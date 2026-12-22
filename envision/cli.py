#!/usr/bin/env python3
"""
ENVISION Discovery: CLI

Two-step pipeline: scrape → classify. Each step reads/writes disk.
No in-memory handoff. Every source is treated identically.

    python3 -m envision                          # scrape + classify all
    python3 -m envision --scrape-only            # scrape all, save to data/metadata/
    python3 -m envision --skip-scrape            # classify from data/metadata/
    python3 -m envision --source dryad           # single source
"""

import argparse
import json
import re
from html import unescape
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# NEI (NIH RePORTER) is disabled: it indexes grants, not datasets. The scraper
# module (envision/scrapers/nei.py) is kept; add "nei" back here to re-enable.
ALL_SOURCES = ["zenodo", "figshare", "dryad", "osf", "datacite", "kaggle"]


# ── Disk I/O for scraped data ───────────────────────────────────────


def _load_scraped(source, data_dir):
    """Load records from data/metadata/{source}/.

    Handles both DatasetMetadata JSON (all scrapers) and raw Zenodo API
    JSON (legacy format from the Zenodo scraper).
    """
    from .metadata import DatasetMetadata

    metadata_dir = data_dir / "metadata" / source
    if not metadata_dir.exists() or not any(metadata_dir.glob("*.json")):
        return None

    # Try loading as DatasetMetadata first (unified format)
    try:
        first = next(metadata_dir.glob("*.json"))
        with open(first) as f:
            sample = json.load(f)
        if "source" in sample and "source_id" in sample:
            records = DatasetMetadata.load_dir(metadata_dir)
            print(f"  Loaded {len(records):,} records ← {metadata_dir}/", flush=True)
            return records
    except Exception:
        pass

    # Fallback: raw Zenodo API JSON
    if source == "zenodo":
        records = _zenodo_json_to_metadata(metadata_dir)
        if records:
            print(
                f"  Loaded {len(records):,} records ← {metadata_dir}/ (raw Zenodo format)",
                flush=True,
            )
            return records

    return None


# ── Zenodo adapter ──────────────────────────────────────────────────


def _zenodo_json_to_metadata(metadata_dir: Path):
    """Convert Zenodo per-record JSON files to DatasetMetadata objects.

    The Zenodo scraper saves one JSON per record to data/metadata/zenodo/.
    This converts them to the same DatasetMetadata format all other
    scrapers produce natively.
    """
    records = []
    for jf in sorted(metadata_dir.glob("*.json")):
        try:
            with open(jf) as f:
                raw = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue
        records.append(zenodo_record_to_metadata(raw, default_id=jf.stem))

    return records


def _ext(name: str) -> str:
    """Lower-case extension of a file name, with compound .nii.gz etc."""
    from .utils import ARCHIVE_EXTS, EYE_IMAGING_EXTS, GENOMICS_EXTS

    base = name.lower().rsplit("/", 1)[-1]
    for ext in sorted(
        EYE_IMAGING_EXTS | GENOMICS_EXTS | ARCHIVE_EXTS, key=len, reverse=True
    ):
        if ext.count(".") > 1 and base.endswith(ext):
            return ext
    return "." + base.rsplit(".", 1)[-1] if "." in base else ""


# Imaging-capable formats that are not plain pictures (volumes, arrays,
# vendor OCT exports). Counted as medical_count, not img_count.
MEDICAL_EXTS = {
    ".dcm",
    ".dicom",
    ".nii",
    ".nii.gz",
    ".mat",
    ".h5",
    ".hdf5",
    ".npy",
    ".npz",
    ".mha",
    ".mhd",
    ".nrrd",
    ".e2e",
    ".fds",
    ".fda",
    ".oct",
    ".img",
    ".vol",
}

def _zenodo_version_from_meta(meta):
    """
    The dataset's version, or None when the source does not provide one

    Taken from metadata as some scrapers store version information there and not in the record. 
    """
    if meta in (None, ""):
        return None

    version = meta.get("version")

    if version == None:
        relations = meta.get("relations") or {}
        version = (relations.get("version") or {}).get("index")

    return str(version) if version not in (None, "") else None


def zenodo_record_to_metadata(raw: dict, default_id: str = ""):
    """Convert one raw Zenodo API record (as saved by the scraper) to DatasetMetadata.

    File counts come from the record's own file list so every record gets
    img/medical/archive/genomics counts, whether or not the scraper ran
    ZIP inspection. Archive members found by that inspection are added to
    zip_contents / zip_file_types and to img_count.
    """
    from .metadata import DatasetMetadata
    from .utils import ARCHIVE_EXTS, EYE_IMAGING_EXTS, GENOMICS_EXTS

    meta = raw.get("metadata", raw)
    zenodo_id = str(raw.get("id", default_id))

    title = meta.get("title", "")
    desc = meta.get("description", "")
    if desc:
        desc = unescape(re.sub("<[^<]+?>", " ", desc)).strip()

    keywords = meta.get("keywords", [])
    if isinstance(keywords, str):
        keywords = [k.strip() for k in keywords.split(",")]

    files = raw.get("files", []) or []
    file_names = [f.get("key", "") for f in files]
    file_types = set()
    total_size = 0
    download_files = []
    img_count = medical_count = archive_count = genomics_count = 0

    for f_info in files:
        name = f_info.get("key", "")
        size = f_info.get("size", 0) or 0
        total_size += size
        ext = _ext(name)
        file_types.add(ext)
        if ext in GENOMICS_EXTS:
            genomics_count += 1
        elif ext in ARCHIVE_EXTS:
            archive_count += 1
        elif ext in MEDICAL_EXTS:
            medical_count += 1
        elif ext in EYE_IMAGING_EXTS:
            img_count += 1
        url = f_info.get("links", {}).get("self", "")
        if url:
            download_files.append(
                {
                    "name": name,
                    "size_bytes": size,
                    "url": url,
                    "file_id": f_info.get("id"),
                    "checksum": f_info.get("checksum"),
                }
            )

    # Archive members seen by the scraper's Range inspection. Both the
    # current ArchiveInspector summary and the older ZipInspector summary
    # carry per-extension counts under "file_types" and sample names.
    analysis = raw.get("_file_analysis", {}) or {}
    zip_contents: list[str] = []
    zip_file_types: dict[str, int] = {}
    for summary in (analysis.get("zip_contents") or {}).values():
        if not isinstance(summary, dict):
            continue
        for key in (
            "imaging_files",
            "sample_imaging_files",
            "genomics_files",
            "sample_genomics_files",
        ):
            zip_contents.extend(summary.get(key) or [])
        for ext, n in (summary.get("file_types") or {}).items():
            zip_file_types[ext] = zip_file_types.get(ext, 0) + int(n)
        img_count += int(summary.get("imaging_file_count", 0) or 0)
    zip_contents = list(dict.fromkeys(zip_contents))

    creators = []
    for c in meta.get("creators", []):
        creators.append(
            {
                "creatorName": c.get("name", ""),
                "nameType": "Personal",
            }
        )

    # External links: data-platform URLs from related identifiers and from
    # the description, the same rule the scraper uses to keep a record.
    weblinks = raw.get("_weblinks", []) or []
    platform_urls = [
        w.get("url", "")
        for w in weblinks
        if isinstance(w, dict) and w.get("type") == "data_platform"
    ]
    external_links = list(
        dict.fromkeys(list(raw.get("_dataset_links", []) or []) + platform_urls)
    )

    # Access requests. Zenodo's API puts a links.access_request endpoint on
    # every record (it is templated), so access_right is the signal: a
    # restricted record takes requests on its record page (approval is at
    # the owner's discretion), an embargoed one opens by itself on
    # embargo_date, open and closed records have nothing to request.
    record_url = f"https://zenodo.org/records/{zenodo_id}"
    access_right = meta.get("access_right")
    # The legacy record JSON leaves access_conditions empty on current
    # records; the owner's request settings and conditions text live in the
    # InvenioRDM record's parent.access.settings, which the scraper saves as
    # _access_settings for non-open records.
    settings = raw.get("_access_settings") or {}
    access_conditions = (meta.get("access_conditions")
                         or settings.get("accept_conditions_text") or None)
    if access_conditions:
        access_conditions = unescape(re.sub("<[^<]+?>", " ", access_conditions))
        access_conditions = re.sub(r"\s+", " ", access_conditions).strip() or None
    access_request = None
    access_request_url = None
    if access_right == "restricted":
        access_request = True
        access_request_url = record_url
        if settings and not (settings.get("allow_user_requests")
                             or settings.get("allow_guest_requests")):
            note = ("The owner does not take access requests through Zenodo; "
                    "contact the depositor.")
            access_conditions = f"{access_conditions} {note}" if access_conditions else note
    elif access_right in ("open", "embargoed", "closed"):
        access_request = False

    version = _zenodo_version_from_meta(raw.get("metadata"))

    return DatasetMetadata(
        source="zenodo",
        source_id=zenodo_id,
        doi=meta.get("doi", raw.get("doi", "")),
        url=record_url,
        title=title,
        description=desc,
        keywords=keywords,
        file_names=file_names,
        file_types=file_types,
        file_count=len(files),
        total_size_bytes=total_size,
        img_count=img_count,
        medical_count=medical_count,
        archive_count=archive_count,
        genomics_count=genomics_count,
        zip_contents=zip_contents,
        zip_file_types=zip_file_types,
        access_type=access_right,
        license=meta.get("license", {}).get("id") if isinstance(meta.get("license"), dict) else None,
        access_request=access_request,
        access_request_url=access_request_url,
        access_conditions=access_conditions,
        embargo_until=meta.get("embargo_date") or None,
        creators=creators,
        publication_year=(
            meta.get("publication_date", "")[:4]
            if meta.get("publication_date")
            else None
        ),
        related_identifiers=meta.get("related_identifiers", []) or [],
        external_links=external_links,
        files=download_files,
        version=version
    )


# ── Per-source scraper dispatch ─────────────────────────────────────


def _scrape_source(source, args):
    """Run one scraper. Returns list[DatasetMetadata]."""
    # Figshare has no default cap (None); the other sources keep 100.
    fs_mpq = args.max_per_query
    mpq = args.max_per_query or 100
    zips = not args.no_zip_inspect

    if source == "zenodo":
        from .scraper import run_scrape

        output_dir = Path.cwd() / "data"
        run_scrape(output_dir=output_dir, datasets_only=True, inspect_zips=zips)
        return _zenodo_json_to_metadata(output_dir / "metadata" / "zenodo")

    scrapers = {
        "figshare": (
            ".scrapers.figshare",
            "FigshareScraper",
            dict(max_per_query=fs_mpq, inspect_zips=zips),
        ),
        "dryad": (
            ".scrapers.dryad",
            "DryadScraper",
            dict(max_per_query=mpq, inspect_zips=zips),
        ),
        "osf": (".scrapers.osf", "OSFScraper", dict(max_per_query=min(mpq, 50))),
        "datacite": (".scrapers.datacite", "DataCiteScraper", dict(max_per_query=mpq)),
        "kaggle": (
            ".scrapers.kaggle",
            "KaggleScraper",
            dict(max_per_query=mpq, inspect_zips=zips),
        ),
    }

    if source not in scrapers:
        print(f"  Unknown source: {source}", flush=True)
        return None

    module_path, class_name, kwargs = scrapers[source]
    import importlib

    mod = importlib.import_module(module_path, package="envision")
    scraper_cls = getattr(mod, class_name)
    return scraper_cls().scrape(**kwargs)


# ── Main pipeline ───────────────────────────────────────────────────


def pipeline_cli():
    """Entry point for python3 -m envision."""
    parser = argparse.ArgumentParser(
        prog="envision",
        description="ENVISION: Eye imaging dataset discovery pipeline",
    )
    parser.add_argument(
        "--source",
        default="all",
        choices=ALL_SOURCES + ["all"],
        help="Source to process (default: all)",
    )
    parser.add_argument(
        "--scrape-only",
        action="store_true",
        help="Scrape and save to disk, skip classification",
    )
    parser.add_argument(
        "--skip-scrape",
        action="store_true",
        help="Classify from previously scraped data on disk",
    )
    parser.add_argument(
        "--results-dir", help="Output directory for classification results"
    )
    parser.add_argument("--addf-output", help="Directory for ADDF schema export")
    parser.add_argument(
        "--max-per-query",
        type=int,
        default=None,
        help="Max results per search query (default: 100; Figshare: no cap)",
    )
    parser.add_argument(
        "--no-zip-inspect",
        action="store_true",
        help="Skip ZIP content inspection (faster)",
    )
    parser.add_argument(
        "--dedup", action="store_true", help="Run cross-source duplicate detection"
    )
    parser.add_argument(
        "--dedup-threshold",
        type=float,
        default=0.92,
        help="Cosine similarity threshold for dedup (default: 0.92)",
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="After classification, download files for records labelled "
        "EYE_IMAGING (gated by --download-threshold). Writes to "
        "{--download-dir}/{source}/{source_id}/. See docs/downloading.md.",
    )
    parser.add_argument(
        "--download-threshold",
        type=float,
        default=0.80,
        help="Min EYE_IMAGING probability required to download (default: 0.80)",
    )
    parser.add_argument(
        "--download-dir",
        help="Base dir for downloaded files (default: ./data/downloads)",
    )
    parser.add_argument(
        "--image-positives",
        metavar="FILE",
        help="CSV of records an image classifier found eye images in. Records "
        "on it are labelled EYE_IMAGING whatever the text classifier said. "
        "Off unless given here or as ENVISION_IMAGE_POSITIVES. "
        "See docs/image_positive_override.md.",
    )
    parser.add_argument(
        "--image-classifier",
        action="store_true",
        help="Also run the image classifier (modality CNN from "
        "envision-eye-actionable) over every scraped Zenodo and Figshare "
        "record and merge what it finds into the results. Off by default. "
        "See docs/image_classifier.md.",
    )
    parser.add_argument(
        "--image-model",
        metavar="ONNX",
        help="The CNN's ONNX file (its .json sidecar must sit next to it). "
        "Default: ENVISION_IMAGE_MODEL.",
    )
    parser.add_argument(
        "--nominate",
        choices=["either", "image", "text"],
        default="either",
        help="With --image-classifier, which classifier decides EYE_IMAGING "
        "for scanned records: either (default), image or text.",
    )

    args = parser.parse_args()
    if args.image_classifier and not args.scrape_only:
        from .image_classifier import SOURCES as IMAGE_SOURCES
        from .image_classifier import model_path

        selected = ALL_SOURCES if args.source == "all" else [args.source]
        if set(selected) & set(IMAGE_SOURCES) and model_path(args.image_model) is None:
            parser.error("--image-classifier needs --image-model or ENVISION_IMAGE_MODEL")
    _run_pipeline(args)


def _results_dir(args):
    """Where run_pipeline writes: --results-dir, else its own default."""
    from .pipeline import default_results_dir

    return Path(args.results_dir) if args.results_dir else default_results_dir()


def _report_image_positives(image_positives, args):
    """Print what the image-positive list changed and save the detail."""
    from .overrides import write_report

    report = image_positives.report()
    report["sources_run"] = ALL_SOURCES if args.source == "all" else [args.source]
    print(f"\n{'#'*70}", flush=True)
    print("# IMAGE-POSITIVE OVERRIDE", flush=True)
    print(f"{'#'*70}", flush=True)
    print(f"  On the list:                   {report['records_on_list']:,}", flush=True)
    print(f"  Found in the scraped records:  {report['matched_in_scrape']:,}", flush=True)
    print(
        f"  NEGATIVE -> EYE_IMAGING:       "
        f"{report['relabelled_negative_to_eye_imaging']:,}",
        flush=True,
    )
    print(
        f"  Already EYE_IMAGING by text:   {report['already_eye_imaging_by_text']:,}",
        flush=True,
    )
    print(f"  Not in the scraped records:    {len(report['not_in_scrape']):,}", flush=True)
    if report["rows_skipped_no_identifier"]:
        print(
            f"  List rows with no identifier:  "
            f"{report['rows_skipped_no_identifier']:,} (not used)",
            flush=True,
        )
    out = write_report(_results_dir(args), report)
    print(f"  Detail -> {out}", flush=True)


def _run_pipeline(args):
    """Scrape → disk → classify. Every source follows the same path."""
    import sys
    import traceback

    sources = ALL_SOURCES if args.source == "all" else [args.source]
    data_dir = Path.cwd() / "data"
    image_failures: list[str] = []

    # Opt-in: off unless --image-positives or ENVISION_IMAGE_POSITIVES is set.
    image_positives = None
    if not args.scrape_only:
        from .overrides import from_args_or_env, retire_old_report

        image_positives = from_args_or_env(getattr(args, "image_positives", None))
        # A report left by an earlier run must not describe this run's results.
        replaced = retire_old_report(
            _results_dir(args), image_positives is not None, sources
        )
        if replaced is not None:
            print(f"Image-positive override OFF: noted in {replaced}", flush=True)
        if image_positives is not None:
            print(
                f"Image-positive override ON: {len(image_positives):,} records "
                f"from {image_positives.path}",
                flush=True,
            )

    for source in sources:
        print(f"\n{'#'*70}", flush=True)
        print(f"# {source.upper()}", flush=True)
        print(f"{'#'*70}", flush=True)

        try:
            records = None

            # ── Step 1: Scrape (each scraper saves per-record JSON to data/metadata/{source}/)
            if not args.skip_scrape:
                records = _scrape_source(source, args)
                if not records:
                    print(f"  Scraper returned 0 records for {source}", flush=True)

            if args.scrape_only:
                continue

            # ── Step 2: Load from disk → classify
            if records is None:
                records = _load_scraped(source, data_dir)

            if records is None:
                print(
                    f"  No data for {source}. Run without --skip-scrape first.",
                    flush=True,
                )
                continue

            from .pipeline import run_pipeline

            from .image_classifier import SOURCES as IMAGE_SOURCES

            image_step = getattr(args, "image_classifier", False) and source in IMAGE_SOURCES
            run_pipeline(
                metadata_records=records,
                source=source,
                results_dir=args.results_dir,
                # with the image step the ADDF export waits for the final labels
                addf_output_dir=None if image_step else args.addf_output,
                image_positives=image_positives,
            )

            # ── Step 2b: Image classifier (optional, Zenodo and Figshare) ──
            if image_step:
                from .image_classifier import ImageClassifierError, model_path
                from .image_classifier import run as run_image_classifier

                try:
                    run_image_classifier(
                        source,
                        _results_dir(args),
                        model_path(args.image_model),
                        nominate=args.nominate,
                    )
                except ImageClassifierError as e:
                    print(f"\n  ERROR [{source}] image classifier: {e}", flush=True)
                    image_failures.append(source)
                    continue
                if args.addf_output:
                    _export_addf_from_results(records, source, _results_dir(args), args.addf_output)

            # ── Step 3: Download (optional, gated by classification) ────
            if args.download:
                from .downloader import run_download

                results_dir = (
                    Path(args.results_dir)
                    if args.results_dir
                    else Path.cwd() / "results"
                )
                eye_file = results_dir / f"{source}_eye_imaging.json"
                if not eye_file.exists():
                    print(f"  No {eye_file.name} — skipping download", flush=True)
                else:
                    with open(eye_file) as f:
                        eye_imaging_results = json.load(f)
                    download_dir = (
                        Path(args.download_dir)
                        if args.download_dir
                        else data_dir / "downloads"
                    )
                    run_download(
                        source=source,
                        metadata_records=records,
                        eye_imaging_results=eye_imaging_results,
                        download_dir=download_dir,
                        confidence_threshold=args.download_threshold,
                    )

        except Exception as e:
            print(f"\n  ERROR [{source}]: {e}", flush=True)
            traceback.print_exc()
            sys.stdout.flush()
            sys.stderr.flush()
            continue

    if image_positives is not None:
        _report_image_positives(image_positives, args)

    # Cross-source dedup
    if args.dedup and args.source == "all" and not args.scrape_only:
        results_dir = args.results_dir or "results"
        print(f"\n{'#'*70}", flush=True)
        print("# CROSS-SOURCE DEDUPLICATION", flush=True)
        print(f"{'#'*70}", flush=True)
        try:
            from .dedup import run_dedup

            duplicates = run_dedup(results_dir, threshold=args.dedup_threshold)
            print(f"  Found {len(duplicates)} duplicate pairs", flush=True)
        except Exception as e:
            print(f"  Dedup failed: {e}", flush=True)

    if image_failures:
        # The text results are saved, but the run did not do what was asked:
        # fail so automation.sh (set -e) stops before posting.
        print(f"\nImage classifier failed for: {', '.join(image_failures)}", flush=True)
        sys.exit(1)


def _export_addf_from_results(records, source, results_dir, addf_output):
    """ADDF export from the final labels (after the image classifier step)."""
    from .addf_export import ADDFExporter

    with open(Path(results_dir) / f"{source}_all_results.json", encoding="utf-8") as f:
        rows = {str(r.get("source_id")): r for r in json.load(f)}
    pairs = []
    for meta in records:
        r = rows.get(str(meta.source_id))
        if r is None or r.get("label") != "EYE_IMAGING":
            continue
        cls = {
            "label": "EYE_IMAGING",
            "confidence": r.get("confidence", 0),
            "probabilities": {
                "EYE_IMAGING": r.get("prob_eye_imaging", 0),
                "NEGATIVE": r.get("prob_negative", 0),
            },
        }
        pairs.append((meta, cls))
    paths = ADDFExporter.export_batch(pairs, Path(addf_output))
    print(f"  ADDF export: {len(paths)} records → {addf_output}", flush=True)
