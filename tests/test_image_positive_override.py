"""Tests for the opt-in image-positive override.

The override must do nothing unless a list is given, and when a list is
given it may only turn NEGATIVE into EYE_IMAGING for records on the list.
"""

import argparse
import json

import pytest

from envision import cli, overrides, pipeline
from envision.metadata import DatasetMetadata
from envision.overrides import ImagePositives, load_image_positives


def cls(label, p_eye):
    return {
        "label": label,
        "confidence": max(p_eye, 1 - p_eye),
        "probabilities": {"EYE_IMAGING": p_eye, "NEGATIVE": 1 - p_eye},
    }


def meta(source, source_id, doi=None, url="", title="t"):
    return DatasetMetadata(source=source, source_id=source_id, doi=doi, url=url, title=title)


def write_list(tmp_path, text, name="list.csv"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


RECORDS = [
    meta("zenodo", "111", doi="10.5281/zenodo.111"),            # NEGATIVE, on the list
    meta("zenodo", "222", doi="10.5281/zenodo.222"),            # NEGATIVE, not on the list
    meta("figshare", "333", doi="10.1371/journal.pone.1.g002"),  # EYE_IMAGING, on the list
    meta("datacite", "10.6084/m9.figshare.444.v2", doi="10.6084/m9.figshare.444.v2"),  # NEGATIVE, on the list
]
CLASSES = [cls("NEGATIVE", 0.02), cls("NEGATIVE", 0.03), cls("EYE_IMAGING", 0.97), cls("NEGATIVE", 0.10)]
LIST_CSV = (
    "repository,record_id,doi,title\n"
    "zenodo,111,10.5281/zenodo.111,a\n"
    "figshare,figshare-333,10.1371/journal.pone.1.g002,b\n"
    "figshare,figshare-444,10.6084/m9.figshare.444.v1,c\n"
    "zenodo,999,10.5281/zenodo.999,never scraped\n"
)


# ── off by default ───────────────────────────────────────────────────


def test_without_a_list_rows_are_exactly_as_before():
    rows, addf = pipeline._build_results(RECORDS, CLASSES)
    assert [r["label"] for r in rows] == ["NEGATIVE", "NEGATIVE", "EYE_IMAGING", "NEGATIVE"]
    for row in rows:
        assert "label_source" not in row
        assert "text_label" not in row
    assert [m.source_id for m, _ in addf] == ["333"]


def test_off_when_neither_flag_nor_environment(monkeypatch):
    monkeypatch.delenv(overrides.ENV_VAR, raising=False)
    assert overrides.from_args_or_env(None) is None
    monkeypatch.setenv(overrides.ENV_VAR, "  ")
    assert overrides.from_args_or_env(None) is None


# ── with a list ──────────────────────────────────────────────────────


def test_listed_negative_becomes_eye_imaging(tmp_path):
    positives = load_image_positives(write_list(tmp_path, LIST_CSV))
    rows, addf = pipeline._build_results(RECORDS, CLASSES, positives)

    assert [r["label"] for r in rows] == ["EYE_IMAGING", "NEGATIVE", "EYE_IMAGING", "EYE_IMAGING"]
    assert [r["label_source"] for r in rows] == [
        "image_classifier", "text_classifier", "text_classifier", "image_classifier",
    ]
    assert [r["text_label"] for r in rows] == ["NEGATIVE", "NEGATIVE", "EYE_IMAGING", "NEGATIVE"]
    # the text classifier's numbers are kept as they were
    assert rows[0]["prob_eye_imaging"] == 0.02
    assert rows[0]["confidence"] == 0.98
    # exported records carry the new label
    assert [(m.source_id, c["label"]) for m, c in addf] == [
        ("111", "EYE_IMAGING"), ("333", "EYE_IMAGING"), ("10.6084/m9.figshare.444.v2", "EYE_IMAGING"),
    ]
    assert positives.relabelled == 2
    assert positives.already_positive == 1
    assert positives.unmatched() == ["zenodo:999"]


def test_list_never_turns_a_positive_negative(tmp_path):
    positives = load_image_positives(write_list(tmp_path, "source,source_id\nzenodo,111\n"))
    rows, _ = pipeline._build_results(RECORDS, CLASSES, positives)
    assert rows[2]["label"] == "EYE_IMAGING"
    assert rows[1]["label"] == "NEGATIVE"


def test_overridden_records_reach_the_eye_imaging_file(tmp_path):
    positives = load_image_positives(write_list(tmp_path, LIST_CSV))
    rows, _ = pipeline._build_results(RECORDS, CLASSES, positives)
    pipeline._save_results(rows, "zenodo", tmp_path / "results")
    saved = json.loads((tmp_path / "results" / "zenodo_eye_imaging.json").read_text())
    assert [r["source_id"] for r in saved] == ["333", "10.6084/m9.figshare.444.v2", "111"]


# ── matching ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "listed, scraped, expected",
    [
        (dict(source="zenodo", source_id="5"), dict(source="zenodo", source_id="5"), True),
        (dict(source="zenodo", source_id="5"), dict(source="kaggle", source_id="5"), False),
        # a Zenodo record that came in through DataCite
        (dict(source="zenodo", source_id="5"), dict(source="datacite", source_id="x", doi="10.5281/zenodo.5"), True),
        (dict(source="zenodo", source_id="5"), dict(source="datacite", source_id="x", doi="10.5281/zenodo.55"), False),
        # Figshare version DOIs are one article
        (dict(source="figshare", source_id="figshare-7"), dict(source="datacite", source_id="x", doi="10.6084/m9.figshare.7.v3"), True),
        (dict(doi="10.6084/m9.figshare.7.v1"), dict(source="figshare", source_id="7"), True),
        (dict(doi="10.6084/m9.figshare.7.v1"), dict(source="figshare", source_id="70"), False),
        # publisher DOIs match exactly, with or without the resolver prefix
        (dict(doi="https://doi.org/10.1371/Journal.pone.1.g002"), dict(source="figshare", source_id="9", doi="10.1371/journal.pone.1.g002"), True),
        (dict(doi="10.1371/journal.pone.1.g002"), dict(source="figshare", source_id="9", doi="10.1371/journal.pone.1.g003"), False),
        # URL only
        (dict(url="https://zenodo.org/records/8"), dict(source="zenodo", source_id="8"), True),
        (dict(url="https://plos.figshare.com/articles/figure/_Some_title_/1000455"), dict(source="figshare", source_id="1000455"), True),
    ],
)
def test_matching(listed, scraped, expected):
    positives = ImagePositives([{"name": "x", "keys": overrides._keys(**listed)}])
    assert positives.match(**scraped) is expected


# ── reading the list ─────────────────────────────────────────────────


def test_reads_source_and_repository_headers(tmp_path):
    a = load_image_positives(write_list(tmp_path, "source,source_id\nzenodo,1\n", "a.csv"))
    b = load_image_positives(write_list(tmp_path, "Repository,Record_ID,extra\nzenodo,1,z\n", "b.csv"))
    assert a.match("zenodo", "1") and b.match("zenodo", "1")


def test_rows_with_nothing_to_match_on_are_counted(tmp_path):
    positives = load_image_positives(write_list(tmp_path, "source,source_id,doi\nzenodo,1,\n,,\nzenodo,,\n"))
    assert len(positives) == 1
    assert positives.skipped == 2


def test_missing_file_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_image_positives(tmp_path / "nope.csv")


def test_list_without_a_usable_column_is_an_error(tmp_path):
    with pytest.raises(ValueError):
        load_image_positives(write_list(tmp_path, "title,notes\na,b\n"))


def test_flag_wins_over_environment(tmp_path, monkeypatch):
    env_list = write_list(tmp_path, "source,source_id\nzenodo,1\n", "env.csv")
    arg_list = write_list(tmp_path, "source,source_id\nzenodo,2\n", "arg.csv")
    monkeypatch.setenv(overrides.ENV_VAR, str(env_list))
    assert overrides.from_args_or_env(None).match("zenodo", "1")
    chosen = overrides.from_args_or_env(str(arg_list))
    assert chosen.match("zenodo", "2") and not chosen.match("zenodo", "1")


# ── command line ─────────────────────────────────────────────────────


def test_report_is_written_next_to_the_results(tmp_path, capsys):
    positives = load_image_positives(write_list(tmp_path, LIST_CSV))
    pipeline._build_results(RECORDS, CLASSES, positives)
    args = argparse.Namespace(source="all", results_dir=str(tmp_path / "results"))
    cli._report_image_positives(positives, args)

    report = json.loads((tmp_path / "results" / "image_positive_override.json").read_text())
    assert report["records_on_list"] == 4
    assert report["matched_in_scrape"] == 3
    assert report["relabelled_negative_to_eye_imaging"] == 2
    assert report["already_eye_imaging_by_text"] == 1
    assert report["not_in_scrape"] == ["zenodo:999"]
    assert "NEGATIVE -> EYE_IMAGING:       2" in capsys.readouterr().out
