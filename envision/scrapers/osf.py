"""
ENVISION Discovery: OSF Scraper

Searches Open Science Framework for eye imaging datasets.

OSF search runs on SHARE (https://share.osf.io/trove/index-card-search), the
index behind the search page on osf.io. The old api.osf.io/v2/search/
endpoint returns 404 since late 2026. SHARE gives the ids of matching
projects and registrations; each new one is then read from the OSF API
(/v2/nodes/<id>/ or /v2/registrations/<id>/), which also lists its files.

API docs: https://developer.osf.io/ and https://share.osf.io/trove/docs
Rate limits: Unauthenticated 100 req/hr. Authenticated (token) 10,000 req/day.

Set OSF_TOKEN env var for higher rate limits:
    export OSF_TOKEN=<your-personal-access-token>
Create tokens at: https://osf.io/settings/tokens
"""

import logging
import os
import re
import time
from html import unescape
from pathlib import Path
from typing import Optional

import requests

from ..metadata import DatasetMetadata, SavedRecords
from ..scraper import (
    EYE_IMAGING_EXTS,
    ARCHIVE_EXTS,
    GENOMICS_EXTS,
    SEARCH_TERMS,
)
from ..utils import request_with_backoff, ArchiveInspector

logger = logging.getLogger(__name__)

API_BASE = "https://api.osf.io/v2"
SEARCH_URL = "https://share.osf.io/trove/index-card-search"

# SHARE resource type -> OSF API collection. Preprints, files and users are
# not searched, as before.
SEARCH_TYPES = {
    "Project": "nodes",
    "ProjectComponent": "nodes",
    "Registration": "registrations",
    "RegistrationComponent": "registrations",
}


class OSFScraper:
    """Scrape OSF for eye imaging datasets.

    OSF rate limits:
      - Unauthenticated: 100 requests/hour (hard hourly window)
      - Authenticated (OSF_TOKEN): ~10,000 requests/day

    This scraper tracks request count and pauses at the hourly limit
    until the window resets, rather than hammering 403s for hours.
    """

    REQUEST_DELAY = 2.0   # seconds between every API call (proactive)
    HOURLY_LIMIT = 95     # stay under 100/hr with a safety margin
    HOURLY_LIMIT_AUTH = 400  # ~10K/day = ~400/hr with margin

    def __init__(self, output_dir: Optional[Path] = None):
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})

        token = os.environ.get("OSF_TOKEN")
        if token:
            self.session.headers.update({"Authorization": f"Bearer {token}"})
            self._rate_limit = self.HOURLY_LIMIT_AUTH
            logger.info(f"OSF: Authenticated (~{self._rate_limit} req/hr)")
        else:
            self._rate_limit = self.HOURLY_LIMIT
            logger.info(f"OSF: Unauthenticated ({self._rate_limit} req/hr). Set OSF_TOKEN for more.")

        self._request_count = 0
        self._window_start = time.time()
        self._failed_searches = 0

        self.metadata_dir = (Path(output_dir) if output_dir else Path.cwd() / "data") / "metadata" / "osf"
        self.metadata_dir.mkdir(parents=True, exist_ok=True)
        self.saved = SavedRecords.from_dir(self.metadata_dir)
        if self.saved:
            logger.info(f"Resuming: {len(self.saved)} existing OSF records")

    def _request(self, method, url_or_endpoint, **kwargs):
        """Make a rate-limited OSF API request, respecting the hourly window."""
        # Check if we've hit the hourly limit
        elapsed = time.time() - self._window_start
        if self._request_count >= self._rate_limit:
            wait = max(0, 3600 - elapsed) + 5  # wait until window resets + buffer
            if wait > 0:
                logger.info(
                    f"  OSF: {self._request_count} requests in {elapsed/60:.0f}min, "
                    f"pausing {wait/60:.1f}min until hourly window resets"
                )
                time.sleep(wait)
            self._request_count = 0
            self._window_start = time.time()

        # Reset window if an hour has passed
        if elapsed >= 3600:
            self._request_count = 0
            self._window_start = time.time()

        time.sleep(self.REQUEST_DELAY)
        self._request_count += 1
        return request_with_backoff(
            self.session, method, url_or_endpoint, max_retries=5, **kwargs
        )

    def search(
        self,
        query: str,
        max_results: int = 50,
    ) -> list[DatasetMetadata]:
        """Search OSF projects and registrations by full text (SHARE index)."""
        results = []
        url = SEARCH_URL
        params = {
            "cardSearchText": query,
            "cardSearchFilter[resourceType]": ",".join(SEARCH_TYPES),
            "page[size]": 25,
        }
        first_page = True

        while url and len(results) < max_results:
            resp = self._request("get", url, params=params)
            if resp is None:
                if first_page:
                    self._failed_searches += 1
                break
            first_page = False

            try:
                data = resp.json()
            except ValueError:
                logger.warning(f"  OSF search: response for '{query}' is not JSON")
                self._failed_searches += 1
                break
            cards = data.get("data") or []
            if not cards:
                break

            for card in cards:
                item_id, item_type = self._card_id_and_type(card)
                # Only projects and registrations (not preprints, files, users)
                if not item_id or item_type is None:
                    continue
                modified = self._card_modified(card)
                if not self.saved.should_fetch(item_id, modified):
                    continue

                item = self._get_item(item_id, item_type)
                if item is None:
                    continue
                meta = self._item_to_metadata(item)
                if meta:
                    meta.source_modified = modified
                    meta.save(self.metadata_dir)
                    results.append(meta)

            # Pagination: the next link carries the query and a cursor
            url = (data.get("links") or {}).get("next")
            params = {}

        return results

    @staticmethod
    def _card_modified(card) -> Optional[str]:
        """dateModified of a SHARE search result (a day, no time), or None."""
        values = card.get("dateModified") if isinstance(card, dict) else None
        if not isinstance(values, list):
            values = [values]
        for v in values:
            if isinstance(v, dict):
                v = v.get("@value")
            if v:
                return str(v)
        return None

    @staticmethod
    def _card_id_and_type(card) -> tuple[str, Optional[str]]:
        """OSF id and API collection ("nodes" / "registrations") of one
        SHARE search result. The collection is None for other resource types."""
        if not isinstance(card, dict):
            return "", None
        iri = str(card.get("@id") or "")
        m = re.match(r"^https?://osf\.io/([a-z0-9]+)/?$", iri, flags=re.I)
        if not m:
            return "", None
        item_type = None
        for rt in card.get("resourceType") or []:
            name = rt.get("@id") if isinstance(rt, dict) else rt
            if name in SEARCH_TYPES:
                item_type = SEARCH_TYPES[name]
                break
        return m.group(1).lower(), item_type

    def _get_item(self, item_id: str, item_type: str) -> dict | None:
        """Read one project or registration from the OSF API. The result has
        the shape the old search endpoint returned (id, type, attributes)."""
        resp = self._request("get", f"{API_BASE}/{item_type}/{item_id}/")
        if resp is None:
            return None
        try:
            item = resp.json().get("data")
        except ValueError:
            return None
        if not isinstance(item, dict) or not item.get("id"):
            return None
        item.setdefault("type", item_type)
        return item

    def scrape(
        self,
        search_terms: list[str] | None = None,
        max_per_query: int = 50,
    ) -> list[DatasetMetadata]:
        """Run full scrape using all search terms."""
        if search_terms is None:
            search_terms = SEARCH_TERMS

        all_results = []
        self._failed_searches = 0
        for i, term in enumerate(search_terms, 1):
            logger.info(f"[{i}/{len(search_terms)}] OSF: '{term}'")
            results = self.search(term, max_results=max_per_query)
            all_results.extend(results)
            logger.info(f"  Found {len(results)} (total: {len(all_results)})")
        if self._failed_searches:
            # A dead endpoint used to look like "no new records". Say so.
            level = logging.ERROR if self._failed_searches == len(search_terms) else logging.WARNING
            logger.log(
                level,
                f"OSF: search failed for {self._failed_searches} of "
                f"{len(search_terms)} terms ({SEARCH_URL}). Records already on "
                f"disk are kept.",
            )
        logger.info(f"OSF: {self.saved.summary()}")
        return all_results

    def _get_files(self, item_id: str, item_type: str) -> list[dict]:
        """Fetch file list for an OSF node or registration."""
        endpoint = "registrations" if item_type == "registrations" else "nodes"
        resp = self._request(
            "get",
            f"{API_BASE}/{endpoint}/{item_id}/files/osfstorage/",
            params={"page[size]": 100},
        )
        if resp is None:
            return []
        try:
            return resp.json().get("data", [])
        except Exception:
            return []

    def _list_files_recursive(
        self, node_id: str, item_type: str = "nodes",
        max_depth: int = 2, max_calls: int = 6,
    ) -> list[tuple[str, int]]:
        """Walk the OSF storage tree for one node/registration and return
        ``[(filename, size_bytes), ...]``.

        Budgeted breadth-first traversal: at most ``max_calls`` API hits per
        record, descending at most ``max_depth`` levels. Entries we don't
        reach within budget are silently skipped — the goal is good-enough
        file_types coverage given OSF's 100/400 req-hour cap, not a perfect
        listing.
        """
        endpoint = "registrations" if item_type == "registrations" else "nodes"
        start_url = f"{API_BASE}/{endpoint}/{node_id}/files/osfstorage/"
        queue: list[tuple[str, int]] = [(start_url, 0)]
        files: list[tuple[str, int]] = []
        calls_used = 0

        while queue and calls_used < max_calls:
            url, depth = queue.pop(0)
            resp = self._request(
                "get", url, params={"page[size]": 100},
            )
            calls_used += 1
            if resp is None or resp.status_code != 200:
                continue
            try:
                data = resp.json().get("data", [])
            except Exception:
                continue
            for entry in data:
                a = entry.get("attributes", {}) or {}
                kind = a.get("kind")
                name = a.get("name") or ""
                if kind == "file":
                    files.append((name, a.get("size") or 0))
                elif kind == "folder" and depth < max_depth:
                    rel = (
                        entry.get("relationships", {})
                        .get("files", {}).get("links", {})
                        .get("related", {}).get("href")
                    )
                    if rel:
                        queue.append((rel, depth + 1))
        return files

    def _files_to_counts(self, file_entries: list[tuple[str, int]]) -> dict:
        """Categorize a list of (name, size) tuples into the file-field
        counters used by DatasetMetadata."""
        file_types: set[str] = set()
        img_count = 0
        medical_count = 0
        archive_count = 0
        genomics_count = 0

        for name, _ in file_entries:
            name_lower = name.lower()
            if "." in name_lower:
                file_types.add("." + name_lower.rsplit(".", 1)[-1])
            for ext in sorted(
                EYE_IMAGING_EXTS | ARCHIVE_EXTS | GENOMICS_EXTS,
                key=len, reverse=True,
            ):
                if name_lower.endswith(ext):
                    file_types.add(ext)
                    if ext in EYE_IMAGING_EXTS:
                        if ext in {".jpg", ".jpeg", ".png", ".tif",
                                   ".tiff", ".bmp", ".gif"}:
                            img_count += 1
                        else:
                            medical_count += 1
                    elif ext in ARCHIVE_EXTS:
                        archive_count += 1
                    elif ext in GENOMICS_EXTS:
                        genomics_count += 1
                    break
        return {
            "file_types": file_types,
            "img_count": img_count,
            "medical_count": medical_count,
            "archive_count": archive_count,
            "genomics_count": genomics_count,
        }

    def _item_to_metadata(self, item: dict) -> DatasetMetadata | None:
        """Convert an OSF search result to DatasetMetadata."""
        attrs = item.get("attributes", {})
        item_id = item.get("id", "")
        item_type = item.get("type", "nodes")

        title = attrs.get("title", "")
        if not title:
            return None

        description = attrs.get("description", "")
        if description:
            description = unescape(re.sub("<[^<]+?>", " ", description)).strip()

        keywords = attrs.get("tags", [])
        if not isinstance(keywords, list):
            keywords = []

        # Budgeted recursive file listing (≤6 API calls per record, depth ≤2).
        # We previously skipped this entirely because OSF unauth is 100 req/hr;
        # with an OSF_TOKEN it's ~400 req/hr which makes the budget workable.
        file_entries = self._list_files_recursive(item_id, item_type=item_type)
        file_names = [n for n, _ in file_entries]
        total_size = sum(s for _, s in file_entries)
        counts = self._files_to_counts(file_entries)
        file_types = counts["file_types"]
        img_count = counts["img_count"]
        medical_count = counts["medical_count"]
        archive_count = counts["archive_count"]
        genomics_count = counts["genomics_count"]
        zip_contents: list[str] = []

        # Dates
        date_created = attrs.get("date_created", "")
        date_modified = attrs.get("date_modified", "")
        pub_year = date_created[:4] if date_created and len(date_created) >= 4 else None

        dates = []
        if date_created:
            dates.append({"dateValue": date_created[:10], "dateType": "Created"})
        if date_modified:
            dates.append({"dateValue": date_modified[:10], "dateType": "Updated"})

        return DatasetMetadata(
            source="osf",
            source_id=item_id,
            doi=None,
            url=f"https://osf.io/{item_id}/",
            title=title,
            description=description[:10_000],
            keywords=keywords,
            file_names=file_names[:50],
            file_types=file_types,
            file_count=len(file_entries),
            total_size_bytes=total_size,
            img_count=img_count,
            medical_count=medical_count,
            archive_count=archive_count,
            genomics_count=genomics_count,
            zip_contents=zip_contents,
            access_type="open" if attrs.get("public", True) else "restricted",
            license=None,
            # Private OSF nodes take access requests on the node page.
            access_request=False if attrs.get("public", True) else True,
            access_request_url=None if attrs.get("public", True) else f"https://osf.io/{item_id}/",
            creators=[],
            publication_year=pub_year,
            dates=dates,
            related_identifiers=[],
            external_links=[],
            files=[],  # OSF files not fetched at scrape time (rate-limited); see downloader OSF path
        )
