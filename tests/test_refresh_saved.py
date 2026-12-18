"""Tests for re-fetching saved records that the source has changed since,
instead of keeping the first saved copy forever."""

import json

import pytest

import envision.scraper as scraper_mod
from envision.metadata import DatasetMetadata, SavedRecords
from envision.scraper import ZenodoScraper
from envision.scrapers import kaggle
from envision.scrapers.dryad import _dryad_modified
from envision.scrapers.figshare import _figshare_modified
from envision.scrapers.kaggle import KaggleScraper
from envision.scrapers.osf import OSFScraper


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


# ---------------------------------------------------------------- SavedRecords

def test_new_records_are_fetched_once_per_run():
    saved = SavedRecords()
    assert saved.should_fetch("a", "t1")
    assert not saved.should_fetch("a", "t1")  # same record under another term
    assert (saved.new, saved.refreshed, saved.unchanged) == (1, 0, 0)


def test_unchanged_saved_record_is_skipped():
    saved = SavedRecords({"a": "t1"})
    assert not saved.should_fetch("a", "t1")
    assert saved.unchanged == 1


def test_changed_saved_record_is_fetched_once():
    saved = SavedRecords({"a": "t1"})
    assert saved.should_fetch("a", "t2")
    assert not saved.should_fetch("a", "t2")
    assert saved.refreshed == 1


def test_record_saved_without_a_value_is_fetched_to_store_one():
    assert SavedRecords({"a": None}).should_fetch("a", "t1")


def test_no_value_from_the_source_keeps_the_saved_copy():
    assert not SavedRecords({"a": "t1"}).should_fetch("a", None)
    assert not SavedRecords({"a": None}).should_fetch("a", "")


def test_ids_are_compared_as_strings():
    assert not SavedRecords({"123": "t1"}).should_fetch(123, "t1")


def test_from_dir_reads_saved_values(tmp_path):
    DatasetMetadata(source="kaggle", source_id="o/a", source_modified="t1").save(tmp_path)
    DatasetMetadata(source="kaggle", source_id="o/b").save(tmp_path)
    (tmp_path / "broken.json").write_text("{not json")
    saved = SavedRecords.from_dir(tmp_path)
    assert saved.stamps == {"o_a": "t1", "o_b": None, "broken": None}


def test_source_modified_survives_save_and_load(tmp_path):
    DatasetMetadata(source="osf", source_id="abc12", source_modified="2021-08-27").save(tmp_path)
    assert DatasetMetadata.load(tmp_path / "abc12.json").source_modified == "2021-08-27"


# ---------------------------------------------------------------- per-source values

def test_dryad_value_has_version_and_day():
    assert _dryad_modified({"versionNumber": 4, "lastModificationDate": "2021-02-04"}) == "v4 2021-02-04"
    assert _dryad_modified({}) is None


def test_figshare_value_prefers_modified_date_then_revision():
    assert _figshare_modified({"modified_date": "m", "timeline": {"revision": "r"}}) == "m"
    assert _figshare_modified({"timeline": {"revision": "r"}}) == "r"
    assert _figshare_modified({"timeline": None}) is None


def test_osf_value_from_share_card():
    assert OSFScraper._card_modified({"dateModified": [{"@value": "2021-08-27"}]}) == "2021-08-27"
    assert OSFScraper._card_modified({"dateModified": "2021-08-27"}) == "2021-08-27"
    assert OSFScraper._card_modified({}) is None


# ---------------------------------------------------------------- Kaggle search

def _kaggle(tmp_path, monkeypatch, listing):
    monkeypatch.setattr(kaggle, "_load_credentials", lambda: None)
    s = KaggleScraper(output_dir=tmp_path)
    s.fetched = []

    def fake_request(method, url, **kwargs):
        if url.endswith("/datasets/list"):
            return FakeResponse(listing if kwargs["params"]["page"] == 1 else [])
        return FakeResponse({})

    def fake_convert(dataset, inspect_zips=True):
        s.fetched.append(dataset["ref"])
        return DatasetMetadata(source="kaggle", source_id=dataset["ref"], title=dataset["title"])

    monkeypatch.setattr(s, "_request", fake_request)
    monkeypatch.setattr(s, "_dataset_to_metadata", fake_convert)
    return s


def test_kaggle_refetches_only_changed_datasets(tmp_path, monkeypatch):
    meta_dir = tmp_path / "metadata" / "kaggle"
    for ref, stamp in (("o/same", "2024-01-01"), ("o/edited", "2024-01-01")):
        DatasetMetadata(source="kaggle", source_id=ref, title="old", source_modified=stamp).save(meta_dir)

    listing = [
        {"ref": "o/same", "title": "new", "lastUpdated": "2024-01-01"},
        {"ref": "o/edited", "title": "new", "lastUpdated": "2025-06-01"},
        {"ref": "o/fresh", "title": "new", "lastUpdated": "2025-06-01"},
    ]
    s = _kaggle(tmp_path, monkeypatch, listing)
    s.search("retina")

    assert s.fetched == ["o/edited", "o/fresh"]
    assert DatasetMetadata.load(meta_dir / "o_same.json").title == "old"
    edited = DatasetMetadata.load(meta_dir / "o_edited.json")
    assert (edited.title, edited.source_modified) == ("new", "2025-06-01")


# ---------------------------------------------------------------- Zenodo search

def _zenodo(tmp_path, monkeypatch, hits, keep):
    meta_dir = tmp_path / "metadata" / "zenodo"
    meta_dir.mkdir(parents=True)
    for rid, modified in ((1, "2024-01-01T00:00:00"), (2, "2024-01-01T00:00:00")):
        (meta_dir / f"{rid}.json").write_text(json.dumps({"id": rid, "modified": modified, "title": "old"}))

    sc = ZenodoScraper(tmp_path)
    pages = [hits]

    def fake_request(session, method, url, failures=None, **kwargs):
        return FakeResponse({"hits": {"total": len(hits), "hits": pages.pop(0) if pages else []}})

    monkeypatch.setattr(scraper_mod, "request_with_backoff", fake_request)
    monkeypatch.setattr(scraper_mod.time, "sleep", lambda s: None)
    sc.enriched = []
    monkeypatch.setattr(sc, "_enrich_record", lambda r, inspect_zips=True: sc.enriched.append(r["id"]) or r)
    monkeypatch.setattr(sc, "_should_keep", lambda r: keep)
    monkeypatch.setattr(sc, "_keep_reason", lambda r: None)
    return sc, meta_dir


def test_zenodo_refetches_records_modified_since_saved(tmp_path, monkeypatch):
    hits = [
        {"id": 1, "modified": "2024-01-01T00:00:00", "title": "new"},
        {"id": 2, "modified": "2025-06-01T00:00:00", "title": "new"},
    ]
    sc, meta_dir = _zenodo(tmp_path, monkeypatch, hits, keep=True)
    sc.search("retina")

    assert sc.enriched == [2]
    assert json.loads((meta_dir / "1.json").read_text())["title"] == "old"
    assert json.loads((meta_dir / "2.json").read_text())["title"] == "new"
    assert sc.stats["refreshed"] == 1
    assert sc.stats["skipped_existing"] == 1


def test_zenodo_drops_a_saved_record_edited_out_of_scope(tmp_path, monkeypatch):
    hits = [{"id": 2, "modified": "2025-06-01T00:00:00"}]
    sc, meta_dir = _zenodo(tmp_path, monkeypatch, hits, keep=False)
    sc.search("retina")

    assert not (meta_dir / "2.json").exists()
    assert (meta_dir / "1.json").exists()
    assert sc.stats["dropped_on_refresh"] == 1
