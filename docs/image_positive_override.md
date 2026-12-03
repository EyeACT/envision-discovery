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

The `.env` line is read by `python-dotenv`, which is in `requirements.txt`
and in the project dependencies.

The run stops with an error, instead of running without the override, when
the file named is missing, when it has no usable column, or when a row has
nothing but a URL that is not a web address.

## The list

A CSV with a header. These columns are read, any others are ignored:

| Column                     | Notes                                              |
| -------------------------- | -------------------------------------------------- |
| `source` or `repository`   | `zenodo`, `figshare`, `dryad`, `osf`, `datacite`, `kaggle` |
| `source_id` or `record_id` | the repository's record id; a `figshare-` prefix is fine |
| `doi`                      | optional                                           |
| `url`                      | optional                                           |

A row needs a source with an id, or a DOI, or a URL. A row with none of
these is not used, and the number of such rows is printed and saved in the
report.

A scraped record matches a row by any of these:

- source and id
- DOI. `10.5061/dryad.x`, `doi:10.5061/dryad.x` and
  `https://doi.org/10.5061/dryad.x` are the same DOI. Dryad and DataCite use
  the DOI as the record id, so an id that is a DOI is read as one.
- Zenodo record id, from a `10.5281/zenodo.<id>` DOI (with or without a
  version suffix) or a `zenodo.org/records/<id>` URL
- Figshare article id, from a `10.6084/m9.figshare.<id>` DOI (with or without
  a version suffix) or an article URL on `figshare.com` or one of its
  subdomains
- OSF id from an `osf.io/<id>` URL, Kaggle dataset from a
  `kaggle.com/datasets/<owner>/<name>` URL, Dryad DOI from a
  `datadryad.org/.../dataset/doi:<doi>` URL
- the URL itself, for any other address

So a Zenodo or Figshare record that was scraped through DataCite is matched
too. The repository is read from the host name of the URL, so an address on
another site that only contains `zenodo.org/records/<id>` is not that Zenodo
record.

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

## The report

At the end of the run the counts are printed and saved to
`image_positive_override.json`, in the same directory as the result files:
how many records are on the list, how many were found in the scrape, how many
changed label, and which were not in the scrape. It also has `enabled` and
the time of the run.

A record is counted only after its source's result files are written. If
writing fails for a source, its records are not in the counts.

The report always describes the latest run. A run with the override on
replaces it. A run with the override off replaces an old report with a short
one that says `"enabled": false`. If there is no old report, a run with the
override off writes no report at all.
