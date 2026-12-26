"""A stand-in portal, ArcGIS Server and third-party web server, over real HTTP.

``Site`` runs two local HTTP servers:

* ``portal`` on 127.0.0.1 - the portal (/portal/sharing/rest/...) and its
  federated server (/server/rest/services/...), same host.
* ``other`` on localhost - a third-party host (WMS, tiles, KML and a public
  ArcGIS service). Tokens must never arrive here.

Every request is recorded (host, path, params) so tests can check which ones
carried a token.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

USER, PASSWORD = "gisadmin", "s3cret"
ORG = "ORG123"


def _layer_json(name: str) -> Dict[str, Any]:
    return {"currentVersion": 11.3, "name": name, "type": "Feature Layer"}


class Site:
    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        self.lock = threading.Lock()
        self.tokens_issued = 0
        self.expire_first_search = False   # answer 498 once, to test sign-in refresh
        self.search_total_override: Optional[int] = None
        self.portal = self._start("127.0.0.1")
        self.other = self._start("localhost")
        self.p = f"http://127.0.0.1:{self.portal.server_address[1]}"
        self.o = f"http://localhost:{self.other.server_address[1]}"
        self.closed_port_url = "http://127.0.0.1:9/arcgis/rest/services/Gone/MapServer"
        self.portal_url = self.p + "/portal"
        self.server = self.p + "/server/rest/services"

    # -- servers ---------------------------------------------------------------
    def _start(self, host: str) -> ThreadingHTTPServer:
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:  # quiet
                pass

            def _params(self) -> Dict[str, str]:
                parts = urllib.parse.urlsplit(self.path)
                params = dict(urllib.parse.parse_qsl(parts.query))
                if self.command == "POST":
                    n = int(self.headers.get("Content-Length") or 0)
                    params.update(urllib.parse.parse_qsl(self.rfile.read(n).decode()))
                return params

            def _handle(self) -> None:
                parts = urllib.parse.urlsplit(self.path)
                params = self._params()
                with site.lock:
                    site.requests.append({"host": host, "path": parts.path, "params": params,
                                          "method": self.command,
                                          "referer": self.headers.get("Referer", "")})
                status, ctype, body = site.route(host, parts.path, params)
                if isinstance(body, (dict, list)):
                    body = json.dumps(body).encode()
                elif isinstance(body, str):
                    body = body.encode()
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", body.decode())
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_GET = do_POST = _handle

        server = ThreadingHTTPServer((host if host != "localhost" else "localhost", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def close(self) -> None:
        for s in (self.portal, self.other):
            s.shutdown()
            s.server_close()

    def tokens_seen(self, host: str) -> List[str]:
        return [r["path"] for r in self.requests if r["host"] == host and r["params"].get("token")]

    # -- content -----------------------------------------------------------------
    def items(self) -> List[Dict[str, Any]]:
        base = {"owner": USER, "access": "org", "created": 1700000000000, "modified": 1760000000000,
                "numViews": 5}
        return [
            dict(base, id="m1", title="Pipeline Ops", type="Web Map", ownerFolder="f1"),
            dict(base, id="m2", title="=Field Map", type="Web Map", ownerFolder=None, access="public"),
            dict(base, id="app1", title="Ops Viewer", type="Web Mapping Application"),
            dict(base, id="m4", title="Locked map", type="Web Map", owner="jsmith", access="private"),
        ]

    def map_data(self, item_id: str) -> Optional[Dict[str, Any]]:
        s, o = self.server, self.o
        if item_id == "m1":
            return {
                "operationalLayers": [
                    {"id": "a", "title": "Pipes", "layerType": "ArcGISFeatureLayer",
                     "url": f"{s}/Pipes/FeatureServer/0"},
                    {"id": "g", "title": "Assets", "layerType": "GroupLayer", "layers": [
                        {"id": "b", "title": "Valves", "layerType": "ArcGISFeatureLayer",
                         "url": f"{s}/Pipes/FeatureServer/1/"},
                        {"id": "c", "title": "Secure", "layerType": "ArcGISMapServiceLayer",
                         "url": f"{s}/Secure/MapServer"},
                    ]},
                    {"id": "d", "title": "Sketch", "featureCollection": {"layers": []}},
                    {"id": "e", "title": "Slow", "layerType": "ArcGISMapServiceLayer",
                     "url": f"{s}/Slow/MapServer"},
                    {"id": "f", "title": "Missing", "layerType": "ArcGISFeatureLayer",
                     "url": f"{s}/Missing/FeatureServer/0"},
                    {"id": "w", "title": "Weather", "layerType": "WMS", "url": f"{o}/wms"},
                    {"id": "x", "title": "Edits", "layerType": "ArcGISFeatureLayer",
                     "url": f"{s}/Pipes/FeatureServer/0/applyEdits"},
                ],
                "baseMap": {"title": "Company Basemap", "baseMapLayers": [
                    {"id": "vt", "title": "Streets", "layerType": "VectorTileLayer", "itemId": "itemVT"},
                    {"id": "ref", "title": "Labels", "layerType": "WebTiledLayer", "isReference": True,
                     "templateUrl": f"{o}/tiles/{{level}}/{{col}}/{{row}}.png"},
                ]},
                "tables": [{"id": "t", "title": "Inspections", "url": f"{s}/Pipes/FeatureServer/2"}],
            }
        if item_id == "m2":
            return {
                "operationalLayers": [
                    {"id": "a", "title": "Pipes", "layerType": "ArcGISFeatureLayer",
                     "url": f"{s}/Pipes/FeatureServer/0"},
                    {"id": "h", "title": "Hang", "layerType": "ArcGISMapServiceLayer",
                     "url": f"{s}/Hang/MapServer"},
                    {"id": "br", "title": "Broken", "layerType": "ArcGISMapServiceLayer",
                     "url": f"{s}/Broken/MapServer"},
                    {"id": "li", "title": "Login", "layerType": "ArcGISMapServiceLayer",
                     "url": f"{s}/Login/MapServer"},
                    {"id": "pub", "title": "Public", "layerType": "ArcGISMapServiceLayer",
                     "url": f"{o}/arcgis/rest/services/Public/MapServer"},
                    {"id": "mv", "title": "Moved", "layerType": "ArcGISMapServiceLayer",
                     "url": f"{s}/Moved/MapServer"},
                    {"id": "k", "title": "Wells KML", "layerType": "KML", "url": f"{o}/data.kml"},
                    {"id": "gone", "title": "Gone", "layerType": "ArcGISMapServiceLayer",
                     "url": self.closed_port_url},
                ],
                "baseMap": {"title": "OSM", "baseMapLayers": [
                    {"id": "osm", "title": "OpenStreetMap", "layerType": "OpenStreetMap"}]},
            }
        return None

    # -- routing -------------------------------------------------------------------
    def route(self, host: str, path: str, params: Dict[str, str]) -> Tuple[int, str, Any]:
        js = "application/json"
        if host == "localhost":
            if path == "/wms":
                if params.get("SERVICE") == "WMS" and params.get("REQUEST") == "GetCapabilities":
                    return 200, "text/xml", "<WMS_Capabilities version='1.3.0'/>"
                return 200, "text/xml", "<ServiceExceptionReport><ServiceException>bad</ServiceException>"
            if path == "/tiles/0/0/0.png":
                return 200, "image/png", b"\x89PNG"
            if path == "/data.kml":
                return 200, "application/vnd.google-earth.kml+xml", "<kml/>"
            if path == "/arcgis/rest/services/Public/MapServer":
                return 200, js, {"currentVersion": 11.1, "mapName": "Public"}
            return 404, "text/plain", "not found"

        token = params.get("token", "")
        if path == "/portal/sharing/rest/generateToken":
            if params.get("username") == USER and params.get("password") == PASSWORD:
                with self.lock:
                    self.tokens_issued += 1
                    n = self.tokens_issued
                return 200, js, {"token": f"tok{n}", "expires": 0}
            return 200, js, {"error": {"code": 400, "message": "Unable to generate token.",
                                       "details": ["Invalid username or password."]}}
        if path.startswith("/portal/sharing/rest/"):
            if not token.startswith("tok"):
                return 200, js, {"error": {"code": 499, "message": "Token Required"}}
            return self.portal_route(path[len("/portal/sharing/rest/"):], params)
        if path.startswith("/server/rest/services/"):
            return self.server_route(path[len("/server/rest/services/"):].rstrip("/"), token)
        return 404, "text/plain", "not found"

    def portal_route(self, rest: str, params: Dict[str, str]) -> Tuple[int, str, Any]:
        js = "application/json"
        if rest == "portals/self":
            return 200, js, {"id": ORG, "name": "Pipeline Co", "isPortal": True,
                             "user": {"username": USER, "role": "org_admin"}}
        if rest == "portals/self/servers":
            return 200, js, {"servers": [{"url": self.p + "/server", "adminUrl": self.p + "/server"}]}
        if rest == "search":
            if self.expire_first_search:
                self.expire_first_search = False
                return 200, js, {"error": {"code": 498, "message": "Invalid token."}}
            q = params.get("q", "")
            assert 'type:"Web Map"' in q and f"orgid:{ORG}" in q, q
            results = [i for i in self.items() if "Web Map" in i["type"]]  # fuzzy, like the real API
            if 'owner:"' in q:
                owner = q.split('owner:"', 1)[1].split('"', 1)[0]
                results = [i for i in results if i["owner"] == owner]
            start, num = int(params.get("start", 1)), int(params.get("num", 10))
            page = results[start - 1:start - 1 + num]
            nxt = start + num if start - 1 + num < len(results) else -1
            total = self.search_total_override if self.search_total_override and 'owner:"' not in q \
                else len(results)
            return 200, js, {"total": total, "start": start, "num": num, "nextStart": nxt,
                             "results": page}
        if rest == "portals/self/users":
            return 200, js, {"users": [{"username": USER}, {"username": "jsmith"}], "nextStart": -1}
        if rest == f"content/users/{USER}":
            return 200, js, {"folders": [{"id": "f1", "title": "Ops"}], "items": []}
        if rest.startswith("content/users/"):
            return 200, js, {"error": {"code": 403, "message": "You do not have permissions"}}
        if rest == "content/items/itemVT":
            return 200, js, {"id": "itemVT", "type": "Vector Tile Service",
                             "url": self.server + "/Hosted/Basemap/VectorTileServer"}
        if rest.startswith("content/items/"):
            parts = rest.split("/")
            item_id = parts[2]
            if len(parts) == 4 and parts[3] == "data":
                if item_id == "m4":
                    return 200, js, {"error": {"code": 403, "message": "You do not have access to "
                                               "this resource or operation."}}
                data = self.map_data(item_id)
                return (200, js, data) if data else (200, js, {"error": {"code": 400,
                                                                         "message": "Item not found"}})
            match = [i for i in self.items() if i["id"] == item_id]
            return (200, js, match[0]) if match else (200, js, {"error": {"code": 400,
                                                                            "message": "Item not found"}})
        return 200, js, {"error": {"code": 400, "message": f"Unknown {rest}"}}

    def server_route(self, rest: str, token: str) -> Tuple[int, str, Any]:
        js = "application/json"
        if rest.startswith("Pipes/FeatureServer"):
            return 200, js, _layer_json(rest)
        if rest == "Secure/MapServer":
            if not token.startswith("tok"):
                return 200, js, {"error": {"code": 499, "message": "Token Required", "details": []}}
            return 200, js, {"mapName": "Secure"}
        if rest == "Slow/MapServer":
            time.sleep(0.35)
            return 200, js, {"mapName": "Slow"}
        if rest == "Hang/MapServer":
            time.sleep(2.0)
            return 200, js, {"mapName": "Hang"}
        if rest.startswith("Missing/FeatureServer"):
            return 200, js, {"error": {"code": 400, "message": "Invalid URL", "details": ["Invalid URL"]}}
        if rest == "Broken/MapServer":
            return 500, "text/html", "<html>Server Error</html>"
        if rest == "Login/MapServer":
            return 200, "text/html", "<html><body>Sign in to ArcGIS</body></html>"
        if rest == "Moved/MapServer":  # moved to another host
            return 301, "text/html", self.o + "/arcgis/rest/services/Public/MapServer?f=json"
        if rest == "Hosted/Basemap/VectorTileServer":
            return 200, js, {"currentVersion": 11.3, "name": "Basemap"}
        return 404, "text/plain", "not found"
