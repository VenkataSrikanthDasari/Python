"""A small, read-only client for the portal sharing REST API.

The client talks to ``<portal>/sharing/rest`` (and ``<portal>/portaladmin``
for the license report) through a *session*, which knows how to send one
request. Three sessions exist (see ``auth.py``):

* ``TokenSession``   - a token from generateToken or from ArcGIS Pro, sent
                       over plain HTTPS (standard library only).
* ``ArcGISSession``  - an ``arcgis.gis.GIS`` connection (saved profiles,
                       Windows sign-in / IWA, PKI, SAML through Pro).

Tokens are always sent in the POST body, never in the URL, so they do not
end up in web server or proxy logs.
"""
from __future__ import annotations

import json
import logging
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Iterator, List, Optional

log = logging.getLogger("portal_tools")

USER_AGENT = "portal-admin-tools/1.0"

# The only endpoints these tools ever call. All of them are reads. Anything
# else (addItem, updateUserRole, share, deleteItems, ...) is refused before a
# request is sent, so a bug or a typo can never change the portal.
_SEG = r"[^/]+"
READ_ENDPOINTS = [re.compile("^" + p + "$", re.IGNORECASE) for p in (
    r"/sharing/rest/info",
    r"/sharing/rest/portals/self",
    r"/sharing/rest/portals/self/users",
    r"/sharing/rest/portals/self/roles",
    rf"/sharing/rest/portals/self/roles/{_SEG}/privileges",
    r"/sharing/rest/portals/self/userLicenseTypes",
    r"/sharing/rest/portals/self/purchases",
    r"/sharing/rest/portals/self/servers",
    r"/sharing/rest/community/users",
    rf"/sharing/rest/community/users/{_SEG}",
    r"/sharing/rest/community/groups",
    rf"/sharing/rest/community/groups/{_SEG}",
    rf"/sharing/rest/community/groups/{_SEG}/users",
    rf"/sharing/rest/content/users/{_SEG}",
    rf"/sharing/rest/content/users/{_SEG}/{_SEG}",
    rf"/sharing/rest/content/groups/{_SEG}",
    rf"/sharing/rest/content/items/{_SEG}",
    rf"/sharing/rest/content/items/{_SEG}/groups",
    rf"/sharing/rest/content/listings/{_SEG}/userEntitlements",
    r"/sharing/rest/search",
    r"/portaladmin/license",
)]

# REST operations that change a portal. A folder id or user name that is
# exactly one of these words is refused too, to be safe.
_WRITE_WORDS = {
    "add", "additem", "update", "updateitem", "delete", "deleteitems", "create", "remove",
    "share", "unshare", "reassign", "move", "protect", "unprotect", "invite", "join",
    "leave", "disable", "enable", "export", "import", "applyedits", "removeusers",
    "addusers", "updateuserrole", "updateuserlicensetype", "generatetoken",
}


def is_read_endpoint(url: str, base_path: str = "") -> bool:
    """True when ``url`` is one of the read endpoints in READ_ENDPOINTS.

    ``base_path`` is the portal's own path (``/portal`` for
    https://host/portal), which is removed before matching.
    """
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    base = base_path.rstrip("/")
    if base and path.lower().startswith(base.lower() + "/"):
        path = path[len(base):]
    last = path.rsplit("/", 1)[-1]
    if urllib.parse.unquote(last).lower() in _WRITE_WORDS:
        return False
    return any(p.match(path) for p in READ_ENDPOINTS)


class PortalError(RuntimeError):
    """The portal answered with an error (or could not be reached)."""

    def __init__(self, message: str, code: Optional[int] = None, url: str = ""):
        super().__init__(message)
        self.code = code
        self.url = url

    @property
    def is_permission(self) -> bool:
        text = str(self).lower()
        return self.code in (401, 403) or "not authorized" in text or "permission" in text \
            or "does not have privileges" in text


class ReadOnlyViolation(PortalError):
    """Raised before sending a request that would change the portal."""


def error_of(result: Any) -> Optional[Dict[str, Any]]:
    if isinstance(result, dict) and isinstance(result.get("error"), dict):
        return result["error"]
    return None


def make_ssl_context(verify: bool = True, ca_bundle: str = "") -> Optional[ssl.SSLContext]:
    if ca_bundle:
        return ssl.create_default_context(cafile=ca_bundle)
    if not verify:
        log.warning("SSL certificate checks are OFF (--no-verify-ssl). Use --ca-bundle instead "
                    "if your portal uses an internal certificate authority.")
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return None


class UrllibTransport:
    """Sends form-encoded POST requests and returns parsed JSON.

    Retries a few times on network errors and HTTP 5xx answers.
    """

    def __init__(self, timeout: float = 60, verify_ssl: bool = True, ca_bundle: str = "",
                 retries: int = 3, sleep: Callable[[float], None] = time.sleep):
        self.timeout = timeout
        self.context = make_ssl_context(verify_ssl, ca_bundle)
        self.retries = max(1, retries)
        self.sleep = sleep

    def post(self, url: str, params: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Any:
        data = urllib.parse.urlencode({k: _form_value(v) for k, v in params.items()
                                       if v is not None}).encode("utf-8")
        hdrs = {"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"}
        hdrs.update(headers or {})
        last_error: Optional[Exception] = None
        for attempt in range(1, self.retries + 1):
            request = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=self.timeout, context=self.context) as resp:
                    body = resp.read().decode("utf-8", errors="replace")
                break
            except urllib.error.HTTPError as exc:
                if exc.code < 500 or attempt == self.retries:
                    body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
                    try:
                        return json.loads(body)
                    except ValueError:
                        raise PortalError(f"HTTP {exc.code} from the portal", exc.code, url) from None
                last_error = exc
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                last_error = exc
                if attempt == self.retries:
                    reason = getattr(exc, "reason", exc)
                    raise PortalError(f"Could not reach {url}: {reason}", None, url) from None
            log.debug("Retrying %s after %s (attempt %d)", url, last_error, attempt)
            self.sleep(min(2 ** (attempt - 1), 8))
        try:
            return json.loads(body)
        except ValueError:
            snippet = re.sub(r"\s+", " ", body)[:200]
            raise PortalError(f"The portal did not answer with JSON: {snippet}", None, url) from None


def _form_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


class TokenSession:
    """Sends requests with a portal token through a transport."""

    def __init__(self, transport: Any, token: str = "", referer: str = "",
                 refresh: Optional[Callable[[], str]] = None, label: str = "token"):
        self.transport = transport
        self.token = token
        self.referer = referer
        self._refresh = refresh
        self.label = label

    def request(self, url: str, params: Dict[str, Any]) -> Any:
        body = dict(params)
        headers: Dict[str, str] = {}
        if self.token:
            body["token"] = self.token
        if self.referer:
            headers["Referer"] = self.referer
        return self.transport.post(url, body, headers)

    def refresh(self) -> bool:
        if not self._refresh:
            return False
        self.token = self._refresh()
        return bool(self.token)


class ArcGISSession:
    """Sends requests through an ``arcgis.gis.GIS`` connection.

    Uses ``gis._con.post``, which carries whatever sign-in the GIS object
    made (token, IWA, PKI). It is an internal but long-standing part of the
    ArcGIS API for Python (1.x and 2.x).
    """

    def __init__(self, gis: Any, label: str = "arcgis"):
        self.gis = gis
        self.label = label

    def request(self, url: str, params: Dict[str, Any]) -> Any:
        try:
            result = self.gis._con.post(url, dict(params))
        except Exception as exc:  # the API raises plain Exceptions for portal errors
            text = str(exc)
            code = None
            m = re.search(r"Error Code:\s*(\d+)", text)
            if m:
                code = int(m.group(1))
            return {"error": {"code": code, "message": text.splitlines()[0] if text else "error"}}
        if isinstance(result, (str, bytes)):
            try:
                result = json.loads(result)
            except ValueError:
                return {"error": {"message": "The portal did not answer with JSON"}}
        return result

    def refresh(self) -> bool:
        return False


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


class PortalClient:
    """Read-only access to one portal."""

    def __init__(self, portal_url: str, session: Any, page_size: int = 100):
        self.portal_url = normalize_portal_url(portal_url)
        self.rest_url = self.portal_url + "/sharing/rest"
        self.admin_url = self.portal_url + "/portaladmin"
        self.session = session
        self.page_size = max(1, min(int(page_size), 100))
        self.requests = 0

    # -- single requests ------------------------------------------------------
    def url_for(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return f"{self.rest_url}/{path.lstrip('/')}"

    def get(self, path: str, **params: Any) -> Dict[str, Any]:
        """Run one read request and return its JSON. Raises PortalError."""
        url = self.url_for(path)
        if not is_read_endpoint(url, urllib.parse.urlsplit(self.portal_url).path):
            raise ReadOnlyViolation(f"Refused {url}: these tools only call read endpoints.", None, url)
        params = {k: v for k, v in params.items() if v is not None}
        params["f"] = "json"
        result = self._send(url, params)
        err = error_of(result)
        if err and err.get("code") in (498, 499) and self.session.refresh():
            log.info("Token expired; signed in again.")
            result = self._send(url, params)
            err = error_of(result)
        if err:
            details = "; ".join(str(d) for d in (err.get("details") or []) if d)
            message = err.get("message") or "error"
            if details and details not in message:
                message = f"{message} ({details})"
            raise PortalError(message, _int(err.get("code")), url)
        if not isinstance(result, dict):
            raise PortalError("Unexpected answer from the portal", None, url)
        return result

    def admin_get(self, path: str, **params: Any) -> Dict[str, Any]:
        return self.get(f"{self.admin_url}/{path.lstrip('/')}", **params)

    def _send(self, url: str, params: Dict[str, Any]) -> Any:
        self.requests += 1
        log.debug("POST %s %s", url, {k: v for k, v in params.items() if k != "token"})
        return self.session.request(url, params)

    # -- paging ---------------------------------------------------------------
    def pages(self, path: str, list_key: str, limit: Optional[int] = None,
              on_page: Optional[Callable[[Dict[str, Any]], None]] = None,
              **params: Any) -> Iterator[Dict[str, Any]]:
        """Yield every result of a paged endpoint (start/num/nextStart)."""
        start = 1
        seen = 0
        while True:
            res = self.get(path, start=start, num=self.page_size, **params)
            if on_page:
                on_page(res)
            items = res.get(list_key)
            if items is None:
                items = res.get("results") or []
            for item in items:
                yield item
                seen += 1
                if limit is not None and seen >= limit:
                    return
            nxt = _int(res.get("nextStart"))
            if not items or nxt is None or nxt <= start or nxt == -1:
                return
            start = nxt

    def all(self, path: str, list_key: str, **params: Any) -> List[Dict[str, Any]]:
        return list(self.pages(path, list_key, **params))

    def total(self, path: str, **params: Any) -> int:
        res = self.get(path, start=1, num=1, **params)
        return _int(res.get("total")) or 0


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
