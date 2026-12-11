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

Fields added to every row of a scanned source (``<source>_all_results.json``):

    image_status          the scanner's record status (ok, no_eye_images, ...)
    image_label           EYE_IMAGING when the scanner found eye images, else NEGATIVE
    image_files           image files in the record (counted, or estimated
                          from a sample for large records)
    images_classified     images the CNN actually classified
    image_modalities      [{modality, label, fileCount, fileCountComplete,
                            fileExtensions, detectionMethod}], the portal shape
    text_label            what the text classifier said
    label_source          which classifier the final ``label`` follows

``--nominate`` picks the final label of a scanned record:

    either  (default) EYE_IMAGING when either classifier says so
    image   the image classifier alone
    text    the text classifier alone (the CNN fields are still added)

A record the scanner has no result for keeps the text classifier's label.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ENV_MODEL = "ENVISION_IMAGE_MODEL"
SOURCES = ("zenodo", "figshare")
NOMINATE = ("either", "image", "text")
DETECTION_METHOD = "image-classifier"

# Scanner statuses that mean "eye images found"
EYE_STATUSES = {"ok", "ok_partial_download"}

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


def model_path(arg: str | None = None) -> Path | None:
    """The ONNX model from the flag or the environment, or None."""
    value = (arg or os.environ.get(ENV_MODEL, "")).strip()
    return Path(value) if value else None


def scan_dir(results_dir: Path, source: str) -> Path:
    """Where the scanner keeps its resumable output for one source."""
    return Path(results_dir) / "image_scan" / source


def run_scan(source: str, results_dir: Path, model: Path, extra_args: list[str] | None = None) -> Path:
    """Run the scanner over ``<source>_all_results.json``.

    The scanner is resumable: records already in its results file are not
    scanned again, so a weekly run only scans new records. Returns the
    scanner's results JSONL.
    """
    if source not in SOURCES:
        raise ValueError(f"the image classifier reads {', '.join(SOURCES)} only, not {source}")
    model = Path(model)
    if not model.is_file() or not model.with_suffix(".json").is_file():
        raise FileNotFoundError(f"image model {model} and its .json sidecar must both exist")
    try:
        import envision_eye_actionable.survey  # noqa: F401
    except ImportError as e:
        raise RuntimeError("the image classifier needs envision-eye-actionable: "
                           "pip install -e '.[image]'") from e
    out = scan_dir(results_dir, source)
    out.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, "-m", "envision_eye_actionable.survey", "run",
        "--model", str(model),
        "--scrape", str(Path(results_dir) / f"{source}_all_results.json"),
        "--source", source,
        "--out-dir", str(out),
        "--scratch-dir", str(Path(results_dir).parent / "data" / "image_scan_scratch"),
        *(extra_args or []),
    ]
    print(f"  Image classifier: {' '.join(cmd[2:5])} ... ({source})", flush=True)
    subprocess.run(cmd, check=True)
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


def scan_key(source: str, source_id) -> str:
    """The scanner's record id of a discovery row (Figshare ids are prefixed)."""
    sid = str(source_id or "").strip()
    if source == "figshare" and not sid.startswith("figshare-"):
        return f"figshare-{sid}"
    return sid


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


def merge(source: str, results_dir: Path, scan_rows: dict[str, dict], nominate: str = "either") -> dict:
    """Add the image fields to ``<source>_all_results.json`` and rewrite
    ``<source>_eye_imaging.json`` from the final labels. Returns counts."""
    if nominate not in NOMINATE:
        raise ValueError(f"nominate must be one of {NOMINATE}")
    results_dir = Path(results_dir)
    all_file = results_dir / f"{source}_all_results.json"
    with open(all_file, encoding="utf-8") as fp:
        rows = json.load(fp)

    counts = {"rows": len(rows), "scanned": 0, "image_eye": 0, "eye_imaging": 0,
              "added_by_image": 0, "dropped_by_image": 0}
    for r in rows:
        text_label = r.get("text_label") or r.get("label")
        r["text_label"] = text_label
        r.setdefault("label_source", "text_classifier")
        s = scan_rows.get(scan_key(source, r.get("source_id")))
        if s is None:
            # not scanned (yet): the label stays as the text step left it
            if r.get("label") == "EYE_IMAGING":
                counts["eye_imaging"] += 1
            continue
        counts["scanned"] += 1
        image_eye = s.get("status") in EYE_STATUSES
        counts["image_eye"] += image_eye
        r["image_status"] = s.get("status")
        r["image_label"] = "EYE_IMAGING" if image_eye else "NEGATIVE"
        r["image_files"] = int(s.get("n_image_files") or 0)
        r["images_classified"] = int(s.get("n_classified") or 0)
        r["image_modalities"] = modalities_of(s)

        text_eye = text_label == "EYE_IMAGING"
        if nominate == "image":
            final = image_eye
        elif nominate == "text":
            final = text_eye
        else:
            final = image_eye or text_eye
        r["label"] = "EYE_IMAGING" if final else "NEGATIVE"
        if final and not text_eye:
            r["label_source"] = "image_classifier"
            counts["added_by_image"] += 1
        elif text_eye and not final:
            r["label_source"] = "image_classifier"
            counts["dropped_by_image"] += 1
        elif nominate == "image":
            r["label_source"] = "image_classifier"
        elif nominate == "either" and image_eye == text_eye:
            r["label_source"] = "both"
        else:
            r["label_source"] = "text_classifier"
        counts["eye_imaging"] += final

    _write(all_file, rows)
    eye = sorted((r for r in rows if r.get("label") == "EYE_IMAGING"),
                 key=lambda x: (-(x.get("prob_eye_imaging") or 0), -(x.get("size_mb") or 0)))
    _write(results_dir / f"{source}_eye_imaging.json", eye)
    return counts


def _write(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(data, fp, indent=2, ensure_ascii=False)
    tmp.replace(path)


def run(source: str, results_dir: Path, model: Path, nominate: str = "either",
        extra_args: list[str] | None = None) -> dict | None:
    """Scan one source and merge. None for a source the CNN does not read."""
    if source not in SOURCES:
        return None
    jsonl = run_scan(source, results_dir, model, extra_args)
    counts = merge(source, results_dir, load_scan(jsonl), nominate)
    print(
        f"  Image classifier ({nominate}): {counts['scanned']:,} of {counts['rows']:,} records scanned, "
        f"{counts['image_eye']:,} with eye images; EYE_IMAGING {counts['eye_imaging']:,} "
        f"(+{counts['added_by_image']:,} added, -{counts['dropped_by_image']:,} dropped by the CNN)",
        flush=True,
    )
    return counts
