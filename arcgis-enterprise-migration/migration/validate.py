"""Step 4: validate the repathed projects.

For every ``.aprx`` under ``validate.input_folder`` (the repathed
projects) it reports:

* broken data sources (``aprx.listBrokenDataSources()`` plus each layer's
  ``isBroken``), and
* sources that still point at the old servers or folders. The markers come
  from the repath rules (``path_prefix`` and SDE ``server``/``instance``)
  plus ``validate.old_source_patterns``.

Writes ``reports/validation.csv``. A project with any problem is marked
failed, and publish skips it while ``publish.skip_invalid_projects`` is on.
Read only.
"""
from __future__ import annotations

from typing import Any, Dict, List

from . import state as st
from .context import StepContext
from .discovery import filter_items, find_projects
from .rules import iter_leaves, leaf_mentions, leaf_workspace, old_source_markers

STEP = "validate"
COLUMNS = ["project", "map", "kind", "layer", "problem", "workspace", "dataset", "detail"]


def _validate_project(path: str, rel: str, markers: List[str]) -> List[Dict[str, Any]]:
    from .arcpy_helpers import (connection_properties, describe_object, get_arcpy,
                                get_query_sql, iter_data_objects)

    arcpy = get_arcpy()
    problems: List[Dict[str, Any]] = []
    aprx = arcpy.mp.ArcGISProject(path)
    try:
        if not aprx.listMaps():
            problems.append({"project": rel, "problem": "no_maps", "detail": "project has no maps"})
        for m, obj, kind in iter_data_objects(aprx):
            info = describe_object(obj, kind)
            if info["is_group"] or info["is_web"] or info["is_basemap"] or not info["supports_datasource"]:
                continue
            base = {"project": rel, "map": m.name, "kind": kind, "layer": info["long_name"]}
            cp = connection_properties(obj) or {}
            leaves = list(iter_leaves(cp))
            if info["is_broken"]:
                first = leaves[0][1] if leaves else {}
                problems.append(dict(base, problem="broken", workspace=leaf_workspace(first),
                                     dataset=first.get("dataset", ""), detail=info["data_source"]))
            for _location, leaf in leaves:
                hits = leaf_mentions(leaf, markers)
                if hits:
                    problems.append(dict(base, problem="old_source", workspace=leaf_workspace(leaf),
                                         dataset=leaf.get("dataset", ""),
                                         detail="still mentions: " + ", ".join(hits)))
            sql = get_query_sql(obj)
            if sql:
                hits = [mk for mk in markers if mk in sql.lower()]
                if hits:
                    problems.append(dict(base, problem="old_source_in_sql",
                                         detail="query SQL mentions: " + ", ".join(hits)))
        # Catches sources the layer walk cannot see (e.g. inside layouts).
        seen = {(p.get("map"), p.get("layer")) for p in problems if p["problem"] == "broken"}
        for item in aprx.listBrokenDataSources():
            name = getattr(item, "longName", None) or getattr(item, "name", "")
            if not any(layer == name for _m, layer in seen):
                problems.append({"project": rel, "problem": "broken", "layer": name,
                                 "detail": "listed by listBrokenDataSources"})
    finally:
        del aprx
    return problems


def run(ctx: StepContext) -> Dict[str, Any]:
    cfg, log = ctx.cfg, ctx.logger
    root = cfg.folder_validate_input
    projects = filter_items(find_projects(root), ctx.only)
    markers = old_source_markers(cfg.get("repath.rules") or [], cfg.get("validate.old_source_patterns") or [])
    log.info("Validate: %d project(s) under %s; old-source markers: %s",
             len(projects), root, ", ".join(markers) or "none")
    all_problems: List[Dict[str, Any]] = []
    counts = {"valid": 0, "invalid": 0, "failed": 0}
    for n, rel in enumerate(projects, start=1):
        log.info("[%d/%d] Validate %s", n, len(projects), rel)
        ctx.state.start(STEP, rel)
        try:
            problems = _validate_project(str(root / rel), rel, markers)
            all_problems.extend(problems)
            if problems:
                kinds: Dict[str, int] = {}
                for p in problems:
                    kinds[p["problem"]] = kinds.get(p["problem"], 0) + 1
                msg = ", ".join(f"{v} {k}" for k, v in sorted(kinds.items()))
                ctx.state.finish(STEP, rel, st.FAILED, msg, problems=kinds)
                counts["invalid"] += 1
                log.warning("    %s", msg)
            else:
                ctx.state.finish(STEP, rel, st.DONE, "no broken or old sources")
                counts["valid"] += 1
        except Exception as exc:
            log.exception("Validate failed for %s", rel)
            ctx.state.finish(STEP, rel, st.FAILED, str(exc))
            counts["failed"] += 1
    st.write_csv(cfg.folder_reports / "validation.csv", all_problems, COLUMNS)
    log.info("Validate finished: %s", counts)
    return counts
