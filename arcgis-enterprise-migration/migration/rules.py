"""Repath rules: which data sources move where, and what they become.

This module is pure Python so the matching logic can be unit tested
without ArcGIS Pro. ``migration.repath`` applies the results with arcpy.

A layer's ``connectionProperties`` is a dict such as::

    {"dataset": "GISPROD.GISADMIN.Pipeline",
     "workspace_factory": "SDE",
     "connection_info": {"server": "OLDSQL01", "instance": "sde:sqlserver:OLDSQL01",
                          "database": "GISPROD", "authentication_mode": "OSA", ...}}

For a joined layer it is nested: ``{"source": {...}, "destination": {...},
"join_type": ..., ...}`` and every leaf is handled on its own.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

ACTION_TARGET_WORKSPACE = "target_workspace"
ACTION_REPLACE_PREFIX = "replace_path_prefix"
ACTION_SET_CONNECTION_INFO = "set_connection_info"


def normalize_path(value: Any) -> str:
    """Lower-case, forward slashes, no trailing slash. For comparisons only."""
    text = str(value or "").strip().replace("\\", "/")
    while text.endswith("/") and len(text) > 1:
        text = text[:-1]
    return text.lower()


def path_has_prefix(path: Any, prefix: Any) -> bool:
    """True when ``path`` is ``prefix`` or lies inside it (folder boundary aware)."""
    p, pre = normalize_path(path), normalize_path(prefix)
    if not pre:
        return False
    return p == pre or p.startswith(pre + "/")


def replace_path_prefix(path: str, old: str, new: str) -> str:
    """Swap the ``old`` prefix of ``path`` for ``new``, keeping the remainder.

    The remainder keeps the original separators; the result uses the
    separator style of ``new``.
    """
    if not path_has_prefix(path, old):
        raise ValueError(f"{path!r} does not start with {old!r}")
    norm = str(path).replace("\\", "/")
    old_len = len(normalize_path(old))
    remainder = norm[old_len:].lstrip("/")
    if not remainder:
        return new
    sep = "\\" if "\\" in new else "/"
    return new.rstrip("\\/") + sep + remainder.replace("/", sep)


# -- connection property helpers ------------------------------------------

def is_join(cp: Any) -> bool:
    return isinstance(cp, dict) and "source" in cp and "destination" in cp


def iter_leaves(cp: Any, path: Tuple[str, ...] = ()) -> Iterator[Tuple[Tuple[str, ...], Dict[str, Any]]]:
    """Yield (location, leaf) for every plain data source in ``cp``."""
    if not isinstance(cp, dict):
        return
    if is_join(cp):
        yield from iter_leaves(cp["source"], path + ("source",))
        yield from iter_leaves(cp["destination"], path + ("destination",))
    else:
        yield path, cp


def replace_leaves(cp: Dict[str, Any], fn: Callable[[Tuple[str, ...], Dict[str, Any]], Dict[str, Any]],
                   path: Tuple[str, ...] = ()) -> Dict[str, Any]:
    """Return a copy of ``cp`` with every leaf replaced by ``fn(location, leaf)``."""
    if is_join(cp):
        result = copy.deepcopy(cp)
        result["source"] = replace_leaves(cp["source"], fn, path + ("source",))
        result["destination"] = replace_leaves(cp["destination"], fn, path + ("destination",))
        return result
    return fn(path, copy.deepcopy(cp))


def leaf_workspace(leaf: Dict[str, Any]) -> str:
    """A readable description of where a leaf's data lives."""
    info = leaf.get("connection_info") or {}
    factory = str(leaf.get("workspace_factory") or "")
    if factory.upper() == "SDE":
        parts = [str(info.get(k)) for k in ("server", "instance", "database", "version", "user") if info.get(k)]
        return "SDE:" + "|".join(parts)
    return str(info.get("database") or info.get("url") or "")


def workspace_key(leaf: Dict[str, Any]) -> Tuple[str, ...]:
    """A hashable key that groups leaves sharing one workspace."""
    info = leaf.get("connection_info") or {}
    factory = str(leaf.get("workspace_factory") or "")
    if factory.upper() == "SDE":
        return (factory.upper(),) + tuple(
            str(info.get(k) or "").lower()
            for k in ("server", "instance", "database", "version", "user", "authentication_mode")
        )
    return (factory.upper(), normalize_path(info.get("database") or info.get("url") or ""))


# -- rule matching ----------------------------------------------------------

def rule_matches(leaf: Dict[str, Any], rule: Dict[str, Any]) -> bool:
    """True when every condition in ``rule["match"]`` holds for ``leaf``.

    Conditions (all optional, combined with AND):
      workspace_factory: "SDE", "File Geodatabase", "Shape File", ...
      connection_info:   {key: value} compared case-insensitively
      path_prefix:       folder or .gdb the source lies in
      dataset_regex:     regex searched in the dataset name (case-insensitive)
    """
    match = rule.get("match") or {}
    if not match:
        return False
    info = leaf.get("connection_info") or {}

    factory = match.get("workspace_factory")
    if factory and str(leaf.get("workspace_factory") or "").lower() != str(factory).lower():
        return False

    wanted = match.get("connection_info") or {}
    for key, value in wanted.items():
        if str(info.get(key) or "").lower() != str(value).lower():
            return False

    prefix = match.get("path_prefix")
    if prefix:
        if not path_has_prefix(info.get("database") or "", prefix):
            return False

    regex = match.get("dataset_regex")
    if regex and not re.search(regex, str(leaf.get("dataset") or ""), flags=re.IGNORECASE):
        return False
    return True


def find_rule(leaf: Dict[str, Any], rules: List[Dict[str, Any]]) -> Optional[Tuple[int, Dict[str, Any]]]:
    """First matching rule (index, rule), or None. Order in the config matters."""
    for index, rule in enumerate(rules):
        if rule_matches(leaf, rule):
            return index, rule
    return None


def rule_action(rule: Dict[str, Any]) -> str:
    for action in (ACTION_TARGET_WORKSPACE, ACTION_REPLACE_PREFIX, ACTION_SET_CONNECTION_INFO):
        if rule.get(action):
            return action
    raise ValueError(f"Rule has no action: {rule.get('name') or rule}")


def rule_name(index: int, rule: Dict[str, Any]) -> str:
    return str(rule.get("name") or f"rule {index + 1}")


# -- dataset names -----------------------------------------------------------

def split_qualified(name: str) -> Tuple[str, str]:
    """Split ``DB.OWNER.Table`` into (``DB.OWNER``, ``Table``)."""
    if "." in name:
        qualifier, base = name.rsplit(".", 1)
        return qualifier, base
    return "", name


def new_dataset_name(dataset: str, rule: Dict[str, Any], renames: Dict[str, str]) -> str:
    """Apply, in order: the rule's ``dataset_owner`` swap, its
    ``dataset_prefix`` (added to unqualified names only), then the global
    ``dataset_renames`` (exact name, case-insensitive)."""
    name = str(dataset or "")
    owner = rule.get("dataset_owner")
    if owner:
        old_q = str(owner["from"]).rstrip(".")
        new_q = str(owner["to"]).rstrip(".")
        qualifier, base = split_qualified(name)
        if qualifier.lower() == old_q.lower():
            name = f"{new_q}.{base}" if new_q else base
    prefix = rule.get("dataset_prefix")
    if prefix and "." not in name:
        name = f"{prefix}{name}"
    for old, new in (renames or {}).items():
        if name.lower() == str(old).lower():
            name = str(new)
            break
    return name


def resolve_dataset(name: str, index: Dict[str, List[str]], match_unqualified: bool = True) -> Tuple[Optional[str], str]:
    """Find ``name`` in a target workspace index.

    ``index`` maps lower-case names (full and unqualified) to full paths, as
    built by ``build_name_index``. Returns (full_path or None, note).
    """
    key = name.lower()
    hits = index.get(key, [])
    if len(hits) == 1:
        return hits[0], "exact"
    if len(hits) > 1:
        return None, f"ambiguous: {len(hits)} datasets named {name}"
    if match_unqualified:
        _, base = split_qualified(name)
        hits = index.get("~" + base.lower(), [])
        if len(hits) == 1:
            return hits[0], "matched on unqualified name"
        if len(hits) > 1:
            return None, f"ambiguous: {len(hits)} datasets end in {base}"
    return None, f"not found in target: {name}"


def build_name_index(full_paths: List[str]) -> Dict[str, List[str]]:
    """Index full dataset paths by name. Unqualified names get a ``~`` key."""
    index: Dict[str, List[str]] = {}
    for full in full_paths:
        base = full.replace("\\", "/").rsplit("/", 1)[-1]
        index.setdefault(base.lower(), []).append(full)
        _, short = split_qualified(base)
        index.setdefault("~" + short.lower(), []).append(full)
    return index


# -- planning a leaf ----------------------------------------------------------

@dataclass
class LeafPlan:
    """What should happen to one data source."""

    status: str                      # "planned", "unmatched", "not_applicable", "error"
    rule_index: Optional[int] = None
    rule_name: str = ""
    action: str = ""
    old_dataset: str = ""
    new_dataset: str = ""
    old_workspace: str = ""
    # For replace_path_prefix / set_connection_info the complete new leaf is
    # known here. For target_workspace it is built later with arcpy.
    new_leaf: Optional[Dict[str, Any]] = None
    target_workspace: str = ""
    message: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)


# Sources that have no workspace to repath.
_NOT_APPLICABLE_FACTORIES = {"", "featureservice", "wmsserver", "wmtsserver", "arcgisserver", "imageserver"}


def plan_leaf(leaf: Dict[str, Any], rules: List[Dict[str, Any]], renames: Dict[str, str]) -> LeafPlan:
    """Decide what to do with one leaf. No arcpy calls."""
    old_dataset = str(leaf.get("dataset") or "")
    plan = LeafPlan(status="planned", old_dataset=old_dataset, old_workspace=leaf_workspace(leaf))
    factory = str(leaf.get("workspace_factory") or "").replace(" ", "").lower()
    if factory in _NOT_APPLICABLE_FACTORIES:
        plan.status = "not_applicable"
        plan.message = f"web or unknown source ({leaf.get('workspace_factory') or 'none'})"
        return plan

    found = find_rule(leaf, rules)
    if not found:
        plan.status = "unmatched"
        plan.message = "no rule matches this source"
        return plan
    index, rule = found
    plan.rule_index, plan.rule_name = index, rule_name(index, rule)
    plan.action = rule_action(rule)
    plan.new_dataset = new_dataset_name(old_dataset, rule, renames)

    if plan.action == ACTION_TARGET_WORKSPACE:
        plan.target_workspace = str(rule[ACTION_TARGET_WORKSPACE])
    elif plan.action == ACTION_REPLACE_PREFIX:
        spec = rule[ACTION_REPLACE_PREFIX]
        info = leaf.get("connection_info") or {}
        try:
            new_db = replace_path_prefix(str(info.get("database") or ""), str(spec["from"]), str(spec["to"]))
        except ValueError as exc:
            plan.status, plan.message = "error", str(exc)
            return plan
        new_leaf = copy.deepcopy(leaf)
        new_leaf.setdefault("connection_info", {})["database"] = new_db
        new_leaf["dataset"] = plan.new_dataset
        plan.new_leaf = new_leaf
    elif plan.action == ACTION_SET_CONNECTION_INFO:
        new_leaf = copy.deepcopy(leaf)
        new_leaf.setdefault("connection_info", {}).update(
            {str(k): v for k, v in dict(rule[ACTION_SET_CONNECTION_INFO]).items()}
        )
        if rule.get("workspace_factory"):
            new_leaf["workspace_factory"] = rule["workspace_factory"]
        new_leaf["dataset"] = plan.new_dataset
        plan.new_leaf = new_leaf
    return plan


def apply_sql_replacements(sql: str, replacements: List[Dict[str, str]]) -> str:
    """Case-insensitive literal replacements in a query layer's SQL."""
    result = sql or ""
    for rep in replacements or []:
        result = re.sub(re.escape(str(rep["from"])), lambda _m, to=str(rep["to"]): to,
                        result, flags=re.IGNORECASE)
    return result


def old_source_markers(rules: List[Dict[str, Any]], extra: List[str]) -> List[str]:
    """Substrings that should no longer appear in any repathed data source.

    Taken from each rule's path_prefix and its SDE server/instance/database
    conditions, plus the user's own ``validate.old_source_patterns``.
    """
    markers: List[str] = []
    for rule in rules or []:
        match = rule.get("match") or {}
        if match.get("path_prefix"):
            markers.append(normalize_path(match["path_prefix"]))
        info = match.get("connection_info") or {}
        for key in ("server", "instance"):
            if info.get(key):
                markers.append(str(info[key]).lower())
    markers.extend(str(x).lower() for x in (extra or []) if str(x).strip())
    seen, unique = set(), []
    for m in markers:
        if m and m not in seen:
            seen.add(m)
            unique.append(m)
    return unique


def leaf_mentions(leaf: Dict[str, Any], markers: List[str]) -> List[str]:
    """Markers found in a leaf's connection details (used by validate)."""
    info = leaf.get("connection_info") or {}
    haystack = " ".join(
        [normalize_path(info.get("database"))]
        + [str(info.get(k) or "").lower() for k in ("server", "instance")]
    )
    return [m for m in markers if m in haystack]
