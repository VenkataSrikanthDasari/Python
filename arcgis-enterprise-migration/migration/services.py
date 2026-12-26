"""Service planning and service definition draft edits.

Pure Python (no arcpy) so naming and the XML edit are unit tested.
"""
from __future__ import annotations

import re
import xml.dom.minidom as minidom
from pathlib import PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Tuple

MAX_SERVICE_NAME = 120


def sanitize_service_name(text: str) -> str:
    """Letters, digits and underscores only; must not start with a digit."""
    name = re.sub(r"[^A-Za-z0-9_]+", "_", str(text or "")).strip("_")
    name = re.sub(r"_+", "_", name)
    if not name:
        name = "Service"
    if name[0].isdigit():
        name = "S_" + name
    return name[:MAX_SERVICE_NAME]


def _join_tags(tags: Any) -> str:
    if isinstance(tags, (list, tuple)):
        return ", ".join(str(t).strip() for t in tags if str(t).strip())
    return str(tags or "")


def plan_services(projects: Iterable[Tuple[str, List[str]]], explicit: List[Dict[str, Any]],
                  defaults: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build the list of services to publish.

    ``projects`` is [(project_rel_path, [map names])]. When ``explicit``
    services are configured only those are published; otherwise one service
    per map: ``<project>`` for a one-map project, ``<project>_<map>`` when it
    has several. Duplicate names get ``_2``, ``_3``...

    ``defaults`` holds ``service_type``, ``metadata`` (summary, tags, ...),
    ``portal_folder`` and ``server_folder``.
    """
    services: List[Dict[str, Any]] = []
    if explicit:
        for svc in explicit:
            name = sanitize_service_name(svc.get("service_name") or
                                         f"{PurePosixPath(str(svc['aprx'])).stem}_{svc['map']}")
            services.append({"aprx": str(svc["aprx"]).replace("\\", "/"), "map": str(svc["map"]),
                             "service_name": name, "_explicit": svc})
    else:
        for rel, maps in projects:
            stem = PurePosixPath(rel).stem
            for map_name in maps:
                raw = stem if len(maps) == 1 else f"{stem}_{map_name}"
                services.append({"aprx": rel, "map": map_name, "service_name": sanitize_service_name(raw),
                                 "_explicit": {}})

    used = set()
    meta_defaults = dict(defaults.get("metadata") or {})
    result = []
    for svc in services:
        base = name = svc["service_name"]
        n = 2
        while name.lower() in used:
            name = sanitize_service_name(f"{base}_{n}")
            n += 1
        used.add(name.lower())
        given = svc.pop("_explicit")
        metadata = dict(meta_defaults)
        for key in ("summary", "tags", "description", "credits", "use_limitations"):
            if given.get(key) not in (None, ""):
                metadata[key] = given[key]
        metadata["tags"] = _join_tags(metadata.get("tags"))
        result.append({
            "aprx": svc["aprx"],
            "map": svc["map"],
            "service_name": name,
            "service_type": str(given.get("service_type") or defaults.get("service_type") or "MAP_IMAGE").upper(),
            "portal_folder": given.get("portal_folder", defaults.get("portal_folder", "")) or "",
            "server_folder": given.get("server_folder", defaults.get("server_folder", "")) or "",
            "metadata": metadata,
        })
    return result


def enable_feature_access(sddraft_path: str, capabilities: str = "Query") -> bool:
    """Turn on the FeatureServer extension in a map image ``.sddraft``.

    Esri's documented pattern: find the ``SVCExtension`` whose ``TypeName``
    is ``FeatureServer``, set ``Enabled`` to true and set its
    ``WebCapabilities``. Returns True when the extension was found.
    """
    doc = minidom.parse(sddraft_path)
    found = False
    for type_name in doc.getElementsByTagName("TypeName"):
        if not type_name.firstChild or type_name.firstChild.data != "FeatureServer":
            continue
        extension = type_name.parentNode
        for enabled in extension.getElementsByTagName("Enabled"):
            if enabled.parentNode is extension and enabled.firstChild is not None:
                enabled.firstChild.data = "true"
                found = True
        if capabilities:
            for prop in extension.getElementsByTagName("PropertySetProperty"):
                keys = prop.getElementsByTagName("Key")
                values = prop.getElementsByTagName("Value")
                if keys and keys[0].firstChild and keys[0].firstChild.data == "WebCapabilities" and values:
                    if values[0].firstChild is not None:
                        values[0].firstChild.data = capabilities
                    else:
                        values[0].appendChild(doc.createTextNode(capabilities))
    if found:
        with open(sddraft_path, "w", encoding="utf-8") as fh:
            doc.writexml(fh)
    return found


def classify_outputs(outputs: List[Any]) -> Dict[str, List[str]]:
    """Split UploadServiceDefinition outputs into URLs and portal item ids."""
    urls, item_ids = [], []
    for value in outputs:
        text = str(value or "").strip()
        if text.lower().startswith("http"):
            urls.append(text)
        elif re.fullmatch(r"[0-9a-fA-F]{32}", text):
            item_ids.append(text.lower())
    return {"urls": urls, "item_ids": item_ids}


def guess_service_url(server_url: str, folder: str, name: str, kind: str = "MapServer") -> str:
    base = server_url.rstrip("/")
    path = f"{folder.strip('/')}/{name}" if folder else name
    return f"{base}/rest/services/{path}/{kind}"


def service_urls_for(record: Dict[str, Any], server_url: Optional[str]) -> List[str]:
    """URLs to check for a published service: upload outputs first,
    otherwise the conventional REST URL."""
    urls = [u for u in record.get("urls", []) if "/rest/services/" in u]
    if not urls and server_url and record.get("service_type") != "HOSTED_FEATURE":
        urls = [guess_service_url(server_url, record.get("server_folder", ""), record["item"])]
        if record.get("service_type") == "MAP_IMAGE_WITH_FEATURE":
            urls.append(guess_service_url(server_url, record.get("server_folder", ""),
                                          record["item"], "FeatureServer"))
    return urls
