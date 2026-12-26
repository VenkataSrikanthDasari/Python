"""Step 1: inventory.

Scans the source folders for MXD, MAPX and APRX files and writes:

* ``documents.csv``       one row per document (maps, layers, broken count)
* ``layers.csv``          one row per layer/table data source (joins expanded)
* ``sources_summary.csv`` one row per distinct workspace, with layer counts
* ``suggested_rules.yaml`` a starter ``repath.rules`` block to fill in

Read only: source documents are opened but never saved.
"""
from __future__ import annotations

from typing import Any, Dict, List

from . import state as st
from .context import StepContext
from .discovery import discover_documents, filter_items
from .rules import iter_leaves, leaf_workspace, workspace_key

STEP = "inventory"

LAYER_COLUMNS = [
    "document", "doc_type", "map", "kind", "layer", "long_name", "join_part",
    "is_group", "is_web", "is_basemap", "is_broken", "is_query_layer",
    "workspace_factory", "server", "instance", "database", "version", "user",
    "authentication_mode", "dataset", "workspace", "data_source", "definition_query", "query_sql",
]


def _rows_for_document(doc, cfg) -> Dict[str, Any]:
    """Open one document and describe every data source in it."""
    from .arcpy_helpers import (connection_properties, describe_object, get_query_sql,
                                iter_data_objects, open_as_project)

    template = str(cfg.template_aprx) if cfg.template_aprx else None
    aprx = open_as_project(doc.path, template, include_layout=True,
                           remove_template_items=bool(cfg.get("convert.remove_template_items")))
    rows: List[Dict[str, Any]] = []
    maps = aprx.listMaps()
    try:
        for m, obj, kind in iter_data_objects(aprx):
            info = describe_object(obj, kind)
            base = {
                "document": doc.rel, "doc_type": doc.ext.lstrip("."), "map": m.name, "kind": kind,
                "layer": info["name"], "long_name": info["long_name"], "is_group": info["is_group"],
                "is_web": info["is_web"], "is_basemap": info["is_basemap"], "is_broken": info["is_broken"],
                "data_source": info["data_source"], "definition_query": info["definition_query"],
            }
            if info["is_group"] or not info["supports_datasource"]:
                rows.append(dict(base, join_part=""))
                continue
            sql = get_query_sql(obj)
            base["is_query_layer"] = sql is not None
            base["query_sql"] = sql or ""
            cp = connection_properties(obj)
            leaves = list(iter_leaves(cp)) if cp else []
            if not leaves:
                rows.append(dict(base, join_part=""))
                continue
            for location, leaf in leaves:
                ci = leaf.get("connection_info") or {}
                rows.append(dict(
                    base,
                    join_part="/".join(location),
                    workspace_factory=leaf.get("workspace_factory", ""),
                    server=ci.get("server", ""), instance=ci.get("instance", ""),
                    database=ci.get("database", ""), version=ci.get("version", ""),
                    user=ci.get("user", ""), authentication_mode=ci.get("authentication_mode", ""),
                    dataset=leaf.get("dataset", ""), workspace=leaf_workspace(leaf),
                ))
        summary = {
            "maps": len(maps),
            "layouts": len(aprx.listLayouts()),
            "data_sources": sum(1 for r in rows if r.get("workspace_factory")),
            "broken": sum(1 for r in rows if r.get("is_broken")),
        }
    finally:
        del aprx
    return {"rows": rows, "summary": summary}


def _summarize_sources(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[tuple, Dict[str, Any]] = {}
    for row in rows:
        if not row.get("workspace_factory"):
            continue
        leaf = {
            "workspace_factory": row["workspace_factory"],
            "connection_info": {k: row.get(k) for k in
                                ("server", "instance", "database", "version", "user", "authentication_mode")},
        }
        key = workspace_key(leaf)
        g = groups.setdefault(key, {
            "workspace_factory": row["workspace_factory"], "server": row.get("server", ""),
            "instance": row.get("instance", ""), "database": row.get("database", ""),
            "version": row.get("version", ""), "user": row.get("user", ""),
            "authentication_mode": row.get("authentication_mode", ""),
            "workspace": row.get("workspace", ""), "layer_count": 0, "broken_count": 0,
            "documents": set(), "datasets": set(),
        })
        g["layer_count"] += 1
        g["broken_count"] += 1 if row.get("is_broken") else 0
        g["documents"].add(row["document"])
        g["datasets"].add(row.get("dataset", ""))
    out = []
    for g in groups.values():
        g["document_count"] = len(g.pop("documents"))
        g["dataset_count"] = len(g.pop("datasets"))
        out.append(g)
    return sorted(out, key=lambda r: -r["layer_count"])


def _yaml_str(value: Any) -> str:
    text = str(value).replace("\\", "/").replace('"', '\\"')
    return f'"{text}"'


def suggested_rules_yaml(sources: List[Dict[str, Any]]) -> str:
    """A starter ``repath.rules`` block, one rule per distinct workspace.

    Forward slashes are used for paths (arcpy accepts them on Windows) so
    the YAML needs no escaping. Every TODO must be filled in by hand.
    """
    lines = [
        "# Generated by the inventory step. Copy what you need into the",
        "# repath.rules list of your config and replace every TODO.",
        "# Rules are tried in order; the first match wins.",
        "rules:",
    ]
    for i, src in enumerate(sources, start=1):
        factory = src["workspace_factory"]
        label = "source %d: %s" % (i, src["workspace"])
        lines.append("  - name: %s  # %d layers" % (_yaml_str(label), src["layer_count"]))
        lines.append("    match:")
        lines.append(f"      workspace_factory: {_yaml_str(factory)}")
        if str(factory).upper() == "SDE":
            lines.append("      connection_info:")
            for key in ("server", "instance", "database", "version"):
                if src.get(key):
                    lines.append(f"        {key}: {_yaml_str(src[key])}")
            lines.append('    target_workspace: "TODO: path/to/new_connection.sde"')
            lines.append('    # dataset_owner: {from: "OLDDB.OLDOWNER", to: "newdb.newowner"}')
        else:
            lines.append(f"      path_prefix: {_yaml_str(src.get('database', ''))}")
            lines.append('    target_workspace: "TODO: path/to/new_connection.sde"')
            lines.append('    # dataset_prefix: "newdb.newowner."   # file gdb names have no owner')
            lines.append('    # or, when the files only moved: replace_path_prefix: {from: "...", to: "..."}')
    return "\n".join(lines) + "\n"


def run(ctx: StepContext) -> Dict[str, Any]:
    cfg, log = ctx.cfg, ctx.logger
    out_folder = cfg.folder_inventory
    cache = st.RowCache(out_folder / "_cache")
    docs = discover_documents(cfg.source_folders, cfg.get("source.include"),
                              cfg.get("source.exclude"), bool(cfg.get("source.recursive")))
    wanted = set(filter_items([d.rel for d in docs], ctx.only))
    docs = [d for d in docs if d.rel in wanted]
    log.info("Inventory: %d document(s) found", len(docs))

    doc_rows: List[Dict[str, Any]] = []
    for n, doc in enumerate(docs, start=1):
        record = ctx.state.get(STEP, doc.rel)
        if ctx.should_skip(STEP, doc.rel) and cache.has(doc.rel):
            log.debug("[%d/%d] %s: already inventoried", n, len(docs), doc.rel)
            doc_rows.append(dict(record.get("summary", {}), document=doc.rel, status=record["status"]))
            continue
        log.info("[%d/%d] Inventory %s", n, len(docs), doc.rel)
        ctx.state.start(STEP, doc.rel, path=doc.path)
        try:
            result = _rows_for_document(doc, cfg)
            cache.put(doc.rel, result["rows"])
            status = st.WARNING if result["summary"]["broken"] else st.DONE
            msg = f"{result['summary']['broken']} broken source(s)" if result["summary"]["broken"] else ""
            ctx.state.finish(STEP, doc.rel, status, msg, summary=result["summary"])
            doc_rows.append(dict(result["summary"], document=doc.rel, status=status))
        except Exception as exc:  # keep going with the next document
            log.exception("Inventory failed for %s", doc.rel)
            ctx.state.finish(STEP, doc.rel, st.FAILED, str(exc))
            doc_rows.append({"document": doc.rel, "status": st.FAILED, "error": str(exc)})

    rows = cache.all_rows([d.rel for d in docs])
    st.write_csv(out_folder / "documents.csv", doc_rows,
                 ["document", "status", "maps", "layouts", "data_sources", "broken", "error"])
    st.write_csv(out_folder / "layers.csv", rows, LAYER_COLUMNS)
    sources = _summarize_sources(rows)
    st.write_csv(out_folder / "sources_summary.csv", sources)
    (out_folder / "suggested_rules.yaml").write_text(suggested_rules_yaml(sources), encoding="utf-8")
    log.info("Inventory written to %s (%d data sources, %d distinct workspaces)",
             out_folder, len(rows), len(sources))
    return {"documents": len(docs), "data_sources": len(rows), "workspaces": len(sources)}
