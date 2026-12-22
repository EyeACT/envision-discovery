import pytest 

@pytest.fixture(scope="module")
def version_from_meta():
    pytest.importorskip("cuid2")
    pytest.importorskip("markdownify")

    from add_dataset_records import _version_from_meta
    return _version_from_meta 

@pytest.fixture(scope="module")
def zenodo_version_from_meta():
    pytest.importorskip("cuid2")
    pytest.importorskip("markdownify")

    from envision.cli import _zenodo_version_from_meta
    return _zenodo_version_from_meta 


def test_returns_none_for_meta_with_none_version(version_from_meta):
    meta = {
        "source": "kaggle",
        "source_id": "yasaswigunti/odir-dataset-short",
        "doi": None,
        "url": "https://www.kaggle.com/datasets/yasaswigunti/odir-dataset-short",
        "version": None,
        "title": "ODIR Dataset short",
        "description": "",
        "keywords": [],
    }

    assert version_from_meta(meta) == None

def test_returns_none_for_meta_with_no_version_key(version_from_meta):
    meta = {
        "source": "kaggle",
        "source_id": "yasaswigunti/odir-dataset-short",
        "doi": None,
        "url": "https://www.kaggle.com/datasets/yasaswigunti/odir-dataset-short",
        "title": "ODIR Dataset short",
        "description": "",
        "keywords": [],
    }

    assert version_from_meta(meta) == None



def test_returns_version_for_meta_with_version(version_from_meta):
    meta = {
        "source": "kaggle",
        "source_id": "yasaswigunti/odir-dataset-short",
        "doi": None,
        "url": "https://www.kaggle.com/datasets/yasaswigunti/odir-dataset-short",
        "version": "4",
        "title": "ODIR Dataset short",
        "description": "",
        "keywords": [],
    }

    assert version_from_meta(meta) == "4"



def test_returns_version_for_zenodo_meta_user_supplied(zenodo_version_from_meta):
    meta = {
        "source": "zenodo",
        "source_id": "yasaswigunti/odir-dataset-short",
        "doi": None,
        "url": "https://www.kaggle.com/datasets/yasaswigunti/odir-dataset-short",
        "version": "4",
        "title": "ODIR Dataset short",
        "description": "",
        "keywords": [],
    }


    assert zenodo_version_from_meta(meta) == "4"


def test_returns_version_for_zenodo_meta_system_supplied(zenodo_version_from_meta):
    meta = {
        "source": "zenodo",
        "source_id": "yasaswigunti/odir-dataset-short",
        "doi": None,
        "url": "https://www.kaggle.com/datasets/yasaswigunti/odir-dataset-short",
        "version": None,
        "relations": {
            "version": {
                "index": 0
            }
        },
        "title": "ODIR Dataset short",
        "description": "",
        "keywords": [],
    }


    assert zenodo_version_from_meta(meta) == "0"
    
    meta = {
        "source": "zenodo",
        "source_id": "yasaswigunti/odir-dataset-short",
        "doi": None,
        "url": "https://www.kaggle.com/datasets/yasaswigunti/odir-dataset-short",
        "relations": {
            "version": {
                "index": 0
            }
        },
        "title": "ODIR Dataset short",
        "description": "",
        "keywords": [],
    }


    assert zenodo_version_from_meta(meta) == "0"
