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
import json
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

ENV_VAR = "ENVISION_IMAGE_POSITIVES"
REPORT_NAME = "image_positive_override.json"

_SOURCE_COLS = ("source", "repository")
_ID_COLS = ("source_id", "record_id", "id")

_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_HOST_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$")


def _doi(value) -> str:
    """A DOI in one form: lower case, no "doi:" prefix, no resolver address.

    Dryad writes its DOIs as "doi:10.5061/dryad.x"; a list usually has the
    bare "10.5061/dryad.x". Both must give the same key.
    """
    d = str(value or "").strip().lower()
    d = re.sub(r"^doi:\s*", "", d)
    d = re.sub(r"^https?://(dx\.)?doi\.org/", "", d)
    return re.sub(r"^doi:\s*", "", d)


def _doi_keys(d: str) -> set[str]:
    """The DOI itself, plus the repository record id when the DOI carries one."""
    keys = {f"doi:{d}"}
    m = re.match(r"^10\.5281/zenodo\.(\d+)(?:\.v\d+)?$", d)
    if m:
        keys.add(f"zenodo:{m.group(1)}")
    m = re.match(r"^10\.6084/m9\.figshare\.(\d+)", d)
    if m:
        keys.add(f"figshare:{m.group(1)}")
    return keys


def _url_parts(url) -> tuple[str, str, str]:
    """Host (without "www."), path and query of a web address.

    ("", "", "") when the value is not an http(s) address with a real host.
    """
    u = str(url or "").strip()
    if not u:
        return "", "", ""
    if not re.match(r"^[a-z][a-z0-9+.-]*://", u, flags=re.I):
        u = "https://" + u
    try:
        parts = urlsplit(u)
        host = (parts.hostname or "").lower()
    except ValueError:
        return "", "", ""
    if parts.scheme.lower() not in ("http", "https") or not _HOST_RE.match(host):
        return "", "", ""
    return host.removeprefix("www."), unquote(parts.path), parts.query


def _url_keys(url) -> set[str]:
    """Keys read from a record's web address.

    The repository is taken from the host name, never from text found
    somewhere in the address, so "notzenodo.org/records/8" is not Zenodo
    record 8. Every usable address also gives a key for the address itself,
    which matches a scraped record with the same address.
    """
    host, path, query = _url_parts(url)
    if not host:
        return set()
    path = path.lower()
    keys = {"url:" + host + path.rstrip("/") + (f"?{query.lower()}" if query else "")}

    if host == "zenodo.org":
        m = re.match(r"^/records?/(\d+)(?:/|$)", path)
        if m:
            keys.add(f"zenodo:{m.group(1)}")
    elif host == "figshare.com" or host.endswith(".figshare.com"):
        m = re.match(r"^/articles/(?:[^/]+/)*?(\d+)(?:/\d+)?/?$", path)
        if m:
            keys.add(f"figshare:{m.group(1)}")
    elif host == "osf.io":
        m = re.match(r"^/([a-z0-9]+)/?$", path)
        if m:
            keys.add(f"osf:{m.group(1)}")
    elif host == "kaggle.com":
        m = re.match(r"^/datasets/([^/]+/[^/]+)/?$", path)
        if m:
            keys.add(f"kaggle:{m.group(1)}")
    elif host == "datadryad.org":
        m = re.search(r"/dataset/(doi:[^?#]+?)/?$", path)
        if m:
            keys |= _doi_keys(_doi(m.group(1)))
    elif host in ("doi.org", "dx.doi.org"):
        d = _doi(path.lstrip("/"))
        if _DOI_RE.match(d):
            keys |= _doi_keys(d)

    return keys


def _keys(source=None, source_id=None, doi=None, url=None) -> set[str]:
    """Keys that identify one record across sources and DOI versions.

    A Zenodo or Figshare record that was scraped through DataCite has
    source "datacite", so the repository id is also read from the DOI and
    the URL. A Figshare DOI carries a version suffix (.v2); the article id
    in front of it is the record. Dryad and DataCite use the DOI as the
    record id, so an id that is a DOI is read as one.
    """
    keys: set[str] = set()

    source = (source or "").strip().lower()
    source_id = str(source_id or "").strip()
    if source == "figshare":
        source_id = re.sub(r"^figshare-", "", source_id, flags=re.I)
    id_as_doi = _doi(source_id)
    if _DOI_RE.match(id_as_doi):
        keys |= _doi_keys(id_as_doi)
        source_id = id_as_doi
    if source and source_id:
        keys.add(f"{source}:{source_id.lower()}")

    d = _doi(doi)
    if d:
        keys |= _doi_keys(d)

    keys |= _url_keys(url)

    return keys


class ImagePositives:
    """A list of records to label EYE_IMAGING, with a record of what matched.

    Counting is in two steps. While the rows of one source are built, what
    matched is staged. It is added to the counts only by commit(), which the
    pipeline calls after that source's result files are written. So the
    report never counts a label that was not saved.
    """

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
        self._staged_matched: set[int] = set()
        self._staged_relabelled = 0
        self._staged_already_positive = 0

    def __len__(self) -> int:
        return len(self.entries)

    def find(self, source=None, source_id=None, doi=None, url=None) -> set[int]:
        """The list entries the scraped record matches. Counts nothing."""
        hit: set[int] = set()
        for key in _keys(source, source_id, doi, url):
            hit |= self._index.get(key, set())
        return hit

    def match(self, source=None, source_id=None, doi=None, url=None) -> bool:
        """True when the scraped record is on the list. Counts nothing."""
        return bool(self.find(source, source_id, doi, url))

    def stage(self, hit: set[int], relabelled: bool) -> None:
        """Note one matched record. It is counted when commit() is called."""
        self._staged_matched |= hit
        if relabelled:
            self._staged_relabelled += 1
        else:
            self._staged_already_positive += 1

    def commit(self) -> None:
        """Count what was staged. Call after the rows are written to disk."""
        self._matched |= self._staged_matched
        self.relabelled += self._staged_relabelled
        self.already_positive += self._staged_already_positive
        self.rollback()

    def rollback(self) -> None:
        """Drop what was staged and not committed."""
        self._staged_matched = set()
        self._staged_relabelled = 0
        self._staged_already_positive = 0

    def unmatched(self) -> list[str]:
        """List entries no saved record matched so far."""
        return [e["name"] for i, e in enumerate(self.entries) if i not in self._matched]

    def report(self) -> dict:
        return {
            "enabled": True,
            "run_at": datetime.now().isoformat(timespec="seconds"),
            "list": self.path,
            "records_on_list": len(self.entries),
            "rows_skipped_no_identifier": self.skipped,
            "matched_in_scrape": len(self._matched),
            "relabelled_negative_to_eye_imaging": self.relabelled,
            "already_eye_imaging_by_text": self.already_positive,
            "not_in_scrape": self.unmatched(),
        }


def load_image_positives(path: str | os.PathLike) -> ImagePositives:
    """Read the list. Raises if the file is missing, has no usable column, or
    has a row whose only identifier is a URL that cannot be read, so an
    override that was asked for never silently does nothing."""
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
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if k is not None}
            source = next((row[c] for c in _SOURCE_COLS if row.get(c)), "")
            source_id = next((row[c] for c in _ID_COLS if row.get(c)), "")
            keys = _keys(source, source_id, row.get("doi"), row.get("url"))
            if not keys:
                if row.get("url"):
                    raise ValueError(
                        f"{path}, line {reader.line_num}: the only identifier is "
                        f"the url {row['url']!r}, which is not a web address. "
                        f"Give a source with an id, a DOI, or a full URL."
                    )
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


def write_report(results_dir: str | os.PathLike, report: dict) -> Path:
    """Save the report next to the result files it describes."""
    results_dir = Path(results_dir)
    results_dir.mkdir(exist_ok=True, parents=True)
    out = results_dir / REPORT_NAME
    with open(out, "w") as f:
        json.dump(report, f, indent=2)
    return out


def retire_old_report(results_dir: str | os.PathLike, enabled: bool, sources_run: list[str]) -> Path | None:
    """Stop a report from an earlier run describing this run's results.

    Called before any result file is written. With the override on, the old
    report is removed; the new one is written at the end of the run. With
    the override off, an old report is replaced by one that says so. When
    there is no old report nothing is written, so a setup that never used
    the override gets no new file.
    """
    out = Path(results_dir) / REPORT_NAME
    if not out.exists():
        return None
    if enabled:
        out.unlink()
        return None
    return write_report(
        results_dir,
        {
            "enabled": False,
            "run_at": datetime.now().isoformat(timespec="seconds"),
            "sources_run": sources_run,
            "note": "No image-positive list was given for this run. "
            "Labels are the text classifier's.",
        },
    )
