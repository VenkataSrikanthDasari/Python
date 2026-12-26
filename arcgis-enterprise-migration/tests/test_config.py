from pathlib import Path

import pytest

from migration.config import ConfigError, Config, DEFAULTS, deep_merge, expand_env, load_config, validate_config

ROOT = Path(__file__).resolve().parents[1]


def test_example_config_loads_and_validates():
    cfg = load_config(str(ROOT / "config" / "config.example.yaml"))
    assert validate_config(cfg, ["inventory", "convert", "repath", "validate", "publish", "verify"]) == []
    assert cfg.folder_converted.as_posix().endswith("migration_work/converted")
    assert cfg.folder_repath_input == cfg.folder_converted
    assert cfg.get("repath.rules")[0]["target_workspace"].endswith(".sde")


def test_expand_env(monkeypatch):
    monkeypatch.setenv("MIG_SERVER", "gis01")
    missing = []
    out = expand_env({"a": "https://${MIG_SERVER}/portal", "b": ["${NOPE:-x}", "${MISSING_VAR}"]}, missing)
    assert out["a"] == "https://gis01/portal"
    assert out["b"][0] == "x"
    assert missing == ["MISSING_VAR"]


def test_missing_env_is_an_error(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("project:\n  work_folder: ${SURELY_NOT_SET_12345}\n")
    with pytest.raises(ConfigError):
        load_config(str(p))


def test_deep_merge_keeps_defaults():
    merged = deep_merge(DEFAULTS, {"publish": {"share": {"everyone": True}}})
    assert merged["publish"]["share"]["everyone"] is True
    assert merged["publish"]["share"]["groups"] == []
    assert DEFAULTS["publish"]["share"]["everyone"] is False  # not mutated


def test_bad_rules_are_reported(tmp_path):
    cfg = Config(deep_merge(DEFAULTS, {"repath": {"rules": [
        {"match": {}, "target_workspace": "x.sde"},
        {"match": {"server": "x"}, "target_workspace": "a", "replace_path_prefix": {"from": "a", "to": "b"}},
    ]}}), tmp_path)
    errors = validate_config(cfg, ["repath"])
    assert any("rules[0]" in e and "match" in e for e in errors)
    assert any("rules[1]" in e and "unknown key" in e for e in errors)
    assert any("rules[1]" in e and "exactly one" in e for e in errors)


def test_publish_needs_server_for_map_image(tmp_path):
    cfg = Config(deep_merge(DEFAULTS, {}), tmp_path)
    errors = validate_config(cfg, ["publish"])
    assert any("federated_server_url" in e for e in errors)


def test_json_config(tmp_path):
    p = tmp_path / "c.json"
    p.write_text('{"project": {"work_folder": "work"}, "source": {"folders": ["src"]}}')
    cfg = load_config(str(p))
    assert cfg.work_folder == tmp_path / "work"
    assert cfg.source_folders == [tmp_path / "src"]


def test_json_example_matches_yaml_example():
    y = load_config(str(ROOT / "config" / "config.example.yaml"))
    j = load_config(str(ROOT / "config" / "config.example.json"))
    assert y.data == j.data
