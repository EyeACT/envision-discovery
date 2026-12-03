"""Tests for the OSF scraper's search, which moved from api.osf.io/v2/search/
(404 since late 2026) to the SHARE index behind osf.io's own search page."""

import logging

import pytest

from envision.scrapers import osf as osf_mod
from envision.scrapers.osf import API_BASE, SEARCH_TYPES, SEARCH_URL, OSFScraper


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def card(osf_id, kind="Project"):
    return {"@id": f"https://osf.io/{osf_id}", "resourceType": [{"@id": kind}]}


def item(osf_id, collection="nodes", title="Retinal OCT volumes"):
    return {
        "data": {
            "id": osf_id,
            "type": collection,
            "attributes": {
                "title": title,
                "description": "<p>OCT scans</p>",
                "tags": ["oct"],
                "date_created": "2025-01-17T15:41:20",
                "date_modified": "2025-02-01T10:00:00",
                "public": True,
            },
        }
    }


@pytest.fixture
def scraper(tmp_path, monkeypatch):
    monkeypatch.delenv("OSF_TOKEN", raising=False)
    monkeypatch.setattr(osf_mod.time, "sleep", lambda s: None)
    s = OSFScraper(output_dir=tmp_path)
    s.calls = []
    return s


def route(scraper, pages, items=None, files=None):
    """Serve search pages in order, items by id, and an empty file listing."""
    pages = list(pages)
    items = items or {}

    def fake_request(method, url, **kwargs):
        scraper.calls.append((url, kwargs.get("params")))
        if url.startswith(SEARCH_URL):
            return pages.pop(0) if pages else None
        if "/files/" in url:
            return FakeResponse({"data": files or []})
        osf_id = url.rstrip("/").rsplit("/", 1)[-1]
        return items.get(osf_id)

    scraper._request = fake_request


def test_search_asks_share_for_projects_and_registrations(scraper):
    route(scraper, [FakeResponse({"data": [], "links": {}})])
    scraper.search("retinal OCT")
    url, params = scraper.calls[0]
    assert url == SEARCH_URL
    assert params["cardSearchText"] == "retinal OCT"
    assert params["cardSearchFilter[resourceType]"].split(",") == list(SEARCH_TYPES)
    assert "api.osf.io/v2/search" not in url


def test_results_are_read_from_the_osf_api_and_saved(scraper):
    route(
        scraper,
        [FakeResponse({"data": [card("abc12"), card("reg34", "Registration")], "links": {}})],
        items={"abc12": FakeResponse(item("abc12")), "reg34": FakeResponse(item("reg34", "registrations"))},
        files=[{"attributes": {"kind": "file", "name": "scan_001.tif", "size": 10}}],
    )
    found = scraper.search("retinal OCT")

    assert [m.source_id for m in found] == ["abc12", "reg34"]
    urls = [u for u, _ in scraper.calls]
    assert f"{API_BASE}/nodes/abc12/" in urls
    assert f"{API_BASE}/registrations/reg34/" in urls
    assert f"{API_BASE}/registrations/reg34/files/osfstorage/" in urls
    first = found[0]
    assert first.source == "osf"
    assert first.url == "https://osf.io/abc12/"
    assert first.title == "Retinal OCT volumes"
    assert first.description == "OCT scans"
    assert first.keywords == ["oct"]
    assert first.img_count == 1
    assert (scraper.metadata_dir / "abc12.json").exists()


def test_seen_ids_and_other_types_cost_no_lookup(scraper):
    scraper.seen_ids.add("old11")
    route(
        scraper,
        [FakeResponse({"data": [card("old11"), card("pre22", "Preprint"), card("new33"), "junk", {"@id": "https://example.org/x"}], "links": {}})],
        items={"new33": FakeResponse(item("new33"))},
    )
    found = scraper.search("glaucoma dataset")
    assert [m.source_id for m in found] == ["new33"]
    lookups = [u for u, _ in scraper.calls if u.startswith(API_BASE) and "/files/" not in u]
    assert lookups == [f"{API_BASE}/nodes/new33/"]


def test_follows_the_next_link_until_the_cap(scraper):
    next_url = SEARCH_URL + "?page%5Bcursor%5D=abc"
    route(
        scraper,
        [
            FakeResponse({"data": [card("aaa11")], "links": {"next": next_url}}),
            FakeResponse({"data": [card("bbb22")], "links": {"next": next_url + "2"}}),
            FakeResponse({"data": [card("ccc33")], "links": {}}),
        ],
        items={k: FakeResponse(item(k)) for k in ("aaa11", "bbb22", "ccc33")},
    )
    found = scraper.search("fundus photography", max_results=2)
    assert [m.source_id for m in found] == ["aaa11", "bbb22"]
    searches = [(u, p) for u, p in scraper.calls if u.startswith(SEARCH_URL)]
    assert searches[1] == (next_url, {})
    assert len(searches) == 2


def test_record_that_cannot_be_read_is_skipped(scraper):
    route(
        scraper,
        [FakeResponse({"data": [card("gone1"), card("good2")], "links": {}})],
        items={"good2": FakeResponse(item("good2"))},  # gone1 -> None (401, 404, 410)
    )
    assert [m.source_id for m in scraper.search("macular OCT")] == ["good2"]


def test_dead_search_endpoint_is_reported(scraper, caplog):
    route(scraper, [])  # every search request fails
    with caplog.at_level(logging.WARNING, logger=osf_mod.logger.name):
        found = scraper.scrape(search_terms=["a", "b", "c"])
    assert found == []
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "search failed for 3 of 3 terms" in errors[0].getMessage()


def test_partly_failed_search_is_a_warning(scraper, caplog):
    route(scraper, [FakeResponse({"data": [], "links": {}}), FakeResponse(ValueError("not json"))])
    with caplog.at_level(logging.WARNING, logger=osf_mod.logger.name):
        scraper.scrape(search_terms=["a", "b"])
    assert not [r for r in caplog.records if r.levelno == logging.ERROR]
    assert any("search failed for 1 of 2 terms" in r.getMessage() for r in caplog.records)
