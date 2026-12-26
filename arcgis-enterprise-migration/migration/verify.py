"""Step 6: post-publish verification.

For each service the publish step finished, checks that:

* each service REST endpoint answers ``?f=json`` without an error, and
  reports its layer count and capabilities;
* the portal item exists, and has a summary and tags (missing metadata is
  a warning, not a failure).

Writes ``reports/verify.csv``. Read only.
"""
from __future__ import annotations

from typing import Any, Dict, List

from . import state as st
from .context import StepContext
from .discovery import filter_items
from .services import service_urls_for

STEP = "verify"
COLUMNS = ["service_name", "status", "check", "target", "result", "detail"]


def _check_url(url: str, token, timeout: float, verify_ssl: bool) -> Dict[str, Any]:
    from .portal import get_json

    try:
        data = get_json(url, token=token, timeout=timeout, verify_ssl=verify_ssl)
    except Exception as exc:
        return {"ok": False, "detail": f"request failed: {exc}"}
    if "error" in data:
        err = data["error"]
        return {"ok": False, "detail": f"{err.get('code', '')} {err.get('message', '')}".strip()}
    layers = len(data.get("layers") or []) + len(data.get("tables") or [])
    caps = data.get("capabilities", "")
    return {"ok": True, "detail": f"{layers} layer(s)/table(s); capabilities: {caps}"}


def _find_items(portal: str, record: Dict[str, Any], token, timeout: float, verify_ssl: bool) -> List[Dict[str, Any]]:
    from .portal import get_json

    items = []
    for item_id in record.get("item_ids") or []:
        data = get_json(f"{portal}/sharing/rest/content/items/{item_id}", token=token,
                        timeout=timeout, verify_ssl=verify_ssl)
        if "error" not in data:
            items.append(data)
    if items:
        return items
    # No ids from the upload: search by exact title.
    name = record["item"]
    data = get_json(f"{portal}/sharing/rest/search", {"q": f'title:"{name}"', "num": 20},
                    token=token, timeout=timeout, verify_ssl=verify_ssl)
    return [r for r in data.get("results") or []
            if str(r.get("title", "")).lower() == name.lower()
            and r.get("type") in ("Map Service", "Feature Service")]


def run(ctx: StepContext) -> Dict[str, Any]:
    from .portal import ensure_signed_in, get_token

    cfg, log = ctx.cfg, ctx.logger
    published = [r for r in ctx.state.items("publish") if r.get("status") in st.FINISHED_OK]
    names = set(filter_items([r["item"] for r in published], ctx.only))
    published = [r for r in published if r["item"] in names]
    log.info("Verify: %d published service(s)", len(published))
    if not published:
        return {"services": 0}

    portal = ensure_signed_in(str(cfg.get("publish.portal_url") or ""))
    token = get_token()
    timeout = float(cfg.get("verify.timeout_seconds") or 30)
    verify_ssl = bool(cfg.get("verify.verify_ssl"))
    server_url = str(cfg.get("publish.federated_server_url") or "")

    rows: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    for record in published:
        name = record["item"]
        ctx.state.start(STEP, name)
        checks: List[Dict[str, Any]] = []
        try:
            urls = service_urls_for(record, server_url)
            if not urls:
                checks.append({"check": "service", "target": "", "result": "fail",
                               "detail": "no service URL known"})
            for url in urls:
                res = _check_url(url, token, timeout, verify_ssl)
                checks.append({"check": "service", "target": url,
                               "result": "ok" if res["ok"] else "fail", "detail": res["detail"]})
            items = _find_items(portal, record, token, timeout, verify_ssl)
            if not items:
                checks.append({"check": "portal_item", "target": name, "result": "fail",
                               "detail": "no portal item found"})
            for item in items:
                missing = [k for k in ("snippet", "tags") if not item.get(k)]
                checks.append({
                    "check": "portal_item", "target": item.get("id", ""),
                    "result": "warn" if missing else "ok",
                    "detail": (f"{item.get('type', '')}, owner {item.get('owner', '')}, "
                               f"access {item.get('access', '')}"
                               + (f"; missing: {', '.join(missing)}" if missing else "")),
                })
            if any(c["result"] == "fail" for c in checks):
                status = st.FAILED
            elif any(c["result"] == "warn" for c in checks):
                status = st.WARNING
            else:
                status = st.DONE
            message = "; ".join(f"{c['check']} {c['result']}" for c in checks)
            ctx.state.finish(STEP, name, status, message, checks=checks)
        except Exception as exc:
            log.exception("Verify failed for %s", name)
            status = st.FAILED
            checks.append({"check": "error", "result": "fail", "detail": str(exc)})
            ctx.state.finish(STEP, name, status, str(exc))
        counts[status] = counts.get(status, 0) + 1
        for c in checks:
            rows.append(dict(c, service_name=name, status=status))
        log.info("    %s: %s", name, status)

    st.write_csv(cfg.folder_reports / "verify.csv", rows, COLUMNS)
    log.info("Verify finished: %s", counts)
    return {"services": len(published), **counts}
