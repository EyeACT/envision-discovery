"""Optional image classifier step: look inside the files, not only the text.

The text classifier reads a record's title, description and keywords. A
deposit can hold eye images and describe them poorly, or describe eye
research and hold no eye images. With ``--image-classifier`` the pipeline
also runs the modality CNN from envision-eye-actionable (its ``survey``
command) over every scraped Zenodo and Figshare record, merges what it
found into the same result files, and can let it decide the label.

Nothing here runs unless ``--image-classifier`` is given. Other sources are
left as the text classifier labelled them.

The CNN is an ONNX file with a ``.json`` sidecar next to it, given with
``--image-model`` or ``ENVISION_IMAGE_MODEL``. No download, no token.

Fields added to every scanned row (``<source>_all_results.json``):

    image_status          the scanner's record status (ok, no_eye_images, ...)
    image_label           EYE_IMAGING (eye images found), NEGATIVE (every
                          image looked at, none is an eye image) or
                          UNKNOWN (the scan did not finish: error, too large,
                          access restricted, ...)
    image_files           image files in the record (counted, or estimated
                          from a sample for large records)
    images_classified     images the CNN actually classified
    image_modalities      [{modality, label, fileCount, fileCountComplete,
                            fileExtensions, detectionMethod}], the portal
                          shape; [] after a finished scan with no eye
                          images; absent when the label is UNKNOWN
    text_label            what the text classifier said
    label_source          which classifier the final ``label`` follows

``--nominate`` picks the final label of a record with a finished scan:

    either  (default) EYE_IMAGING when either classifier says so
    image   the image classifier alone
    text    the text classifier alone (the CNN fields are still added)

A record on the image-positive list (overrides.py) stays EYE_IMAGING. A
record with no finished scan keeps the label of the text step.

Scan output is kept per model (``results/image_scan/<model sha>/<source>/``)
and a record whose file list changed since its scan is scanned again.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

ENV_MODEL = "ENVISION_IMAGE_MODEL"
SOURCES = ("zenodo", "figshare")
NOMINATE = ("either", "image", "text")
DETECTION_METHOD = "image-classifier"

# Scanner statuses that mean "eye images found"
EYE_STATUSES = {"ok", "ok_partial_download"}
# Scanner statuses of a finished scan that found no eye image. Every other
# status (error, skipped_size, images_unreadable, access restricted, any
# *_partial_download without eye images, ...) says nothing about the record.
NEGATIVE_STATUSES = {"no_eye_images", "mask_dominated", "no_image_files", "no_images_in_archives"}
# Statuses the scanner tries again on the next run
RETRY_STATUSES = ("error", "crashed", "remote_listing_failed")

# Values of the portal's PublishedDataset.verificationStatus
VERIFICATION_CONFIRMED = "confirmed"            # eye images found in the files
VERIFICATION_NO_EYE_IMAGES = "no_eye_images"    # text matched, finished scan found no supported eye image
VERIFICATION_NOT_VERIFIABLE = "not_verifiable"  # scan cannot finish: too large, restricted, unreadable, ...
VERIFICATION_PENDING = "pending"                # not scanned yet, or a failed scan that is tried again
VERIFICATION_NOT_CHECKED = "not_checked"        # source the image classifier does not read

# CNN class -> modality stored on the portal (same values as the portal's
# scripts/import-image-analysis.ts, so both writers agree)
MODALITIES = {
    "CFP": ("color_fundus_photography", "Color Fundus Photography"),
    "IR": ("infrared_reflectance", "Infrared Reflectance (IR)"),
    "PSC": ("pseudo_color_fundus", "Pseudo-color Fundus (UWF)"),
    "FAF": ("fundus_autofluorescence", "Fundus Autofluorescence (FAF)"),
    "OCT": ("oct", "Optical Coherence Tomography (OCT)"),
    "OCTA": ("octa", "OCT Angiography (OCTA)"),
}


class ImageClassifierError(RuntimeError):
    """The image classifier step failed for a source."""


def model_path(arg: str | None = None) -> Path | None:
    """The ONNX model from the flag or the environment, or None."""
    value = (arg or os.environ.get(ENV_MODEL, "")).strip()
    return Path(value) if value else None


def model_key(model: Path) -> str:
    """Short id of the model: the ONNX sha256 from its sidecar, else hashed."""
    model = Path(model)
    try:
        sha = json.loads(model.with_suffix(".json").read_text(encoding="utf-8")).get("onnx_sha256") or ""
    except (OSError, ValueError):
        sha = ""
    if not sha:
        h = hashlib.sha256()
        with open(model, "rb") as fp:
            for block in iter(lambda: fp.read(1 << 20), b""):
                h.update(block)
        sha = h.hexdigest()
    return str(sha)[:12]


def scan_dir(results_dir: Path, source: str, model: Path) -> Path:
    """Where the scanner keeps its resumable output for one source and model."""
    return Path(results_dir) / "image_scan" / model_key(model) / source


def scan_key(source: str, source_id) -> str:
    """The scanner's record id of a discovery row (Figshare ids are prefixed)."""
    sid = str(source_id or "").strip()
    if source == "figshare" and not sid.startswith("figshare-"):
        return f"figshare-{sid}"
    return sid


def fingerprint(row: dict) -> str:
    """What the scan of a record depends on besides the model: its files."""
    parts = [str(row.get("file_count") or ""), str(row.get("size_mb") or ""),
             "|".join(sorted(str(n) for n in row.get("file_names") or []))]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


@contextmanager
def source_lock(out: Path):
    """One discovery run at a time per source and model (scan and merge)."""
    out.mkdir(parents=True, exist_ok=True)
    lock = out / ".discovery.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            pid = int(lock.read_text().strip() or 0)
        except (OSError, ValueError):
            pid = 0
        if pid and _alive(pid):
            raise ImageClassifierError(f"another run (pid {pid}) holds {lock}") from None
        lock.unlink(missing_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield
    finally:
        lock.unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


def forget_changed(out: Path, rows: list[dict], source: str) -> list[str]:
    """Drop the scan of every record whose files changed since it was scanned,
    so the scanner does it again. Returns the record ids dropped."""
    fp_file = out / "fingerprints.json"
    try:
        old = json.loads(fp_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    now = {scan_key(source, r.get("source_id")): fingerprint(r) for r in rows}
    changed = {k for k, v in now.items() if k in old and old[k] != v}
    jsonl = out / "survey_results.jsonl"
    if changed and jsonl.exists():
        keep = []
        with open(jsonl, encoding="utf-8") as fp:
            for line in fp:
                try:
                    rid = str(json.loads(line).get("record_id") or "")
                except ValueError:
                    rid = ""
                if rid not in changed:
                    keep.append(line)
        _write_text(jsonl, "".join(keep))
        for rid in changed:
            for sub in ("legacy", "datacite"):
                (out / "cache" / sub / f"{rid}.json").unlink(missing_ok=True)
            if rid.startswith("figshare-"):
                (out / "cache" / "figshare" / f"{rid[len('figshare-'):]}.json").unlink(missing_ok=True)
    return sorted(changed)


def save_fingerprints(out: Path, rows: list[dict], source: str, scanned: dict[str, dict]) -> None:
    now = {scan_key(source, r.get("source_id")): fingerprint(r) for r in rows}
    _write_text(out / "fingerprints.json", json.dumps({k: v for k, v in now.items() if k in scanned}))


def run_scan(source: str, results_dir: Path, model: Path, extra_args: list[str] | None = None) -> Path:
    """Run the scanner over ``<source>_all_results.json`` (caller holds the lock).

    The scanner is resumable: records already in its results file are not
    scanned again (failed ones are, see RETRY_STATUSES), so a weekly run
    only scans new, changed and failed records. Returns the results JSONL.
    """
    if source not in SOURCES:
        raise ValueError(f"the image classifier reads {', '.join(SOURCES)} only, not {source}")
    model = Path(model)
    if not model.is_file() or not model.with_suffix(".json").is_file():
        raise FileNotFoundError(f"image model {model} and its .json sidecar must both exist")
    try:
        import envision_eye_actionable.survey  # noqa: F401
    except ImportError as e:
        raise ImageClassifierError("the image classifier needs envision-eye-actionable: "
                                   "pip install -e '.[image]'") from e
    out = scan_dir(results_dir, source, model)
    out.mkdir(parents=True, exist_ok=True)
    # A fixed argument list (no shell): the only inputs are the validated
    # source name and local paths.
    cmd = [
        sys.executable, "-m", "envision_eye_actionable.survey", "run",
        "--model", str(model),
        "--scrape", str(Path(results_dir) / f"{source}_all_results.json"),
        "--source", source,
        "--out-dir", str(out),
        "--scratch-dir", str(Path(results_dir).parent / "data" / "image_scan_scratch"),
        "--retry-status", ",".join(RETRY_STATUSES),
        *(extra_args or []),
    ]
    print(f"  Image classifier: scanning {source} into {out}", flush=True)
    subprocess.run(cmd, check=True)  # nosec B603: list form, no shell
    return out / "survey_results.jsonl"


def load_scan(path: Path) -> dict[str, dict]:
    """Last finished row per record id from the scanner's JSONL."""
    rows: dict[str, dict] = {}
    path = Path(path)
    if not path.exists():
        return rows
    with open(path, encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            rid = str(row.get("record_id") or "")
            if rid and row.get("status") not in (None, "started", "pending"):
                rows[rid] = row
    return rows


def image_label_of(row: dict) -> str:
    """EYE_IMAGING, NEGATIVE (finished scan, no eye image) or UNKNOWN."""
    status = row.get("status")
    if status in EYE_STATUSES:
        return "EYE_IMAGING"
    if status in NEGATIVE_STATUSES:
        return "NEGATIVE"
    return "UNKNOWN"


def verification_of(row: dict, source: str) -> tuple[str, str | None] | None:
    """Portal verification status and scanner detail of one result row.

    ``row`` is a row of ``<source>_all_results.json`` (after ``merge``).
    Returns None when this run says nothing about the record: a Zenodo or
    Figshare row without image fields (image step off, or record not
    scanned). The portal then keeps what it has, so a text-only run never
    undoes an earlier scan.
    """
    if source not in SOURCES:
        return VERIFICATION_NOT_CHECKED, None
    label = row.get("image_label")
    if label is None:
        return None
    status = row.get("image_status")
    if label == "EYE_IMAGING":
        return VERIFICATION_CONFIRMED, status
    if label == "NEGATIVE":
        return VERIFICATION_NO_EYE_IMAGES, status
    if status in RETRY_STATUSES:
        return VERIFICATION_PENDING, status
    return VERIFICATION_NOT_VERIFIABLE, status


def modalities_of(row: dict) -> list[dict]:
    """Portal modality entries of one scanner row.

    Only the classes the scanner lists as present (its own cutoff), so a few
    stray images do not become a modality. The count is exact when every
    image was classified, otherwise the larger of the sample count and the
    estimate for the whole record.
    """
    if row.get("status") not in EYE_STATUSES:
        return []
    present = [c.strip() for c in str(row.get("present_eye_classes") or "").split(",") if c.strip()]
    detail = row.get("_class_detail") or {}
    n_files = int(row.get("n_image_files") or 0)
    complete = int(row.get("n_classified") or 0) >= n_files and not str(row.get("status")).endswith(
        "_partial_download")
    out = []
    for cls in present:
        if cls not in MODALITIES:
            continue
        d = detail.get(cls) or {}
        count = int(d.get("count") or 0)
        if not complete:
            count = max(count, int(d.get("est_files") or 0))
        modality, label = MODALITIES[cls]
        out.append({
            "modality": modality,
            "label": label,
            "fileCount": count,
            "fileCountComplete": complete,
            "fileExtensions": [],
            "detectionMethod": DETECTION_METHOD,
        })
    return out


IMAGE_FIELDS = ("image_status", "image_label", "image_files", "images_classified", "image_modalities")


def merge(source: str, results_dir: Path, scan_rows: dict[str, dict], nominate: str = "either") -> dict:
    """Add the image fields to ``<source>_all_results.json`` and rewrite
    ``<source>_eye_imaging.json`` from the final labels. Returns counts.

    Safe to repeat: the text label is kept in ``text_label`` and the final
    label is always computed from it, the scan and the image-positive list.
    """
    if nominate not in NOMINATE:
        raise ValueError(f"nominate must be one of {NOMINATE}")
    results_dir = Path(results_dir)
    all_file = results_dir / f"{source}_all_results.json"
    with open(all_file, encoding="utf-8") as fp:
        rows = json.load(fp)

    counts = {"rows": len(rows), "scanned": 0, "image_eye": 0, "image_unknown": 0, "eye_imaging": 0,
              "added_by_image": 0, "dropped_by_image": 0}
    for r in rows:
        text_label = r.get("text_label") or r.get("label")
        r["text_label"] = text_label
        listed = bool(r.get("image_positive_list"))
        text_eye = text_label == "EYE_IMAGING" or listed
        s = scan_rows.get(scan_key(source, r.get("source_id")))
        for k in IMAGE_FIELDS:
            r.pop(k, None)
        image = image_label_of(s) if s is not None else None
        if s is not None:
            counts["scanned"] += 1
            r["image_status"] = s.get("status")
            r["image_label"] = image
            r["image_files"] = int(s.get("n_image_files") or 0)
            r["images_classified"] = int(s.get("n_classified") or 0)
            if image != "UNKNOWN":
                r["image_modalities"] = modalities_of(s)
            counts["image_eye"] += image == "EYE_IMAGING"
            counts["image_unknown"] += image == "UNKNOWN"

        if image in (None, "UNKNOWN") or nominate == "text":
            final = text_eye
        elif nominate == "image":
            final = image == "EYE_IMAGING" or listed
        else:
            final = image == "EYE_IMAGING" or text_eye
        r["label"] = "EYE_IMAGING" if final else "NEGATIVE"

        if listed and text_label != "EYE_IMAGING" and image != "EYE_IMAGING":
            r["label_source"] = "image_positive_list"
        elif image in (None, "UNKNOWN") or nominate == "text":
            r["label_source"] = "image_classifier" if listed and text_label != "EYE_IMAGING" else "text_classifier"
        elif final != (text_label == "EYE_IMAGING") or nominate == "image":
            r["label_source"] = "image_classifier"
        elif (image == "EYE_IMAGING") == text_eye:
            r["label_source"] = "both"
        else:
            r["label_source"] = "text_classifier"
        counts["added_by_image"] += final and text_label != "EYE_IMAGING" and image == "EYE_IMAGING"
        counts["dropped_by_image"] += (not final) and text_label == "EYE_IMAGING"
        counts["eye_imaging"] += final

    eye = sorted((r for r in rows if r.get("label") == "EYE_IMAGING"),
                 key=lambda x: (-(x.get("prob_eye_imaging") or 0), -(x.get("size_mb") or 0)))
    # Both files are written to temp files first, then the eye-imaging file is
    # replaced before the all-results file. A stop in between leaves the
    # eye-imaging file (what gets posted) already final, and the next merge
    # recomputes everything from text_label, so the pair converges.
    eye_tmp = _tmp_json(results_dir / f"{source}_eye_imaging.json", eye)
    all_tmp = _tmp_json(all_file, rows)
    eye_tmp.replace(results_dir / f"{source}_eye_imaging.json")
    all_tmp.replace(all_file)
    return counts


def _tmp_json(path: Path, data) -> Path:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(data, fp, indent=2, ensure_ascii=False)
    return tmp


def _write_text(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def run(source: str, results_dir: Path, model: Path, nominate: str = "either",
        extra_args: list[str] | None = None) -> dict | None:
    """Scan one source and merge. None for a source the CNN does not read.
    Raises ImageClassifierError when the step fails."""
    if source not in SOURCES:
        return None
    results_dir = Path(results_dir)
    try:
        out = scan_dir(results_dir, source, model)
        with source_lock(out):
            with open(results_dir / f"{source}_all_results.json", encoding="utf-8") as fp:
                rows = json.load(fp)
            changed = forget_changed(out, rows, source)
            if changed:
                print(f"  Image classifier: {len(changed):,} records changed since their scan, "
                      "scanning them again", flush=True)
            jsonl = run_scan(source, results_dir, model, extra_args)
            scanned = load_scan(jsonl)
            counts = merge(source, results_dir, scanned, nominate)
            save_fingerprints(out, rows, source, scanned)
    except ImageClassifierError:
        raise
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        raise ImageClassifierError(f"image classifier failed for {source}: {e}") from e
    print(
        f"  Image classifier ({nominate}): {counts['scanned']:,} of {counts['rows']:,} records scanned, "
        f"{counts['image_eye']:,} with eye images, {counts['image_unknown']:,} unfinished; "
        f"EYE_IMAGING {counts['eye_imaging']:,} (+{counts['added_by_image']:,} added, "
        f"-{counts['dropped_by_image']:,} dropped by the CNN)",
        flush=True,
    )
    return counts
