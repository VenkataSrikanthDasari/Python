"""Step 3: repath layers and tables to the new data sources.

Reads every ``.aprx`` under ``repath.input_folder`` (the converted
projects), applies ``repath.rules`` to each layer and standalone table, and
saves the result with ``saveACopy`` under ``repath.output_folder``.

For each data source (each side of a join counts on its own):

1. The first rule whose ``match`` fits is chosen (see ``migration.rules``).
2. The new connection is built:
   * ``target_workspace``: the target dataset is looked up in the new
     workspace (.sde or .gdb) and its exact connection properties are read
     from arcpy (``ConnectionProbe``), so authentication details are right.
   * ``replace_path_prefix``: the folder/.gdb path is swapped (files moved).
   * ``set_connection_info``: the given keys are written into the SDE
     connection (server or database renamed, same schema).
3. ``updateConnectionProperties(old, new, auto_update_joins_and_relates=True,
   validate=...)`` is called on the layer/table and the result is checked.
4. Query layers also get ``repath.sql_replacements`` applied to their SQL.

Dry run: everything above happens in memory and is reported, nothing is
saved. Target workspaces must still be reachable, which makes a dry run a
good test of the rules.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from . import state as st
from .context import StepContext
from .discovery import filter_items, find_projects
from .rules import (ACTION_TARGET_WORKSPACE, LeafPlan, apply_sql_replacements, build_name_index,
                    leaf_workspace, plan_leaf, replace_leaves, resolve_dataset)

STEP = "repath"

COLUMNS = [
    "project", "map", "kind", "layer", "join_part", "result", "leaf_status", "rule", "action",
    "old_workspace", "old_dataset", "new_workspace", "new_dataset", "broken_before", "broken_after",
    "is_query_layer", "sql_changed", "message",
]

# Object-level results.
UPDATED = "updated"
ALREADY_OK = "already_ok"
REJECTED = "rejected"        # arcpy refused the new source (validate=True)
BROKEN = "broken"            # changed, but the layer does not draw
ERROR = "error"
UNMATCHED = "unmatched"
NOT_APPLICABLE = "not_applicable"
ERROR_RESULTS = (REJECTED, BROKEN, ERROR)


class TargetIndexes:
    """Caches the list of datasets in each target workspace for the run."""

    def __init__(self) -> None:
        self._indexes: Dict[str, Dict[str, List[str]]] = {}
        self._first: Dict[str, str] = {}

    def get(self, workspace: str) -> Dict[str, List[str]]:
        from .arcpy_helpers import list_workspace_datasets

        key = os.path.normcase(workspace)
        if key not in self._indexes:
            paths = list_workspace_datasets(workspace)
            if not paths:
                raise RuntimeError(f"No datasets found in target workspace: {workspace}")
            self._indexes[key] = build_name_index(paths)
            self._first[key] = paths[0]
        return self._indexes[key]

    def any_dataset(self, workspace: str) -> str:
        self.get(workspace)
        return self._first[os.path.normcase(workspace)]


def _repath_object(aprx, obj, cfg, probe, indexes: TargetIndexes, is_query: bool
                   ) -> Tuple[str, Optional[Dict[str, Any]], List[Tuple[Tuple[str, ...], LeafPlan]]]:
    """Plan and apply the change for one layer/table.

    Returns (result, new_cp_or_None, [(location, plan), ...]).
    """
    from .arcpy_helpers import connection_properties, safe_get

    rules = cfg.get("repath.rules") or []
    renames = cfg.get("repath.dataset_renames") or {}
    match_unqualified = bool(cfg.get("repath.match_unqualified_names"))
    cp = connection_properties(obj)
    plans: List[Tuple[Tuple[str, ...], LeafPlan]] = []
    if not cp:
        return NOT_APPLICABLE, None, plans

    def build(location: Tuple[str, ...], leaf: Dict[str, Any]) -> Dict[str, Any]:
        plan = plan_leaf(leaf, rules, renames)
        plans.append((location, plan))
        if plan.status != "planned":
            return leaf
        try:
            if plan.action == ACTION_TARGET_WORKSPACE:
                ws = plan.target_workspace
                index = indexes.get(ws)
                if is_query and not location:
                    # A query layer's "dataset" is the query itself: keep it
                    # and swap only the workspace connection.
                    ws_cp = probe.for_workspace(aprx, ws, indexes.any_dataset(ws))
                    new_leaf = dict(leaf)
                    new_leaf["workspace_factory"] = ws_cp.get("workspace_factory")
                    new_leaf["connection_info"] = ws_cp.get("connection_info")
                    plan.new_dataset = str(leaf.get("dataset") or "")
                    plan.message = "query layer: workspace swapped, check its SQL"
                else:
                    full, note = resolve_dataset(plan.new_dataset, index, match_unqualified)
                    if not full:
                        plan.status, plan.message = "error", note
                        return leaf
                    new_leaf = probe.for_dataset(aprx, full)
                    plan.new_dataset = str(new_leaf.get("dataset") or plan.new_dataset)
                    plan.message = "" if note == "exact" else note
            else:
                new_leaf = plan.new_leaf or leaf
            plan.new_leaf = new_leaf
            return new_leaf
        except Exception as exc:  # one bad source must not stop the project
            plan.status, plan.message = "error", str(exc)
            return leaf

    new_cp = replace_leaves(cp, build)
    statuses = [p.status for _, p in plans]
    if "error" in statuses:
        return ERROR, None, plans
    if "planned" not in statuses:
        if "unmatched" in statuses:
            return UNMATCHED, None, plans
        return NOT_APPLICABLE, None, plans
    if new_cp == cp:
        return ALREADY_OK, new_cp, plans

    validate = bool(cfg.get("repath.validate_new_source"))
    # Positional args: current, new, auto_update_joins_and_relates, validate.
    obj.updateConnectionProperties(cp, new_cp, True, validate)
    after = connection_properties(obj)
    if after == cp:
        return REJECTED, new_cp, plans
    if bool(safe_get(obj, "isBroken", False)):
        return BROKEN, new_cp, plans
    return UPDATED, new_cp, plans


def _repath_project(rel: str, in_path: str, out_path: str, ctx: StepContext,
                    probe, indexes: TargetIndexes) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    from .arcpy_helpers import (describe_object, get_arcpy, get_query_sql, iter_data_objects,
                                safe_get, set_query_sql)

    arcpy = get_arcpy()
    cfg = ctx.cfg
    sql_reps = cfg.get("repath.sql_replacements") or []
    rows: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    aprx = arcpy.mp.ArcGISProject(in_path)
    try:
        for m, obj, kind in list(iter_data_objects(aprx)):
            info = describe_object(obj, kind)
            base = {"project": rel, "map": m.name, "kind": kind, "layer": info["long_name"],
                    "broken_before": info["is_broken"]}
            if info["is_group"] or info["is_web"] or info["is_basemap"] or not info["supports_datasource"]:
                counts[NOT_APPLICABLE] = counts.get(NOT_APPLICABLE, 0) + 1
                continue
            sql = get_query_sql(obj)
            is_query = sql is not None
            try:
                result, _new_cp, plans = _repath_object(aprx, obj, cfg, probe, indexes, is_query)
            except Exception as exc:
                ctx.logger.exception("Repath failed for %s / %s", rel, info["long_name"])
                result, plans = ERROR, []
                rows.append(dict(base, result=ERROR, message=str(exc), is_query_layer=is_query))
            sql_changed = False
            if is_query and sql_reps and result in (UPDATED, ALREADY_OK):
                new_sql = apply_sql_replacements(sql or "", sql_reps)
                if new_sql != sql:
                    sql_changed = set_query_sql(obj, new_sql)
                    if bool(safe_get(obj, "isBroken", False)):
                        result = BROKEN
            counts[result] = counts.get(result, 0) + 1
            broken_after = bool(safe_get(obj, "isBroken", False))
            for location, plan in plans:
                rows.append(dict(
                    base, join_part="/".join(location), result=result, leaf_status=plan.status,
                    rule=plan.rule_name, action=plan.action, old_workspace=plan.old_workspace,
                    old_dataset=plan.old_dataset,
                    new_workspace=leaf_workspace(plan.new_leaf) if plan.new_leaf else "",
                    new_dataset=plan.new_dataset, broken_after=broken_after,
                    is_query_layer=is_query, sql_changed=sql_changed,
                    message=plan.message or ("query layer SQL left as is" if is_query and not sql_changed else ""),
                ))

        if not ctx.dry_run:
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            if os.path.exists(out_path):
                os.remove(out_path)
            aprx.saveACopy(out_path)
    finally:
        del aprx
    return rows, counts


def project_status(counts: Dict[str, int], fail_on_unmatched: bool) -> Tuple[str, str]:
    errors = sum(counts.get(k, 0) for k in ERROR_RESULTS)
    unmatched = counts.get(UNMATCHED, 0)
    parts = [f"{v} {k}" for k, v in sorted(counts.items()) if v]
    message = ", ".join(parts)
    if errors or (fail_on_unmatched and unmatched):
        return st.FAILED, message
    if unmatched:
        return st.WARNING, message
    return st.DONE, message


def run(ctx: StepContext) -> Dict[str, Any]:
    from .arcpy_helpers import ConnectionProbe

    cfg, log = ctx.cfg, ctx.logger
    in_root, out_root = cfg.folder_repath_input, cfg.folder_repathed
    projects = filter_items(find_projects(in_root), ctx.only)
    if not projects:
        log.warning("Repath: no .aprx files under %s (run convert first?)", in_root)
    log.info("Repath: %d project(s) %s -> %s%s", len(projects), in_root, out_root,
             " (DRY RUN, nothing saved)" if ctx.dry_run else "")
    cache = st.RowCache(cfg.folder_reports / "_repath_cache")
    probe, indexes = ConnectionProbe(), TargetIndexes()
    fail_on_unmatched = bool(cfg.get("repath.fail_on_unmatched"))
    totals: Dict[str, int] = {}

    for n, rel in enumerate(projects, start=1):
        in_path, out_path = str(in_root / rel), str(out_root / rel)
        if not ctx.dry_run and ctx.should_skip(STEP, rel) and os.path.exists(out_path):
            log.debug("[%d/%d] %s: already repathed", n, len(projects), rel)
            continue
        log.info("[%d/%d] Repath %s", n, len(projects), rel)
        ctx.state.start(STEP, rel, source=in_path, output=out_path)
        try:
            rows, counts = _repath_project(rel, in_path, out_path, ctx, probe, indexes)
            cache.put(rel, rows)
            status, message = project_status(counts, fail_on_unmatched)
            if ctx.dry_run:
                status, message = st.DRY_RUN, f"{status}: {message}"
            ctx.state.finish(STEP, rel, status, message, counts=counts,
                             output=None if ctx.dry_run else out_path)
            for k, v in counts.items():
                totals[k] = totals.get(k, 0) + v
            log.info("    %s", message or "nothing to repath")
        except Exception as exc:
            log.exception("Repath failed for %s", rel)
            ctx.state.finish(STEP, rel, st.FAILED, str(exc))

    rows = cache.all_rows(projects)
    name = "repath_dry_run.csv" if ctx.dry_run else "repath.csv"
    st.write_csv(cfg.folder_reports / name, rows, COLUMNS)
    log.info("Repath finished: %s. Before/after report: %s", totals, cfg.folder_reports / name)
    return {"projects": len(projects), **totals}
