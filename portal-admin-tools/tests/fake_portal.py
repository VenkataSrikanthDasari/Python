"""A stand-in ArcGIS Enterprise portal with canned answers.

``FakePortal.post`` behaves like a transport (used in-process); ``serve``
puts the same answers behind a real HTTP server.
"""
from __future__ import annotations

import datetime as dt
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional

TOKEN = "tok123"
NOW = dt.datetime(2026, 12, 25, 12, 0, tzinfo=dt.timezone.utc)
ORG = "0123456789ABCDEF"


def ago(days: int) -> int:
    return int((NOW - dt.timedelta(days=days)).timestamp() * 1000)


def _user(name, full, role, type_id, last_days, role_id=None, disabled=False, provider="arcgis", **kw):
    u = {"username": name, "fullName": full, "email": f"{name}@example.com", "role": role,
         "userLicenseTypeId": type_id, "level": "2", "provider": provider, "disabled": disabled,
         "created": ago(800), "modified": ago(10), "storageUsage": 5 * 1024 * 1024,
         "storageQuota": 2 * 1024 * 1024 * 1024, "lastLogin": ago(last_days) if last_days is not None else -1,
         "tags": ["pipeline"]}
    if role_id:
        u["roleId"] = role_id
    u.update(kw)
    return u


USERS = [
    _user("gisadmin", "GIS Admin", "org_admin", "creatorUT", 1),
    _user("jsmith", "=Jane Smith", "org_publisher", "GISProfessionalAdvUT", 30),
    _user("viewer1", "Vera Viewer", "org_user", "viewerUT", None, role_id="iAAAAAAAAAAAAAAA"),
    _user("fieldtech", "Field Tech", "org_user", "fieldWorkerUT", 200, role_id="rCustom1"),
    _user("olduser", "Old User", "org_user", "creatorUT", 400, disabled=True),
    _user("addison", "Addison Lee", "org_user", "creatorUT", 100, provider="enterprise",
          idpUsername="CORP\\alee"),
    _user("mark_smith", "Mark Smith", "org_user", "creatorUT", 95),
]

GROUPS = [
    {"id": "g1", "title": "Pipeline Editors", "owner": "gisadmin", "access": "org", "created": ago(500),
     "modified": ago(20), "isInvitationOnly": True, "isViewOnly": False,
     "capabilities": ["updateitemcontrol"], "membershipAccess": "org", "tags": ["edit"],
     "snippet": "Editors", "protected": True},
    {"id": "g2", "title": "Viewers", "owner": "jsmith", "access": "public", "created": ago(300),
     "modified": ago(5), "capabilities": [], "providerGroupName": "CN=GIS Viewers"},
    {"id": "g3", "title": "Viewers", "owner": "gisadmin", "access": "private", "created": ago(100),
     "modified": ago(100), "capabilities": []},
]
MEMBERS = {
    "g1": {"owner": "gisadmin", "admins": ["gisadmin", "jsmith"], "users": ["fieldtech", "addison"]},
    "g2": {"owner": "jsmith", "admins": ["jsmith"], "users": ["viewer1", "olduser", "exuser"]},
    "g3": {"owner": "gisadmin", "admins": ["gisadmin"], "users": []},
}

CONTENT = {  # user -> {folder id: (title, [items])}; "" is the root folder
    "gisadmin": {
        "": ("", [
            {"id": "i1", "title": "Pipelines Web Map", "type": "Web Map", "access": "public",
             "size": 2 * 1024 * 1024, "numViews": 120, "created": ago(400), "modified": ago(3),
             "tags": ["pipe"], "contentStatus": "org_authoritative"},
            {"id": "i2", "title": "Valves", "type": "Feature Service", "access": "shared",
             "size": 10 * 1024 * 1024, "numViews": 50, "created": ago(400), "modified": ago(40),
             "url": "https://gis.example.com/server/rest/services/Hosted/Valves/FeatureServer"},
            {"id": "i3", "title": "=SUM(A1)", "type": "Web Map", "access": "private", "size": -1,
             "numViews": 0, "created": ago(10), "modified": ago(10)},
        ]),
        "f1": ("Ops", [
            {"id": "i4", "title": "Ops Dashboard", "type": "Dashboard", "access": "org", "size": 1024,
             "numViews": 9, "created": ago(30), "modified": ago(2), "protected": True},
            {"id": "i5", "title": "Ops App", "type": "Web Experience", "access": "shared", "size": 2048,
             "numViews": 4, "created": ago(30), "modified": ago(2)},
        ]),
    },
    "jsmith": {"": ("", [{"id": "i6", "title": "Survey", "type": "Form", "access": "shared",
                           "size": 4096, "numViews": 7, "created": ago(60), "modified": ago(60)}])},
}
ITEM_GROUPS = {"i2": ["g1"], "i5": ["g1", "g2"], "i6": ["g2"]}
GROUP_ITEMS = {"g1": 2, "g2": 2, "g3": 0}

ROLES = [{"id": "rCustom1", "name": "Field Editor", "description": "Edit in the field",
          "created": ago(700), "modified": ago(70)}]
PRIVILEGES = {"rCustom1": ["portal:user:joinGroup", "features:user:edit", "portal:user:viewOrgUsers"]}
USER_TYPES = [{"id": "creatorUT", "name": "Creator"}, {"id": "viewerUT", "name": "Viewer"},
              {"id": "fieldWorkerUT", "name": "Mobile Worker"},
              {"id": "GISProfessionalAdvUT", "name": "GIS Professional Advanced"}]
LICENSE = {"licenseInfo": {"userTypes": [{"id": "creatorUT", "maxUsers": 10},
                                         {"id": "viewerUT", "maxUsers": "50"},
                                         {"id": "GISProfessionalAdvUT", "maxUsers": 2}]}}
PURCHASES = [
    {"listing": {"itemId": "proListing", "title": "ArcGIS Pro"},
     "provision": {"orgEntitlements": {"entitlements": {"desktopAdvN": {"num": 3},
                                                        "spatialAnalystN": {"num": 1}}}}},
    {"listing": {"itemId": "freeApp", "title": "Free app"}, "provision": {}},
]
ENTITLEMENTS = {"proListing": [{"username": "jsmith", "entitlements": ["desktopAdvN", "spatialAnalystN"]},
                               {"username": "gisadmin", "entitlements": ["desktopAdvN"]}]}
SERVERS = [{"id": "s1", "name": "gis.example.com:6443", "url": "https://gis.example.com/server",
            "adminUrl": "https://gis.example.com:6443/arcgis", "serverRole": "HOSTING_SERVER",
            "serverFunction": "", "serverType": "ArcGIS", "isHosted": True}]


def _page(items: List[Any], params: Dict[str, Any], key: str) -> Dict[str, Any]:
    start = int(params.get("start", 1))
    num = int(params.get("num", 10))
    chunk = items[start - 1:start - 1 + num]
    nxt = start + len(chunk) if start - 1 + num < len(items) else -1
    return {"total": len(items), "start": start, "num": len(chunk), "nextStart": nxt, key: chunk}


class FakePortal:
    """Answers requests for https://gis.example.com/portal."""

    base_path = "/portal"

    def __init__(self, refuse: Optional[set] = None, expire_once: bool = False, admin: bool = True):
        self.calls: List[Dict[str, Any]] = []
        self.refuse = set(refuse or ())
        self.expire_once = expire_once
        self.admin = admin
        self.token = TOKEN
        self.lock = threading.Lock()

    # transport interface
    def post(self, url: str, params: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Any:
        path = urllib.parse.urlsplit(url).path
        with self.lock:
            self.calls.append({"path": path, "params": dict(params), "url": url})
        return self.answer(path, {k: str(v) for k, v in params.items()})

    def answer(self, path: str, p: Dict[str, str]) -> Any:
        if not path.startswith(self.base_path):
            return {"error": {"code": 404, "message": "Not found"}}
        path = path[len(self.base_path):]
        if path == "/sharing/rest/generateToken":
            if p.get("username") == "gisadmin" and p.get("password") == "s3cret":
                return {"token": self.token, "expires": 0, "ssl": True}
            return {"error": {"code": 400, "message": "Unable to generate token.",
                              "details": ["Invalid username or password."]}}
        if p.get("token") != self.token:
            return {"error": {"code": 498, "message": "Invalid token."}}
        if self.expire_once:
            self.expire_once = False
            self.token = "tok456"
            return {"error": {"code": 498, "message": "Invalid token."}}
        for r in self.refuse:
            if path.startswith(r):
                return {"error": {"code": 403, "message": "You do not have permissions to access this resource or perform this operation."}}
        return self.route(path, p)

    def route(self, path: str, p: Dict[str, str]) -> Any:
        parts = path.strip("/").split("/")
        if path.startswith("/portaladmin/license"):
            return LICENSE
        rest = parts[2:]  # after sharing/rest
        if rest == ["portals", "self"]:
            me = USERS[0] if self.admin else USERS[1]
            privs = ["portal:admin:viewUsers"] if self.admin else ["portal:user:createItem"]
            return {"id": ORG, "name": "Pipeline GIS", "portalHostname": "gis.example.com/portal",
                    "currentVersion": "2024.1", "isPortal": True, "portalMode": "singletenancy",
                    "user": {"username": me["username"], "role": me["role"], "privileges": privs}}
        if rest == ["portals", "self", "users"]:
            return _page(USERS, p, "users")
        if rest == ["community", "users"]:
            return _page(USERS, p, "results")
        if rest == ["portals", "self", "roles"]:
            return _page(ROLES, p, "roles")
        if len(rest) == 5 and rest[:3] == ["portals", "self", "roles"] and rest[4] == "privileges":
            return {"privileges": PRIVILEGES.get(rest[3], [])}
        if rest == ["portals", "self", "userLicenseTypes"]:
            return {"userLicenseTypes": USER_TYPES}
        if rest == ["portals", "self", "purchases"]:
            return {"purchases": PURCHASES}
        if rest == ["portals", "self", "servers"]:
            return {"servers": SERVERS}
        if rest == ["community", "groups"]:
            assert p.get("q") == f"orgid:{ORG}", p
            return _page(GROUPS, p, "results")
        if len(rest) == 4 and rest[:2] == ["community", "groups"] and rest[3] == "users":
            return MEMBERS[rest[2]]
        if len(rest) == 3 and rest[:2] == ["content", "groups"]:
            return {"total": GROUP_ITEMS.get(rest[2], 0), "items": []}
        if len(rest) in (3, 4) and rest[:2] == ["content", "users"]:
            user = rest[2]
            folders = CONTENT.get(user, {})
            fid = rest[3] if len(rest) == 4 else ""
            if fid not in folders and fid:
                return {"error": {"code": 400, "message": "Folder not found"}}
            items = [dict(it, owner=user) for it in folders.get(fid, ("", []))[1]]
            res = _page(items, p, "items")
            if not fid:
                res["folders"] = [{"id": f, "title": t} for f, (t, _) in folders.items() if f]
            return res
        if len(rest) == 4 and rest[:2] == ["content", "items"] and rest[3] == "groups":
            gids = ITEM_GROUPS.get(rest[2], [])
            return {"admin": [{"id": g, "title": next(x["title"] for x in GROUPS if x["id"] == g)}
                              for g in gids[:1]],
                    "member": [{"id": g, "title": next(x["title"] for x in GROUPS if x["id"] == g)}
                               for g in gids[1:]], "other": []}
        if len(rest) == 4 and rest[:2] == ["content", "listings"] and rest[3] == "userEntitlements":
            return _page(ENTITLEMENTS.get(rest[2], []), p, "userEntitlements")
        if rest == ["search"]:
            q = p.get("q", "")
            if q.startswith("owner:"):
                owner = q.split(":", 1)[1].strip('"')
                n = sum(len(v[1]) for v in CONTENT.get(owner, {}).values())
            else:
                n = sum(len(v[1]) for u in CONTENT.values() for v in u.values())
            return {"total": n, "results": []}
        return {"error": {"code": 400, "message": f"Unknown path {path}"}}


def serve(portal: FakePortal):
    """Serve ``portal`` over HTTP on a free port. Returns (server, base_url, requests_log)."""
    seen: List[Dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8")
            params = dict(urllib.parse.parse_qsl(body))
            seen.append({"method": "POST", "path": self.path, "params": params,
                         "referer": self.headers.get("Referer")})
            result = portal.post("http://x" + urllib.parse.urlsplit(self.path).path, params)
            data = json.dumps(result).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            seen.append({"method": "GET", "path": self.path})
            self.send_response(405)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/portal", seen
