"""Status report: ``status.json``, ``status.csv`` and ``status.html``.

The HTML page is self-contained (no scripts, no external files). It shows
a constellation-style graph: the six steps sit on a ring around the run,
and every item is a dot around its step, coloured by status. Hover a dot
to see the item and its message. While a run is going the runner rewrites
the page after each step and the page reloads itself every 30 seconds.
"""
from __future__ import annotations

import html
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import STEPS
from . import state as st

COLORS = {
    st.DONE: "#2e9d5b",
    st.WARNING: "#d99a1e",
    st.FAILED: "#d1453b",
    st.DRY_RUN: "#3b7dd8",
    st.RUNNING: "#8a63d2",
    st.PENDING: "#9aa3ad",
    st.SKIPPED: "#c9ced4",
}

CSV_COLUMNS = ["step", "item", "status", "message", "attempts", "started", "finished"]


def build_summary(state: st.RunState) -> Dict[str, Any]:
    steps = {}
    for step in STEPS:
        counts = state.counts(step)
        steps[step] = {"total": sum(counts.values()), "counts": counts}
    return {"steps": steps, "runs": state.data.get("runs", [])[-10:]}


def _constellation_svg(state: st.RunState, size: int = 640, max_dots: int = 240) -> str:
    cx = cy = size / 2
    ring = size * 0.32
    parts: List[str] = [
        f'<svg viewBox="0 0 {size} {size}" width="100%" style="max-width:{size}px" role="img" '
        f'aria-label="Migration status constellation">'
    ]
    positions = []
    for i, step in enumerate(STEPS):
        angle = -math.pi / 2 + 2 * math.pi * i / len(STEPS)
        positions.append((cx + ring * math.cos(angle), cy + ring * math.sin(angle), angle))
    # Chain lines between steps, and spokes to the centre.
    for i in range(len(STEPS)):
        x1, y1, _ = positions[i]
        x2, y2, _ = positions[(i + 1) % len(STEPS)]
        if i < len(STEPS) - 1:
            parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                         f'stroke="#b8c0c8" stroke-width="2" stroke-dasharray="4 4"/>')
        parts.append(f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{x1:.1f}" y2="{y1:.1f}" '
                     f'stroke="#dde2e6" stroke-width="1"/>')
    parts.append(f'<circle cx="{cx}" cy="{cy}" r="26" fill="#24313d"/>'
                 f'<text x="{cx}" y="{cy + 4}" text-anchor="middle" font-size="11" fill="#fff">run</text>')

    for (x, y, angle), step in zip(positions, STEPS):
        items = state.items(step)
        counts = state.counts(step)
        if not items:
            node_color = COLORS[st.PENDING]
        elif counts.get(st.FAILED):
            node_color = COLORS[st.FAILED]
        elif counts.get(st.WARNING):
            node_color = COLORS[st.WARNING]
        elif counts.get(st.DRY_RUN) and not counts.get(st.DONE):
            node_color = COLORS[st.DRY_RUN]
        else:
            node_color = COLORS[st.DONE]
        # Item "stars" in rings around the step node.
        shown = items[:max_dots]
        per_ring, radius, k = 14, 34.0, 0
        for idx, item in enumerate(shown):
            if k == per_ring:
                k, radius, per_ring = 0, radius + 11, per_ring + 7
            a = angle + 2 * math.pi * k / per_ring
            k += 1
            px, py = x + radius * math.cos(a), y + radius * math.sin(a)
            color = COLORS.get(item.get("status"), COLORS[st.PENDING])
            tip = html.escape(f"{item.get('item')}: {item.get('status')} {item.get('message') or ''}".strip())
            parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4" fill="{color}"><title>{tip}</title></circle>')
        total = len(items)
        label = f"{step} ({total})" + (f" +{total - max_dots} more" if total > max_dots else "")
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="22" fill="{node_color}" stroke="#fff" stroke-width="3">'
                     f'<title>{html.escape(json.dumps(counts))}</title></circle>')
        ly = y + (radius + 22 if math.sin(angle) >= -0.2 else -(radius + 14))
        parts.append(f'<text x="{x:.1f}" y="{ly:.1f}" text-anchor="middle" font-size="13" '
                     f'font-weight="600" fill="#24313d">{html.escape(label)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _html(state: st.RunState, title: str, generated: str, refresh: bool) -> str:
    summary = build_summary(state)
    rows = []
    for step in STEPS:
        info = summary["steps"][step]
        cells = "".join(f"<td>{info['counts'].get(s, 0) or ''}</td>" for s in
                        (st.DONE, st.WARNING, st.FAILED, st.DRY_RUN, st.PENDING, st.SKIPPED))
        rows.append(f"<tr><th>{step}</th><td>{info['total']}</td>{cells}</tr>")
    problem_rows = []
    for item in state.items():
        if item.get("status") in (st.FAILED, st.WARNING):
            problem_rows.append(
                f"<tr><td>{html.escape(item.get('step', ''))}</td><td>{html.escape(item.get('item', ''))}</td>"
                f"<td><span class='pill' style='background:{COLORS.get(item['status'])}'>{item['status']}</span></td>"
                f"<td>{html.escape(str(item.get('message') or ''))}</td></tr>")
    legend = "".join(f"<span class='pill' style='background:{c}'>{s}</span> " for s, c in COLORS.items())
    meta = '<meta http-equiv="refresh" content="30">' if refresh else ""
    problems = ("".join(problem_rows) if problem_rows
                else "<tr><td colspan='4'>Nothing failed or needs a look.</td></tr>")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">{meta}
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} status</title>
<style>
 body {{ font-family: Segoe UI, Arial, sans-serif; margin: 24px; color: #24313d; }}
 h1 {{ font-size: 20px; margin-bottom: 4px; }} .muted {{ color: #6b7785; font-size: 13px; }}
 table {{ border-collapse: collapse; margin: 12px 0 24px; font-size: 13px; }}
 th, td {{ border-bottom: 1px solid #e4e8ec; padding: 6px 10px; text-align: left; vertical-align: top; }}
 .pill {{ color: #fff; border-radius: 10px; padding: 1px 8px; font-size: 12px; }}
 .wrap {{ display: flex; flex-wrap: wrap; gap: 24px; align-items: flex-start; }}
</style></head><body>
<h1>{html.escape(title)}</h1>
<div class="muted">Generated {html.escape(generated)}</div>
<div class="wrap"><div>{_constellation_svg(state)}<div>{legend}</div></div>
<div><table><tr><th>Step</th><th>Items</th><th>Done</th><th>Warning</th><th>Failed</th>
<th>Dry run</th><th>Pending</th><th>Skipped</th></tr>{''.join(rows)}</table></div></div>
<h2 style="font-size:16px">Needs a look</h2>
<table><tr><th>Step</th><th>Item</th><th>Status</th><th>Message</th></tr>{problems}</table>
</body></html>
"""


def write_reports(state: st.RunState, folder: Path, title: str, html_report: bool = True,
                  in_progress: bool = False) -> Dict[str, Optional[Path]]:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    summary = build_summary(state)
    json_path = folder / "status.json"
    st.atomic_write_text(json_path, json.dumps({"summary": summary, "items": state.items()},
                                               indent=2, default=str))
    csv_path = st.write_csv(folder / "status.csv", state.items(), CSV_COLUMNS)
    html_path = None
    if html_report:
        html_path = folder / "status.html"
        st.atomic_write_text(html_path, _html(state, title, st.now_iso(), in_progress))
    return {"json": json_path, "csv": csv_path, "html": html_path}
