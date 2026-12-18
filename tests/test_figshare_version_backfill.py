"""Saved Figshare records without a version get it backfilled."""

from envision.metadata import DatasetMetadata
from envision.scrapers.figshare import FigshareScraper


class _Resp:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


def _record(source_id, version=None):
    return DatasetMetadata(source="figshare", source_id=source_id, title="t", version=version)


def test_backfill_adds_missing_versions(tmp_path, monkeypatch):
    sc = FigshareScraper(tmp_path)
    _record("1").save(sc.metadata_dir)
    _record("2", version="3").save(sc.metadata_dir)
    _record("4").save(sc.metadata_dir)

    calls = []

    def fake_request(method, endpoint, **kwargs):
        calls.append(endpoint)
        if endpoint == "articles/4":
            return None  # fetch failed: record left as is
        return _Resp({"version": 2})

    monkeypatch.setattr(sc, "_request", fake_request)

    assert sc.backfill_versions() == {"1": "2"}
    assert calls == ["articles/1", "articles/4"]  # record 2 already had one
    assert DatasetMetadata.load(sc.metadata_dir / "1.json").version == "2"
    assert DatasetMetadata.load(sc.metadata_dir / "2.json").version == "3"
    assert DatasetMetadata.load(sc.metadata_dir / "4.json").version is None


def test_failed_detail_fetch_gets_version_in_same_run(tmp_path, monkeypatch):
    """Detail fetch fails while scraping: the record is saved without a version,
    then the backfill at the end of scrape() retries it."""
    sc = FigshareScraper(tmp_path)
    detail_calls = {"n": 0}

    class _SearchResp(_Resp):
        headers = {}

    def fake_request(method, endpoint, **kwargs):
        if endpoint == "articles/search":
            item_type = kwargs["json"]["item_type"]
            hits = [{"id": 7, "title": "OCT", "doi": "10.6084/m9.figshare.7"}]
            return _SearchResp(hits if item_type == 1 else [])
        if endpoint == "articles/7":
            detail_calls["n"] += 1
            if detail_calls["n"] == 1:
                return None  # detail fetch fails during search
            return _Resp({"id": 7, "version": 5})
        raise AssertionError(endpoint)

    monkeypatch.setattr(sc, "_request", fake_request)

    out = sc.scrape(search_terms=["oct"], inspect_zips=False)

    assert [m.version for m in out] == ["5"]
    assert DatasetMetadata.load(sc.metadata_dir / "7.json").version == "5"


def test_article_version_is_stored_as_string(tmp_path, monkeypatch):
    sc = FigshareScraper(tmp_path)
    monkeypatch.setattr(sc, "_request", lambda method, endpoint, **kw: _Resp({"id": 9, "title": "OCT", "version": 4}))

    meta = sc._article_to_metadata({"id": 9}, inspect_zips=False)

    assert meta.version == "4"


def test_numeric_version_in_saved_record_loads_as_string(tmp_path):
    import json

    path = tmp_path / "5.json"
    path.write_text(json.dumps({"source": "figshare", "source_id": "5", "version": 2}))

    assert DatasetMetadata.load(path).version == "2"
