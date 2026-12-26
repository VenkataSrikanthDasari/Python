"""CSV and Excel output."""
from __future__ import annotations

import csv
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List

log = logging.getLogger("portal_tools")

EXCEL_CELL_LIMIT = 32767
EXCEL_MAX_COLUMNS = 16384


@dataclass
class Table:
    """One output table: a CSV file and a sheet in the workbook."""
    title: str            # sheet name (31 characters at most in Excel)
    slug: str             # CSV file suffix
    columns: List[str]
    rows: List[Dict[str, Any]] = field(default_factory=list)
    note: str = ""        # shown in the log, e.g. what was skipped


def safe_text(value: Any) -> Any:
    """Numbers stay numbers; text that Excel would run as a formula gets a leading '."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (list, tuple, set)):
        value = "; ".join(str(v) for v in value if v not in (None, ""))
    text = str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        try:
            float(text)
            return text
        except ValueError:
            text = "'" + text
    return text


def write_csv(path: str, table: Table) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(table.columns)
        for row in table.rows:
            writer.writerow([safe_text(row.get(c, "")) for c in table.columns])


def _sheet_names(tables: List[Table]) -> List[str]:
    names: List[str] = []
    for t in tables:
        base = re.sub(r"[\[\]:*?/\\]", "_", t.title)[:31] or "Sheet"
        name, n = base, 2
        while name.lower() in (x.lower() for x in names):
            suffix = f" ({n})"
            name = base[:31 - len(suffix)] + suffix
            n += 1
        names.append(name)
    return names


def write_excel(path: str, tables: List[Table]) -> bool:
    """One workbook, one sheet per table. Returns False when openpyxl is missing."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        log.warning("openpyxl is not installed, so no Excel file was written (CSV only). "
                    "Install it with: python -m pip install openpyxl")
        return False
    wb = Workbook(write_only=False)
    wb.remove(wb.active)
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="305496")
    for name, table in zip(_sheet_names(tables), tables):
        columns = table.columns
        if len(columns) > EXCEL_MAX_COLUMNS:
            log.warning("Sheet %s has %d columns; Excel keeps the first %d. The CSV file has all of them.",
                        name, len(columns), EXCEL_MAX_COLUMNS)
            columns = columns[:EXCEL_MAX_COLUMNS]
        ws = wb.create_sheet(title=name)
        ws.append(columns)
        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill
        widths = [min(len(str(c)), 40) for c in columns]
        for row in table.rows:
            values = []
            for i, col in enumerate(columns):
                v = safe_text(row.get(col, ""))
                if isinstance(v, str) and len(v) > EXCEL_CELL_LIMIT:
                    v = v[:EXCEL_CELL_LIMIT - 3] + "..."
                values.append(v)
                if i < 200:
                    widths[i] = max(widths[i], min(len(str(v)), 60))
            ws.append(values)
        for i, w in enumerate(widths[:200], start=1):
            ws.column_dimensions[get_column_letter(i)].width = w + 2
        ws.freeze_panes = "B2" if table.slug == "membership_matrix" else "A2"
        if table.rows:
            ws.auto_filter.ref = ws.dimensions
    wb.save(path)
    return True


def write_tables(tables: List[Table], out_dir: str, prefix: str, fmt: str = "both") -> List[str]:
    """Write every table as CSV and/or one workbook. Returns the files written."""
    os.makedirs(out_dir, exist_ok=True)
    written: List[str] = []
    if fmt in ("csv", "both"):
        for t in tables:
            path = os.path.join(out_dir, f"{prefix}_{t.slug}.csv")
            write_csv(path, t)
            written.append(path)
    if fmt in ("excel", "both") and tables:
        path = os.path.join(out_dir, f"{prefix}.xlsx")
        if write_excel(path, tables):
            written.append(path)
    return written
