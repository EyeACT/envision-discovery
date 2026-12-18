# ENVISION Discovery

Eye imaging dataset discovery pipeline. Discovers eye imaging datasets across 6 scientific data repositories (Zenodo, Figshare, Dryad, OSF, DataCite, Kaggle), inspects ZIP/TAR contents via HTTP Range requests, and classifies records using [envision-classifier](https://github.com/EyeACT/envision-classifier).

Part of the [EyeACT](https://github.com/EyeACT) project by the [FAIR Data Innovations Hub](https://fairdataihub.org).

## Quick Start

This project uses [mise](https://mise.jdx.dev) to manage tool versions (Python 3.12, uv) and [uv](https://docs.astral.sh/uv/) for dependency management.

### Prerequisites

Install mise by following the [mise installation guide](https://mise.jdx.dev/getting-started.html).

### Install dependencies

```bash
# Install Python 3.12 and uv (as specified in mise.toml)
mise install

# Install project dependencies
uv pip install -r requirements.txt
```

**Requirements**: Python >= 3.10, [envision-classifier](https://github.com/EyeACT/envision-classifier) (installed automatically)

## Usage

### Automated pipeline

```bash
# Full pipeline: scrape all repos -> classify -> post to portal
./automation.sh

# Run steps independently
./automation.sh scrape      # Scrape only (saves to data/metadata/{source}/)
./automation.sh classify    # Classify existing data (loads from data/metadata/)
./automation.sh post        # Post results to portal only
```

### CLI

```bash
# Scrape and classify all 7 repositories
python -m envision

# Single repository
python -m envision --source dryad

# Scrape only (saves per-record JSON, no classification)
python -m envision --scrape-only

# Classify existing data (loads from data/metadata/, no scraping)
python -m envision --skip-scrape --results-dir ./results

# Classify + download files for records labelled EYE_IMAGING
python -m envision --source zenodo --skip-scrape --download

# Download across all sources at a tighter confidence gate
python -m envision --source all --download --download-threshold 0.95
```

Files are **only** downloaded after a record is classified as EYE_IMAGING with
confidence ≥ `--download-threshold` (default 0.80). They land in
`data/downloads/{source}/{source_id}/` alongside a per-record `manifest.json`.
See [docs/downloading.md](docs/downloading.md).

### Letting the image classifier overrule the text label (opt-in)

Some records hold eye images but describe them poorly, so the text classifier
labels them NEGATIVE. A list of records the image classifier found eye images
in can be given with `--image-positives list.csv`, or with
`ENVISION_IMAGE_POSITIVES=list.csv` in `.env`. Records on the list are then
labelled EYE_IMAGING. Without a list nothing changes.
See [docs/image_positive_override.md](docs/image_positive_override.md).

### Running the image classifier in the pipeline (opt-in)

With `--image-classifier` the pipeline also runs the modality CNN over every
scraped Zenodo and Figshare record. It looks at the image files themselves,
adds what it found to the same result files (status, image counts, modalities)
and sends the modality counts to the portal. `--nominate` picks the label:
`either` (default), `image` or `text`. Other sources keep the text label.
See [docs/image_classifier.md](docs/image_classifier.md).

### Turning downloads into training-ready trees

That's a separate tool — [envision-eye-actionable](https://github.com/EyeACT/envision-eye-actionable).
It reads this repo's `data/downloads/{source}/{id}/` layout by default and
produces HuggingFace-loadable ADDF v0.1.0 trees at `data/actionable/{source}/{id}/`.

```bash
pip install envision-eye-actionable
envision-conform --source zenodo                  # conforms every downloaded record
envision-conform --source zenodo --source-id 4521044   # one record
```

### Scrapers

All 7 scrapers follow the same pattern:

- Save per-record JSON to `data/metadata/{source}/` as they scrape
- Resume automatically on restart, and refresh what changed: a saved record is fetched again only when the last-modified value in the search result differs from the one saved with it (`source_modified`; Zenodo uses the saved record's `modified`). Values: Zenodo `modified`, Figshare `modified_date` or `timeline.revision`, Dryad version number and `lastModificationDate`, DataCite `updated`, OSF `dateModified` (a day, no time), Kaggle `lastUpdated`. Records saved before this was kept are fetched once to store a value. NEI has no such value and keeps its first copy. Each scrape logs how many records were new, changed and unchanged
- Proactive rate limiting (delay before every API call) + exponential backoff: 429 is retried until the rate limit clears, while 403, 5xx and network errors get a bounded number of retries and are then recorded as failures instead of hanging the run
- Shared search terms across 47 ophthalmology-specific queries
- Zenodo writes `data/scrape_query_report.json`: per search term the reported total, hits paged through, records kept, and a status of `ok`, `capped` (hits left unread, e.g. the 10,000 result API cap) or `error` (a request failed), plus every failed request. Check it before trusting a scrape as complete.
- Zenodo archives that cannot be listed (a ZIP central directory over 64 MB, a server that ignores Range, a failed request after retries, or a `.rar`/`.7z`) no longer make a record look image-free: the record is kept, its `_file_analysis.uninspectable_archives` names the archives, and the query report counts such records per term (`kept_uninspectable`). Archive HEAD and Range requests are retried on 429 and 5xx.
- Figshare searches figures, media, datasets and filesets (item types 1 to 4) with no per-term cap: bare words must all match, as on Zenodo, and pages follow the `X-Cursor` header past Figshare's 10,000 offset cap. `--max-per-query N` still caps it when asked. For a full keyword pull with per-term counts and file listings, use `envision/scrapers/figshare_full.py` (see `docs/figshare_pull.md`).
- Unchanged saved records are not re-checked against the current queries or filters. Clear `data/metadata/{source}/` when the queries or keep rules change. A Zenodo record that is refreshed and no longer passes the keep rules is removed from `data/metadata/zenodo/`.

| Source       | API                  | Rate Limit           | Archive Inspection  | Notes                                       |
| ------------ | -------------------- | -------------------- | ------------------- | ------------------------------------------- |
| **Zenodo**   | REST + Elasticsearch | 2s/req               | ZIP, TAR            | AND-required queries, date-range pagination |
| **Figshare** | REST (POST)          | 1s (0.3s with token) | ZIP, TAR            | Set `FIGSHARE_ACCESS_TOKEN` in `.env`; cursor paging, no cap |
| **DataCite** | REST                 | 1s/req               | N/A (metadata only) | Indexes DOIs across repositories            |
| **Kaggle**   | REST                 | 1s/req               | ZIP, TAR            | Requires `KAGGLE_API_TOKEN`                 |
| **Dryad**    | REST                 | 1.5s/req             | ZIP, TAR            | Small corpus                                |
| **NEI**      | NIH RePORTER (POST)  | 1.5s/req             | N/A (grants)        | **Disabled** in the CLI (grants, not datasets) |
| **OSF**      | SHARE search + REST v2 | 2s/req             | ZIP, TAR            | Set `OSF_TOKEN` in `.env` for higher limits |

### Output

Each scraper saves per-record JSON to `data/metadata/{source}/{source_id}.json`.

Classification results go to `results/`:

| File                        | Description                                             |
| --------------------------- | ------------------------------------------------------- |
| `{source}_eye_imaging.json` | Records classified as EYE_IMAGING, sorted by confidence |
| `{source}_all_results.json` | All classified records with binary labels               |

Each classified record:

```json
{
  "source": "zenodo",
  "source_id": "8254022",
  "doi": "10.5281/zenodo.8254022",
  "url": "https://zenodo.org/records/8254022",
  "label": "EYE_IMAGING",
  "confidence": 0.9998,
  "prob_eye_imaging": 0.9998,
  "prob_negative": 0.0002,
  "title": "Dataset for PT-OCT ANN Project",
  "description": "...",
  "keywords": ["PT-OCT", "ANN"],
  "access_type": "open",
  "access_request": false,
  "access_request_url": null,
  "access_conditions": null,
  "embargo_until": null,
  "license": "cc-by-4.0",
  "file_types": [".zip"],
  "file_names": ["Data.zip"],
  "file_count": 1,
  "img_count": 0,
  "medical_count": 0,
  "archive_count": 1,
  "genomics_count": 0,
  "size_mb": 302.1,
  "external_links": [],
  "related_dois": []
}
```

Data access requests: every record carries four fields that say whether
non-open data can be asked for. `access_request` is `true` when the
repository offers a route to request the data (a Zenodo restricted record's
request form, a confidential or metadata-only Figshare item's author
contact, a private OSF node), `false` when the record is open or opens by
itself, and `null` when the source API does not say (DataCite, NIH
RePORTER). `access_request_url` is the page where the request is made,
`access_conditions` the depositor's stated conditions or reason, and
`embargo_until` the date an embargo lifts. These are filled during the
scrape; for Zenodo they are also derived from already-saved raw records,
so existing scrapes gain the fields without re-scraping.

### Classification labels

| Label           | Description                                                                                      |
| --------------- | ------------------------------------------------------------------------------------------------ |
| **EYE_IMAGING** | Actual eye imaging datasets (fundus, OCT, OCTA, cornea, slit-lamp, anterior segment)             |
| **NEGATIVE**    | Everything else (non-eye data, software/code, eye-adjacent non-imaging, non-eye medical imaging) |

## Repository structure

```
envision-discovery/
├── envision/
│   ├── __init__.py         # Re-exports EyeImagingClassifier from envision-classifier
│   ├── __main__.py         # python -m envision entry point
│   ├── cli.py              # CLI (--source, --skip-scrape, --scrape-only, --download)
│   ├── scraper.py          # Zenodo scraper with ZIP inspection + AND queries
│   ├── pipeline.py         # Classification pipeline (downloads model from HuggingFace)
│   ├── downloader.py       # Post-classification file downloader (gated by EYE_IMAGING)
│   ├── addf_export.py      # ADDF metadata export (dataset_description + structure_description from the scrape)
│   ├── metadata.py         # DatasetMetadata dataclass (save/load/resume)
│   ├── utils.py            # Shared utilities (backoff, archive inspector, pagination)
│   └── scrapers/           # Per-source scrapers (all save to data/metadata/{source}/)
│       ├── datacite.py
│       ├── figshare.py
│       ├── kaggle.py
│       ├── dryad.py
│       ├── nei.py
│       └── osf.py
├── automation.sh           # Weekly cron — scrape/classify/post (run steps independently)
├── data/
│   └── metadata/           # Per-record JSON files per source (not committed)
│       ├── zenodo/
│       ├── figshare/
│       ├── datacite/
│       ├── kaggle/
│       ├── dryad/
│       ├── nei/
│       └── osf/
├── results/                # Classification output (not committed)
├── .env.example            # API tokens template (Figshare, OSF, Kaggle, Portal)
├── pyproject.toml
└── README.md
```

## Related repositories

- [envision-eye-actionable](https://github.com/EyeACT/envision-eye-actionable) — turns this repo's downloads into HuggingFace-loadable ADDF v0.1.0 trees
- [envision-classifier](https://github.com/EyeACT/envision-classifier) — The SetFit classifier package (`pip install envision-classifier`)
- [Model weights on HuggingFace](https://huggingface.co/fairdataihub/envision-eye-imaging-classifier-by-metadata)

## License

MIT License. Individual dataset licenses vary — check each dataset before use.
