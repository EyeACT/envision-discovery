"""The optional image classifier step: merge into the result files and the
portal modality payload. The scanner itself is not run here."""

import json

import pytest

from envision import image_classifier as ic


def _scan_row(rid, status="ok", present="", detail=None, n_files=10, n_classified=10):
    return {"record_id": rid, "status": status, "present_eye_classes": present,
            "_class_detail": detail or {}, "n_image_files": n_files, "n_classified": n_classified}


def _results(tmp_path, source, rows):
    (tmp_path / f"{source}_all_results.json").write_text(json.dumps(rows), encoding="utf-8")
    (tmp_path / f"{source}_eye_imaging.json").write_text(
        json.dumps([r for r in rows if r["label"] == "EYE_IMAGING"]), encoding="utf-8")


def _rows(n_text_eye=(), ids=("1", "2", "3", "4")):
    return [{"source": "zenodo", "source_id": i, "label": "EYE_IMAGING" if i in n_text_eye else "NEGATIVE",
             "prob_eye_imaging": 0.9 if i in n_text_eye else 0.1, "size_mb": 1} for i in ids]


def _scan(tmp_path):
    return {
        "1": _scan_row("1", "ok", "OCT", {"OCT": {"count": 8, "est_files": 8}}),
        "2": _scan_row("2", "no_eye_images"),
        "3": _scan_row("3", "ok", "CFP, FAF", {"CFP": {"count": 40, "est_files": 900},
                                                "FAF": {"count": 5, "est_files": 110}},
                       n_files=1000, n_classified=300),
    }


def _load(tmp_path, name):
    return json.loads((tmp_path / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("nominate,expected", [
    ("either", {"1", "2", "3"}),     # text says 2, image says 1 and 3
    ("image", {"1", "3"}),
    ("text", {"2"}),
])
def test_merge_nominate(tmp_path, nominate, expected):
    _results(tmp_path, "zenodo", _rows(n_text_eye=("2",)))
    ic.merge("zenodo", tmp_path, _scan(tmp_path), nominate)
    eye = {r["source_id"] for r in _load(tmp_path, "zenodo_eye_imaging.json")}
    assert eye == expected
    rows = {r["source_id"]: r for r in _load(tmp_path, "zenodo_all_results.json")}
    assert rows["2"]["text_label"] == "EYE_IMAGING"
    assert rows["1"]["image_label"] == "EYE_IMAGING" and rows["2"]["image_label"] == "NEGATIVE"
    # record 4 was not scanned: no image fields, text label kept
    assert "image_status" not in rows["4"] and rows["4"]["label"] == "NEGATIVE"


def test_merge_is_repeatable(tmp_path):
    _results(tmp_path, "zenodo", _rows(n_text_eye=("2",)))
    ic.merge("zenodo", tmp_path, _scan(tmp_path), "image")
    ic.merge("zenodo", tmp_path, _scan(tmp_path), "text")
    rows = {r["source_id"]: r for r in _load(tmp_path, "zenodo_all_results.json")}
    # the text label survives a first merge that overwrote "label"
    assert rows["2"]["label"] == "EYE_IMAGING" and rows["1"]["label"] == "NEGATIVE"


def test_modalities_exact_when_all_classified(tmp_path):
    m = ic.modalities_of(_scan(tmp_path)["1"])
    assert m == [{"modality": "oct", "label": "Optical Coherence Tomography (OCT)", "fileCount": 8,
                  "fileCountComplete": True, "fileExtensions": [], "detectionMethod": "image-classifier"}]


def test_modalities_estimated_when_sampled(tmp_path):
    m = {x["modality"]: x for x in ic.modalities_of(_scan(tmp_path)["3"])}
    assert m["color_fundus_photography"]["fileCount"] == 900
    assert m["fundus_autofluorescence"]["fileCount"] == 110
    assert not m["color_fundus_photography"]["fileCountComplete"]


def test_modalities_only_present_classes():
    row = _scan_row("9", "ok", "OCT", {"OCT": {"count": 50, "est_files": 50}, "IR": {"count": 1, "est_files": 1}},
                    n_files=51, n_classified=51)
    assert [m["modality"] for m in ic.modalities_of(row)] == ["oct"]


def test_no_modalities_without_eye_images():
    assert ic.modalities_of(_scan_row("9", "no_eye_images")) == []
    assert ic.modalities_of(_scan_row("9", "skipped_size", "OCT", {"OCT": {"count": 3}})) == []


def test_partial_download_is_not_complete():
    row = _scan_row("9", "ok_partial_download", "OCT", {"OCT": {"count": 5, "est_files": 5}}, 5, 5)
    assert ic.modalities_of(row)[0]["fileCountComplete"] is False


def test_figshare_ids_are_prefixed(tmp_path):
    rows = [{"source": "figshare", "source_id": "123", "label": "NEGATIVE", "prob_eye_imaging": 0.1}]
    _results(tmp_path, "figshare", rows)
    ic.merge("figshare", tmp_path, {"figshare-123": _scan_row("figshare-123", "ok", "CFP",
                                                              {"CFP": {"count": 1, "est_files": 1}}, 1, 1)})
    assert _load(tmp_path, "figshare_eye_imaging.json")[0]["source_id"] == "123"


def test_load_scan_keeps_last_finished_row(tmp_path):
    p = tmp_path / "survey_results.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in [
        {"record_id": "1", "status": "started"},
        {"record_id": "1", "status": "error"},
        {"record_id": "1", "status": "started"},
        {"record_id": "1", "status": "ok"},
        {"record_id": "2", "status": "started"},
    ]) + "\nnot json\n", encoding="utf-8")
    rows = ic.load_scan(p)
    assert rows["1"]["status"] == "ok" and "2" not in rows


def test_run_scan_needs_model_and_sidecar(tmp_path):
    m = tmp_path / "m.onnx"
    m.write_bytes(b"x")
    with pytest.raises(FileNotFoundError):
        ic.run_scan("zenodo", tmp_path, m)
    with pytest.raises(ValueError):
        ic.run_scan("osf", tmp_path, m)


def test_other_sources_are_left_alone(tmp_path):
    assert ic.run("osf", tmp_path, tmp_path / "m.onnx") is None


def test_portal_payload_sends_modalities_only_when_found(tmp_path, monkeypatch):
    pytest.importorskip("cuid2")
    pytest.importorskip("markdownify")
    import add_dataset_records as adr

    mods = [{"modality": "oct", "label": "OCT", "fileCount": 3, "fileCountComplete": True,
             "fileExtensions": [], "detectionMethod": "image-classifier"}]
    base = {"title": "t", "datasetId": "d", "canonicalId": "c", "created": "1", "data": {}, "doi": "",
            "publishedMetadata": {}, "PublishedDatasetRegistrationDetails": {}}
    path = tmp_path / "datasetRecord.json"
    path.write_text(json.dumps([{**base, "modalities": mods}, {**base, "modalities": None},
                                {**base, "modalities": []}]), encoding="utf-8")
    monkeypatch.setattr(adr, "DATASET_RECORDS_OUTPUT_FILE", str(path))
    monkeypatch.setattr(adr, "SITES", {"staging": "https://example.invalid"})
    sent = []

    class Ok:
        def raise_for_status(self):
            pass

    monkeypatch.setattr(adr.requests, "post", lambda url, headers, json, timeout: sent.append(json) or Ok())
    adr.add_dataset_records_to_database()
    assert sent[0]["modalities"] == mods
    assert "modalities" not in sent[1] and "modalities" not in sent[2]
