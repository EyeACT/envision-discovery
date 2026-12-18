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


def test_unfinished_scan_keeps_text_label(tmp_path):
    rows = _rows(n_text_eye=("1", "2"), ids=("1", "2"))
    _results(tmp_path, "zenodo", rows)
    scan = {"1": _scan_row("1", "error"), "2": _scan_row("2", "skipped_size")}
    ic.merge("zenodo", tmp_path, scan, "image")
    out = {r["source_id"]: r for r in _load(tmp_path, "zenodo_all_results.json")}
    assert out["1"]["label"] == "EYE_IMAGING" and out["2"]["label"] == "EYE_IMAGING"
    assert out["1"]["image_label"] == "UNKNOWN" and "image_modalities" not in out["1"]


def test_finished_negative_scan_sends_empty_modalities(tmp_path):
    _results(tmp_path, "zenodo", _rows(n_text_eye=("2",)))
    ic.merge("zenodo", tmp_path, _scan(tmp_path), "either")
    out = {r["source_id"]: r for r in _load(tmp_path, "zenodo_all_results.json")}
    assert out["2"]["image_modalities"] == []      # clears an earlier scan's rows on the portal
    assert "image_modalities" not in out["4"]       # not scanned: portal keeps what it has


def test_verification_status_follows_the_scan(tmp_path):
    rows = _rows(n_text_eye=("2", "4", "5", "6"), ids=("1", "2", "4", "5", "6"))
    _results(tmp_path, "zenodo", rows)
    scan = {**_scan(tmp_path), "5": _scan_row("5", "skipped_size"), "6": _scan_row("6", "error")}
    ic.merge("zenodo", tmp_path, scan, "either")
    out = {r["source_id"]: r for r in _load(tmp_path, "zenodo_all_results.json")}
    assert ic.verification_of(out["1"], "zenodo") == ("confirmed", "ok")
    assert ic.verification_of(out["2"], "zenodo") == ("no_eye_images", "no_eye_images")
    assert ic.verification_of(out["5"], "zenodo") == ("not_verifiable", "skipped_size")
    assert ic.verification_of(out["6"], "zenodo") == ("pending", "error")   # tried again next run
    assert ic.verification_of(out["4"], "zenodo") is None                   # not scanned: portal keeps its value
    # text-only run (no image fields): nothing is sent for Zenodo or Figshare
    assert ic.verification_of({"label": "EYE_IMAGING"}, "figshare") is None
    assert ic.verification_of({"label": "EYE_IMAGING"}, "osf") == ("not_checked", None)


def test_image_positive_list_survives_the_image_step(tmp_path):
    rows = _rows(ids=("2",))
    rows[0].update(label="EYE_IMAGING", text_label="NEGATIVE", image_positive_list=True)
    _results(tmp_path, "zenodo", rows)
    ic.merge("zenodo", tmp_path, {"2": _scan_row("2", "no_eye_images")}, "image")
    out = _load(tmp_path, "zenodo_all_results.json")[0]
    assert out["label"] == "EYE_IMAGING" and out["label_source"] == "image_positive_list"


def test_changed_records_are_scanned_again(tmp_path):
    out = tmp_path / "scan"
    out.mkdir()
    rows = [{"source_id": "1", "file_count": 2, "size_mb": 1, "file_names": ["a.png", "b.png"]},
            {"source_id": "2", "file_count": 1, "size_mb": 1, "file_names": ["c.png"]}]
    (out / "survey_results.jsonl").write_text(
        "\n".join(json.dumps(r) for r in [{"record_id": "1", "status": "ok"}, {"record_id": "2", "status": "ok"}])
        + "\n", encoding="utf-8")
    ic.save_fingerprints(out, rows, "zenodo", {"1": {}, "2": {}})
    rows[1]["file_names"] = ["c.png", "d.png"]
    assert ic.forget_changed(out, rows, "zenodo") == ["2"]
    assert set(ic.load_scan(out / "survey_results.jsonl")) == {"1"}


def test_scan_output_is_kept_per_model(tmp_path):
    a, b = tmp_path / "a.onnx", tmp_path / "b.onnx"
    for m, sha in ((a, "aaaa" * 16), (b, "bbbb" * 16)):
        m.write_bytes(b"x")
        m.with_suffix(".json").write_text(json.dumps({"onnx_sha256": sha}), encoding="utf-8")
    assert ic.scan_dir(tmp_path, "zenodo", a) != ic.scan_dir(tmp_path, "zenodo", b)


def test_lock_refuses_a_second_run(tmp_path):
    with ic.source_lock(tmp_path):
        with pytest.raises(ic.ImageClassifierError):
            with ic.source_lock(tmp_path):
                pass
    with ic.source_lock(tmp_path):      # released
        pass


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
    assert "modalities" not in sent[1]          # no finished scan: portal keeps its rows
    assert sent[2]["modalities"] == []          # finished scan, no eye images: clears them


def test_portal_payload_sends_verification_only_when_known(tmp_path, monkeypatch):
    pytest.importorskip("cuid2")
    pytest.importorskip("markdownify")
    import add_dataset_records as adr

    base = {"title": "t", "datasetId": "d", "canonicalId": "c", "created": "1", "data": {}, "doi": "",
            "publishedMetadata": {}, "PublishedDatasetRegistrationDetails": {}}
    path = tmp_path / "datasetRecord.json"
    path.write_text(json.dumps([{**base, "verification": ["not_verifiable", "skipped_size"]},
                                {**base, "verification": None}]), encoding="utf-8")
    monkeypatch.setattr(adr, "DATASET_RECORDS_OUTPUT_FILE", str(path))
    monkeypatch.setattr(adr, "SITES", {"staging": "https://example.invalid"})
    sent = []

    class Ok:
        def raise_for_status(self):
            pass

    monkeypatch.setattr(adr.requests, "post", lambda url, headers, json, timeout: sent.append(json) or Ok())
    adr.add_dataset_records_to_database()
    assert sent[0]["verificationStatus"] == "not_verifiable"
    assert sent[0]["verificationDetail"] == "skipped_size"
    assert "verificationStatus" not in sent[1]


def test_cli_text_only_source_needs_no_model(monkeypatch):
    from envision import cli

    seen = {}
    monkeypatch.delenv("ENVISION_IMAGE_MODEL", raising=False)
    monkeypatch.setattr(cli, "_run_pipeline", lambda args: seen.setdefault("ran", args.source))
    monkeypatch.setattr("sys.argv", ["envision", "--source", "osf", "--image-classifier", "--skip-scrape"])
    cli.pipeline_cli()
    assert seen["ran"] == "osf"
    monkeypatch.setattr("sys.argv", ["envision", "--source", "zenodo", "--image-classifier", "--skip-scrape"])
    with pytest.raises(SystemExit):
        cli.pipeline_cli()


def test_download_gate_takes_image_positives():
    import inspect

    from envision import downloader

    src = inspect.getsource(downloader.run_download)
    assert 'r.get("image_label") == "EYE_IMAGING"' in src
