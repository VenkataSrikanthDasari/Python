"""Signing in. No password is ever stored in a file by these tools.

Ways to sign in (``--auth``):

``pro``      The portal ArcGIS Pro is signed in to (its active portal). Run
             the tools from Pro's Python (propy.bat). Uses ``arcpy`` for a
             token, or ``arcgis.gis.GIS("pro")`` when that is all there is.
``builtin``  A built-in portal account. The user name comes from ``--user`` or
             ARCGIS_PORTAL_USER, the password from ARCGIS_PORTAL_PASSWORD or a
             prompt. Needs only the Python standard library.
``profile``  A profile saved with the ArcGIS API for Python
             (``GIS(url, user, profile="name")`` once, beforehand). The
             password then lives in the Windows Credential Manager.
``iwa``      Windows sign-in (Integrated Windows Authentication), through the
             ArcGIS API for Python.
``auto``     (default) ``profile`` if --profile is given, ``builtin`` if a user
             name is given, otherwise ``pro``.
"""
from __future__ import annotations

import getpass
import logging
import os
import sys
from typing import Any, Callable, Dict, Optional

from .client import (ArcGISSession, PortalClient, PortalError, TokenSession, UrllibTransport,
                     error_of, normalize_portal_url)

log = logging.getLogger("portal_tools")

ENV_URL = "ARCGIS_PORTAL_URL"
ENV_USER = "ARCGIS_PORTAL_USER"
ENV_PASSWORD = "ARCGIS_PORTAL_PASSWORD"

AUTH_CHOICES = ("auto", "pro", "builtin", "profile", "iwa")


class SignInError(RuntimeError):
    pass


def pick_auth(auth: str, user: str = "", profile: str = "") -> str:
    if auth and auth != "auto":
        return auth
    if profile:
        return "profile"
    if user or os.environ.get(ENV_USER):
        return "builtin"
    return "pro"


def get_password(user: str, prompt: Callable[[str], str] = getpass.getpass) -> str:
    password = os.environ.get(ENV_PASSWORD, "")
    if password:
        return password
    if not sys.stdin or not sys.stdin.isatty():
        raise SignInError(f"No password: set {ENV_PASSWORD} for this session, or run the tool "
                          "in a console so it can ask for one.")
    return prompt(f"Password for {user}: ")


def generate_token(transport: Any, portal_url: str, user: str, password: str,
                   minutes: int = 120) -> str:
    """Built-in account sign-in through <portal>/sharing/rest/generateToken."""
    url = normalize_portal_url(portal_url) + "/sharing/rest/generateToken"
    result = transport.post(url, {"username": user, "password": password, "client": "referer",
                                  "referer": normalize_portal_url(portal_url),
                                  "expiration": minutes, "f": "json"},
                            {"Referer": normalize_portal_url(portal_url)})
    err = error_of(result)
    if err:
        msg = err.get("message") or "sign-in failed"
        details = "; ".join(str(d) for d in err.get("details") or [] if d)
        raise SignInError(f"Sign-in to {portal_url} as {user} failed: {msg}" + (f" ({details})" if details else ""))
    token = (result or {}).get("token")
    if not token:
        raise SignInError(f"Sign-in to {portal_url} as {user} returned no token.")
    return token


def _import_arcpy() -> Any:
    import arcpy  # type: ignore  # noqa: F401
    return arcpy


def _import_gis() -> Any:
    from arcgis.gis import GIS  # type: ignore
    return GIS


def connect(options: Dict[str, Any], transport: Optional[Any] = None,
            arcpy_loader: Callable[[], Any] = _import_arcpy,
            gis_loader: Callable[[], Any] = _import_gis,
            prompt: Callable[[str], str] = getpass.getpass) -> PortalClient:
    """Sign in as ``options`` says and return a read-only PortalClient."""
    portal = normalize_portal_url(options.get("portal") or os.environ.get(ENV_URL, ""))
    user = options.get("user") or os.environ.get(ENV_USER, "")
    profile = options.get("profile") or ""
    auth = pick_auth(options.get("auth") or "auto", user, profile)
    page_size = int(options.get("page_size") or 100)
    transport = transport or UrllibTransport(timeout=float(options.get("timeout") or 60),
                                             verify_ssl=not options.get("no_verify_ssl"),
                                             ca_bundle=options.get("ca_bundle") or "")

    if auth == "builtin":
        if not portal:
            raise SignInError(f"--auth builtin needs the portal URL (--portal or {ENV_URL}).")
        if not user:
            raise SignInError(f"--auth builtin needs a user name (--user or {ENV_USER}).")
        password = get_password(user, prompt)
        token = generate_token(transport, portal, user, password)

        def refresh() -> str:
            return generate_token(transport, portal, user, password)

        log.info("Signed in to %s as %s (built-in account).", portal, user)
        return PortalClient(portal, TokenSession(transport, token, portal, refresh, "builtin"), page_size)

    if auth == "pro":
        try:
            arcpy = arcpy_loader()
        except ImportError:
            arcpy = None
        if arcpy is not None:
            active = normalize_portal_url(arcpy.GetActivePortalURL() or "")
            info = None
            try:
                info = arcpy.GetSigninToken()
            except Exception:  # noqa: BLE001 - arcpy raises various errors when signed out
                info = None
            if not active or not info or not info.get("token"):
                raise SignInError("ArcGIS Pro is not signed in to a portal. Sign in to your portal in "
                                  "ArcGIS Pro (and make it the active portal), or use --auth builtin.")
            if portal and portal.lower() != active.lower():
                raise SignInError(f"ArcGIS Pro's active portal is {active}, not {portal}. Make {portal} the "
                                  "active portal in ArcGIS Pro, or leave out --portal.")
            log.info("Using ArcGIS Pro's active portal %s.", active)
            referer = info.get("referer") or active
            return PortalClient(active, TokenSession(transport, info["token"], referer, None, "pro"), page_size)
        try:
            GIS = gis_loader()
        except ImportError:
            raise SignInError("--auth pro needs ArcGIS Pro's Python (arcpy) or the ArcGIS API for "
                              "Python. Run the tool with propy.bat, or use --auth builtin.") from None
        gis = GIS("pro")
        log.info("Using ArcGIS Pro's active portal %s (ArcGIS API for Python).", gis.url)
        return PortalClient(gis.url, ArcGISSession(gis, "pro"), page_size)

    if auth in ("profile", "iwa"):
        try:
            GIS = gis_loader()
        except ImportError:
            raise SignInError(f"--auth {auth} needs the ArcGIS API for Python (the arcgis package, "
                              "included with ArcGIS Pro).") from None
        verify = not options.get("no_verify_ssl")
        try:
            if auth == "profile":
                if not profile:
                    raise SignInError("--auth profile needs --profile NAME.")
                gis = GIS(portal, profile=profile, verify_cert=verify) if portal else \
                    GIS(profile=profile, verify_cert=verify)
            else:
                if not portal:
                    raise SignInError(f"--auth iwa needs the portal URL (--portal or {ENV_URL}).")
                gis = GIS(portal, verify_cert=verify)
        except SignInError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SignInError(f"Sign-in failed: {exc}") from None
        if getattr(gis, "users", None) is not None and getattr(gis.users, "me", "x") is None:
            raise SignInError(f"Connected to {gis.url} anonymously, so admin reports would be empty. "
                              "Check the profile or Windows sign-in.")
        log.info("Signed in to %s with the ArcGIS API for Python (%s).", gis.url, auth)
        return PortalClient(gis.url, ArcGISSession(gis, auth), page_size)

    raise SignInError(f"Unknown --auth {auth!r}. Choose one of {', '.join(AUTH_CHOICES)}.")


def whoami(client: PortalClient) -> Dict[str, Any]:
    """The signed-in user and their role, from portals/self."""
    info = client.get("portals/self")
    user = info.get("user") or {}
    return {"username": user.get("username", ""), "role": user.get("role", ""),
            "privileges": user.get("privileges") or [], "portal": info}


def check_admin(client: PortalClient) -> Dict[str, Any]:
    """Warn (don't fail) when the signed-in account is not an administrator."""
    me = whoami(client)
    privileges = set(me["privileges"])
    is_admin = me["role"] == "org_admin" or "portal:admin:viewUsers" in privileges
    if not me["username"]:
        raise PortalError("The portal treated this session as anonymous. Check the sign-in.")
    if not is_admin:
        log.warning("%s is not an administrator. Reports will only show what this account can see "
                    "(no e-mail addresses, last logins or other members' private content).",
                    me["username"])
    me["is_admin"] = is_admin
    return me
