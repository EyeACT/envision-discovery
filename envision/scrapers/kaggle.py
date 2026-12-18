"""
ENVISION Discovery: Kaggle Scraper

Searches Kaggle for eye imaging datasets via their public API.
API docs: https://github.com/Kaggle/kaggle-api
"""

import json
import logging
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
)
from ..utils import request_with_backoff, ArchiveInspector

logger = logging.getLogger(__name__)

API_BASE = "https://www.kaggle.com/api/v1"


def _load_credentials() -> dict | None:
    """Load Kaggle API credentials.

    Supports three methods (checked in order):
      1. KAGGLE_API_TOKEN env var (new-style bearer token, starts with KGAT_)
      2. KAGGLE_USERNAME + KAGGLE_KEY env vars (legacy basic auth)
      3. ~/.kaggle/kaggle.json file (legacy basic auth)

    Returns dict with either {"bearer": token} or {"basic": (user, key)},
    or None if no credentials found.
    """
    import os

    # New-style API token (Bearer auth)
    api_token = os.environ.get("KAGGLE_API_TOKEN")
    if api_token:
        return {"bearer": api_token}

    # Legacy username + key (Basic auth)
    username = os.environ.get("KAGGLE_USERNAME")
    key = os.environ.get("KAGGLE_KEY")
    if username and key:
        return {"basic": (username, key)}

    kaggle_json = Path.home() / ".kaggle" / "kaggle.json"
    if kaggle_json.exists():
        try:
            creds = json.loads(kaggle_json.read_text())
            username = creds.get("username")
            key = creds.get("key")
            if username and key:
                return {"basic": (username, key)}
        except (json.JSONDecodeError, KeyError) as e:
            logger.warning(f"Failed to parse {kaggle_json}: {e}")

    logger.warning(
        "Kaggle credentials not found. Set KAGGLE_API_TOKEN env var "
        "(new-style token starting with KGAT_), or KAGGLE_USERNAME + "
        "KAGGLE_KEY, or create ~/.kaggle/kaggle.json."
    )
    return None


def _version_details(view: dict) -> tuple[str | None, str | None, int | None]:
    """Return (published, updated, version) from a /datasets/view/ response.

    published is the creationDate of the first version, updated the
    creationDate of the current one (same as lastUpdated), and version the
    current version number. Any of them is None when Kaggle doesn't give it.
    """
    versions = [
        v for v in (view.get("versions") or [])
        if isinstance(v, dict) and v.get("creationDate")
    ]
    published = updated = None
    if versions:
        by_number = sorted(versions, key=lambda v: v.get("versionNumber") or 0)
        published = by_number[0]["creationDate"]
        updated = by_number[-1]["creationDate"]
    updated = view.get("lastUpdated") or updated

    version = view.get("currentVersionNumber")
    if version is None and versions:
        version = max((v.get("versionNumber") or 0) for v in versions) or None
    return published, updated, version


class KaggleScraper:
    """Scrape Kaggle for eye imaging datasets."""

    REQUEST_DELAY = 1.0  # seconds between every API call (proactive)

    def __init__(self, output_dir: Optional[Path] = None):
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})
        self.metadata_dir = (Path(output_dir) if output_dir else Path.cwd() / "data") / "metadata" / "kaggle"
        self.metadata_dir.mkdir(parents=True, exist_ok=True)
        self.saved = SavedRecords.from_dir(self.metadata_dir)
        if self.saved:
            logger.info(f"Resuming: {len(self.saved)} existing Kaggle records")

        creds = _load_credentials()
        if creds and "bearer" in creds:
            self.session.headers.update({"Authorization": f"Bearer {creds['bearer']}"})
        elif creds and "basic" in creds:
            self.session.auth = creds["basic"]
        else:
            logger.warning("KaggleScraper initialised without API credentials")

    def _request(self, method, url_or_endpoint, **kwargs):
        """Make a rate-limited Kaggle API request."""
        time.sleep(self.REQUEST_DELAY)
        return request_with_backoff(self.session, method, url_or_endpoint, **kwargs)

    def search(
        self,
        query: str,
        max_results: int = 100,
        inspect_zips: bool = True,
    ) -> list[DatasetMetadata]:
        """Search Kaggle for datasets matching query."""
        results = []
        page = 1

        while len(results) < max_results:
            params = {
                "search": query,
                "page": page,
                "filetype": "all",
            }

            resp = self._request(
                "get", f"{API_BASE}/datasets/list", params=params,
            )
            if resp is None:
                break
            datasets = resp.json()

            if not datasets:
                break

            for dataset in datasets:
                ref = dataset.get("ref", "")
                safe_id = ref.replace("/", "_")
                modified = dataset.get("lastUpdated")
                if not ref or not self.saved.should_fetch(safe_id, modified):
                    continue

                meta = self._dataset_to_metadata(dataset, inspect_zips)
                if meta:
                    meta.source_modified = modified
                    meta.save(self.metadata_dir)
                    results.append(meta)

            page += 1

            # Kaggle returns 20 results per page by default
            if len(datasets) < 20:
                break

        return results

    def scrape(
        self,
        search_terms: list[str] | None = None,
        max_per_query: int = 100,
        inspect_zips: bool = True,
    ) -> list[DatasetMetadata]:
        """Run full scrape using all search terms."""
        if search_terms is None:
            search_terms = SEARCH_TERMS

        all_results = []
        for i, term in enumerate(search_terms, 1):
            logger.info(f"[{i}/{len(search_terms)}] Kaggle: '{term}'")
            results = self.search(term, max_results=max_per_query, inspect_zips=inspect_zips)
            all_results.extend(results)
            logger.info(f"  Found {len(results)} (total: {len(all_results)})")
        logger.info(f"Kaggle: {self.saved.summary()}")
        return all_results

    def _list_files_via_remote_zip(
        self, owner_slug: str, dataset_slug: str
    ) -> tuple[list[str], int]:
        """Return (filenames, total_size_bytes) for a Kaggle dataset.

        Kaggle's ``/datasets/view/`` endpoint returns an empty ``files`` list
        (verified 2026-04-24). The whole-dataset download endpoint redirects
        to a signed Google Cloud Storage URL that supports Range requests,
        so we resolve the redirect and read the ZIP central directory
        remotely to extract the full file listing without downloading
        gigabytes of data. Returns ([], 0) on any failure.
        """
        try:
            from remotezip import RemoteZip
        except ImportError:
            logger.warning(
                "remotezip not installed; Kaggle file_types will be empty. "
                "pip install remotezip"
            )
            return [], 0

        url = f"{API_BASE}/datasets/download/{owner_slug}/{dataset_slug}"
        try:
            time.sleep(self.REQUEST_DELAY)
            r = self.session.get(
                url, stream=True, allow_redirects=True, timeout=30,
            )
            if r.status_code != 200:
                r.close()
                return [], 0
            final_url = r.url
            size = int(r.headers.get("Content-Length") or 0)
            r.close()
            if size == 0:
                return [], 0

            with RemoteZip(final_url, session=self.session) as zf:
                names = [
                    info.filename for info in zf.infolist()
                    if not info.is_dir()
                ]
            return names, size
        except Exception as e:
            logger.debug(f"Kaggle ZIP inspect failed for {owner_slug}/{dataset_slug}: {e}")
            return [], 0

    def _dataset_to_metadata(
        self, dataset: dict, inspect_zips: bool = True
    ) -> DatasetMetadata | None:
        """Convert a Kaggle dataset to DatasetMetadata."""
        ref = dataset.get("ref", "")
        parts = ref.split("/", 1)
        if len(parts) != 2:
            logger.debug(f"Invalid Kaggle dataset ref: {ref}")
            return None
        owner_slug, dataset_slug = parts

        published, updated, version = None, None, None
        try:
            resp = self._request("get", f"{API_BASE}/datasets/view/{owner_slug}/{dataset_slug}")
            if resp is not None:
                published, updated, version = _version_details(resp.json())
        except Exception as e:
            logger.debug(f"Failed to get Kaggle dataset version details for {ref}: {e}")
        if version is None:
            # The search result carries the version too
            version = dataset.get("currentVersionNumber")
        if updated is None:
            updated = dataset.get("lastUpdated")
        if published is None:
            published = updated

        # Published first: add_dataset_records takes the first date as the
        # date the dataset was made available
        dates = []
        if published:
            dates.append({"dateValue": published, "dateType": "Issued"})
        if updated and updated != published:
            dates.append({"dateValue": updated, "dateType": "Updated"})


        # Kaggle's /datasets/view/ returns an empty files list; read the
        # whole-dataset ZIP's central directory instead.
        file_names, zip_total_size = self._list_files_via_remote_zip(
            owner_slug, dataset_slug
        )
        # Prefer the actual archive size from Content-Length; fall back
        # to the search-result totalBytes if the archive probe failed.
        total_size = zip_total_size or (dataset.get("totalBytes", 0) or 0)

        file_types: set[str] = set()
        img_count = 0
        medical_count = 0
        archive_count = 0
        genomics_count = 0
        zip_contents: list[str] = list(file_names[:50])
        download_files: list[dict] = []

        # Whole-dataset archive endpoint (Kaggle serves all files as one ZIP)
        dataset_archive_url = (
            f"{API_BASE}/datasets/download/{owner_slug}/{dataset_slug}"
        )
        download_files.append({
            "name": f"{dataset_slug}.zip",
            "size_bytes": total_size,
            "url": dataset_archive_url,
            "file_id": ref,
            "checksum": None,
        })

        for name in file_names:
            name_lower = name.lower()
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

        # Description (subtitle serves as short description)
        description = dataset.get("subtitle", "")

        # Keywords / tags
        tags_raw = dataset.get("tags", [])
        keywords = []
        for tag in tags_raw:
            if isinstance(tag, dict):
                keywords.append(tag.get("name", tag.get("ref", "")))
            else:
                keywords.append(str(tag))
        keywords = [k for k in keywords if k]

        # Creators
        creators = []
        creator_name = dataset.get("creatorName", "")
        if creator_name:
            creators.append({
                "creatorName": creator_name,
                "nameType": "Personal",
            })

        # License
        license_name = dataset.get("licenseName")

        # URL
        url = f"https://www.kaggle.com/datasets/{ref}"

        return DatasetMetadata(
            source="kaggle",
            source_id=ref,
            doi=None,
            url=url,
            title=dataset.get("title", ""),
            description=description[:10_000],
            keywords=keywords,
            file_names=file_names[:50],
            file_types=file_types,
            file_count=len(file_names),
            total_size_bytes=total_size,
            img_count=img_count,
            medical_count=medical_count,
            archive_count=archive_count,
            genomics_count=genomics_count,
            zip_contents=zip_contents,
            access_type="open",
            license=license_name,
            access_request=False,  # listed Kaggle datasets are publicly downloadable
            creators=creators,
            publication_year=published[:4] if published else None,
            version=str(version) if version not in (None, "") else None,
            dates=dates,
            related_identifiers=[],
            external_links=[],
            files=download_files,
        )