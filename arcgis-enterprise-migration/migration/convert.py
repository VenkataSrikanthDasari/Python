"""Step 2: convert MXD and MAPX documents to ArcGIS Pro projects (.aprx).

Each document is imported into a fresh copy of the blank template project
(``convert.template_aprx``) and saved with ``saveACopy`` under
``<work_folder>/converted``, keeping the source folder structure. Existing
``.aprx`` files are copied the same way, so later steps only ever change
copies. The template and the source documents are never modified.

Dry run: lists what would be created and writes nothing.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

from . import state as st
from .context import StepContext
from .discovery import discover_documents, filter_items, plan_output_names

STEP = "convert"


def _convert_one(doc, out_path: str, cfg) -> Dict[str, Any]:
    from .arcpy_helpers import open_as_project, safe_get

    template = str(cfg.template_aprx) if cfg.template_aprx else None
    aprx = open_as_project(
        doc.path, template,
        include_layout=bool(cfg.get("convert.include_layout")),
        remove_template_items=bool(cfg.get("convert.remove_template_items")),
    )
    try:
        maps = aprx.listMaps()
        if not maps:
            raise RuntimeError("No maps were imported from the document.")
        broken = aprx.listBrokenDataSources()
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        if os.path.exists(out_path):
            os.remove(out_path)  # only reached on --force or after a failed run
        aprx.saveACopy(out_path)
        return {
            "maps": [m.name for m in maps],
            "layouts": [l.name for l in aprx.listLayouts()],
            "broken_count": len(broken),
            "broken": [safe_get(b, "name", "") for b in broken][:50],
        }
    finally:
        del aprx


def run(ctx: StepContext) -> Dict[str, Any]:
    cfg, log = ctx.cfg, ctx.logger
    docs = discover_documents(cfg.source_folders, cfg.get("source.include"),
                              cfg.get("source.exclude"), bool(cfg.get("source.recursive")))
    if not cfg.get("convert.copy_existing_aprx"):
        docs = [d for d in docs if d.ext != ".aprx"]
    plan = plan_output_names(docs)  # planned on the full list so names stay stable
    wanted = set(filter_items([d.rel for d in docs], ctx.only))
    docs = [d for d in docs if d.rel in wanted]
    out_root = cfg.folder_converted
    log.info("Convert: %d document(s) -> %s", len(docs), out_root)

    rows: List[Dict[str, Any]] = []
    counts = {"converted": 0, "skipped": 0, "failed": 0, "planned": 0}
    for n, doc in enumerate(docs, start=1):
        out_rel = plan[doc.rel]
        out_path = str(out_root / out_rel)
        row = {"document": doc.rel, "source": doc.path, "output": out_rel}

        if ctx.should_skip(STEP, doc.rel) and os.path.exists(out_path):
            log.debug("[%d/%d] %s: already converted", n, len(docs), doc.rel)
            counts["skipped"] += 1
            rows.append(dict(row, status="already_done"))
            continue
        if ctx.dry_run:
            log.info("[%d/%d] DRY RUN would convert %s -> %s", n, len(docs), doc.rel, out_rel)
            ctx.state.finish(STEP, doc.rel, st.DRY_RUN, "planned", output=out_rel)
            counts["planned"] += 1
            rows.append(dict(row, status=st.DRY_RUN))
            continue

        log.info("[%d/%d] Convert %s -> %s", n, len(docs), doc.rel, out_rel)
        ctx.state.start(STEP, doc.rel, source=doc.path, output=out_rel)
        try:
            result = _convert_one(doc, out_path, cfg)
            status = st.WARNING if result["broken_count"] else st.DONE
            msg = (f"{result['broken_count']} broken source(s) before repath"
                   if result["broken_count"] else "")
            ctx.state.finish(STEP, doc.rel, status, msg, output=out_rel, maps=result["maps"],
                             layouts=result["layouts"], broken_count=result["broken_count"])
            counts["converted"] += 1
            rows.append(dict(row, status=status, maps=len(result["maps"]),
                             layouts=len(result["layouts"]), broken=result["broken_count"]))
        except Exception as exc:
            log.exception("Convert failed for %s", doc.rel)
            ctx.state.finish(STEP, doc.rel, st.FAILED, str(exc), output=out_rel)
            counts["failed"] += 1
            rows.append(dict(row, status=st.FAILED, error=str(exc)))

    st.write_csv(cfg.folder_reports / "convert.csv", rows,
                 ["document", "status", "output", "maps", "layouts", "broken", "source", "error"])
    log.info("Convert finished: %s", counts)
    return counts
