"""Opt-in override: records an image classifier found eye images in.

The text classifier reads the title, description and keywords of a record.
A deposit can hold eye images and still describe them poorly (a journal
figure titled "Fig 2", a benchmark that lists eye data among many other
kinds), so it is labelled NEGATIVE and never reaches the portal.

When a list of image-positive records is given (``--image-positives FILE``
or ``ENVISION_IMAGE_POSITIVES`` in the environment), every scraped record
on that list is labelled EYE_IMAGING whatever the text classifier said.
The text classifier's own label and probabilities are kept on the row.

Nothing in this module runs unless a list is given.

List format: a CSV with a header. Columns used, all others ignored:

    source or repository    zenodo, figshare, dryad, osf, datacite, kaggle
    source_id or record_id  the repository's record id ("figshare-" prefix allowed)
    doi                     optional
    url                     optional

A row needs a source with an id, or a DOI, or a URL.
"""

from __future__ import annotations

import csv
import os
import re
from pathlib import Path

ENV_VAR = "ENVISION_IMAGE_POSITIVES"

_SOURCE_COLS = ("source", "repository")
_ID_COLS = ("source_id", "record_id", "id")


def _keys(source=None, source_id=None, doi=None, url=None) -> set[str]:
    """Keys that identify one record across sources and DOI versions.

    A Zenodo or Figshare record that was scraped through DataCite has
    source "datacite", so the repository id is also read from the DOI and
    the URL. A Figshare DOI carries a version suffix (.v2); the article id
    in front of it is the record.
    """
    keys: set[str] = set()

    source = (source or "").strip().lower()
    source_id = str(source_id or "").strip()
    if source == "figshare":
        source_id = re.sub(r"^figshare-", "", source_id, flags=re.I)
    if source and source_id:
        keys.add(f"{source}:{source_id.lower()}")

    if doi:
        d = re.sub(r"^https?://(dx\.)?doi\.org/", "", str(doi).strip().lower())
        if d:
            keys.add(f"doi:{d}")
            m = re.match(r"^10\.5281/zenodo\.(\d+)$", d)
            if m:
                keys.add(f"zenodo:{m.group(1)}")
            m = re.match(r"^10\.6084/m9\.figshare\.(\d+)", d)
            if m:
                keys.add(f"figshare:{m.group(1)}")

    if url:
        u = str(url).strip().lower()
        m = re.search(r"zenodo\.org/records?/(\d+)", u)
        if m:
            keys.add(f"zenodo:{m.group(1)}")
        m = re.search(r"figshare\.[^/]+/articles/(?:[^/]+/)*?(\d+)(?:/\d+)?/?$", u)
        if m:
            keys.add(f"figshare:{m.group(1)}")

    return keys


class ImagePositives:
    """A list of records to label EYE_IMAGING, with a record of what matched."""

    def __init__(self, entries: list[dict], path: str | None = None, skipped: int = 0):
        self.path = path
        self.entries = entries  # [{"name": str, "keys": set[str]}]
        self.skipped = skipped  # rows with nothing to match on
        self._index: dict[str, set[int]] = {}
        for i, entry in enumerate(entries):
            for key in entry["keys"]:
                self._index.setdefault(key, set()).add(i)
        self._matched: set[int] = set()
        self.relabelled = 0  # NEGATIVE -> EYE_IMAGING
        self.already_positive = 0  # on the list and EYE_IMAGING by text

    def __len__(self) -> int:
        return len(self.entries)

    def match(self, source=None, source_id=None, doi=None, url=None) -> bool:
        """True when the scraped record is on the list."""
        hit: set[int] = set()
        for key in _keys(source, source_id, doi, url):
            hit |= self._index.get(key, set())
        self._matched |= hit
        return bool(hit)

    def unmatched(self) -> list[str]:
        """List entries no scraped record matched so far."""
        return [e["name"] for i, e in enumerate(self.entries) if i not in self._matched]

    def report(self) -> dict:
        return {
            "list": self.path,
            "records_on_list": len(self.entries),
            "rows_skipped_no_identifier": self.skipped,
            "matched_in_scrape": len(self._matched),
            "relabelled_negative_to_eye_imaging": self.relabelled,
            "already_eye_imaging_by_text": self.already_positive,
            "not_in_scrape": self.unmatched(),
        }


def load_image_positives(path: str | os.PathLike) -> ImagePositives:
    """Read the list. Raises if the file is missing or has no usable column,
    so an override that was asked for never silently does nothing."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"image-positive list not found: {path}")

    entries: list[dict] = []
    skipped = 0
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fields = [c.strip().lower() for c in (reader.fieldnames or [])]
        has_id = any(c in fields for c in _SOURCE_COLS) and any(c in fields for c in _ID_COLS)
        if not (has_id or "doi" in fields or "url" in fields):
            raise ValueError(
                f"{path}: need a source (or repository) column with source_id "
                f"(or record_id), or a doi column, or a url column; found {fields}"
            )
        for raw in reader:
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            source = next((row[c] for c in _SOURCE_COLS if row.get(c)), "")
            source_id = next((row[c] for c in _ID_COLS if row.get(c)), "")
            keys = _keys(source, source_id, row.get("doi"), row.get("url"))
            if not keys:
                skipped += 1
                continue
            name = f"{source}:{source_id}" if source and source_id else (row.get("doi") or row.get("url"))
            entries.append({"name": name, "keys": keys})

    return ImagePositives(entries, path=str(path), skipped=skipped)


def from_args_or_env(arg_value: str | None) -> ImagePositives | None:
    """The list named on the command line, else the one named in the
    environment, else None (the override is off)."""
    path = arg_value or os.environ.get(ENV_VAR, "").strip()
    if not path:
        return None
    return load_image_positives(path)
