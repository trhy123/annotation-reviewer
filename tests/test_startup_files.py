"""Portable settings and JSON must tolerate a damaged neighbouring file."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PySide6.QtCore import QSettings

from inference import inference_config as cfg

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def folders(tmp_path, monkeypatch):
    current, old = (tmp_path / name for name in ("presets_inference", "presets_detection"))
    current.mkdir()
    old.mkdir()
    monkeypatch.setattr(cfg, "presets_directory", lambda: current)
    monkeypatch.setattr(cfg, "application_data_root", lambda: tmp_path)
    return current, old


def valid(name):
    return json.dumps({"preset": name, "modules": {"species_rules": False}, "parameters": {}})


def test_portable_files_and_legacy_directory(folders, caplog):
    current, old = folders
    for folder in folders:
        (folder / "._General.json").write_bytes(b"\x00\x05\x16\x07\xff")
        (folder / ".DS_Store").write_bytes(b"\xfe")
        (folder / "subdir.json").mkdir()
    (current / "new.json").write_text(valid("New"), encoding="utf-8-sig")
    (current / "old.json").write_bytes(b"\xfe")
    (old / "old.json").write_text(valid("Old"), encoding="utf-8")
    (old / "new.json").write_text(valid("Shadow"), encoding="utf-8")
    assert [e[0] for e in cfg.list_presets()] == ["New", "Old"]
    assert cfg.load_config("Old")["modules"]["species_rules"] is False
    assert str(current / "old.json") in caplog.text and "UnicodeDecodeError" in caplog.text
    assert "._General" not in caplog.text and "subdir.json" not in caplog.text


@pytest.mark.parametrize("bad", [b"\xff", b"{", b"[]", b"{}", b'{"preset":"Bad"}',
    b'{"preset":"Bad","modules":[]}', b'{"preset":2,"parameters":{}}',
    b'{"preset":"Bad","aliases":5,"modules":{}}',
    b'{"preset":"Bad","parameters":{"STATIC_RELINK_SIZE_RATIO":0}}',
    b'{"preset":"Bad","modules":{"species_rules":1}}',
    b'{"preset":"Bad","parameters":{"MAIN_DET_CONF_THRESHOLD":5}}',
    b'{"preset":"Bad","pipeline":null,"parameters":{}}'])
def test_corrupt_preset_is_local(folders, bad, caplog):
    current, _ = folders
    broken = current / "General.json"
    broken.write_bytes(bad)
    assert cfg.default_preset() == "General"
    assert cfg.load_config()["confidence_policy"] == "dual_stream_v1"
    (current / "usable.json").write_text(valid("Usable"), encoding="utf-8")
    assert cfg.load_config()["preset"] == "Usable"
    assert broken.read_bytes() == bad and str(broken) in caplog.text


def test_inaccessible_or_disappearing_presets(folders, caplog):
    for error in (PermissionError, FileNotFoundError):
        path = folders[0] / (error.__name__ + ".json")
        with patch.object(cfg, "_preset_files", return_value=[path]), \
             patch.object(Path, "read_text", side_effect=error("simulated")):
            assert cfg.load_config()["preset"] == "General"
        assert str(path) in caplog.text and error.__name__ in caplog.text


def test_official_json_and_fallback():
    for folder in ("presets_inference", "translations", "examples/analysis_example",
                   "examples/analysis_example/utils", "tests/fixtures"):
        for path in (ROOT / folder).glob("*.json"):
            if not path.name.startswith("._"):
                json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=lambda x: pytest.fail(f"{path}: {x}"))
    directory = ROOT / "presets_inference"
    assert cfg.SCHEMA == json.loads((directory / "postprocess_schema.json").read_text(encoding="utf-8-sig"))
    with patch.object(cfg, "presets_directory", return_value=directory), patch.object(cfg,"application_data_root",return_value=directory):
        assert {item[2] for item in cfg.list_presets()} == {p for p in directory.glob("*.json")
            if p.name != "postprocess_schema.json" and not p.name.startswith("._")}
        official = cfg.load_config("General")
    with patch.object(cfg, "_preset_files", return_value=[]):
        assert cfg.load_config() == official


def test_restore_scans_once_and_preserves_invalid_settings(folders, caplog):
    from ui.inference_controller import InferenceUIController
    current, _ = folders
    (current / "bad.json").write_bytes(b"\xff")
    ini = current.parent / "settings.ini"
    ini.write_text("[inference]\npostprocess_config=broken\n", encoding="utf-8")
    before = ini.read_bytes()
    controller = SimpleNamespace(main=SimpleNamespace(settings=QSettings(str(ini), QSettings.IniFormat)))
    with patch.object(cfg, "_preset_files", wraps=cfg._preset_files) as scan:
        InferenceUIController.restore_config(controller)
        assert scan.call_count == 1
    assert controller.config["preset"] == "General"
    assert ini.read_bytes() == before and str(ini) in caplog.text


@pytest.mark.parametrize("data", [b"\xff", b"[missing", b"", b"[classes]\nfoo=bad",
    b"[inference]\nyolo_imgsz=bad", b"[inference]\npostprocess_config=bad", None])
def test_unusable_settings_are_isolated(tmp_path, monkeypatch, caplog, data):
    from app import config
    ini = tmp_path / "settings.ini"
    if data is not None:
        ini.write_bytes(data)
    monkeypatch.setattr(config, "SETTINGS_INI_PATH", ini)
    monkeypatch.setattr(config, "_session_settings", None)
    config.prepare_session_settings()
    assert config.SETTINGS_INI_PATH != ini and str(ini) in caplog.text
    config.ensure_settings_ini()
    if data is None:
        assert not ini.exists()
    else:
        assert ini.read_bytes() == data


def test_translation_sidecars_and_broken_index(tmp_path, monkeypatch, caplog):
    from app import i18n
    folder = tmp_path / "translations"
    folder.mkdir()
    index = folder / "languages.json"
    index.write_bytes(b"\xff")
    (folder / "._zh_CN.json").write_bytes(b"\xff")
    (folder / "broken.json").write_bytes(b"\xff")
    (folder / "not_a_file.json").mkdir()
    (folder / "fr.json").write_text('[{}, {"Yes":"Oui"}]', encoding="utf-8-sig")
    monkeypatch.setattr(i18n, "bundled_binary_root", lambda: tmp_path)
    assert [x[0] for x in i18n.available_languages()] == ["en", "fr"]
    assert index.read_bytes() == b"\xff"
    assert i18n.catalogue_path("._zh_CN") is None and "._zh_CN" not in caplog.text
    assert str(index) in caplog.text and str(folder / "broken.json") in caplog.text


def test_settings_snapshot_survives_preference_failure(folders, caplog):
    current, _ = folders
    (current / "Good.json").write_text(valid("Good"), encoding="utf-8")
    (current / "Bad.json").write_text("[]", encoding="utf-8")
    from ui.inference_controller import InferenceUIController
    ini = current.parent / "settings.ini"
    ini.write_text("[inference]\npreset=Bad\n", encoding="utf-8")
    before = ini.read_bytes()
    controller = SimpleNamespace(main=SimpleNamespace(settings=QSettings(str(ini), QSettings.IniFormat),
                                inference_yolo_conf=SimpleNamespace(value=lambda: .1)))
    InferenceUIController.restore_config(controller)
    assert controller.config["preset"] == "Good"
    assert ini.read_bytes() == before
    assert "Unknown inference preset" in caplog.text
