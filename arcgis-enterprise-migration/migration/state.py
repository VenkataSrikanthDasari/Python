"""Run status tracking.

``RunState`` keeps one record per (step, item) in a JSON file so a batch
can be stopped and resumed: items finished in an earlier run are skipped
unless ``--force`` is given. ``RowCache`` keeps each item's report rows in
its own small JSON file, so a resumed run can still write complete CSVs.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

# Status values used across all steps.
PENDING = "pending"
RUNNING = "running"
DONE = "done"            # finished, nothing to look at
WARNING = "warning"      # finished, but something needs a look
FAILED = "failed"
SKIPPED = "skipped"      # deliberately not processed (filtered, not applicable)
DRY_RUN = "dry_run"      # planned/analyzed only, nothing written

FINISHED_OK = (DONE, WARNING)
ALL_STATUSES = (PENDING, RUNNING, DONE, WARNING, FAILED, SKIPPED, DRY_RUN)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def atomic_write_text(path: Path, text: str) -> None:
    """Write a file so a crash never leaves it half written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def item_key(step: str, item_id: str) -> str:
    return f"{step}::{item_id}"


class RunState:
    """Persistent per-item status for every step."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.data: Dict[str, Any] = {"items": {}, "runs": []}
        if self.path.is_file():
            with open(self.path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            self.data["items"] = loaded.get("items", {})
            self.data["runs"] = loaded.get("runs", [])
        # An item still marked "running" means the previous run stopped
        # mid-item. It did not finish, so it will be processed again.
        for record in self.data["items"].values():
            if record.get("status") == RUNNING:
                record["status"] = PENDING
                record["message"] = "interrupted in an earlier run; will retry"

    # -- runs -------------------------------------------------------------
    def begin_run(self, run_id: str, steps: List[str], dry_run: bool) -> None:
        self.data["runs"].append(
            {"run_id": run_id, "steps": steps, "dry_run": dry_run, "started": now_iso(), "finished": None}
        )
        self.save()

    def end_run(self, run_id: str, summary: Dict[str, Any]) -> None:
        for run in reversed(self.data["runs"]):
            if run.get("run_id") == run_id:
                run["finished"] = now_iso()
                run["summary"] = summary
                break
        self.save()

    # -- items ------------------------------------------------------------
    def get(self, step: str, item_id: str) -> Optional[Dict[str, Any]]:
        return self.data["items"].get(item_key(step, item_id))

    def is_finished_ok(self, step: str, item_id: str) -> bool:
        record = self.get(step, item_id)
        return bool(record) and record.get("status") in FINISHED_OK

    def start(self, step: str, item_id: str, **info: Any) -> None:
        with self._lock:
            key = item_key(step, item_id)
            record = self.data["items"].get(key, {})
            record.update(
                {"step": step, "item": item_id, "status": RUNNING, "started": now_iso(),
                 "finished": None, "message": ""}
            )
            record.update(info)
            record["attempts"] = int(record.get("attempts", 0)) + 1
            self.data["items"][key] = record
        self.save()

    def finish(self, step: str, item_id: str, status: str, message: str = "", **outputs: Any) -> None:
        if status not in ALL_STATUSES:
            raise ValueError(f"Unknown status: {status}")
        with self._lock:
            key = item_key(step, item_id)
            record = self.data["items"].get(key, {"step": step, "item": item_id})
            record.update({"status": status, "finished": now_iso(), "message": message})
            record.update(outputs)
            self.data["items"][key] = record
        self.save()

    def items(self, step: Optional[str] = None) -> List[Dict[str, Any]]:
        records = list(self.data["items"].values())
        if step:
            records = [r for r in records if r.get("step") == step]
        return sorted(records, key=lambda r: (r.get("step", ""), r.get("item", "")))

    def counts(self, step: Optional[str] = None) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for record in self.items(step):
            result[record["status"]] = result.get(record["status"], 0) + 1
        return result

    def save(self) -> None:
        with self._lock:
            text = json.dumps(self.data, indent=2, sort_keys=True, default=str)
        atomic_write_text(self.path, text)


class RowCache:
    """Per-item report rows kept on disk, combined into one CSV at the end."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def _file(self, item_id: str) -> Path:
        digest = hashlib.sha1(item_id.encode("utf-8")).hexdigest()[:16]
        return self.folder / f"{digest}.json"

    def put(self, item_id: str, rows: List[Dict[str, Any]]) -> None:
        payload = {"item": item_id, "rows": rows}
        atomic_write_text(self._file(item_id), json.dumps(payload, default=str))

    def has(self, item_id: str) -> bool:
        return self._file(item_id).is_file()

    def get(self, item_id: str) -> List[Dict[str, Any]]:
        path = self._file(item_id)
        if not path.is_file():
            return []
        with open(path, encoding="utf-8") as fh:
            return json.load(fh).get("rows", [])

    def all_rows(self, item_ids: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        """Rows for the given items (or every cached item), in item order."""
        rows: List[Dict[str, Any]] = []
        if item_ids is not None:
            for item_id in item_ids:
                rows.extend(self.get(item_id))
            return rows
        payloads = []
        for path in self.folder.glob("*.json"):
            with open(path, encoding="utf-8") as fh:
                payloads.append(json.load(fh))
        for payload in sorted(payloads, key=lambda p: p.get("item", "")):
            rows.extend(payload.get("rows", []))
        return rows


def write_csv(path: Path, rows: List[Dict[str, Any]], columns: Optional[List[str]] = None) -> Path:
    """Write rows to CSV (UTF-8 with BOM so Excel opens it cleanly)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if columns is None:
        columns = []
        for row in rows:
            for key in row:
                if key not in columns:
                    columns.append(key)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: _cell(row.get(k)) for k in columns})
    os.replace(tmp, path)
    return path


def _cell(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    return "" if value is None else value
