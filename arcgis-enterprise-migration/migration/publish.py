"""Step 5: analyze and publish map image and feature services.

For each service (explicit ``publish.services`` or, with
``publish.auto_services``, one per map of every valid repathed project):

1. ``map.getWebLayerSharingDraft(...)`` builds a sharing draft:
   * ``MAP_IMAGE``              federated server, references registered data
   * ``MAP_IMAGE_WITH_FEATURE`` same, with the FeatureServer extension on
   * ``HOSTED_FEATURE``         hosted feature layer (data is copied)
2. ``exportToSDDraft`` writes ``<staging>/<name>.sddraft``.
3. ``arcpy.server.StageService`` analyzes and stages ``<name>.sd``. Analyzer
   warnings and errors are captured into the report.
4. ``arcpy.server.UploadServiceDefinition`` publishes (skipped in dry run).

Dry run stops after staging: nothing is published, but every analyzer
error (unregistered data, unsupported layers...) shows up in the report.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Tuple

from . import state as st
from .context import StepContext
from .discovery import filter_items, find_projects
from .services import classify_outputs, enable_feature_access, plan_services

STEP = "publish"
COLUMNS = ["service_name", "status", "service_type", "project", "map", "analyzer_errors",
           "analyzer_warnings", "urls", "item_ids", "message"]

FEDERATED_TYPES = ("MAP_IMAGE", "MAP_IMAGE_WITH_FEATURE")


def _messages(result: Any, severity: int) -> List[str]:
    """Messages of a geoprocessing result (or arcpy.GetMessages as fallback)."""
    from .arcpy_helpers import get_arcpy

    text = ""
    try:
        text = result.getMessages(severity) if result is not None else ""
    except Exception:
        text = ""
    if not text:
        try:
            text = get_arcpy().GetMessages(severity)
        except Exception:
            text = ""
    return [line.strip() for line in str(text).splitlines() if line.strip()]


def _set(draft: Any, name: str, value: Any, log) -> None:
    """Set a draft property if this Pro version has it."""
    if value in (None, ""):
        return
    if hasattr(draft, name):
        setattr(draft, name, value)
    else:
        log.warning("Sharing draft has no '%s' property in this ArcGIS Pro version; skipped.", name)


def _project_maps(root, projects: List[str]) -> List[Tuple[str, List[str]]]:
    from .arcpy_helpers import get_arcpy

    arcpy = get_arcpy()
    result = []
    for rel in projects:
        aprx = arcpy.mp.ArcGISProject(str(root / rel))
        try:
            result.append((rel, [m.name for m in aprx.listMaps()]))
        finally:
            del aprx
    return result


def _build_sddraft(svc: Dict[str, Any], path: str, sddraft: str, cfg, log) -> None:
    from .arcpy_helpers import get_arcpy

    arcpy = get_arcpy()
    aprx = arcpy.mp.ArcGISProject(path)
    try:
        maps = [m for m in aprx.listMaps() if m.name == svc["map"]]
        if not maps:
            raise RuntimeError(f"Map '{svc['map']}' not found in {svc['aprx']}")
        m = maps[0]
        if svc["service_type"] == "HOSTED_FEATURE":
            draft = m.getWebLayerSharingDraft("HOSTING_SERVER", "FEATURE", svc["service_name"])
        else:
            draft = m.getWebLayerSharingDraft("FEDERATED_SERVER", "MAP_IMAGE", svc["service_name"])
            _set(draft, "federatedServerUrl", cfg.get("publish.federated_server_url"), log)
            draft.copyDataToServer = bool(cfg.get("publish.copy_data_to_server"))
            _set(draft, "serverFolder", svc["server_folder"], log)
        _set(draft, "portalFolder", svc["portal_folder"], log)
        draft.overwriteExistingService = bool(cfg.get("publish.overwrite_existing"))
        meta = svc["metadata"]
        _set(draft, "summary", meta.get("summary"), log)
        _set(draft, "tags", meta.get("tags"), log)
        _set(draft, "description", meta.get("description"), log)
        _set(draft, "credits", meta.get("credits"), log)
        _set(draft, "useLimitations", meta.get("use_limitations"), log)
        if os.path.exists(sddraft):
            os.remove(sddraft)
        draft.exportToSDDraft(sddraft)
    finally:
        del aprx
    if svc["service_type"] == "MAP_IMAGE_WITH_FEATURE":
        if not enable_feature_access(sddraft, str(cfg.get("publish.feature_capabilities") or "Query")):
            raise RuntimeError("FeatureServer extension not found in the .sddraft; cannot enable feature access.")


def _upload(sd: str, svc: Dict[str, Any], cfg):
    from .arcpy_helpers import get_arcpy

    arcpy = get_arcpy()
    server = ("HOSTING_SERVER" if svc["service_type"] == "HOSTED_FEATURE"
              else cfg.get("publish.federated_server_url"))
    share = cfg.get("publish.share") or {}
    groups = list(share.get("groups") or [])
    if share.get("everyone") or share.get("organization") or groups:
        return arcpy.server.UploadServiceDefinition(
            sd, server,
            in_override="OVERRIDE_DEFINITION",
            in_my_contents="SHARE_ONLINE",
            in_public="PUBLIC" if share.get("everyone") else "PRIVATE",
            in_organization="SHARE_ORGANIZATION" if share.get("organization") else "NO_SHARE_ORGANIZATION",
            in_groups=groups,
        )
    return arcpy.server.UploadServiceDefinition(sd, server)


def _publish_one(svc: Dict[str, Any], ctx: StepContext) -> Dict[str, Any]:
    from .arcpy_helpers import get_arcpy

    arcpy = get_arcpy()
    cfg, log = ctx.cfg, ctx.logger
    staging = cfg.folder_staging
    staging.mkdir(parents=True, exist_ok=True)
    sddraft = str(staging / f"{svc['service_name']}.sddraft")
    sd = str(staging / f"{svc['service_name']}.sd")
    path = str(cfg.folder_publish_input / svc["aprx"])

    _build_sddraft(svc, path, sddraft, cfg, log)
    if os.path.exists(sd):
        os.remove(sd)
    stage_result = None
    try:
        stage_result = arcpy.server.StageService(sddraft, sd)
        errors: List[str] = []
    except Exception as exc:  # arcpy.ExecuteError carries the analyzer errors
        errors = _messages(None, 2) or [str(exc)]
    warnings = _messages(stage_result, 1)
    out: Dict[str, Any] = {"analyzer_errors": errors, "analyzer_warnings": warnings,
                           "sddraft": sddraft, "sd": sd if not errors else ""}
    if errors or ctx.dry_run:
        return out

    upload = _upload(sd, svc, cfg)
    outputs = [upload.getOutput(i) for i in range(upload.outputCount)]
    out.update(classify_outputs(outputs))
    out["upload_warnings"] = _messages(upload, 1)
    return out


def run(ctx: StepContext) -> Dict[str, Any]:
    from .portal import ensure_signed_in

    cfg, log = ctx.cfg, ctx.logger
    root = cfg.folder_publish_input
    explicit = cfg.get("publish.services") or []
    if explicit:
        projects_maps: List[Tuple[str, List[str]]] = []
    else:
        projects = filter_items(find_projects(root), ctx.only)
        if cfg.get("publish.skip_invalid_projects"):
            keep = []
            for rel in projects:
                record = ctx.state.get("validate", rel)
                if record and record.get("status") == st.DONE:
                    keep.append(rel)
                else:
                    log.warning("Skipping %s: not validated clean (run validate, or set "
                                "publish.skip_invalid_projects: false)", rel)
            projects = keep
        projects_maps = _project_maps(root, projects)
    services = plan_services(projects_maps, explicit, {
        "service_type": cfg.get("publish.default_service_type"),
        "metadata": cfg.get("publish.metadata"),
        "portal_folder": cfg.get("publish.portal_folder"),
        "server_folder": cfg.get("publish.server_folder"),
    })
    if explicit and ctx.only:
        names = set(filter_items([s["service_name"] for s in services], ctx.only))
        services = [s for s in services if s["service_name"] in names]
    log.info("Publish: %d service(s)%s", len(services), " (DRY RUN: analyze and stage only)" if ctx.dry_run else "")
    if not services:
        return {"services": 0}

    portal = ensure_signed_in(str(cfg.get("publish.portal_url") or ""))
    log.info("Using portal %s", portal)

    rows: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    for n, svc in enumerate(services, start=1):
        name = svc["service_name"]
        info = {"service_type": svc["service_type"], "project": svc["aprx"], "map": svc["map"],
                "server_folder": svc["server_folder"], "portal_folder": svc["portal_folder"]}
        if not ctx.dry_run and ctx.should_skip(STEP, name):
            log.debug("[%d/%d] %s: already published", n, len(services), name)
            counts["already_done"] = counts.get("already_done", 0) + 1
            continue
        log.info("[%d/%d] %s %s (%s / %s)", n, len(services),
                 "Analyze" if ctx.dry_run else "Publish", name, svc["aprx"], svc["map"])
        ctx.state.start(STEP, name, **info)
        try:
            out = _publish_one(svc, ctx)
            if out["analyzer_errors"]:
                status, message = st.FAILED, f"{len(out['analyzer_errors'])} analyzer error(s)"
                for line in out["analyzer_errors"]:
                    log.error("    %s", line)
            elif ctx.dry_run:
                status = st.DRY_RUN
                message = f"staged OK, {len(out['analyzer_warnings'])} warning(s)"
            else:
                status = st.WARNING if out["analyzer_warnings"] else st.DONE
                message = f"published, {len(out['analyzer_warnings'])} analyzer warning(s)"
            ctx.state.finish(STEP, name, status, message, **out)
            rows.append(dict(info, service_name=name, status=status, message=message, **out))
        except Exception as exc:
            log.exception("Publish failed for %s", name)
            ctx.state.finish(STEP, name, st.FAILED, str(exc))
            status = st.FAILED
            rows.append(dict(info, service_name=name, status=status, message=str(exc)))
        counts[status] = counts.get(status, 0) + 1

    report = "publish_dry_run.csv" if ctx.dry_run else "publish.csv"
    st.write_csv(cfg.folder_reports / report, rows, COLUMNS)
    log.info("Publish finished: %s", counts)
    return {"services": len(services), **counts}
