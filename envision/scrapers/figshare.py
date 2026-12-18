"""
ENVISION Discovery: Figshare Scraper

Searches Figshare for eye imaging datasets via their public API.
API docs: https://docs.figshare.com/
"""

import logging
import re
import time
from pathlib import Path
from typing import Optional

import requests

from ..metadata import DatasetMetadata, SavedRecords
from ..scraper import (
    EYE_IMAGING_EXTS,
    ARCHIVE_EXTS,
    GENOMICS_EXTS,
    SEARCH_TERMS,
    extract_weblinks_from_description,
)
from ..utils import request_with_backoff, ArchiveInspector

logger = logging.getLogger(__name__)

API_BASE = "https://api.figshare.com/v2"
PAGE_SIZE = 1000

# Item types searched (defined_type): figure, media, dataset, fileset. These
# can hold image files; journal contributions, theses and software are left out.
ITEM_TYPES = (1, 2, 3, 4)


def _access_type(detail: dict) -> str:
    """open, embargoed, confidential, metadata_only or download_disabled."""
    if detail.get("is_confidential"):
        return "confidential"
    if detail.get("is_embargoed"):
        return "embargoed"
    if detail.get("is_metadata_record"):
        return "metadata_only"
    if detail.get("download_disabled"):
        return "download_disabled"
    return "open"


def _access_fields(detail: dict) -> dict:
    """access_request / access_request_url / access_conditions / embargo_until.

    Figshare has no built-in request workflow, so for confidential,
    metadata-only and download-disabled items the request route is the
    article page (contact the authors); the reason fields the depositor
    filled in become access_conditions. Embargoed items open by themselves
    on embargo_date.
    """
    url = detail.get("url_public_html") or f"https://figshare.com/articles/dataset/{detail.get('id')}"
    kind = _access_type(detail)
    conditions = (detail.get("confidential_reason") or detail.get("metadata_reason")
                  or detail.get("embargo_reason") or detail.get("embargo_title") or None)
    if conditions:
        conditions = re.sub("<[^<]+?>", " ", str(conditions)).strip() or None
    if kind in ("confidential", "metadata_only", "download_disabled"):
        return {"access_request": True, "access_request_url": url,
                "access_conditions": conditions, "embargo_until": None}
    if kind == "embargoed":
        return {"access_request": False, "access_request_url": None,
                "access_conditions": conditions,
                "embargo_until": detail.get("embargo_date") or None}
    return {"access_request": False, "access_request_url": None,
            "access_conditions": None, "embargo_until": None}


def _figshare_modified(article: dict) -> str | None:
    """Last-modified value of a Figshare search result: modified_date, or
    the timeline's revision date. None when the result has neither."""
    timeline = article.get("timeline") if isinstance(article.get("timeline"), dict) else {}
    return article.get("modified_date") or timeline.get("revision") or None


class FigshareScraper:
    """Scrape Figshare for eye imaging datasets.

    Uses proactive rate limiting (delay before every request) to avoid
    triggering Figshare's aggressive 403 rate limiter. Supports optional
    API token via FIGSHARE_ACCESS_TOKEN env var for higher limits.
    """

    # Figshare rate limits: ~100 req/hr unauthenticated, higher with token
    REQUEST_DELAY = 1.0  # seconds between every API call (proactive)

    def __init__(self, output_dir: Optional[Path] = None):
        import os
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})
        token = os.environ.get("FIGSHARE_ACCESS_TOKEN")
        if token:
            self.session.headers["Authorization"] = f"token {token}"
            self.REQUEST_DELAY = 0.5  # slightly faster with auth
            logger.info("Figshare: using API token (higher rate limits)")
        self.metadata_dir = (Path(output_dir) if output_dir else Path.cwd() / "data") / "metadata" / "figshare"
        self.metadata_dir.mkdir(parents=True, exist_ok=True)
        self.saved = SavedRecords.from_dir(self.metadata_dir)
        if self.saved:
            logger.info(f"Resuming: {len(self.saved)} existing Figshare records")

    def _request(self, method, endpoint, **kwargs):
        """Make a rate-limited Figshare API request."""
        time.sleep(self.REQUEST_DELAY)
        return request_with_backoff(
            self.session, method, f"{API_BASE}/{endpoint}", **kwargs
        )

    def backfill_versions(self) -> dict[str, str]:
        """Add the article version to saved records that lack one.

        Records saved before versions were scraped are skipped by search()
        while Figshare reports them unchanged, so they would never get a version. This
        fetches only articles/{id} for each of them and rewrites the record.
        A record whose detail fetch failed when it was scraped is saved
        without a version, so it is retried here too.
        Returns {source_id: version} for the records updated.
        """
        updated: dict[str, str] = {}
        for path in sorted(self.metadata_dir.glob("*.json")):
            try:
                meta = DatasetMetadata.load(path)
            except Exception as e:
                logger.warning(f"Failed to load {path}: {e}")
                continue
            if meta.version not in (None, ""):
                continue
            resp = self._request("get", f"articles/{meta.source_id}")
            if resp is None:
                logger.debug(f"Could not fetch Figshare article {meta.source_id} for version")
                continue
            version = resp.json().get("version")
            if version in (None, ""):
                continue
            meta.version = str(version)
            meta.save(self.metadata_dir)
            updated[meta.source_id] = meta.version
        if updated:
            logger.info(f"Figshare: added versions to {len(updated)} saved records")
        return updated

    def search(
        self,
        query: str,
        max_results: int | None = None,
        inspect_zips: bool = True,
        item_types: tuple[int, ...] = ITEM_TYPES,
    ) -> list[DatasetMetadata]:
        """Search Figshare for items matching query, one item type at a time.

        Bare words in search_for must all match (Figshare's default). Pages
        follow the X-Cursor response header, which goes past the 10,000
        offset cap of page/page_size paging. max_results None means no cap.
        """
        results = []
        for item_type in item_types:
            cursor = None
            while max_results is None or len(results) < max_results:
                payload = {
                    "search_for": query,
                    "item_type": item_type,
                    "page_size": PAGE_SIZE,
                }
                headers = {"X-Cursor": cursor} if cursor else None
                resp = self._request("post", "articles/search", json=payload, headers=headers)
                if resp is None:
                    logger.warning(f"Figshare search failed for '{query}' (item_type {item_type})")
                    break
                articles = resp.json()
                if not articles:
                    break

                for article in articles:
                    article_id = str(article.get("id", ""))
                    modified = _figshare_modified(article)
                    if not article_id or not self.saved.should_fetch(article_id, modified):
                        continue

                    meta = self._article_to_metadata(article, inspect_zips)
                    if meta:
                        meta.source_modified = modified
                        meta.save(self.metadata_dir)
                        results.append(meta)
                    if max_results is not None and len(results) >= max_results:
                        break

                cursor = resp.headers.get("X-Cursor")
                if len(articles) < PAGE_SIZE or not cursor:
                    break

        return results

    def scrape(
        self,
        search_terms: list[str] | None = None,
        max_per_query: int | None = None,
        inspect_zips: bool = True,
    ) -> list[DatasetMetadata]:
        """Run full scrape using all search terms (max_per_query None or 0: no cap)."""
        if search_terms is None:
            search_terms = SEARCH_TERMS

        self.backfill_versions()

        all_results = []
        for i, term in enumerate(search_terms, 1):
            logger.info(f"[{i}/{len(search_terms)}] Figshare: '{term}'")
            results = self.search(term, max_results=max_per_query or None, inspect_zips=inspect_zips)
            all_results.extend(results)
            logger.info(f"  Found {len(results)} (total: {len(all_results)})")

        # Retry versions for records saved this run after a failed detail fetch
        backfilled = self.backfill_versions()
        for meta in all_results:
            if meta.source_id in backfilled:
                meta.version = backfilled[meta.source_id]
        logger.info(f"Figshare: {self.saved.summary()}")
        return all_results

    def _article_to_metadata(
        self, article: dict, inspect_zips: bool = True
    ) -> DatasetMetadata | None:
        """Convert a Figshare article to DatasetMetadata."""
        # Fetch full article details for file list
        article_id = article.get("id")
        resp = self._request("get", f"articles/{article_id}")
        if resp is not None:
            detail = resp.json()
        else:
            logger.debug(f"Could not fetch Figshare article {article_id} after retries")
            detail = article

        files = detail.get("files", [])
        file_names = [f.get("name", "") for f in files]
        file_types: set[str] = set()
        total_size = 0
        img_count = 0
        medical_count = 0
        archive_count = 0
        genomics_count = 0
        zip_contents: list[str] = []
        download_files: list[dict] = []

        for f in files:
            name_lower = f.get("name", "").lower()
            total_size += f.get("size", 0)

            f_url = f.get("download_url")
            if f_url:
                download_files.append({
                    "name": f.get("name", ""),
                    "size_bytes": f.get("size", 0),
                    "url": f_url,
                    "file_id": f.get("id"),
                    "checksum": f.get("computed_md5") or f.get("supplied_md5"),
                })

            if "." in name_lower:
                raw_ext = "." + name_lower.rsplit(".", 1)[-1]
                file_types.add(raw_ext)

            for ext in sorted(
                EYE_IMAGING_EXTS | ARCHIVE_EXTS | GENOMICS_EXTS,
                key=len,
                reverse=True,
            ):
                if name_lower.endswith(ext):
                    file_types.add(ext)
                    if ext in EYE_IMAGING_EXTS:
                        if ext in {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif"}:
                            img_count += 1
                        else:
                            medical_count += 1
                    elif ext in ARCHIVE_EXTS:
                        archive_count += 1
                    elif ext in GENOMICS_EXTS:
                        genomics_count += 1
                    break

            # Archive inspection (ZIP, TAR, TAR.GZ)
            if inspect_zips and any(name_lower.endswith(ext) for ext in (".zip", ".tar", ".tar.gz", ".tgz")):
                download_url = f.get("download_url")
                if download_url:
                    try:
                        contents = ArchiveInspector.inspect_archive(
                            download_url, f.get("name", ""), self.session
                        )
                        if contents:
                            zip_contents.extend(contents[:50])
                            for zf in contents:
                                if "." in zf:
                                    file_types.add("." + zf.rsplit(".", 1)[-1].lower())
                            summary = ArchiveInspector.summarize_contents(contents)
                            img_count += summary.get("imaging_file_count", 0)
                    except Exception:
                        pass

        # Description
        description = detail.get("description", "")
        if description:
            from bs4 import BeautifulSoup

            try:
                description = BeautifulSoup(description, "html.parser").get_text()
            except Exception:
                pass

        # Keywords / tags
        tags = detail.get("tags", [])
        categories = [c.get("title", "") for c in detail.get("categories", [])]
        keywords = tags + categories

        # Creators
        creators = []
        for author in detail.get("authors", []):
            creators.append({
                "creatorName": author.get("full_name", ""),
                "nameType": "Personal",
            })

        # DOI
        doi = detail.get("doi")

        # get version
        version = detail.get("version")
        version = str(version) if version not in (None, "") else None

        # Publication year
        pub_date = detail.get("published_date", "")
        pub_year = pub_date[:4] if pub_date and len(pub_date) >= 4 else None

        # License
        lic = detail.get("license", {})
        license_name = lic.get("name") if isinstance(lic, dict) else str(lic) if lic else None

        return DatasetMetadata(
            source="figshare",
            source_id=str(article_id),
            doi=doi,
            url=detail.get("url_public_html", f"https://figshare.com/articles/dataset/{article_id}"),
            title=detail.get("title", ""),
            description=description[:10_000],
            keywords=keywords,
            file_names=file_names[:50],
            file_types=file_types,
            file_count=len(files),
            total_size_bytes=total_size,
            img_count=img_count,
            medical_count=medical_count,
            archive_count=archive_count,
            genomics_count=genomics_count,
            zip_contents=zip_contents,
            access_type=_access_type(detail),
            license=license_name,
            **_access_fields(detail),
            creators=creators,
            publication_year=pub_year,
            dates=[{"dateValue": pub_date, "dateType": "Available"}] if pub_date else [],
            related_identifiers=[],
            external_links=[],
            files=download_files,
            version=version
        )
