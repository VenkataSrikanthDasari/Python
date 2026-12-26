"""Find source documents and plan where each converted project goes.

Pure Python (no arcpy), so it is covered by the unit tests.
"""
from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Sequence

DOC_EXTENSIONS = (".mxd", ".mapx", ".aprx")


@dataclass(frozen=True)
class Document:
    """One source map document."""

    path: str   # absolute path on disk
    root: str   # the source folder it was found under
    rel: str    # path relative to the root, forward slashes; used as the item id
    ext: str    # lower-case extension, e.g. ".mxd"

    @property
    def item_id(self) -> str:
        return self.rel


def _matches(rel_posix: str, patterns: Sequence[str]) -> bool:
    # Match case-insensitively against "/<rel>" so a pattern like
    # "*/archive/*" also catches a top-level "archive" folder.
    rel = rel_posix.lower()
    candidates = (rel, "/" + rel, rel.rsplit("/", 1)[-1])
    for pattern in patterns:
        pat = pattern.lower().replace("\\", "/")
        if any(fnmatch.fnmatch(c, pat) for c in candidates):
            return True
    return False


def _label(root: Path) -> str:
    """A safe folder name for a source root (used with several roots)."""
    text = root.name or str(root).strip("\\/").replace(":", "")
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text) or "source"


def discover_documents(
    folders: Iterable[Path],
    include: Sequence[str],
    exclude: Sequence[str],
    recursive: bool = True,
) -> List[Document]:
    """Walk the source folders and return matching documents, sorted.

    With more than one source folder, each document's ``rel`` is prefixed
    with that folder's name so outputs from different roots never collide.
    """
    folders = [Path(f) for f in folders]
    multi = len(folders) > 1
    labels: Dict[str, str] = {}
    used = set()
    for root in folders:
        label = _label(root)
        base, n = label, 2
        while label.lower() in used:
            label = f"{base}_{n}"
            n += 1
        used.add(label.lower())
        labels[str(root)] = label

    docs: List[Document] = []
    for root in folders:
        if not root.is_dir():
            raise FileNotFoundError(f"Source folder not found or not a folder: {root}")
        walker = os.walk(root) if recursive else [(str(root), [], os.listdir(root))]
        for dirpath, dirnames, filenames in walker:
            dirnames.sort()
            for filename in sorted(filenames):
                ext = os.path.splitext(filename)[1].lower()
                if ext not in DOC_EXTENSIONS:
                    continue
                full = Path(dirpath) / filename
                if not full.is_file():
                    continue
                rel = PurePosixPath(*full.relative_to(root).parts).as_posix()
                if not _matches(rel, include) or _matches(rel, exclude):
                    continue
                if multi:
                    rel = f"{labels[str(root)]}/{rel}"
                docs.append(Document(path=str(full), root=str(root), rel=rel, ext=ext))
    docs.sort(key=lambda d: d.rel.lower())
    return docs


def plan_output_names(docs: Sequence[Document]) -> Dict[str, str]:
    """Map each document's ``rel`` to a relative ``.aprx`` output path.

    ``Maps/Pipeline.mxd`` becomes ``Maps/Pipeline.aprx``. When two sources
    would produce the same output (``Pipeline.mxd`` and ``Pipeline.mapx`` in
    one folder, compared case-insensitively), the extension is added to the
    name: ``Pipeline_mxd.aprx`` and ``Pipeline_mapx.aprx``.
    """
    def base(doc: Document) -> str:
        return str(PurePosixPath(doc.rel).with_suffix(".aprx"))

    groups: Dict[str, List[Document]] = {}
    for doc in docs:
        groups.setdefault(base(doc).lower(), []).append(doc)

    plan: Dict[str, str] = {}
    taken = set()
    for doc in docs:
        out = base(doc)
        if len(groups[out.lower()]) > 1:
            p = PurePosixPath(doc.rel)
            out = str(p.with_name(f"{p.stem}_{doc.ext.lstrip('.')}.aprx"))
        candidate, n = out, 2
        while candidate.lower() in taken:
            p = PurePosixPath(out)
            candidate = str(p.with_name(f"{p.stem}_{n}.aprx"))
            n += 1
        taken.add(candidate.lower())
        plan[doc.rel] = candidate
    return plan


def find_projects(folder: Path) -> List[str]:
    """Relative paths (forward slashes) of every .aprx under ``folder``.

    Skips Pro's ``.backups`` folders and temporary files.
    """
    folder = Path(folder)
    if not folder.is_dir():
        return []
    found = []
    for path in folder.rglob("*.aprx"):
        rel = PurePosixPath(*path.relative_to(folder).parts).as_posix()
        if _matches(rel, ["*/.backups/*", "*/~*"]):
            continue
        found.append(rel)
    return sorted(found, key=str.lower)


def filter_items(item_ids: Sequence[str], only: Sequence[str]) -> List[str]:
    """Keep items matching any ``--only`` glob (all items when none given)."""
    if not only:
        return list(item_ids)
    return [i for i in item_ids if _matches(i, only)]
