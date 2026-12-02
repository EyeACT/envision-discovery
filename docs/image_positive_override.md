# Image-positive override

The text classifier labels a record from its title, description and keywords.
Some records hold eye images but say little about them: a journal figure
titled "Fig 2", a benchmark that lists eye data among many other kinds. They
are labelled NEGATIVE and are not posted to the portal.

The image classifier looks at the files themselves. When it has found eye
images in a record, that result can be made to win over the text label.

This is off by default. Without a list, the pipeline output is the same as
before, field for field.

## Turning it on

Give the pipeline a CSV of the records the image classifier found eye images
in. Either way works:

```bash
# one run
python -m envision --skip-scrape --results-dir ./results --image-positives path/to/list.csv

# every run, with no change to automation.sh: one line in .env
ENVISION_IMAGE_POSITIVES=path/to/list.csv
```

The flag wins when both are set. To turn it off again, remove the line.

If the file named is missing or has no usable column, the run stops with an
error instead of running without the override.

## The list

A CSV with a header. These columns are read, any others are ignored:

| Column                     | Notes                                              |
| -------------------------- | -------------------------------------------------- |
| `source` or `repository`   | `zenodo`, `figshare`, `dryad`, `osf`, `datacite`, `kaggle` |
| `source_id` or `record_id` | the repository's record id; a `figshare-` prefix is fine |
| `doi`                      | optional                                           |
| `url`                      | optional                                           |

A row needs a source with an id, or a DOI, or a URL.

A scraped record matches a row by source and id, by exact DOI, by Zenodo
record id (from a `10.5281/zenodo.<id>` DOI or a `zenodo.org/records/<id>`
URL) or by Figshare article id (from a `10.6084/m9.figshare.<id>` DOI, with or
without a version suffix, or from the article URL). So a Zenodo or Figshare
record that was scraped through DataCite is matched too.

## What changes when it is on

- A record on the list that the text classifier labelled NEGATIVE gets
  `label: "EYE_IMAGING"`. It is written to `<source>_eye_imaging.json`, so
  `add_dataset_records.py` posts it like any other record.
- Every row gets two more fields: `text_label` (what the text classifier said)
  and `label_source` (`text_classifier` or `image_classifier`).
- `confidence`, `prob_eye_imaging` and `prob_negative` stay the text
  classifier's. An overridden record therefore sorts last in
  `<source>_eye_imaging.json`, and `--download` still skips it, because the
  download gate reads `prob_eye_imaging`.
- The list never turns EYE_IMAGING into NEGATIVE.
- A record on the list that was not scraped cannot be added. It is reported.

At the end of the run the counts are printed and saved to
`results/image_positive_override.json`: how many records are on the list, how
many were found in the scrape, how many changed label, and which were not in
the scrape.
