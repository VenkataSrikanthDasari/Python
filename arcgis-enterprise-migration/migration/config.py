"""Configuration loading and validation.

The config file is YAML (preferred) or JSON. Strings may reference
environment variables as ``${NAME}`` or ``${NAME:-default}``. No secrets
belong in the config file: portal credentials come from environment
variables (see README) or from the portal ArcGIS Pro is signed in to.
"""
from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import STEPS


class ConfigError(ValueError):
    """Raised when the config file is missing, unreadable or invalid."""


# Every key the toolkit reads, with its default. Anything the user sets is
# merged over this, so a minimal config only needs the values that differ.
DEFAULTS: Dict[str, Any] = {
    "project": {
        "name": "arcgis-enterprise-migration",
        # All outputs (converted/repathed projects, logs, state, reports)
        # live under this folder.
        "work_folder": "./migration_work",
    },
    "source": {
        "folders": [],
        "include": ["*.mxd", "*.mapx", "*.aprx"],
        # Pro backups and Office-style lock files are never migrated.
        "exclude": ["*/.backups/*", "*/~*"],
        "recursive": True,
    },
    "inventory": {
        "output_folder": "",  # default: <work_folder>/inventory
    },
    "convert": {
        # A blank .aprx used as the container for imported MXD/MAPX files.
        # Required whenever the source holds .mxd or .mapx files.
        "template_aprx": "",
        "include_layout": True,
        "output_folder": "",  # default: <work_folder>/converted
        # Existing .aprx files are copied (saveACopy) so later steps never
        # touch the originals.
        "copy_existing_aprx": True,
        # Remove maps/layouts that came from the template, keeping only
        # what was imported.
        "remove_template_items": True,
    },
    "repath": {
        "input_folder": "",   # default: convert.output_folder
        "output_folder": "",  # default: <work_folder>/repathed
        "rules": [],
        "dataset_renames": {},
        "sql_replacements": [],
        # When a target dataset is not found by its full name, accept a
        # unique match on the unqualified name (the part after the last dot).
        "match_unqualified_names": True,
        # validate=True asks arcpy to refuse a new source that does not open.
        "validate_new_source": True,
        # Treat layers that no rule matches as errors instead of warnings.
        "fail_on_unmatched": False,
    },
    "validate": {
        "input_folder": "",  # default: repath.output_folder
        # Extra substrings that must no longer appear in any data source,
        # on top of the ones taken from the repath rules.
        "old_source_patterns": [],
    },
    "publish": {
        "input_folder": "",   # default: repath.output_folder
        "staging_folder": "",  # default: <work_folder>/publish
        "portal_url": "",     # blank: the portal ArcGIS Pro is signed in to
        "federated_server_url": "",
        "portal_folder": "",
        "server_folder": "",
        "overwrite_existing": False,
        "copy_data_to_server": False,
        "default_service_type": "MAP_IMAGE",
        "feature_capabilities": "Query",
        # Publish one service per map of every validated project.
        "auto_services": True,
        # Skip projects whose validation found broken or old sources.
        "skip_invalid_projects": True,
        "services": [],
        "metadata": {
            "summary": "",
            "tags": "",
            "description": "",
            "credits": "",
            "use_limitations": "",
        },
        "share": {
            "everyone": False,
            "organization": False,
            "groups": [],
        },
    },
    "verify": {
        "timeout_seconds": 30,
        "verify_ssl": True,
    },
    "report": {
        "html": True,
    },
}

SERVICE_TYPES = ("MAP_IMAGE", "MAP_IMAGE_WITH_FEATURE", "HOSTED_FEATURE")
RULE_ACTIONS = ("target_workspace", "replace_path_prefix", "set_connection_info")

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Return a new dict with ``override`` merged recursively over ``base``."""
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def expand_env(value: Any, missing: Optional[List[str]] = None) -> Any:
    """Expand ``${VAR}`` and ``${VAR:-default}`` in every string, recursively.

    Names that are not set and have no default are collected in ``missing``.
    """
    if missing is None:
        missing = []
    if isinstance(value, str):
        def _sub(match: "re.Match[str]") -> str:
            name, default = match.group(1), match.group(2)
            if name in os.environ:
                return os.environ[name]
            if default is not None:
                return default
            missing.append(name)
            return match.group(0)
        return _ENV_PATTERN.sub(_sub, value)
    if isinstance(value, list):
        return [expand_env(v, missing) for v in value]
    if isinstance(value, dict):
        return {k: expand_env(v, missing) for k, v in value.items()}
    return value


def _read_file(path: Path) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in (".yaml", ".yml"):
        try:
            import yaml  # PyYAML ships with most ArcGIS Pro environments
        except ImportError as exc:  # pragma: no cover - depends on the env
            raise ConfigError(
                "PyYAML is not installed in this Python environment. Install it "
                "(see README) or use a JSON config with the same keys."
            ) from exc
        data = yaml.safe_load(text) or {}
    elif suffix == ".json":
        data = json.loads(text)
    else:
        raise ConfigError(f"Config must be .yaml, .yml or .json: {path}")
    if not isinstance(data, dict):
        raise ConfigError(f"Config root must be a mapping: {path}")
    return data


class Config:
    """Loaded configuration with resolved folders.

    Use ``cfg.get("repath.rules")`` for dotted access, or the ``folder_*``
    properties for output locations.
    """

    def __init__(self, data: Dict[str, Any], base_dir: Path, path: Optional[Path] = None):
        self.data = data
        self.base_dir = base_dir
        self.path = path

    # -- generic access -------------------------------------------------
    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def resolve_path(self, value: str) -> Path:
        """Resolve a path relative to the config file's folder."""
        p = Path(os.path.expanduser(str(value)))
        if not p.is_absolute():
            p = (self.base_dir / p)
        return p

    # -- folders ----------------------------------------------------------
    @property
    def work_folder(self) -> Path:
        return self.resolve_path(self.get("project.work_folder"))

    def _folder(self, dotted: str, fallback: Path) -> Path:
        value = self.get(dotted)
        return self.resolve_path(value) if value else fallback

    @property
    def folder_inventory(self) -> Path:
        return self._folder("inventory.output_folder", self.work_folder / "inventory")

    @property
    def folder_converted(self) -> Path:
        return self._folder("convert.output_folder", self.work_folder / "converted")

    @property
    def folder_repath_input(self) -> Path:
        return self._folder("repath.input_folder", self.folder_converted)

    @property
    def folder_repathed(self) -> Path:
        return self._folder("repath.output_folder", self.work_folder / "repathed")

    @property
    def folder_validate_input(self) -> Path:
        return self._folder("validate.input_folder", self.folder_repathed)

    @property
    def folder_publish_input(self) -> Path:
        return self._folder("publish.input_folder", self.folder_repathed)

    @property
    def folder_staging(self) -> Path:
        return self._folder("publish.staging_folder", self.work_folder / "publish")

    @property
    def folder_logs(self) -> Path:
        return self.work_folder / "logs"

    @property
    def folder_state(self) -> Path:
        return self.work_folder / "state"

    @property
    def folder_reports(self) -> Path:
        return self.work_folder / "reports"

    @property
    def source_folders(self) -> List[Path]:
        return [self.resolve_path(f) for f in (self.get("source.folders") or [])]

    @property
    def template_aprx(self) -> Optional[Path]:
        value = self.get("convert.template_aprx")
        return self.resolve_path(value) if value else None


def validate_config(cfg: Config, steps: List[str]) -> List[str]:
    """Return a list of problems that would stop the requested steps."""
    errors: List[str] = []
    unknown = [s for s in steps if s not in STEPS]
    if unknown:
        errors.append(f"Unknown step(s): {', '.join(unknown)}. Valid: {', '.join(STEPS)}")

    if {"inventory", "convert"} & set(steps):
        if not cfg.get("source.folders"):
            errors.append("source.folders is empty: list at least one folder to scan.")
        includes = [p.lower() for p in cfg.get("source.include") or []]
        needs_template = any(p.endswith((".mxd", ".mapx")) for p in includes)
        if "convert" in steps and needs_template and not cfg.get("convert.template_aprx"):
            errors.append(
                "convert.template_aprx is required to import .mxd/.mapx files "
                "(a blank project saved from ArcGIS Pro)."
            )

    if "repath" in steps:
        rules = cfg.get("repath.rules") or []
        if not isinstance(rules, list) or not rules:
            errors.append("repath.rules is empty: add at least one rule (see config.example.yaml).")
        else:
            for i, rule in enumerate(rules):
                errors.extend(_check_rule(rule, i))
        renames = cfg.get("repath.dataset_renames") or {}
        if not isinstance(renames, dict):
            errors.append("repath.dataset_renames must be a mapping of old name -> new name.")
        for i, rep in enumerate(cfg.get("repath.sql_replacements") or []):
            if not isinstance(rep, dict) or "from" not in rep or "to" not in rep:
                errors.append(f"repath.sql_replacements[{i}] needs 'from' and 'to'.")

    if "publish" in steps:
        default_type = str(cfg.get("publish.default_service_type", "")).upper()
        types = {default_type}
        services = cfg.get("publish.services") or []
        for i, svc in enumerate(services):
            if not isinstance(svc, dict):
                errors.append(f"publish.services[{i}] must be a mapping.")
                continue
            for key in ("aprx", "map"):
                if not svc.get(key):
                    errors.append(f"publish.services[{i}] is missing '{key}'.")
            types.add(str(svc.get("service_type", default_type)).upper())
        bad = sorted(t for t in types if t not in SERVICE_TYPES)
        if bad:
            errors.append(f"Unknown service type(s): {', '.join(bad)}. Valid: {', '.join(SERVICE_TYPES)}")
        if types & {"MAP_IMAGE", "MAP_IMAGE_WITH_FEATURE"} and not cfg.get("publish.federated_server_url"):
            errors.append("publish.federated_server_url is required for MAP_IMAGE services.")
        if not services and not cfg.get("publish.auto_services"):
            errors.append("publish.services is empty and publish.auto_services is off: nothing to publish.")

    return errors


def _check_rule(rule: Any, index: int) -> List[str]:
    where = f"repath.rules[{index}]"
    if not isinstance(rule, dict):
        return [f"{where} must be a mapping."]
    errors = []
    match = rule.get("match")
    if not isinstance(match, dict) or not match:
        errors.append(f"{where} needs a non-empty 'match' mapping.")
    else:
        allowed = {"workspace_factory", "connection_info", "path_prefix", "dataset_regex"}
        extra = set(match) - allowed
        if extra:
            errors.append(f"{where}.match has unknown key(s): {', '.join(sorted(extra))}")
    actions = [a for a in RULE_ACTIONS if rule.get(a)]
    if len(actions) != 1:
        errors.append(f"{where} needs exactly one of: {', '.join(RULE_ACTIONS)}.")
    prefix = rule.get("replace_path_prefix")
    if prefix is not None and (not isinstance(prefix, dict) or "from" not in prefix or "to" not in prefix):
        errors.append(f"{where}.replace_path_prefix needs 'from' and 'to'.")
    owner = rule.get("dataset_owner")
    if owner is not None and (not isinstance(owner, dict) or "from" not in owner or "to" not in owner):
        errors.append(f"{where}.dataset_owner needs 'from' and 'to'.")
    return errors


def load_config(path: str) -> Config:
    """Load, merge with defaults and expand environment variables."""
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise ConfigError(f"Config file not found: {cfg_path}")
    raw = _read_file(cfg_path)
    missing: List[str] = []
    expanded = expand_env(raw, missing)
    if missing:
        names = ", ".join(sorted(set(missing)))
        raise ConfigError(f"Environment variable(s) used in the config are not set: {names}")
    merged = deep_merge(DEFAULTS, expanded)
    return Config(merged, cfg_path.resolve().parent, cfg_path.resolve())
