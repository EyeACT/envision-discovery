"""
ENVISION Discovery: Unified Dataset Metadata

Provides a source-agnostic DatasetMetadata dataclass for representing
dataset records from Zenodo, Figshare, Dryad, OSF, DataCite, etc.

Every scraper saves per-record JSON files to data/metadata/{source}/.
This module handles serialization, deserialization, and resume.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class DatasetMetadata:
    """Source-agnostic dataset metadata for classification and ADDF export.

    This dataclass normalizes metadata from multiple repository APIs into
    a common structure used by the classifier and ADDF exporter.
    """

    # Identity
    source: str  # "zenodo", "figshare", "dryad", "osf", "datacite"
    source_id: str
    doi: str | None = None
    url: str = ""
    version: str | None = None

    # Text for classification
    title: str = ""
    description: str = ""  # HTML-stripped
    keywords: list[str] = field(default_factory=list)

    # File inventory
    file_names: list[str] = field(default_factory=list)
    file_types: set[str] = field(default_factory=set)
    file_count: int = 0
    total_size_bytes: int = 0
    img_count: int = 0
    medical_count: int = 0
    archive_count: int = 0
    genomics_count: int = 0
    zip_contents: list[str] = field(default_factory=list)  # member names inside archives
    # extension -> member count inside archives. Scrapers that only keep a
    # sample of member names may leave this empty; pipeline._build_results
    # then derives it from zip_contents.
    zip_file_types: dict[str, int] = field(default_factory=dict)

    # Downloadable file manifest. Each entry:
    #   {"name": str, "size_bytes": int, "url": str,
    #    "file_id": str | None, "checksum": str | None}
    # Populated by scrapers when the source API exposes direct download links.
    # Consumed by envision.downloader when --download is passed.
    files: list[dict] = field(default_factory=list)

    # Access & rights
    access_type: str | None = None
    license: str | None = None
    # Data access requests, for records whose files are not openly
    # downloadable. access_request is True when the repository offers a
    # route to ask for the data (request form, author contact), False when
    # the record is open or will open on its own, and None when the source
    # API does not say either way. access_request_url is the page where a
    # request is made, access_conditions the stated conditions or reason
    # (HTML-stripped), embargo_until the date an embargo lifts.
    access_request: bool | None = None
    access_request_url: str | None = None
    access_conditions: str | None = None
    embargo_until: str | None = None

    # Provenance
    creators: list[dict] = field(default_factory=list)
    publication_year: str | None = None
    registered: str | None = None
    created: str | None = None
    dates: list[dict] = field(default_factory=list)
    # The source's last-modified value for the record, as its search results
    # give it (see SavedRecords). None in records saved before it was kept.
    source_modified: str | None = None

    # Links
    related_identifiers: list[dict] = field(default_factory=list)
    external_links: list[str] = field(default_factory=list)

    def to_classifier_text(self) -> str:
        """Compose text for classification (title + description + keywords)."""
        parts = [self.title, self.description]
        if self.keywords:
            parts.append(" ".join(self.keywords))
        return " ".join(p for p in parts if p).strip()

    @property
    def size_mb(self) -> float:
        """Total size in megabytes."""
        return round(self.total_size_bytes / (1024 * 1024), 1)

    def save(self, metadata_dir: Path):
        """Save this record as JSON to metadata_dir/{source_id}.json."""
        metadata_dir.mkdir(parents=True, exist_ok=True)
        safe_id = str(self.source_id).replace("/", "_")
        path = metadata_dir / f"{safe_id}.json"
        d = asdict(self)
        d["file_types"] = sorted(d["file_types"])  # set → list for JSON
        with open(path, "w") as f:
            json.dump(d, f, indent=2)

    @classmethod
    def load(cls, path: Path) -> DatasetMetadata:
        """Load a DatasetMetadata from a JSON file."""
        with open(path) as f:
            d = json.load(f)
        d["file_types"] = set(d.get("file_types", []))
        if d.get("version") is not None:
            d["version"] = str(d["version"])  # older records saved numbers
        return cls(**d)

    @staticmethod
    def load_dir(metadata_dir: Path) -> list[DatasetMetadata]:
        """Load all records from a metadata directory."""
        records = []
        if not metadata_dir.exists():
            return records
        for jf in sorted(metadata_dir.glob("*.json")):
            try:
                records.append(DatasetMetadata.load(jf))
            except Exception as e:
                logger.warning(f"Failed to load {jf}: {e}")
        return records

    @staticmethod
    def existing_ids(metadata_dir: Path) -> set[str]:
        """Get source_ids of already-scraped records for resume."""
        ids = set()
        if not metadata_dir.exists():
            return ids
        for jf in metadata_dir.glob("*.json"):
            ids.add(jf.stem)
        return ids


def _saved_stamp(d: dict) -> str | None:
    return d.get("source_modified")


class SavedRecords:
    """Decides which search hits a scraper fetches.

    A hit is fetched when it is new, or when it is saved but the source's
    last-modified value in the search result differs from the saved one, so
    a re-scrape picks up edits instead of keeping the first copy forever.
    A record saved without a value (before this was kept) is fetched once
    to store one. A hit is skipped when it is unchanged, when the source
    gives no value for it (nothing to compare), or when it was already
    handled this run (the same record turns up under several search terms).
    """

    def __init__(self, stamps: dict[str, str | None] | None = None):
        self.stamps: dict[str, str | None] = dict(stamps or {})
        self.handled: set[str] = set()
        self.new = 0
        self.refreshed = 0
        self.unchanged = 0

    @classmethod
    def from_dir(cls, metadata_dir: Path, stamp_of=_saved_stamp) -> SavedRecords:
        """Read the saved records' IDs (file names) and last-modified values."""
        stamps: dict[str, str | None] = {}
        if metadata_dir.exists():
            for jf in metadata_dir.glob("*.json"):
                try:
                    with open(jf) as f:
                        stamp = stamp_of(json.load(f))
                except Exception as e:
                    logger.warning(f"Failed to read {jf}: {e}")
                    stamp = None
                stamps[jf.stem] = str(stamp) if stamp not in (None, "") else None
        return cls(stamps)

    def __len__(self) -> int:
        return len(self.stamps)

    def add(self, record_id, stamp: str | None = None):
        """Record a saved record, as if it were on disk."""
        self.stamps[str(record_id)] = stamp

    def should_fetch(self, record_id, stamp) -> bool:
        """Whether to fetch the record now. Counts each record once per run."""
        record_id = str(record_id)
        if record_id in self.handled:
            return False
        self.handled.add(record_id)
        if record_id not in self.stamps:
            self.new += 1
            return True
        stamp = str(stamp) if stamp not in (None, "") else None
        if stamp is not None and stamp != self.stamps[record_id]:
            self.refreshed += 1
            return True
        self.unchanged += 1
        return False

    def summary(self) -> str:
        return f"{self.new} new, {self.refreshed} changed since saved, {self.unchanged} unchanged"
