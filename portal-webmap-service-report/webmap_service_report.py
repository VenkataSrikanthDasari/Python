#!/usr/bin/env python3
"""Export every web map in a portal with the services its layers use, and time each service.

Works with ArcGIS Enterprise (Portal for ArcGIS) and ArcGIS Online. Run it from
ArcGIS Pro's Python, for example:

    "C:\\Program Files\\ArcGIS\\Pro\\bin\\Python\\scripts\\propy.bat" webmap_service_report.py

What it does
------------
1. Signs in (see "Sign-in" below) and searches the portal for items of type
   Web Map (only exact "Web Map" items, not Web Mapping Applications).
2. Reads each web map's JSON and lists every layer: operational layers (group
   layers included, as "Group / Layer"), basemap layers (reference layers
   marked) and tables, with the service URL each one uses. A layer that only
   names a portal item gets its URL from that item.
3. Sends one timed request to every distinct URL (a URL used by many maps is
   timed once, and every map that uses it is still listed):
   ArcGIS REST services get ``?f=json``; WMS and WMTS get GetCapabilities;
   tiled layers get one tile; KML, CSV and GeoRSS files are downloaded.
   The HTTP status, the time in milliseconds and any error (including the
   errors ArcGIS returns inside an HTTP 200 answer, such as 499 Token
   Required) are recorded.
4. Writes CSV files and one Excel workbook with these sheets: Summary,
   Slowest services, Failing services, Web maps, Layers, Services, Notes.

Read-only: it never changes the portal or a service. Portal requests are
limited to a fixed list of read endpoints, and a layer URL that is itself an
operation (applyEdits, submitJob, ...) is listed but not called.

Sign-in (nothing is stored in the script or the config file)
-------------------------------------------------------------
``--auth pro``      ArcGIS Pro's active portal (arcpy). Covers SAML / Windows
                    sign-in through Pro. Default when no user name is given.
``--auth builtin``  A built-in portal account: ``--user`` (or
                    ARCGIS_PORTAL_USER) and the password from
                    ARCGIS_PORTAL_PASSWORD or a prompt.
``--auth profile``  A profile saved with the ArcGIS API for Python.
``--auth iwa``      Windows sign-in (Integrated Windows Authentication)
                    through the ArcGIS API for Python.
``--auth pki``      A client certificate (``--cert-file`` / ``--key-file``),
                    standard library only.
``--auth none``     Anonymous: public web maps and services only.

Tokens are sent in the POST body, never in a URL, and only to hosts that
should accept them: the portal itself, its federated servers, ArcGIS Online's
own service hosts (for an ArcGIS Online org) and any host named with
``--token-hosts``. Third-party services are timed without a token.

Needs Python 3.8+ and nothing else; Excel output uses openpyxl, which ships
with ArcGIS Pro (CSV is written without it).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import getpass
import json
import logging
import os
import re
import ssl
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

__version__ = "1.0.0"

log = logging.getLogger("webmap_service_report")

USER_AGENT = f"webmap-service-report/{__version__}"
ENV_URL = "ARCGIS_PORTAL_URL"
ENV_USER = "ARCGIS_PORTAL_USER"
ENV_PASSWORD = "ARCGIS_PORTAL_PASSWORD"
AUTH_CHOICES = ("auto", "pro", "builtin", "profile", "iwa", "pki", "none")
SEARCH_LIMIT = 10000          # the portal search API stops at 10,000 results
MAX_WORKERS = 32
MAX_READ_BYTES = 20 * 1024 * 1024
EXCEL_CELL_LIMIT = 32767

DEFAULTS: Dict[str, Any] = {
    "auth": "auto", "portal": "", "user": "", "profile": "",
    "cert_file": "", "key_file": "", "no_verify_ssl": False, "ca_bundle": "",
    "query": "", "owners": [], "item_ids": [], "max_maps": 0, "no_basemaps": False,
    "check_level": "layer", "no_check": False, "samples": 1, "slow_ms": 2000,
    "check_timeout": 30.0, "check_workers": 8, "per_host": 4, "token_hosts": [],
    "workers": 4, "timeout": 60.0, "top": 25,
    "out_dir": "webmap_reports", "prefix": "", "format": "both",
}
_SECRET_WORDS = ("password", "token", "secret", "passphrase")

# Status values, in the order the summary counts them.
OK, SLOW, ERROR, TIMEOUT, UNREACHABLE, NOT_CHECKED = (
    "OK", "Slow", "Error", "Timed out", "Unreachable", "Not checked")
FAILED_STATUSES = (ERROR, TIMEOUT, UNREACHABLE)


class ReportError(Exception):
    """A problem that stops the whole run (bad option, sign-in failed)."""


class PortalError(RuntimeError):
    def __init__(self, message: str, code: Optional[int] = None, url: str = ""):
        super().__init__(message)
        self.code = code
        self.url = url


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------

def normalize_portal_url(url: str) -> str:
    """https://host/portal/home/ -> https://host/portal (also strips /sharing/rest)."""
    url = (url or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    url = url.rstrip("/")
    for tail in ("/sharing/rest", "/sharing", "/home/index.html", "/home"):
        if url.lower().endswith(tail):
            url = url[: -len(tail)]
    return url.rstrip("/")


def host_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def clean_url(url: str) -> str:
    """Trim spaces and a trailing slash; make protocol-relative URLs https."""
    url = (url or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    return url.rstrip("/") if "?" not in url else url


_SERVICE_RE = re.compile(r"^(?P<root>.+?/(?P<type>[A-Za-z]+Server|WMTS|KmlServer))(?=/|\?|$)", re.I)


def service_root(url: str) -> Tuple[str, str]:
    """('.../rest/services/Pipes/FeatureServer', 'FeatureServer') for '.../FeatureServer/3'.

    Returns (url without query, '') when the URL is not an ArcGIS service URL.
    """
    base = clean_url(url).split("?", 1)[0].rstrip("/")
    # OGC endpoints of an ArcGIS service: .../MapServer/WMSServer
    ogc = re.search(r"/(WMSServer|WFSServer|WCSServer|WMTS)$", base, re.I)
    if ogc:
        return base, ogc.group(1)
    m = _SERVICE_RE.match(base)
    if not m:
        return base, ""
    return m.group("root"), m.group("type")


# Operations that change data or start work. A layer URL ending in one of
# these is listed but never called.
_OPERATION_WORDS = {
    "applyedits", "addfeatures", "updatefeatures", "deletefeatures", "calculate", "truncate",
    "append", "submitjob", "execute", "addtodefinition", "updatedefinition",
    "deletefromdefinition", "edit", "upload", "delete", "update", "add", "export",
    "exportimage", "exporttiles", "createreplica", "synchronizereplica", "unregisterreplica",
    "generatetoken",
}


def is_operation_url(url: str) -> bool:
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    return urllib.parse.unquote(path.rsplit("/", 1)[-1]).lower() in _OPERATION_WORDS


def add_query(url: str, params: Dict[str, str]) -> str:
    """Add params to a URL, keeping existing ones (existing keys win, case-insensitively)."""
    parts = urllib.parse.urlsplit(url)
    pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    have = {k.lower() for k, _ in pairs}
    pairs += [(k, v) for k, v in params.items() if k.lower() not in have]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(pairs)))


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

@dataclass
class Response:
    status: Optional[int]           # HTTP status; None when no answer came back
    body: bytes = b""
    elapsed_ms: float = 0.0
    error: str = ""                 # network error text (timeout, refused, DNS...)
    timed_out: bool = False
    final_url: str = ""
    content_type: str = ""


class _NoTokenRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but never resend a request body (and so never a token)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and new.data is not None:
            return None
        return new


def make_ssl_context(verify: bool = True, ca_bundle: str = "", cert_file: str = "",
                     key_file: str = "") -> Optional[ssl.SSLContext]:
    if not verify:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    elif ca_bundle or cert_file:
        ctx = ssl.create_default_context(cafile=ca_bundle or None)
    else:
        return None
    if cert_file:
        try:
            ctx.load_cert_chain(cert_file, key_file or None)
        except (OSError, ssl.SSLError) as exc:
            raise ReportError(f"Could not load the client certificate {cert_file}: {exc}") from None
    return ctx


class Http:
    """Sends one request and times it. Standard library only.

    Two TLS contexts are kept: the client certificate (PKI) is presented only
    to trusted hosts (the portal and its servers), never to third parties.
    """

    def __init__(self, timeout: float = 60, verify_ssl: bool = True, ca_bundle: str = "",
                 cert_file: str = "", key_file: str = ""):
        self.timeout = timeout
        if not verify_ssl:
            log.warning("Certificate checks are OFF (--no-verify-ssl). Prefer --ca-bundle.")
        plain = make_ssl_context(verify_ssl, ca_bundle)
        with_cert = make_ssl_context(verify_ssl, ca_bundle, cert_file, key_file) if cert_file else plain
        handlers = [urllib.request.ProxyHandler(), _NoTokenRedirects()]
        self._plain = urllib.request.build_opener(urllib.request.HTTPSHandler(context=plain), *handlers)
        self._cert = urllib.request.build_opener(urllib.request.HTTPSHandler(context=with_cert), *handlers)

    def send(self, method: str, url: str, data: Optional[Dict[str, Any]] = None,
             headers: Optional[Dict[str, str]] = None, timeout: Optional[float] = None,
             client_cert: bool = False, max_bytes: int = MAX_READ_BYTES) -> Response:
        body = None
        hdrs = {"User-Agent": USER_AGENT}
        if data is not None:
            body = urllib.parse.urlencode({k: _form_value(v) for k, v in data.items()
                                           if v is not None}).encode("utf-8")
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        hdrs.update(headers or {})
        opener = self._cert if client_cert else self._plain
        request = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        limit = timeout if timeout is not None else self.timeout
        start = time.perf_counter()
        try:
            with opener.open(request, timeout=limit) as resp:
                content = resp.read(max_bytes)
                return Response(resp.status, content, _ms(start), "", False, resp.geturl(),
                                resp.headers.get("Content-Type", ""))
        except urllib.error.HTTPError as exc:
            try:
                content = exc.read(max_bytes) if exc.fp else b""
            except (OSError, ValueError):
                content = b""
            ctype = exc.headers.get("Content-Type", "") if exc.headers else ""
            note = ""
            if 300 <= exc.code < 400:
                where = (exc.headers.get("Location", "") if exc.headers else "").split("?", 1)[0]
                note = f"HTTP {exc.code} redirect to {where or 'another address'} was not followed"
            return Response(exc.code, content, _ms(start), note, False, exc.geturl() or url, ctype)
        except (TimeoutError, OSError, urllib.error.URLError) as exc:  # socket.timeout is TimeoutError
            reason = getattr(exc, "reason", exc)
            timed_out = isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError) \
                or "timed out" in str(reason).lower()
            text = f"timed out after {limit:g} s" if timed_out else str(reason)
            return Response(None, b"", _ms(start), text, timed_out, url, "")


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000.0, 1)


def _form_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


def parse_json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8-sig", errors="replace"))
    except ValueError:
        return None


def rest_error(result: Any) -> Optional[Tuple[Optional[int], str]]:
    """(code, message) of an ArcGIS JSON error, or None."""
    if not isinstance(result, dict):
        return None
    err = result.get("error")
    if isinstance(err, dict):
        msg = str(err.get("message") or "error")
        details = "; ".join(str(d) for d in err.get("details") or [] if d)
        if details and details not in msg:
            msg = f"{msg} ({details})"
        return _int(err.get("code")), msg
    if err:
        return None, str(err)
    if result.get("status") == "error":
        return None, "; ".join(str(m) for m in result.get("messages") or ["error"])
    return None


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Portal access (read-only)
# ---------------------------------------------------------------------------

_SEG = r"[^/]+"
READ_ENDPOINTS = [re.compile("^" + p + "$", re.IGNORECASE) for p in (
    r"/sharing/rest/portals/self",
    r"/sharing/rest/portals/self/servers",
    r"/sharing/rest/portals/self/users",
    r"/sharing/rest/community/self",
    rf"/sharing/rest/content/users/{_SEG}",
    rf"/sharing/rest/content/items/{_SEG}",
    rf"/sharing/rest/content/items/{_SEG}/data",
    r"/sharing/rest/search",
)]


def is_read_endpoint(url: str, base_path: str = "") -> bool:
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    base = base_path.rstrip("/")
    if base and path.lower().startswith(base.lower() + "/"):
        path = path[len(base):]
    return any(p.match(path) for p in READ_ENDPOINTS)


class Portal:
    """Read-only access to one portal's sharing REST API.

    ``token``/``refresh`` are used for built-in and Pro sign-in; ``gis`` (an
    arcgis.gis.GIS) for profile and Windows sign-in; ``client_cert`` for PKI.
    """

    def __init__(self, url: str, http: Http, token: str = "", referer: str = "",
                 refresh: Optional[Callable[[], str]] = None, gis: Any = None,
                 client_cert: bool = False, label: str = "token", page_size: int = 100):
        self.url = normalize_portal_url(url)
        self.rest = self.url + "/sharing/rest"
        self.http = http
        self.token = token
        self.referer = referer
        self._refresh = refresh
        self.gis = gis
        self.client_cert = client_cert
        self.label = label
        self.page_size = page_size
        self.requests = 0
        self._lock = threading.Lock()
        self.info: Dict[str, Any] = {}
        self.server_hosts: List[str] = []

    @property
    def is_arcgis_online(self) -> bool:
        return bool(self.info.get("isPortal") is False) or host_of(self.url).endswith("arcgis.com")

    def get(self, path: str, **params: Any) -> Dict[str, Any]:
        url = path if path.startswith(("http://", "https://")) else f"{self.rest}/{path.lstrip('/')}"
        if not is_read_endpoint(url, urllib.parse.urlsplit(self.url).path):
            raise PortalError(f"Refused {url}: this tool only calls read endpoints.", None, url)
        params = {k: v for k, v in params.items() if v is not None}
        params["f"] = "json"
        result = self._send(url, params)
        err = rest_error(result)
        if err and err[0] in (498, 499) and self.refresh():
            log.info("Token expired; signed in again.")
            result = self._send(url, params)
            err = rest_error(result)
        if err:
            raise PortalError(err[1], err[0], url)
        if not isinstance(result, dict):
            raise PortalError("Unexpected answer from the portal", None, url)
        return result

    def _send(self, url: str, params: Dict[str, Any]) -> Any:
        with self._lock:
            self.requests += 1
        log.debug("POST %s %s", url, {k: v for k, v in params.items() if k != "token"})
        if self.gis is not None:
            try:
                result = self.gis._con.post(url, dict(params))
            except Exception as exc:  # noqa: BLE001 - the API raises plain Exceptions
                text = str(exc)
                m = re.search(r"Error Code:\s*(\d+)", text)
                return {"error": {"code": int(m.group(1)) if m else None,
                                  "message": text.splitlines()[0] if text else "error"}}
            if isinstance(result, (bytes, str)):
                result = parse_json(result if isinstance(result, bytes) else result.encode())
            return result
        body = dict(params)
        headers: Dict[str, str] = {}
        with self._lock:
            token = self.token
        if token:
            body["token"] = token
        if self.referer:
            headers["Referer"] = self.referer
        last: Optional[Response] = None
        for attempt in range(3):
            resp = self.http.send("POST", url, body, headers, client_cert=self.client_cert)
            if resp.status is not None and resp.status < 500:
                break
            last = resp
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
        else:
            assert last is not None
            msg = last.error or f"HTTP {last.status}"
            return {"error": {"code": last.status, "message": f"Could not reach the portal: {msg}"}}
        result = parse_json(resp.body)
        if result is None:
            if resp.status and resp.status >= 400:
                return {"error": {"code": resp.status, "message": f"HTTP {resp.status}"}}
            snippet = re.sub(r"\s+", " ", resp.body[:200].decode("utf-8", "replace"))
            return {"error": {"code": resp.status, "message": f"Not a JSON answer: {snippet}"}}
        return result

    def refresh(self) -> bool:
        if not self._refresh:
            return False
        token = self._refresh()
        with self._lock:
            self.token = token
        return bool(token)

    def current_token(self) -> str:
        with self._lock:
            return self.token

    # -- paging -----------------------------------------------------------------
    def search(self, q: str, limit: Optional[int] = None) -> Tuple[List[Dict[str, Any]], int]:
        """All results of a search (up to the 10,000 the API allows) and the total it reported."""
        start, results, total = 1, [], 0
        while True:
            res = self.get("search", q=q, start=start, num=self.page_size, sortField="title",
                           sortOrder="asc")
            total = _int(res.get("total")) or 0
            page = res.get("results") or []
            results.extend(page)
            if limit and len(results) >= limit:
                return results[:limit], total
            nxt = _int(res.get("nextStart"))
            if not page or nxt is None or nxt <= start or nxt == -1 or nxt > SEARCH_LIMIT:
                return results, total
            start = nxt

    def org_usernames(self) -> List[str]:
        names, start = [], 1
        while True:
            res = self.get("portals/self/users", start=start, num=100)
            page = res.get("users") or []
            names.extend(u.get("username") for u in page if u.get("username"))
            nxt = _int(res.get("nextStart"))
            if not page or nxt is None or nxt <= start or nxt == -1:
                return names
            start = nxt


# ---------------------------------------------------------------------------
# Sign-in
# ---------------------------------------------------------------------------

def pick_auth(auth: str, user: str = "", profile: str = "", cert_file: str = "") -> str:
    if auth and auth != "auto":
        return auth
    if profile:
        return "profile"
    if cert_file:
        return "pki"
    if user or os.environ.get(ENV_USER):
        return "builtin"
    return "pro"


def get_password(user: str, prompt: Callable[[str], str] = getpass.getpass) -> str:
    password = os.environ.get(ENV_PASSWORD, "")
    if password:
        return password
    if not sys.stdin or not sys.stdin.isatty():
        raise ReportError(f"No password: set {ENV_PASSWORD} for this session, or run the script "
                          "in a console so it can ask for one.")
    return prompt(f"Password for {user}: ")


def generate_token(http: Http, portal_url: str, user: str, password: str, minutes: int = 120,
                   client_cert: bool = False) -> str:
    url = normalize_portal_url(portal_url) + "/sharing/rest/generateToken"
    referer = normalize_portal_url(portal_url)
    resp = http.send("POST", url, {"username": user, "password": password, "client": "referer",
                                   "referer": referer, "expiration": minutes, "f": "json"},
                     {"Referer": referer}, client_cert=client_cert)
    if resp.status is None:
        raise ReportError(f"Could not reach {portal_url}: {resp.error}")
    result = parse_json(resp.body)
    err = rest_error(result)
    if err:
        raise ReportError(f"Sign-in to {portal_url} as {user} failed: {err[1]}")
    token = (result or {}).get("token") if isinstance(result, dict) else None
    if not token:
        raise ReportError(f"Sign-in to {portal_url} as {user} returned no token (HTTP {resp.status}).")
    return token


def _import_arcpy() -> Any:
    import arcpy  # type: ignore  # noqa: F401
    return arcpy


def _import_gis() -> Any:
    from arcgis.gis import GIS  # type: ignore
    return GIS


def connect(opts: Dict[str, Any], http: Http, arcpy_loader: Callable[[], Any] = _import_arcpy,
            gis_loader: Callable[[], Any] = _import_gis,
            prompt: Callable[[str], str] = getpass.getpass) -> Portal:
    portal = normalize_portal_url(opts.get("portal") or os.environ.get(ENV_URL, ""))
    user = opts.get("user") or os.environ.get(ENV_USER, "")
    auth = pick_auth(opts.get("auth") or "auto", user, opts.get("profile") or "",
                     opts.get("cert_file") or "")

    if auth in ("builtin", "pki", "none"):
        if not portal:
            raise ReportError(f"--auth {auth} needs the portal URL (--portal or {ENV_URL}).")
        cert = auth == "pki" or bool(opts.get("cert_file"))
        if auth == "pki" and not opts.get("cert_file"):
            raise ReportError("--auth pki needs --cert-file (and --key-file if the key is separate).")
        if auth == "builtin":
            if not user:
                raise ReportError(f"--auth builtin needs a user name (--user or {ENV_USER}).")
            password = get_password(user, prompt)
            token = generate_token(http, portal, user, password, client_cert=cert)
            log.info("Signed in to %s as %s (built-in account).", portal, user)
            return Portal(portal, http, token, portal,
                          lambda: generate_token(http, portal, user, password, client_cert=cert),
                          client_cert=cert, label="builtin")
        if auth == "pki":
            log.info("Using the client certificate for %s.", portal)
            return Portal(portal, http, client_cert=True, label="pki")
        log.info("Connecting to %s anonymously (public content only).", portal)
        return Portal(portal, http, label="none")

    if auth == "pro":
        try:
            arcpy = arcpy_loader()
        except ImportError:
            arcpy = None
        if arcpy is not None:
            active = normalize_portal_url(arcpy.GetActivePortalURL() or "")

            def pro_token() -> Dict[str, Any]:
                try:
                    return arcpy.GetSigninToken() or {}
                except Exception:  # noqa: BLE001 - arcpy raises various errors when signed out
                    return {}

            info = pro_token()
            if not active or not info.get("token"):
                raise ReportError("ArcGIS Pro is not signed in to a portal. Sign in in ArcGIS Pro (and "
                                  "make it the active portal), or use --auth builtin.")
            if portal and portal.lower() != active.lower():
                raise ReportError(f"ArcGIS Pro's active portal is {active}, not {portal}. Make {portal} "
                                  "the active portal in ArcGIS Pro, or leave out --portal.")
            log.info("Using ArcGIS Pro's active portal %s.", active)
            return Portal(active, http, info["token"], info.get("referer") or active,
                          lambda: pro_token().get("token", ""), label="pro")
        try:
            GIS = gis_loader()
        except ImportError:
            raise ReportError("--auth pro needs ArcGIS Pro's Python (arcpy). Run the script with "
                              "propy.bat, or use --auth builtin.") from None
        gis = GIS("pro")
        return _gis_portal(gis, http, "pro")

    if auth in ("profile", "iwa"):
        try:
            GIS = gis_loader()
        except ImportError:
            raise ReportError(f"--auth {auth} needs the ArcGIS API for Python (the arcgis package, "
                              "included with ArcGIS Pro).") from None
        verify = not opts.get("no_verify_ssl")
        try:
            if auth == "profile":
                if not opts.get("profile"):
                    raise ReportError("--auth profile needs --profile NAME.")
                gis = GIS(portal, profile=opts["profile"], verify_cert=verify) if portal else \
                    GIS(profile=opts["profile"], verify_cert=verify)
            else:
                if not portal:
                    raise ReportError(f"--auth iwa needs the portal URL (--portal or {ENV_URL}).")
                gis = GIS(portal, verify_cert=verify)
        except ReportError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ReportError(f"Sign-in failed: {exc}") from None
        return _gis_portal(gis, http, auth)

    raise ReportError(f"Unknown --auth {auth!r}. Choose one of {', '.join(AUTH_CHOICES)}.")


def _gis_portal(gis: Any, http: Http, label: str) -> Portal:
    """Portal over an arcgis GIS; use its token directly when it has one."""
    token = ""
    try:
        token = getattr(gis._con, "token", "") or ""
    except Exception:  # noqa: BLE001
        token = ""
    log.info("Signed in to %s with the ArcGIS API for Python (%s).", gis.url, label)
    if token:
        return Portal(gis.url, http, token, normalize_portal_url(gis.url),
                      lambda: getattr(gis._con, "token", "") or "", label=label)
    return Portal(gis.url, http, gis=gis, label=label)


def describe_session(portal: Portal) -> Dict[str, Any]:
    """Read portals/self, note the signed-in user and the federated server hosts."""
    info = portal.get("portals/self")
    portal.info = info
    user = info.get("user") or {}
    hosts: List[str] = []
    try:
        servers = portal.get("portals/self/servers").get("servers") or []
        for s in servers:
            for key in ("url", "adminUrl"):
                h = host_of(s.get(key) or "")
                if h and h not in hosts:
                    hosts.append(h)
    except PortalError as exc:
        log.debug("Could not list federated servers: %s", exc)
    portal.server_hosts = hosts
    return {"username": user.get("username", ""), "role": user.get("role", ""),
            "org_id": info.get("id", ""), "org_name": info.get("name", ""),
            "is_portal": info.get("isPortal")}


# ---------------------------------------------------------------------------
# Finding web maps and their layers
# ---------------------------------------------------------------------------

@dataclass
class LayerRow:
    section: str            # Operational / Basemap / Basemap (reference) / Table
    title: str              # "Group / Layer" for layers in group layers
    layer_type: str
    item_id: str = ""
    url: str = ""           # the URL the map uses (or the item's URL)
    note: str = ""          # why a layer has no URL to check


def build_query(opts: Dict[str, Any], org_id: str, owners: Optional[Sequence[str]] = None) -> str:
    """Search query for web maps. Results are still filtered to the exact type "Web Map"."""
    q = '(type:"Web Map" -type:"Web Mapping Application")'
    if org_id:
        q += f" AND orgid:{org_id}"
    owners = list(owners if owners is not None else (opts.get("owners") or []))
    if owners:
        q += " AND (" + " OR ".join(f'owner:"{o}"' for o in owners) + ")"
    if opts.get("query"):
        q += f" AND ({opts['query']})"
    return q


def find_web_maps(portal: Portal, opts: Dict[str, Any], org_id: str,
                  notes: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """Every Web Map item the session can see (exact type only)."""
    limit = int(opts.get("max_maps") or 0) or None
    ids = [i for i in opts.get("item_ids") or [] if i]
    items: List[Dict[str, Any]] = []
    if ids:
        for item_id in ids:
            try:
                items.append(portal.get(f"content/items/{item_id}"))
            except PortalError as exc:
                notes.append({"area": "web maps", "note": f"Item {item_id}: {exc}"})
    else:
        q = build_query(opts, org_id)
        log.info("Searching: %s", q)
        found, total = portal.search(q, limit)
        items = found
        if total > SEARCH_LIMIT and not limit:
            log.info("The search found %d web maps; the API returns 10,000 at most, so searching "
                     "owner by owner.", total)
            items = _search_by_owner(portal, opts, org_id, notes) or found
            if len(items) < total:
                notes.append({"area": "web maps", "note": f"The portal reported {total} web maps; "
                              f"{len(items)} were listed."})
    seen, maps = set(), []
    for it in items:
        if (it.get("type") or "") != "Web Map" or it.get("id") in seen:
            continue
        seen.add(it.get("id"))
        maps.append(it)
    return maps[:limit] if limit else maps


def _search_by_owner(portal: Portal, opts: Dict[str, Any], org_id: str,
                     notes: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    owners = list(opts.get("owners") or [])
    if not owners:
        try:
            owners = portal.org_usernames()
        except PortalError as exc:
            notes.append({"area": "web maps", "note": f"Could not list users to search owner by "
                          f"owner ({exc}); only the first 10,000 web maps are in the report."})
            return []
    items: List[Dict[str, Any]] = []
    for owner in owners:
        found, total = portal.search(build_query(opts, org_id, [owner]))
        items.extend(found)
        if total > SEARCH_LIMIT:
            notes.append({"area": "web maps", "note": f"{owner} owns {total} web maps; only the "
                          "first 10,000 are in the report."})
    return items


def walk_layers(data: Dict[str, Any], include_basemaps: bool = True) -> List[LayerRow]:
    rows: List[LayerRow] = []

    def visit(layer: Dict[str, Any], section: str, prefix: str) -> None:
        if not isinstance(layer, dict):
            return
        title = str(layer.get("title") or layer.get("id") or "(untitled)")
        path = f"{prefix} / {title}" if prefix else title
        ltype = str(layer.get("layerType") or ("Feature collection" if layer.get("featureCollection")
                                                else ""))
        children = layer.get("layers") if ltype == "GroupLayer" else None
        if ltype == "GroupLayer":
            for child in children or []:
                visit(child, section, path)
            return
        url = layer.get("url") or layer.get("styleUrl") or layer.get("templateUrl") or ""
        if not url and isinstance(layer.get("wmtsInfo"), dict):
            url = layer["wmtsInfo"].get("url") or ""
        row = LayerRow(section, path, ltype, str(layer.get("itemId") or ""), clean_url(str(url)))
        if not row.url:
            if layer.get("featureCollection"):
                row.note = "Data is stored in the web map (no service)"
            elif ltype in ("OpenStreetMap", "BingMapsAerial", "BingMapsRoad", "BingMapsHybrid"):
                row.note = f"{ltype} basemap (no URL in the map)"
            elif not row.item_id:
                row.note = "No URL in the web map"
        if ltype == "WebTiledLayer" and layer.get("subDomains"):
            row.note = "subDomains=" + ",".join(str(s) for s in layer["subDomains"])
        rows.append(row)

    for layer in data.get("operationalLayers") or []:
        visit(layer, "Operational", "")
    if include_basemaps:
        basemap = data.get("baseMap") or {}
        bm_title = str(basemap.get("title") or "Basemap")
        for layer in basemap.get("baseMapLayers") or []:
            section = "Basemap (reference)" if isinstance(layer, dict) and layer.get("isReference") \
                else "Basemap"
            visit(layer, section, bm_title)
    for table in data.get("tables") or []:
        visit(table, "Table", "")
    return rows


# ---------------------------------------------------------------------------
# Checking services
# ---------------------------------------------------------------------------

@dataclass
class Check:
    """One distinct URL to time."""
    key: str                # what the URL is de-duplicated on
    request_url: str        # what is actually requested
    kind: str               # arcgis / wms / wmts / tile / file / none
    service_url: str
    service_type: str
    note: str = ""


@dataclass
class CheckResult:
    status: str
    http_status: Optional[int] = None
    response_ms: Optional[float] = None
    response_ms_max: Optional[float] = None
    error: str = ""
    token_sent: bool = False
    samples: int = 0


_FILE_TYPES = {"kml", "csv", "georss", "geojson", "ogcfeaturelayer"}


def plan_check(row: LayerRow, level: str = "layer") -> Optional[Check]:
    """Decide what to request for a layer, or None when there is nothing to check."""
    if not row.url:
        return None
    url = row.url
    root, stype = service_root(url)
    ltype = row.layer_type.lower()
    if ltype == "webtiledlayer" or ("{level}" in url or "{z}" in url):
        subs = ""
        if row.note.startswith("subDomains="):
            subs = row.note.split("=", 1)[1].split(",")[0]
        tile = url
        for a, b in (("{subDomain}", subs or "a"), ("{level}", "0"), ("{col}", "0"), ("{row}", "0"),
                     ("{z}", "0"), ("{x}", "0"), ("{y}", "0")):
            tile = tile.replace(a, b)
        return Check(url, tile, "tile", url, "Tiles", "timed one tile (level 0)")
    if ltype == "wms" or stype.lower() == "wmsserver":
        return Check(url.split("?", 1)[0] + "#wms",
                     add_query(url, {"SERVICE": "WMS", "REQUEST": "GetCapabilities"}),
                     "wms", url.split("?", 1)[0], stype or "WMS")
    if ltype == "wmts" or stype.upper() == "WMTS" or "wmts" in url.lower():
        req = url if "getcapabilities" in url.lower() else \
            add_query(url, {"SERVICE": "WMTS", "REQUEST": "GetCapabilities"})
        return Check(url.split("?", 1)[0] + "#wmts", req, "wmts", url.split("?", 1)[0], stype or "WMTS")
    if ltype == "vectortilelayer" and stype.lower() == "vectortileserver":
        return Check(root, root, "arcgis", root, stype)
    if stype and stype.lower() not in ("wfsserver", "wcsserver"):
        target = root if level == "service" else url.split("?", 1)[0].rstrip("/")
        return Check(target, target, "arcgis", root, stype)
    kind_name = row.layer_type or ("File" if row.layer_type.lower() in _FILE_TYPES else "Web resource")
    return Check(url, url, "file", url.split("?", 1)[0], kind_name)


class Checker:
    """Times requests to services, a limited number at a time per host."""

    def __init__(self, http: Http, portal: Optional[Portal], timeout: float = 30, samples: int = 1,
                 slow_ms: float = 2000, per_host: int = 4, token_hosts: Sequence[str] = ()):
        self.http = http
        self.portal = portal
        self.timeout = timeout
        self.samples = max(1, int(samples))
        self.slow_ms = float(slow_ms)
        self.per_host = max(1, int(per_host))
        self._host_locks: Dict[str, threading.Semaphore] = {}
        self._lock = threading.Lock()
        self.trusted = self._trusted_hosts(token_hosts)

    def _trusted_hosts(self, extra: Sequence[str]) -> List[str]:
        hosts: List[str] = []
        if self.portal is not None:
            hosts.append(host_of(self.portal.url))
            hosts.extend(self.portal.server_hosts)
        hosts.extend(h.strip().lower() for h in extra if h and h.strip())
        return [h for i, h in enumerate(hosts) if h and h not in hosts[:i]]

    def is_trusted(self, url: str) -> bool:
        """May the portal's token (or client certificate) go to this URL?"""
        if self.portal is None:
            return False
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme == "http":
            # Only for a portal that itself runs on http (a test machine), same host.
            portal_parts = urllib.parse.urlsplit(self.portal.url)
            return portal_parts.scheme == "http" and host == (portal_parts.hostname or "").lower()
        if parts.scheme != "https":
            return False
        if any(host == h or (h.startswith("*.") and host.endswith(h[1:])) for h in self.trusted):
            return True
        if self.portal.is_arcgis_online:
            return bool(re.match(r"^(services|tiles|basemaps|features|vectortileservices)\d*\.arcgis\.com$",
                                 host)) or host.endswith(".maps.arcgis.com")
        return False

    def _slot(self, url: str) -> threading.Semaphore:
        host = host_of(url)
        with self._lock:
            if host not in self._host_locks:
                self._host_locks[host] = threading.Semaphore(self.per_host)
            return self._host_locks[host]

    def check(self, chk: Check) -> CheckResult:
        if chk.kind == "none":
            return CheckResult(NOT_CHECKED, error=chk.note)
        if is_operation_url(chk.request_url):
            return CheckResult(NOT_CHECKED, error="URL is an operation; not called (read-only)")
        if not chk.request_url.lower().startswith(("http://", "https://")):
            return CheckResult(NOT_CHECKED, error="Not an http(s) URL")
        results = []
        with self._slot(chk.request_url):
            for _ in range(self.samples):
                results.append(self._once(chk))
        first = results[0]
        times = [r.response_ms for r in results if r.response_ms is not None]
        if times:
            first.response_ms = round(statistics.median(times), 1)
            first.response_ms_max = round(max(times), 1)
        first.samples = len(results)
        if first.status == OK and first.response_ms is not None and first.response_ms >= self.slow_ms:
            first.status = SLOW
        return first

    def _once(self, chk: Check, retried: bool = False) -> CheckResult:
        trusted = self.is_trusted(chk.request_url)
        token = self.portal.current_token() if (trusted and self.portal is not None) else ""
        headers: Dict[str, str] = {}
        if chk.kind == "arcgis":
            url = add_query(chk.request_url, {"f": "json"})
            if trusted and self.portal is not None and self.portal.gis is not None and not token:
                resp = self._send_with_gis(url)
            else:
                data = {"f": "json"}
                if token:
                    data["token"] = token
                    if self.portal is not None and self.portal.referer:
                        headers["Referer"] = self.portal.referer
                resp = self.http.send("POST", url, data, headers, timeout=self.timeout,
                                      client_cert=trusted and bool(self.portal and self.portal.client_cert))
            result = self._judge_arcgis(resp, url)
            if (result.error.startswith("498") or result.error.startswith("499")) and token \
                    and not retried and self.portal is not None and self.portal.refresh():
                return self._once(chk, retried=True)
        else:
            resp = self.http.send("GET", chk.request_url, None, headers, timeout=self.timeout,
                                  client_cert=trusted and bool(self.portal and self.portal.client_cert))
            result = self._judge_plain(resp, chk.kind, chk.request_url)
        result.token_sent = bool(token) and chk.kind == "arcgis"
        return result

    def _send_with_gis(self, url: str) -> Response:
        """Windows sign-in (IWA) without a token: send through the GIS's own HTTP session."""
        assert self.portal is not None
        session = getattr(self.portal.gis._con, "_session", None)
        if session is None or not hasattr(session, "post"):
            return self.http.send("POST", url, {"f": "json"}, timeout=self.timeout)
        start = time.perf_counter()
        try:
            r = session.post(url, data={"f": "json"}, timeout=self.timeout)
            return Response(r.status_code, r.content[:MAX_READ_BYTES], _ms(start), "", False, r.url,
                            r.headers.get("Content-Type", ""))
        except Exception as exc:  # noqa: BLE001 - requests raises many kinds
            text = str(exc)
            timed_out = "timed out" in text.lower() or "timeout" in type(exc).__name__.lower()
            return Response(None, b"", _ms(start), f"timed out after {self.timeout:g} s" if timed_out
                            else text, timed_out, url, "")

    @staticmethod
    def _network(resp: Response) -> Optional[CheckResult]:
        if resp.status is None:
            status = TIMEOUT if resp.timed_out else UNREACHABLE
            return CheckResult(status, None, None, error=resp.error)
        return None

    @staticmethod
    def _redirect_note(resp: Response, url: str) -> str:
        if resp.final_url and resp.final_url.split("?", 1)[0] != url.split("?", 1)[0]:
            return f" (redirected to {resp.final_url.split('?', 1)[0]})"
        return ""

    def _judge_arcgis(self, resp: Response, url: str = "") -> CheckResult:
        net = self._network(resp)
        if net:
            return net
        moved = self._redirect_note(resp, url)
        if 300 <= resp.status < 400:
            return CheckResult(ERROR, resp.status, resp.elapsed_ms, error=resp.error or f"HTTP {resp.status}")
        result = parse_json(resp.body)
        err = rest_error(result)
        if err:
            code, msg = err
            return CheckResult(ERROR, resp.status, resp.elapsed_ms,
                               error=(f"{code}: {msg}" if code else msg) + moved)
        if resp.status >= 400:
            return CheckResult(ERROR, resp.status, resp.elapsed_ms, error=f"HTTP {resp.status}{moved}")
        if not isinstance(result, dict):
            snippet = re.sub(r"\s+", " ", resp.body[:120].decode("utf-8", "replace")).strip()
            hint = " (looks like a sign-in page)" if "<html" in snippet.lower() else ""
            return CheckResult(ERROR, resp.status, resp.elapsed_ms,
                               error=f"Not a JSON answer{hint}{moved}: {snippet}")
        return CheckResult(OK, resp.status, resp.elapsed_ms)

    def _judge_plain(self, resp: Response, kind: str, url: str = "") -> CheckResult:
        net = self._network(resp)
        if net:
            return net
        moved = self._redirect_note(resp, url)
        if resp.status >= 300:
            return CheckResult(ERROR, resp.status, resp.elapsed_ms,
                               error=resp.error or f"HTTP {resp.status}{moved}")
        if kind in ("wms", "wmts"):
            head = resp.body[:4000].decode("utf-8", "replace")
            if "ServiceException" in head or "ExceptionReport" in head:
                m = re.search(r"<(?:\w+:)?(?:ServiceException|ExceptionText)[^>]*>(.*?)<", head, re.S)
                msg = re.sub(r"\s+", " ", m.group(1)).strip() if m else "service exception"
                return CheckResult(ERROR, resp.status, resp.elapsed_ms, error=f"OGC error: {msg}{moved}")
        return CheckResult(OK, resp.status, resp.elapsed_ms)


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

LAYER_COLUMNS = [
    "web_map_title", "web_map_id", "owner", "folder", "sharing", "section", "layer_title",
    "layer_type", "layer_item_id", "layer_url", "service_url", "service_type", "host",
    "checked_url", "status", "http_status", "response_ms", "error",
]
SERVICE_COLUMNS = [
    "checked_url", "service_url", "service_type", "host", "status", "http_status", "response_ms",
    "response_ms_max", "samples", "error", "token_sent", "web_map_count", "layer_count", "web_maps",
]
MAP_COLUMNS = [
    "title", "id", "owner", "folder", "sharing", "created", "modified", "views", "layers",
    "distinct_services", "failing_layers", "slowest_ms", "item_page", "error",
]


@dataclass
class Table:
    title: str
    slug: str
    columns: List[str]
    rows: List[Dict[str, Any]] = field(default_factory=list)


def _date(ms: Any) -> str:
    v = _int(ms)
    if not v or v < 0:
        return ""
    return dt.datetime.fromtimestamp(v / 1000.0, dt.timezone.utc).strftime("%Y-%m-%d")


def _access(item: Dict[str, Any]) -> str:
    return {"private": "Private", "shared": "Groups", "org": "Organization",
            "public": "Everyone"}.get(str(item.get("access") or ""), str(item.get("access") or ""))


class Report:
    def __init__(self, portal: Optional[Portal], opts: Dict[str, Any], http: Http):
        self.portal = portal
        self.opts = opts
        self.http = http
        self.notes: List[Dict[str, str]] = []
        self._folders: Dict[str, Dict[str, str]] = {}
        self._items: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def note(self, area: str, text: str) -> None:
        with self._lock:
            self.notes.append({"area": area, "note": text})
        log.warning("%s: %s", area, text)

    # -- portal lookups (cached) ---------------------------------------------
    def folder_title(self, owner: str, folder_id: str) -> str:
        if not folder_id:
            return "(root)"
        with self._lock:
            known = self._folders.get(owner)
        if known is None:
            known = {}
            try:
                res = self.portal.get(f"content/users/{urllib.parse.quote(owner, safe='')}", num=1)
                known = {f.get("id"): f.get("title") for f in res.get("folders") or []}
            except PortalError as exc:
                log.debug("Folders of %s: %s", owner, exc)
            with self._lock:
                self._folders[owner] = known
        return known.get(folder_id) or folder_id

    def item_url(self, item_id: str) -> Tuple[str, str]:
        """(url, error) of a portal item that a layer refers to."""
        with self._lock:
            cached = self._items.get(item_id)
        if cached is None:
            try:
                item = self.portal.get(f"content/items/{item_id}")
                cached = {"url": item.get("url") or "", "error": "" if item.get("url") else
                          f"Item {item_id} ({item.get('type', '')}) has no URL"}
            except PortalError as exc:
                cached = {"url": "", "error": f"Item {item_id}: {exc}"}
            with self._lock:
                self._items[item_id] = cached
        return cached["url"], cached["error"]

    # -- steps -------------------------------------------------------------------
    def read_map(self, item: Dict[str, Any]) -> Dict[str, Any]:
        entry = {"item": item, "layers": [], "error": "",
                 "folder": self.folder_title(item.get("owner", ""), item.get("ownerFolder") or "")}
        try:
            data = self.portal.get(f"content/items/{item['id']}/data")
        except PortalError as exc:
            entry["error"] = f"Could not read the web map: {exc}"
            return entry
        layers = walk_layers(data, not self.opts.get("no_basemaps"))
        for row in layers:
            if not row.url and row.item_id:
                url, err = self.item_url(row.item_id)
                row.url = clean_url(url)
                if err:
                    row.note = err
        entry["layers"] = layers
        return entry

    def run(self, me: Dict[str, Any]) -> List[Table]:
        opts = self.opts
        workers = max(1, min(int(opts.get("workers") or 4), MAX_WORKERS))
        maps = find_web_maps(self.portal, opts, me.get("org_id") or "", self.notes)
        log.info("Found %d web maps. Reading them (%d at a time)...", len(maps), workers)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            entries = list(pool.map(self.read_map, maps))
        for e in entries:
            if e["error"]:
                self.note("web maps", f"{e['item'].get('title')} ({e['item'].get('id')}): {e['error']}")

        level = opts.get("check_level") or "layer"
        checks: Dict[str, Check] = {}
        layer_checks: List[Tuple[Dict[str, Any], LayerRow, Optional[Check]]] = []
        for e in entries:
            for row in e["layers"]:
                chk = plan_check(row, level)
                if chk is not None:
                    chk = checks.setdefault(chk.key, chk)
                layer_checks.append((e, row, chk))

        results: Dict[str, CheckResult] = {}
        if opts.get("no_check"):
            log.info("Skipping the timing (--no-check).")
        elif checks:
            checker = Checker(self.http, self.portal, float(opts.get("check_timeout") or 30),
                              int(opts.get("samples") or 1), float(opts.get("slow_ms") or 2000),
                              int(opts.get("per_host") or 4), opts.get("token_hosts") or [])
            check_workers = max(1, min(int(opts.get("check_workers") or 8), MAX_WORKERS))
            log.info("Timing %d distinct URLs (%d at a time, %d per host)...", len(checks),
                     check_workers, checker.per_host)
            items = list(checks.items())
            with ThreadPoolExecutor(max_workers=check_workers) as pool:
                for (key, _), res in zip(items, pool.map(lambda kv: checker.check(kv[1]), items)):
                    results[key] = res
        return self.tables(entries, layer_checks, checks, results, me)

    # -- tables ------------------------------------------------------------------
    def tables(self, entries: List[Dict[str, Any]], layer_checks, checks: Dict[str, Check],
               results: Dict[str, CheckResult], me: Dict[str, Any]) -> List[Table]:
        no_check = bool(self.opts.get("no_check"))
        layer_rows: List[Dict[str, Any]] = []
        usage: Dict[str, Dict[str, Any]] = {}
        per_map: Dict[str, Dict[str, Any]] = {}
        for e, row, chk in layer_checks:
            item = e["item"]
            res = results.get(chk.key) if chk else None
            if chk is None:
                status, err = NOT_CHECKED, row.note or "No URL"
            elif res is None:
                status, err = (NOT_CHECKED, "--no-check") if no_check else (NOT_CHECKED, "")
            else:
                status, err = res.status, res.error
            root, stype = service_root(row.url) if row.url else ("", "")
            layer_rows.append({
                "web_map_title": item.get("title", ""), "web_map_id": item.get("id", ""),
                "owner": item.get("owner", ""), "folder": e["folder"], "sharing": _access(item),
                "section": row.section, "layer_title": row.title, "layer_type": row.layer_type,
                "layer_item_id": row.item_id, "layer_url": row.url,
                "service_url": chk.service_url if chk else root,
                "service_type": chk.service_type if chk else stype,
                "host": host_of(row.url), "checked_url": chk.request_url if chk else "",
                "status": status, "http_status": res.http_status if res else None,
                "response_ms": res.response_ms if res else None, "error": err,
            })
            m = per_map.setdefault(item.get("id", ""), {"services": set(), "failing": 0, "slowest": None})
            if chk:
                m["services"].add(chk.key)
                u = usage.setdefault(chk.key, {"maps": {}, "layers": 0})
                u["maps"][item.get("id")] = item.get("title", "")
                u["layers"] += 1
            if status in FAILED_STATUSES:
                m["failing"] += 1
            if res and res.response_ms is not None:
                m["slowest"] = max(m["slowest"] or 0, res.response_ms)

        service_rows: List[Dict[str, Any]] = []
        for key, chk in checks.items():
            res = results.get(key) or CheckResult(NOT_CHECKED, error="--no-check" if no_check else "")
            u = usage.get(key, {"maps": {}, "layers": 0})
            titles = sorted(set(u["maps"].values()), key=str.lower)
            service_rows.append({
                "checked_url": chk.request_url, "service_url": chk.service_url,
                "service_type": chk.service_type, "host": host_of(chk.request_url),
                "status": res.status, "http_status": res.http_status, "response_ms": res.response_ms,
                "response_ms_max": res.response_ms_max, "samples": res.samples,
                "error": (res.error or chk.note) if res.status != OK else chk.note,
                "token_sent": "Yes" if res.token_sent else "No",
                "web_map_count": len(u["maps"]), "layer_count": u["layers"],
                "web_maps": "; ".join(titles),
            })
        service_rows.sort(key=lambda r: (r["response_ms"] is None, -(r["response_ms"] or 0)))

        portal_url = self.portal.url if self.portal else ""
        map_rows = []
        for e in entries:
            item = e["item"]
            m = per_map.get(item.get("id", ""), {"services": set(), "failing": 0, "slowest": None})
            map_rows.append({
                "title": item.get("title", ""), "id": item.get("id", ""), "owner": item.get("owner", ""),
                "folder": e["folder"], "sharing": _access(item), "created": _date(item.get("created")),
                "modified": _date(item.get("modified")), "views": item.get("numViews"),
                "layers": len(e["layers"]), "distinct_services": len(m["services"]),
                "failing_layers": m["failing"], "slowest_ms": m["slowest"],
                "item_page": f"{portal_url}/home/item.html?id={item.get('id', '')}" if portal_url else "",
                "error": e["error"],
            })
        map_rows.sort(key=lambda r: (str(r["title"]).lower(), r["id"]))

        top = max(1, int(self.opts.get("top") or 25))
        timed = [r for r in service_rows if r["status"] in (OK, SLOW) and r["response_ms"] is not None]
        slowest = timed[:top]
        failing = sorted([r for r in service_rows if r["status"] in FAILED_STATUSES],
                         key=lambda r: (-r["web_map_count"], r["checked_url"]))
        summary = self.summary_rows(me, map_rows, layer_rows, service_rows, timed)

        cols = list(SERVICE_COLUMNS)
        if int(self.opts.get("samples") or 1) <= 1:
            cols = [c for c in cols if c not in ("response_ms_max", "samples")]
        tables = [
            Table("Summary", "summary", ["metric", "value"], summary),
            Table("Slowest services", "slowest", ["response_ms", "status", "service_type", "checked_url",
                                                   "web_map_count", "web_maps"], slowest),
            Table("Failing services", "failing", ["status", "http_status", "error", "service_type",
                                                   "checked_url", "web_map_count", "layer_count",
                                                   "web_maps"], failing),
            Table("Web maps", "web_maps", MAP_COLUMNS, map_rows),
            Table("Layers", "layers", LAYER_COLUMNS, layer_rows),
            Table("Services", "services", cols, service_rows),
        ]
        if self.notes:
            tables.append(Table("Notes", "notes", ["area", "note"], list(self.notes)))
        return tables

    def summary_rows(self, me, map_rows, layer_rows, service_rows, timed) -> List[Dict[str, Any]]:
        def count(status: str) -> int:
            return sum(1 for r in service_rows if r["status"] == status)
        times = sorted(r["response_ms"] for r in timed)
        p95 = times[min(len(times) - 1, int(round(0.95 * (len(times) - 1))))] if times else None
        slow = timed[0] if timed else None
        rows = [
            ("Portal", self.portal.url if self.portal else ""),
            ("Signed in as", me.get("username") or "(anonymous)"),
            ("Run at", dt.datetime.now().strftime("%Y-%m-%d %H:%M")),
            ("Check level", self.opts.get("check_level") or "layer"),
            ("Web maps", len(map_rows)),
            ("Web maps that could not be read", sum(1 for r in map_rows if r["error"])),
            ("Layers listed", len(layer_rows)),
            ("Distinct URLs", len(service_rows)),
            ("OK", count(OK)),
            (f"Slow (over {self.opts.get('slow_ms') or 2000:g} ms)", count(SLOW)),
            ("Errors", count(ERROR)),
            ("Timed out", count(TIMEOUT)),
            ("Unreachable", count(UNREACHABLE)),
            ("Not checked", count(NOT_CHECKED)),
            ("Layers with no URL to check", sum(1 for r in layer_rows if not r["checked_url"])),
            ("Web maps with a failing layer", sum(1 for r in map_rows if r["failing_layers"])),
            ("Median response (ms)", round(statistics.median(times), 1) if times else None),
            ("95th percentile response (ms)", p95),
            ("Slowest URL", f"{slow['checked_url']} ({slow['response_ms']} ms)" if slow else ""),
        ]
        return [{"metric": k, "value": v} for k, v in rows]


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def safe_text(value: Any) -> Any:
    """Numbers stay numbers; text Excel would run as a formula gets a leading '."""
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


def write_excel(path: str, tables: List[Table]) -> bool:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        log.warning("openpyxl is not installed, so no Excel file was written (CSV only). "
                    "Install it with: python -m pip install openpyxl")
        return False
    fills = {SLOW: "FFF2CC", ERROR: "F8CBAD", TIMEOUT: "F8CBAD", UNREACHABLE: "F8CBAD"}
    wb = Workbook()
    wb.remove(wb.active)
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="305496")
    for table in tables:
        ws = wb.create_sheet(title=re.sub(r"[\[\]:*?/\\]", "_", table.title)[:31])
        ws.append(table.columns)
        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill
        widths = [min(len(c), 40) for c in table.columns]
        status_col = table.columns.index("status") + 1 if "status" in table.columns else 0
        for r, row in enumerate(table.rows, start=2):
            values = []
            for i, col in enumerate(table.columns):
                v = safe_text(row.get(col, ""))
                if isinstance(v, str) and len(v) > EXCEL_CELL_LIMIT:
                    v = v[:EXCEL_CELL_LIMIT - 3] + "..."
                values.append(v)
                widths[i] = max(widths[i], min(len(str(v)), 70))
            ws.append(values)
            if status_col and row.get("status") in fills:
                ws.cell(row=r, column=status_col).fill = PatternFill("solid", fgColor=fills[row["status"]])
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w + 2
        ws.freeze_panes = "A2"
        if table.rows and table.slug != "summary":
            ws.auto_filter.ref = ws.dimensions
    wb.save(path)
    return True


def write_tables(tables: List[Table], out_dir: str, prefix: str, fmt: str = "both") -> List[str]:
    os.makedirs(out_dir, exist_ok=True)
    written: List[str] = []
    if fmt in ("csv", "both"):
        for t in tables:
            path = os.path.join(out_dir, f"{prefix}_{t.slug}.csv")
            write_csv(path, t)
            written.append(path)
    if fmt in ("excel", "both"):
        path = os.path.join(out_dir, f"{prefix}.xlsx")
        if write_excel(path, tables):
            written.append(path)
    return written


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def load_config(path: Optional[str]) -> Dict[str, Any]:
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ReportError(f"Could not read config file {path}: {exc}") from None
    if not isinstance(raw, dict):
        raise ReportError(f"{path} must hold a JSON object.")
    cfg = {k.replace("-", "_"): v for k, v in raw.items() if not k.startswith("_")}
    bad = [k for k in cfg if any(s in k.lower() for s in _SECRET_WORDS) and k != "token_hosts"]
    if bad:
        raise ReportError(f"{path} has {', '.join(bad)}. Passwords and tokens don't go in the config "
                          f"file: set {ENV_PASSWORD} for the session or let the script ask.")
    unknown = [k for k in cfg if k not in DEFAULTS]
    if unknown:
        log.warning("Ignoring unknown config keys: %s", ", ".join(unknown))
    return {k: v for k, v in cfg.items() if k in DEFAULTS}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="webmap_service_report.py",
        description="List every web map in a portal with the service URLs its layers use, time a "
                    "request to each service, and write CSV and Excel.",
        epilog="Read-only: nothing in the portal or in any service is changed.")
    p.add_argument("--version", action="version", version=f"webmap-service-report {__version__}")
    p.add_argument("--config", help="JSON file with any option below (no passwords).")
    g = p.add_argument_group("sign-in")
    g.add_argument("--portal", help=f"Portal URL, e.g. https://gis.example.com/portal or "
                                    f"https://myorg.maps.arcgis.com (or set {ENV_URL}).")
    g.add_argument("--auth", choices=AUTH_CHOICES,
                   help="pro, builtin, profile, iwa, pki or none. Default auto: profile if --profile, "
                        "pki if --cert-file, builtin if a user name is given, otherwise pro.")
    g.add_argument("--user", help=f"User for --auth builtin (or {ENV_USER}); password from "
                                  f"{ENV_PASSWORD} or a prompt.")
    g.add_argument("--profile", help="Saved ArcGIS API for Python profile for --auth profile.")
    g.add_argument("--cert-file", help="Client certificate (PEM) for --auth pki.")
    g.add_argument("--key-file", help="Private key (PEM) for the certificate, if separate.")
    g.add_argument("--ca-bundle", help="PEM file with your internal certificate authority.")
    g.add_argument("--no-verify-ssl", action="store_true", default=None,
                   help="Don't check certificates (test machines only; prefer --ca-bundle).")
    s = p.add_argument_group("which web maps")
    s.add_argument("--owners", nargs="+", help="Only web maps owned by these users.")
    s.add_argument("--query", help='Extra search terms, e.g. "tags:pipeline".')
    s.add_argument("--item-ids", nargs="+", help="Only these web map item ids (no search).")
    s.add_argument("--max-maps", type=int, help="Stop after this many web maps (for a trial run).")
    s.add_argument("--no-basemaps", action="store_true", default=None, help="Leave out basemap layers.")
    c = p.add_argument_group("timing")
    c.add_argument("--check-level", choices=["layer", "service"],
                   help="layer (default): time each layer URL the maps use; service: time each "
                        "service once (.../FeatureServer), fewer requests.")
    c.add_argument("--no-check", action="store_true", default=None,
                   help="Only list maps and URLs; don't time anything.")
    c.add_argument("--samples", type=int, help="Requests per URL; the median is reported (default 1).")
    c.add_argument("--slow-ms", type=float, help="Mark answers slower than this as Slow (default 2000).")
    c.add_argument("--check-timeout", type=float, help="Seconds to wait per service (default 30).")
    c.add_argument("--check-workers", type=int, help=f"Services timed at once (default 8, max {MAX_WORKERS}).")
    c.add_argument("--per-host", type=int, help="At most this many requests at once to one host (default 4).")
    c.add_argument("--token-hosts", nargs="+",
                   help="Extra hosts that may receive your token (e.g. a non-federated server "
                        "that trusts the portal). '*.example.com' allowed.")
    o = p.add_argument_group("output")
    o.add_argument("--out-dir", help="Folder for the files (default: webmap_reports).")
    o.add_argument("--prefix", help="File name prefix (default: webmap_services_<date>_<time>).")
    o.add_argument("--format", choices=["csv", "excel", "both"], help="Default: both.")
    o.add_argument("--top", type=int, help="Rows in the Slowest services sheet (default 25).")
    o.add_argument("--workers", type=int, help="Portal requests at once while reading maps (default 4).")
    o.add_argument("--timeout", type=float, help="Seconds per portal request (default 60).")
    o.add_argument("-v", "--verbose", action="store_true", help="Log every request.")
    o.add_argument("-q", "--quiet", action="store_true", help="Only warnings and errors.")
    return p


def resolve_options(args: argparse.Namespace) -> Dict[str, Any]:
    opts = dict(DEFAULTS)
    opts.update(load_config(args.config))
    for key, value in vars(args).items():
        if key in ("config", "verbose", "quiet") or value is None:
            continue
        opts[key] = value
    for key in ("samples", "check_workers", "per_host", "workers", "top"):
        if int(opts.get(key) or 0) < 1:
            raise ReportError(f"--{key.replace('_', '-')} must be 1 or more.")
    if int(opts["samples"]) > 10:
        raise ReportError("--samples is limited to 10.")
    return opts


def run(opts: Dict[str, Any], portal: Optional[Portal] = None, http: Optional[Http] = None) -> Dict[str, Any]:
    http = http or Http(float(opts.get("timeout") or 60), not opts.get("no_verify_ssl"),
                        opts.get("ca_bundle") or "", opts.get("cert_file") or "", opts.get("key_file") or "")
    portal = portal or connect(opts, http)
    me = describe_session(portal)
    if not me["username"] and portal.label != "none":
        log.warning("The portal treated this session as anonymous; only public web maps will show.")
    report = Report(portal, opts, http)
    tables = report.run(me)
    prefix = opts.get("prefix") or f"webmap_services_{dt.datetime.now():%Y%m%d_%H%M}"
    files = write_tables(tables, opts.get("out_dir") or "webmap_reports", prefix, opts.get("format") or "both")
    return {"tables": tables, "files": files, "requests": portal.requests, "me": me}


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    level = logging.DEBUG if args.verbose else logging.WARNING if args.quiet else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    try:
        opts = resolve_options(args)
        result = run(opts)
    except ReportError as exc:
        log.error("%s", exc)
        return 2
    except PortalError as exc:
        log.error("The portal refused: %s", exc)
        return 2
    except KeyboardInterrupt:
        log.error("Stopped.")
        return 130
    summary = {r["metric"]: r["value"] for r in result["tables"][0].rows}
    log.info("%s web maps, %s layers, %s distinct URLs: %s OK, %s slow, %s failing.",
             summary.get("Web maps"), summary.get("Layers listed"), summary.get("Distinct URLs"),
             summary.get("OK"), next((v for k, v in summary.items() if k.startswith("Slow (")), 0),
             sum(int(summary.get(k) or 0) for k in ("Errors", "Timed out", "Unreachable")))
    for f in result["files"]:
        print(f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
