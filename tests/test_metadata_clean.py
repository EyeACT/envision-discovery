"""Licenses, creators and keywords in the dataset metadata (shared fairly policy)."""

from envision.metadata_clean import (
    addf_rights,
    canonical_license,
    clean_creators,
    clean_keywords,
    harmonize_corpus,
    orcid_url,
)

CC_BY = {
    "rightsName": "Creative Commons Attribution 4.0 International",
    "rightsURI": "https://creativecommons.org/licenses/by/4.0/",
    "rightsIdentifier": {
        "rightsIdentifierValue": "CC-BY-4.0",
        "rightsIdentifierScheme": "SPDX",
        "schemeURI": "https://spdx.org/licenses/",
    },
}


def test_canonical_license_from_each_source_shape():
    assert canonical_license({"id": "cc-by-4.0"}) == "CC-BY-4.0"                       # Zenodo legacy
    assert canonical_license([{"id": "cc-by-4.0", "title": {"en": "CC BY 4.0"}}]) == "CC-BY-4.0"  # InvenioRDM
    assert canonical_license({"name": "CC BY 4.0", "url": "https://creativecommons.org/licenses/by/4.0/"}) == "CC-BY-4.0"
    assert canonical_license([{"rights": "Creative Commons Attribution 3.0 Germany",
                               "rightsUri": "https://creativecommons.org/licenses/by/3.0/de/"}]) == "CC-BY-3.0"
    assert canonical_license("https://spdx.org/licenses/CC0-1.0.html") == "CC0-1.0"   # Dryad
    assert canonical_license("mit-license") == "MIT"
    assert canonical_license("King's Data Access Agreement") == "King's Data Access Agreement"
    assert canonical_license("No license available") is None
    assert canonical_license(None, "", {}) is None


def test_addf_rights_shape():
    assert addf_rights("cc-by-4.0") == [CC_BY]
    assert addf_rights({"id": "cc-by-4.0"}, "https://creativecommons.org/licenses/by/4.0/") == [CC_BY]
    assert addf_rights("No license available") == []
    assert addf_rights(None) == []
    assert addf_rights("King's Data Access Agreement") == [{"rightsName": "King's Data Access Agreement"}]
    other = addf_rights("other-open")
    assert other == [{"rightsName": "Other (Open)"}]


def test_clean_creators_drops_junk_and_merges_one_person():
    out = clean_creators([
        {"creatorName": "Milani, Paolo", "affiliation": [{"affiliationName": "Centro Cardiologico Monzino"}]},
        {"creatorName": "Milani, P.", "affiliation": [{"affiliationName": "University of Milan"}]},
        {"creatorName": "Unknown"},
        {"creatorName": "Jane Doe - University of Bologna"},
        {"creatorName": "  Smith,   John* ", "orcid": "0000-0002-1825-009x"},
    ])
    assert [c["creatorName"] for c in out] == ["Milani, Paolo", "Jane Doe", "Smith, John"]
    assert [a["affiliationName"] for a in out[0]["affiliation"]] == [
        "Centro Cardiologico Monzino", "University of Milan"]
    assert out[1]["affiliation"] == [{"affiliationName": "University of Bologna"}]
    assert out[2]["nameIdentifier"][0]["nameIdentifierValue"] == "https://orcid.org/0000-0002-1825-009X"


def test_clean_creators_affiliation_repeats_and_junk():
    out = clean_creators([{"creatorName": "Doe, Jane", "affiliation": [
        {"affiliationName": "Duke University"}, {"affiliationName": "duke university "},
        {"affiliationName": "n/a"}, {"affiliationName": "https://example.org"}]}])
    assert out[0]["affiliation"] == [{"affiliationName": "Duke University"}]


def test_clean_keywords():
    assert clean_keywords(["OCT; fundus, retina", "oct", "n/a", "Optical Coherence Tomography (OCT)"]) == [
        "OCT", "fundus", "retina", "Optical Coherence Tomography (OCT)"]
    assert clean_keywords("glaucoma") == ["glaucoma"]
    assert clean_keywords(["Numerical model.", "Classification..", "U.S.", "1983"]) == [
        "Numerical model", "Classification", "U.S."]


def test_harmonize_corpus_one_spelling_and_no_repeats():
    a = {"creator": [{"creatorName": "A", "affiliation": [{"affiliationName": "IRCCS Istituto Auxologico Italiano"}]}],
         "subject": [{"subjectValue": "Deep Learning"}]}
    b = {"creator": [{"creatorName": "B", "affiliation": [{"affiliationName": "IRCCS Istituto Auxologico Italiano"}]}],
         "subject": [{"subjectValue": "deep learning"}, {"subjectValue": "Deep-Learning"}]}
    c = {"creator": [{"creatorName": "C", "affiliation": [{"affiliationName": "IRCCS ISTITUTO AUXOLOGICO ITALIANO"}]}]}
    changed = harmonize_corpus([a, b, c])
    assert changed == 3
    assert c["creator"][0]["affiliation"][0]["affiliationName"] == "IRCCS Istituto Auxologico Italiano"
    assert b["subject"] == [{"subjectValue": "Deep Learning"}]


def test_orcid_url():
    assert orcid_url("https://orcid.org/0000-0002-1825-0097") == "https://orcid.org/0000-0002-1825-0097"
    assert orcid_url("nope") is None and orcid_url(None) is None
