"""Tests for the Kaggle published date and version number."""

from envision.scrapers import kaggle
from envision.scrapers.kaggle import KaggleScraper, _version_details

# Trimmed from /datasets/view/paultimothymooney/kermany2018
VIEW = {
    "lastUpdated": "2018-03-25T15:04:56.41Z",
    "currentVersionNumber": 2,
    "versions": [
        {"versionNumber": 2, "creationDate": "2018-03-25T15:04:56.41Z"},
        {"versionNumber": 1, "creationDate": "2018-03-22T12:15:38.623Z"},
    ],
}


class FakeResponse:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


def test_published_is_first_version_and_version_is_current():
    assert _version_details(VIEW) == (
        "2018-03-22T12:15:38.623Z", "2018-03-25T15:04:56.41Z", 2,
    )


def test_version_from_versions_when_current_number_missing():
    view = {k: v for k, v in VIEW.items() if k != "currentVersionNumber"}
    assert _version_details(view)[2] == 2


def test_no_versions_leaves_published_unknown():
    assert _version_details({"lastUpdated": "2020-01-01T00:00:00Z"}) == (
        None, "2020-01-01T00:00:00Z", None,
    )


def _scraper(tmp_path, monkeypatch, view):
    monkeypatch.setattr(kaggle, "_load_credentials", lambda: None)
    s = KaggleScraper(output_dir=tmp_path)
    monkeypatch.setattr(s, "_request", lambda *a, **k: FakeResponse(view))
    monkeypatch.setattr(s, "_list_files_via_remote_zip", lambda *a: ([], 0))
    return s


def test_metadata_has_published_date_first_and_version(tmp_path, monkeypatch):
    s = _scraper(tmp_path, monkeypatch, VIEW)
    meta = s._dataset_to_metadata({"ref": "paultimothymooney/kermany2018"})
    assert meta.version == "2"
    assert meta.publication_year == "2018"
    assert meta.dates == [
        {"dateValue": "2018-03-22T12:15:38.623Z", "dateType": "Issued"},
        {"dateValue": "2018-03-25T15:04:56.41Z", "dateType": "Updated"},
    ]


def test_metadata_falls_back_to_search_result(tmp_path, monkeypatch):
    s = _scraper(tmp_path, monkeypatch, {})
    meta = s._dataset_to_metadata({
        "ref": "a/b",
        "lastUpdated": "2023-08-17T13:35:15.923Z",
        "currentVersionNumber": 1,
    })
    assert meta.version == "1"
    assert meta.dates == [
        {"dateValue": "2023-08-17T13:35:15.923Z", "dateType": "Issued"},
    ]
