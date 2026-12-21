# Image classifier in the pipeline (opt-in)

The text classifier reads a record's title, description and keywords. Some
records hold eye images but describe them poorly, and some describe eye
research but hold no eye images. The image classifier looks at the files
instead: the modality CNN from
[envision-eye-actionable](https://github.com/EyeACT/envision-eye-actionable)
classifies the images of each record (CFP, IR, UWF pseudo-color, FAF, OCT,
OCTA, or not an eye image).

It is off unless asked for, and it reads Zenodo and Figshare only. Records from
other sources keep the text classifier's label.

## Setup

```bash
pip install -e '.[image]'
```

The CNN is an ONNX file with a `.json` sidecar next to it (the sidecar holds
its checksum, which is checked on load). Put both on the machine and point to
the ONNX file:

```bash
ENVISION_IMAGE_MODEL=/path/to/model.onnx
```

No download and no token at run time.

## Running

```bash
python3 -m envision --skip-scrape --image-classifier --nominate either
```

For `automation.sh` set `ENVISION_IMAGE_CLASSIFIER=1` (and optionally
`ENVISION_NOMINATE`) in `.env` or the environment: the script exports `.env`
before it starts.

For each source the scanner reads `results/<source>_all_results.json` and keeps
its own resumable output in `results/image_scan/<model sha>/<source>/`, so a new
model starts a fresh scan. Records already scanned are not scanned again,
except records whose file list changed since their scan and scans that failed
(`error`, `crashed`, `remote_listing_failed`). After the first full pass a
weekly run only scans new, changed and failed records. Large records are
sampled (image counts are then estimates, marked `fileCountComplete: false`).

One run at a time per source: a second run on the same results directory
stops with an error. If the image step fails for a source the text results are
still saved, but the command exits with an error, so `automation.sh` stops
before posting.

The scanner (envision-eye-actionable) is pinned to a reviewed commit in
`pyproject.toml`; bump it on purpose.

## What it changes

Every scanned row of `results/<source>_all_results.json` gets:

| Field | Meaning |
|-------|---------|
| `image_status` | the scanner's status for the record (`ok`, `no_eye_images`, `skipped_size`, ...) |
| `image_label` | `EYE_IMAGING` (eye images found), `NEGATIVE` (scan finished, no eye image) or `UNKNOWN` (scan did not finish: error, too large, restricted access, unreadable images) |
| `image_files` | image files in the record (counted, or estimated from a sample) |
| `images_classified` | images the CNN classified |
| `image_modalities` | per modality: `modality`, `label`, `fileCount`, `fileCountComplete`, `fileExtensions`, `detectionMethod`; `[]` after a finished scan with no eye image; absent when `image_label` is `UNKNOWN` |
| `text_label` | the text classifier's label |
| `label_source` | `text_classifier`, `image_classifier`, `both` or `image_positive_list` |

`--nominate` decides the final `label` of a scanned record:

| Value | EYE_IMAGING when |
|-------|------------------|
| `either` (default) | the text classifier or the image classifier says so |
| `image` | the image classifier says so |
| `text` | the text classifier says so (the image fields are still added) |

A record with `UNKNOWN` keeps the text step's label, and a record on the
image-positive list (`--image-positives`) stays EYE_IMAGING.

`results/<source>_eye_imaging.json` is rewritten from the final labels, so
`add_dataset_records.py` posts the same set it would read anyway. The ADDF
export (`--addf-output`) and the download step (`--download`) also follow the
final labels; a record the image classifier found eye images in is downloaded
whatever its text probability.

## Modalities on the portal

`add_dataset_records.py` sends `modalities` for every record with a finished
scan. The portal then replaces that dataset's modality rows: with the counts
found, or with none when the scan found no eye image (clearing counts from an
earlier scan). For a record with no finished scan the field is left out and the
portal keeps what it has. A modality is listed only when the scanner counts it as present (its own
cutoff), the same rule as the portal's `scripts/import-image-analysis.ts`, so
both writers give the same counts.

## Verification status on the portal

`add_dataset_records.py` also sends `verificationStatus` (and the scanner's
status as `verificationDetail`), which the portal's "Imaging Data
Verification" filter reads:

| `verificationStatus` | When |
|----------------------|------|
| `confirmed` | `image_label` is `EYE_IMAGING` |
| `no_eye_images` | `image_label` is `NEGATIVE`: the text matched, but the scan found none of the image types the CNN knows |
| `not_verifiable` | `image_label` is `UNKNOWN` and the scan will not finish on a retry (too large, restricted, unreadable, ...) |
| `pending` | `image_label` is `UNKNOWN` after a scan that is tried again (`error`, `crashed`, `remote_listing_failed`) |
| `not_checked` | the source is not Zenodo or Figshare, so it is never scanned |

A Zenodo or Figshare record without image fields (image step off, or not
scanned) is sent without a status, and the portal keeps what it has. A new
dataset posted that way starts as `pending`.

Text-positive records with no eye images found are kept on the portal (with
the default `--nominate either`) and shown as `no_eye_images`: the CNN knows
six image types only, so a slit-lamp or external eye photo dataset would
otherwise be dropped.
