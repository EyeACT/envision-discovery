import pytest 

@pytest.fixture(scope="module")
def version_from_record():
    pytest.importorskip("cuid2")
    pytest.importorskip("markdownify")

    from add_dataset_records import _version_from_record
    return _version_from_record 



def test_returns_empty_string_for_non_figshare_doi(version_from_record):
    record = {
        "doi": "10.5281/zenodo.10035093",
        "externalUrl": "https://zenodo.org/records/10035093"
    }

    assert version_from_record(record, record["doi"]) == None


def test_returns_empty_version_from_latest_figshare_doi(version_from_record):
    record = {
        "doi": "10.6084/m9.figshare.31385596",
        "externalUrl": "https://figshare.com/articles/dataset/Tunisian_OCT_Dataset_for_Multi-Disease_Retinal_ClassificationTunisian_OCT_Dataset_for_Multi-Disease_Retinal_Classification/31385596"
    }

    assert version_from_record(record, record["doi"]) == None


def test_returns_version_for_figshare_doi(version_from_record):
    record = {
        "doi": "10.6084/m9.figshare.31385596.v3",
        "externalUrl": "https://figshare.com/articles/dataset/Tunisian_OCT_Dataset_for_Multi-Disease_Retinal_ClassificationTunisian_OCT_Dataset_for_Multi-Disease_Retinal_Classification/31385596/3"
    }

    assert version_from_record(record, record["doi"]) == "3"



def test_returns_version_for_custom_figshare_doi(version_from_record):
    record = {
        "doi": "10.1364/BOE.7.001783.v007",
        "externalUrl": "https://opticapublishing.figshare.com/articles/media/Visualization_7_Multi-modal_adaptive_optics_system_including_fundus_photography_and_optical_coherence_tomography_for_the_clinical_setting/4915187",
    }

    assert version_from_record(record, record["doi"]) == "007"


def test_returns_provided_version_for_figshare_when_exists(version_from_record):
    record = {
        "doi": "10.1364/BOE.7.001783.v007",
        "externalUrl": "https://opticapublishing.figshare.com/articles/media/Visualization_7_Multi-modal_adaptive_optics_system_including_fundus_photography_and_optical_coherence_tomography_for_the_clinical_setting/4915187",
        "version": "1"
    }


    assert version_from_record(record, record["doi"]) == "1"

def test_ignores_version_suffix_on_non_figshare_doi(version_from_record):
    record = {
        "doi": "10.5061/dryad.abc123.v2",
        "url": "https://datadryad.org/stash/dataset/doi:10.5061/dryad.abc123.v2",
    }

    assert version_from_record(record, record["doi"], "dryad") is None


def test_uses_version_suffix_when_source_is_figshare(version_from_record):
    record = {"doi": "10.1364/BOE.7.001783.v007", "url": "https://doi.org/10.1364/BOE.7.001783.v007"}

    assert version_from_record(record, record["doi"], "figshare") == "007"


def test_from_doi_suffix_needs_figshare():
    from envision.utils import from_doi

    assert from_doi("10.6084/m9.figshare.31385596.v3") == "3"
    assert from_doi("https://doi.org/10.6084/m9.figshare.31385596.v3") == "3"
    assert from_doi("10.5061/dryad.abc123.v2") is None
    assert from_doi("10.1364/BOE.7.001783.v007") is None
    assert from_doi("10.1364/BOE.7.001783.v007", figshare=True) == "007"
