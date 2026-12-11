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

In `automation.sh` set `ENVISION_IMAGE_CLASSIFIER=1` (and optionally
`ENVISION_NOMINATE`).

For each source the scanner reads `results/<source>_all_results.json` and keeps
its own resumable output in `results/image_scan/<source>/`. Records already
scanned are not scanned again, so after the first full pass a weekly run only
scans new records. Large records are sampled (image counts are then estimates,
marked `fileCountComplete: false`).

## What it changes

Every scanned row of `results/<source>_all_results.json` gets:

| Field | Meaning |
|-------|---------|
| `image_status` | the scanner's status for the record (`ok`, `no_eye_images`, `skipped_size`, ...) |
| `image_label` | `EYE_IMAGING` when eye images were found, else `NEGATIVE` |
| `image_files` | image files in the record (counted, or estimated from a sample) |
| `images_classified` | images the CNN classified |
| `image_modalities` | per modality: `modality`, `label`, `fileCount`, `fileCountComplete`, `fileExtensions`, `detectionMethod` |
| `text_label` | the text classifier's label |
| `label_source` | `text_classifier`, `image_classifier` or `both` |

`--nominate` decides the final `label` of a scanned record:

| Value | EYE_IMAGING when |
|-------|------------------|
| `either` (default) | the text classifier or the image classifier says so |
| `image` | the image classifier says so |
| `text` | the text classifier says so (the image fields are still added) |

`results/<source>_eye_imaging.json` is rewritten from the final labels, so
`add_dataset_records.py` posts the same set it would read anyway.

## Modalities on the portal

`add_dataset_records.py` sends `modalities` only for records where the image
classifier found eye images. The portal then replaces that dataset's modality
rows. For every other record the field is left out and the portal keeps what it
has. A modality is listed only when the scanner counts it as present (its own
cutoff), the same rule as the portal's `scripts/import-image-analysis.ts`, so
both writers give the same counts.
