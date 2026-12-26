"""Portal sign-in and small REST helpers.

Credentials are never stored in the config. Two ways to sign in:

1. Leave ``ARCGIS_PORTAL_USER`` / ``ARCGIS_PORTAL_PASSWORD`` unset and sign
   in to the portal in ArcGIS Pro first (or use Windows/IWA sign-in). The
   scripts use Pro's active portal.
2. Set both variables for the session; the scripts call
   ``arcpy.SignInToPortal`` with ``publish.portal_url``.
"""
from __future__ import annotations

import json
import os
import ssl
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

from .log import get_logger

log = get_logger("portal")

ENV_USER = "ARCGIS_PORTAL_USER"
ENV_PASSWORD = "ARCGIS_PORTAL_PASSWORD"


def _norm(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


def ensure_signed_in(portal_url: str = "") -> str:
    """Sign in if credentials are in the environment; return the portal URL in use."""
    from .arcpy_helpers import get_arcpy

    arcpy = get_arcpy()
    user, password = os.environ.get(ENV_USER), os.environ.get(ENV_PASSWORD)
    if user and password:
        if not portal_url:
            raise RuntimeError(f"{ENV_USER} is set, so publish.portal_url is required to sign in.")
        log.info("Signing in to %s as %s", portal_url, user)
        arcpy.SignInToPortal(portal_url, user, password)
    active = arcpy.GetActivePortalURL() or ""
    if not active:
        raise RuntimeError("No active portal. Sign in to your portal in ArcGIS Pro, "
                           f"or set {ENV_USER} and {ENV_PASSWORD}.")
    if portal_url and _norm(active) != _norm(portal_url):
        log.warning("Pro's active portal is %s, not the configured %s. Publishing goes to the "
                    "active portal; make it the active portal in Pro or set the env variables.",
                    active, portal_url)
    token = get_token()
    if not token:
        raise RuntimeError(f"Not signed in to {active}. Sign in in ArcGIS Pro or set {ENV_USER}/{ENV_PASSWORD}.")
    return active.rstrip("/")


def get_token() -> Optional[Dict[str, Any]]:
    """Token of the active portal (dict with token, referer, expires) or None."""
    from .arcpy_helpers import get_arcpy

    try:
        return get_arcpy().GetSigninToken()
    except Exception:
        return None


def get_json(url: str, params: Optional[Dict[str, Any]] = None, token: Optional[Dict[str, Any]] = None,
             timeout: float = 30, verify_ssl: bool = True) -> Dict[str, Any]:
    """GET ``url`` with ``f=json`` (and the token) and return the parsed JSON.

    The token is sent as a form-encoded POST body rather than in the URL so
    it does not end up in server or proxy logs.
    """
    query = dict(params or {})
    query["f"] = "json"
    headers = {"User-Agent": "arcgis-enterprise-migration"}
    if token and token.get("token"):
        query["token"] = token["token"]
        if token.get("referer"):
            headers["Referer"] = token["referer"]
    data = urllib.parse.urlencode(query).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    context = None
    if url.lower().startswith("https") and not verify_ssl:
        log.warning("SSL certificate checks are off for %s (verify.verify_ssl: false)", url)
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
        body = response.read().decode("utf-8", errors="replace")
    try:
        return json.loads(body)
    except ValueError:
        return {"error": {"message": "response was not JSON", "body": body[:300]}}
