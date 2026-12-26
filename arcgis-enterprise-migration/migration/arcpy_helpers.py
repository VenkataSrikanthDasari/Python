"""Thin wrappers around arcpy used by several steps.

arcpy is imported lazily so the rest of the package (and the unit tests)
can be imported on a machine without ArcGIS Pro.
"""
from __future__ import annotations

import copy
import os
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .log import get_logger

_ARCPY = None
log = get_logger("arcpy")


def get_arcpy():
    """Import arcpy once, with a clear message when it is missing."""
    global _ARCPY
    if _ARCPY is None:
        try:
            import arcpy  # noqa: F401  (ships with ArcGIS Pro)
        except ImportError as exc:
            raise RuntimeError(
                "arcpy is not available. Run this with ArcGIS Pro's Python, for example:\n"
                '  "C:\\Program Files\\ArcGIS\\Pro\\bin\\Python\\scripts\\propy.bat" run_migration.py ...'
            ) from exc
        _ARCPY = arcpy
    return _ARCPY


def safe_get(obj: Any, name: str, default: Any = None) -> Any:
    """getattr that also swallows arcpy's errors on unsupported properties."""
    try:
        return getattr(obj, name)
    except Exception:  # arcpy raises various errors for unsupported props
        return default


def supports(obj: Any, prop: str) -> bool:
    try:
        return bool(obj.supports(prop))
    except Exception:
        return False


def _uri(item: Any) -> Optional[str]:
    try:
        return item.getDefinition("V3").uRI
    except Exception:
        return None


def open_as_project(doc_path: str, template: Optional[str], include_layout: bool = True,
                    remove_template_items: bool = True):
    """Return an ``ArcGISProject`` holding the document's maps.

    * ``.aprx`` opens directly.
    * ``.mxd`` / ``.mapx`` are imported into a fresh in-memory copy of the
      template project. The template file itself is never saved.

    Callers save with ``aprx.saveACopy(...)`` and must not call ``save()``.
    """
    arcpy = get_arcpy()
    ext = os.path.splitext(doc_path)[1].lower()
    if ext == ".aprx":
        return arcpy.mp.ArcGISProject(doc_path)
    if not template:
        raise RuntimeError(f"A template .aprx is required to import {ext} files (convert.template_aprx).")
    if not os.path.isfile(template):
        raise RuntimeError(f"Template project not found: {template}")

    aprx = arcpy.mp.ArcGISProject(template)
    before_maps = {_uri(m) for m in aprx.listMaps()}
    before_layouts = {_uri(l) for l in aprx.listLayouts()}

    if ext == ".mxd":
        aprx.importDocument(doc_path, include_layout)
    else:  # .mapx (no layout to include)
        aprx.importDocument(doc_path)

    if remove_template_items:
        # Drop maps and layouts that came with the template, identified by
        # their CIM URI so an imported map with the same name is kept.
        if None in before_maps or None in before_layouts:
            log.warning("Could not read template item URIs; template maps/layouts are kept.")
        else:
            for lyt in aprx.listLayouts():
                if _uri(lyt) in before_layouts:
                    aprx.deleteItem(lyt)
            for m in aprx.listMaps():
                if _uri(m) in before_maps:
                    aprx.deleteItem(m)
    return aprx


def iter_data_objects(aprx) -> Iterator[Tuple[Any, Any, str]]:
    """Yield (map, layer_or_table, kind) for every layer and standalone table."""
    for m in aprx.listMaps():
        for lyr in m.listLayers():
            yield m, lyr, "layer"
        for tbl in m.listTables():
            yield m, tbl, "table"


def describe_object(obj: Any, kind: str) -> Dict[str, Any]:
    """Common, safe-to-read facts about a layer or table."""
    info: Dict[str, Any] = {
        "kind": kind,
        "name": safe_get(obj, "name", ""),
        "long_name": safe_get(obj, "longName", safe_get(obj, "name", "")),
        "is_group": bool(safe_get(obj, "isGroupLayer", False)),
        "is_web": bool(safe_get(obj, "isWebLayer", False)),
        "is_basemap": bool(safe_get(obj, "isBasemapLayer", False)),
        "is_broken": bool(safe_get(obj, "isBroken", False)),
        "supports_datasource": supports(obj, "DATASOURCE") if kind == "layer" else True,
    }
    info["data_source"] = safe_get(obj, "dataSource", "") if info["supports_datasource"] else ""
    if kind == "table" or supports(obj, "DEFINITIONQUERY"):
        info["definition_query"] = safe_get(obj, "definitionQuery", "") or ""
    else:
        info["definition_query"] = ""
    return info


def connection_properties(obj: Any) -> Optional[Dict[str, Any]]:
    cp = safe_get(obj, "connectionProperties", None)
    return copy.deepcopy(cp) if isinstance(cp, dict) else None


# -- query layers (CIM) ------------------------------------------------------

def _data_connection(cim: Any) -> Any:
    # Feature layers keep it under featureTable; standalone tables hold it
    # directly.
    table = safe_get(cim, "featureTable")
    if table is not None:
        return safe_get(table, "dataConnection")
    return safe_get(cim, "dataConnection")


def get_query_sql(obj: Any) -> Optional[str]:
    """SQL of a query layer, or None when the object is not a query layer."""
    try:
        cim = obj.getDefinition("V3")
    except Exception:
        return None
    dc = _data_connection(cim)
    if dc is not None and type(dc).__name__ == "CIMSqlQueryDataConnection":
        return safe_get(dc, "sqlQuery", "") or ""
    return None


def set_query_sql(obj: Any, sql: str) -> bool:
    """Write a new SQL statement into a query layer. Returns True on success."""
    cim = obj.getDefinition("V3")
    dc = _data_connection(cim)
    if dc is None or type(dc).__name__ != "CIMSqlQueryDataConnection":
        return False
    dc.sqlQuery = sql
    obj.setDefinition(cim)
    return True


# -- target workspaces ---------------------------------------------------------

def list_workspace_datasets(workspace: str) -> List[str]:
    """Full paths of feature classes, tables and rasters in a workspace,
    including those inside feature datasets."""
    arcpy = get_arcpy()
    if not arcpy.Exists(workspace):
        raise RuntimeError(f"Target workspace does not exist or cannot be opened: {workspace}")
    paths: List[str] = []
    for dirpath, _dirnames, filenames in arcpy.da.Walk(
            workspace, datatype=["FeatureClass", "Table", "RasterDataset", "MosaicDataset"]):
        for name in filenames:
            paths.append(os.path.join(dirpath, name))
    return paths


class ConnectionProbe:
    """Builds the exact ``connectionProperties`` arcpy uses for a dataset.

    Rather than guessing the dict for a new enterprise geodatabase (keys,
    authentication, encrypted password), the probe adds the target dataset
    to a temporary map, reads the layer's ``connectionProperties`` and
    removes the map again. Results are cached for the whole run.
    """

    PROBE_MAP = "__migration_repath_probe__"

    def __init__(self) -> None:
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._workspace_cache: Dict[str, Dict[str, Any]] = {}

    def for_dataset(self, aprx, full_path: str) -> Dict[str, Any]:
        key = os.path.normcase(full_path)
        if key not in self._cache:
            self._cache[key] = self._probe(aprx, full_path)
        return copy.deepcopy(self._cache[key])

    def for_workspace(self, aprx, workspace: str, any_dataset_path: str) -> Dict[str, Any]:
        """Connection of a workspace (used for query layers, whose dataset
        is a query rather than a table)."""
        key = os.path.normcase(workspace)
        if key not in self._workspace_cache:
            self._workspace_cache[key] = self.for_dataset(aprx, any_dataset_path)
        return copy.deepcopy(self._workspace_cache[key])

    def _probe(self, aprx, full_path: str) -> Dict[str, Any]:
        arcpy = get_arcpy()
        if not arcpy.Exists(full_path):
            raise RuntimeError(f"Target dataset not found: {full_path}")
        probe_map = aprx.createMap(self.PROBE_MAP, "MAP")
        try:
            added = probe_map.addDataFromPath(full_path)
            cp = safe_get(added, "connectionProperties", None)
            if not isinstance(cp, dict):
                raise RuntimeError(f"Could not read connection properties of {full_path}")
            return copy.deepcopy(cp)
        finally:
            aprx.deleteItem(probe_map)
