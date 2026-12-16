"""Licenses, creators and keywords in the dataset metadata (shared fairly policy)."""

from envision.metadata_clean import (
    addf_rights,
    canonical_license,
    clean_creators,
    clean_keywords,
    harmonize_corpus,
    orcid_url,
    rights_list,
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
    # InvenioRDM: an id fairly does not know, the title says what it is
    assert canonical_license([{"id": "x-custom", "title": {"en": "Creative Commons Attribution 3.0"}}]) == "CC-BY-3.0"
    # Figshare: the name is vague, the URL is the license
    assert canonical_license({"name": "CC license", "url": "https://creativecommons.org/licenses/by-nc/4.0/"}) == "CC-BY-NC-4.0"
    assert canonical_license([{"rights": "Creative Commons Attribution 3.0 Germany",
                               "rightsUri": "https://creativecommons.org/licenses/by/3.0/de/"}]) == "CC-BY-3.0"
    assert canonical_license("https://spdx.org/licenses/CC0-1.0.html") == "CC0-1.0"   # Dryad
    assert canonical_license("mit-license") == "MIT"
    assert canonical_license("King's Data Access Agreement") == "King's Data Access Agreement"
    assert canonical_license("No license available") is None
    assert canonical_license(None, "", {}) is None


def test_addf_rights_shape():
    assert addf_rights("cc-by-4.0") == [CC_BY]
    # the deposit's own license URL is kept with its license
    legal = addf_rights({"name": "CC BY 4.0", "url": "https://creativecommons.org/licenses/by/4.0/legalcode"})
    assert legal == [dict(CC_BY, rightsURI="https://creativecommons.org/licenses/by/4.0/legalcode")]
    # a custom license keeps its name; its URL stays with it, not as a second license
    custom = addf_rights({"name": "King's Data Access Agreement", "url": "https://www.kcl.ac.uk/data-access"})
    assert custom == [{"rightsName": "King's Data Access Agreement", "rightsURI": "https://www.kcl.ac.uk/data-access"}]
    assert addf_rights("No license available") == []
    assert addf_rights(None) == []
    assert addf_rights("King's Data Access Agreement") == [{"rightsName": "King's Data Access Agreement"}]
    other = addf_rights("other-open")
    assert other == [{"rightsName": "Other (Open)"}]


def test_clean_creators_drops_junk_and_merges_one_person():
    out = clean_creators([
        {"creatorName": "Milani, Paolo", "affiliation": [{"affiliationName": "Centro Cardiologico Monzino"}]},
        {"creatorName": "MILANI PAOLO", "affiliation": [{"affiliationName": "University of Milan"}]},
        {"creatorName": "Unknown"},
        {"creatorName": "Jane Doe - University of Bologna"},
        {"creatorName": "  Smith,   John* ", "orcid": "0000-0002-1825-0097"},
    ])
    assert [c["creatorName"] for c in out] == ["Milani, Paolo", "Jane Doe", "Smith, John"]
    assert [a["affiliationName"] for a in out[0]["affiliation"]] == [
        "Centro Cardiologico Monzino", "University of Milan"]
    assert out[1]["affiliation"] == [{"affiliationName": "University of Bologna"}]
    assert out[2]["nameIdentifier"][0]["nameIdentifierValue"] == "https://orcid.org/0000-0002-1825-0097"


def test_clean_creators_keeps_an_initial_as_its_own_creator():
    # "Zhang, J." may be a second Zhang: an initial is not enough to merge
    out = clean_creators([{"creatorName": "Zhang, Jiong"}, {"creatorName": "Zhang, J."}])
    assert [c["creatorName"] for c in out] == ["Zhang, Jiong", "Zhang, J."]


def test_clean_creators_orcid_decides():
    one = "0000-0002-1825-0097"
    other = "0000-0001-5109-3700"
    same = clean_creators([{"creatorName": "Milani, Paolo", "orcid": one},
                           {"creatorName": "Milani, P.", "orcid": one}])
    assert len(same) == 1
    two = clean_creators([{"creatorName": "Milani, Paolo", "orcid": one},
                          {"creatorName": "Paolo Milani", "orcid": other}])
    assert len(two) == 2


def test_clean_creators_merges_identifiers():
    scopus = {"nameIdentifierValue": "https://www.scopus.com/authid/detail.uri?authorId=1",
              "nameIdentifierScheme": "Scopus"}
    out = clean_creators([
        {"creatorName": "Milani, Paolo", "nameIdentifier": [scopus]},
        {"creatorName": "Paolo Milani", "orcid": "0000-0002-1825-0097"},
    ])
    assert len(out) == 1
    assert [i["nameIdentifierScheme"] for i in out[0]["nameIdentifier"]] == ["Scopus", "ORCID"]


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


def test_rights_list_keeps_every_license():
    out = rights_list([{"rights": "CC BY 4.0"}, {"rights": "MIT", "rightsUri": "https://opensource.org/licenses/MIT"}])
    assert [e["rightsIdentifier"] for e in out] == ["CC-BY-4.0", "MIT"]


def test_orcid_url():
    assert orcid_url("https://orcid.org/0000-0002-1825-0097") == "https://orcid.org/0000-0002-1825-0097"
    assert orcid_url("0000-0002-1694-233X") == "https://orcid.org/0000-0002-1694-233X"
    assert orcid_url("0000-0002-1825-0098") is None          # wrong check digit
    assert orcid_url("nope") is None and orcid_url(None) is None
