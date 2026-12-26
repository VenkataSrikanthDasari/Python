"""Command line shared by every tool."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys
from typing import Any, Dict, List, Optional, Sequence

from . import __version__
from .auth import AUTH_CHOICES, ENV_PASSWORD, ENV_URL, ENV_USER, SignInError, check_admin, connect
from .client import PortalError
from .data import PortalData
from .output import Table, write_tables
from .reports import REPORT_HELP, REPORTS

log = logging.getLogger("portal_tools")

DEFAULTS: Dict[str, Any] = {
    "auth": "auto", "portal": "", "user": "", "profile": "",
    "out_dir": "portal_reports", "prefix": "", "format": "both",
    "workers": 4, "timeout": 60, "page_size": 100,
    "no_verify_ssl": False, "ca_bundle": "",
    "days": 90, "include_disabled": False, "owners": [], "item_sharing": False,
    "item_counts": False, "no_groups": False, "no_group_item_counts": False,
    "no_item_counts": False, "members_only": False,
}

# Which extra options each report reads.
REPORT_OPTIONS = {
    "summary": ["days"],
    "users": ["item_counts", "no_groups"],
    "groups": ["no_group_item_counts"],
    "membership": ["members_only"],
    "roles": [],
    "licenses": [],
    "content": ["owners", "item_sharing"],
    "inactive": ["days", "include_disabled", "no_item_counts", "no_groups"],
}

_SECRET_KEYS = ("password", "token", "secret")


class ConfigError(ValueError):
    pass


def load_config(path: Optional[str]) -> Dict[str, Any]:
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Could not read config file {path}: {exc}") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must hold a JSON object.")
    cfg = {k.replace("-", "_"): v for k, v in raw.items() if not k.startswith("_")}
    bad = [k for k in cfg if any(s in k.lower() for s in _SECRET_KEYS)]
    if bad:
        raise ConfigError(f"{path} has {', '.join(bad)}. Passwords and tokens don't go in the config "
                          f"file: set {ENV_PASSWORD} for the session or let the tool ask.")
    unknown = [k for k in cfg if k not in DEFAULTS and k != "reports"]
    if unknown:
        log.warning("Ignoring unknown config keys: %s", ", ".join(unknown))
    return cfg


def build_parser(prog: str, description: str, reports: Optional[Sequence[str]]) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog, description=description,
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Read-only: nothing in the portal is created, changed or deleted.")
    p.add_argument("--version", action="version", version=f"portal-admin-tools {__version__}")
    p.add_argument("--config", help="JSON file with any of the options below (no passwords).")
    g = p.add_argument_group("sign-in")
    g.add_argument("--portal", help=f"Portal URL, e.g. https://gis.example.com/portal (or set {ENV_URL}).")
    g.add_argument("--auth", choices=AUTH_CHOICES,
                   help="pro = ArcGIS Pro's active portal; builtin = portal account with user name and "
                        "password; profile = saved ArcGIS API for Python profile; iwa = Windows sign-in. "
                        "Default auto: profile if --profile, builtin if a user name is given, else pro.")
    g.add_argument("--user", help=f"User name for --auth builtin (or set {ENV_USER}). The password comes "
                                  f"from {ENV_PASSWORD} or a prompt.")
    g.add_argument("--profile", help="Profile name for --auth profile.")
    g.add_argument("--no-verify-ssl", action="store_true", default=None,
                   help="Don't check the portal's certificate (prefer --ca-bundle).")
    g.add_argument("--ca-bundle", help="PEM file with your internal certificate authority.")
    o = p.add_argument_group("output")
    o.add_argument("--out-dir", help="Folder for the files (default: portal_reports).")
    o.add_argument("--prefix", help="File name prefix (default: portal_<report>_<date>_<time>).")
    o.add_argument("--format", choices=["csv", "excel", "both"], help="Default: both.")
    o.add_argument("--workers", type=int, help="Requests sent at once (default: 4).")
    o.add_argument("--timeout", type=float, help="Seconds per request (default: 60).")
    o.add_argument("--page-size", type=int, help="Results per page, 1-100 (default: 100).")
    o.add_argument("-v", "--verbose", action="store_true", help="Log every request.")
    o.add_argument("-q", "--quiet", action="store_true", help="Only log warnings and errors.")

    shown = set()
    for r in (reports or REPORTS.keys()):
        shown.update(REPORT_OPTIONS.get(r, []))
    if reports is None:
        p.add_argument("--reports", nargs="+", choices=list(REPORTS.keys()),
                       help="Reports to run (default: all). " +
                            "; ".join(f"{k}: {v}" for k, v in REPORT_HELP.items()))
    r = p.add_argument_group("report options")
    if "days" in shown:
        r.add_argument("--days", type=int, help="Inactive means no sign-in for this many days (default: 90).")
    if "include_disabled" in shown:
        r.add_argument("--include-disabled", action="store_true", default=None,
                       help="Also list disabled accounts as inactive.")
    if "owners" in shown:
        r.add_argument("--owners", nargs="+", help="Only the content of these users (default: every user).")
    if "item_sharing" in shown:
        r.add_argument("--item-sharing", action="store_true", default=None,
                       help="List the groups each shared item is shared with (one request per item).")
    if "item_counts" in shown:
        r.add_argument("--item-counts", action="store_true", default=None,
                       help="Add each user's item count (one search per user).")
    if "no_groups" in shown:
        r.add_argument("--no-groups", action="store_true", default=None,
                       help="Skip group memberships (one request per group).")
    if "no_group_item_counts" in shown:
        r.add_argument("--no-group-item-counts", action="store_true", default=None,
                       help="Skip the item count per group.")
    if "no_item_counts" in shown:
        r.add_argument("--no-item-counts", action="store_true", default=None,
                       help="Skip item counts for inactive users.")
    if "members_only" in shown:
        r.add_argument("--members-only", action="store_true", default=None,
                       help="Leave out users who belong to no group.")
    return p


def resolve_options(args: argparse.Namespace) -> Dict[str, Any]:
    opts = dict(DEFAULTS)
    opts.update(load_config(args.config))
    for key, value in vars(args).items():
        if key in ("config",) or value is None:
            continue
        opts[key] = value
    if opts.get("page_size"):
        opts["page_size"] = max(1, min(int(opts["page_size"]), 100))
    if int(opts.get("days") or 0) < 1:
        raise ConfigError("--days must be 1 or more.")
    return opts


def run(reports: Sequence[str], opts: Dict[str, Any], client: Any = None,
        data: Optional[PortalData] = None) -> Dict[str, Any]:
    """Sign in, run the reports and write the files. Returns what happened."""
    client = client or connect(opts)
    me = check_admin(client)
    opts = dict(opts, _me=me)
    data = data or PortalData(client, workers=int(opts.get("workers") or 4))
    tables: List[Table] = []
    ok, failed = [], []
    for name in reports:
        log.info("Running %s report...", name)
        try:
            tables.extend(REPORTS[name](data, opts))
            ok.append(name)
        except PortalError as exc:
            failed.append(name)
            data.note(name, f"Report failed: {exc}")
    if data.notes:
        tables.append(Table("Notes", "notes", ["report", "note"], list(data.notes)))
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M")
    label = reports[0] if len(reports) == 1 else "report"
    prefix = opts.get("prefix") or f"portal_{label}_{stamp}"
    files = write_tables(tables, opts.get("out_dir") or "portal_reports", prefix,
                         opts.get("format") or "both") if ok else []
    return {"ok": ok, "failed": failed, "tables": tables, "files": files, "requests": client.requests,
            "me": me}


def main(argv: Optional[Sequence[str]] = None, reports: Optional[Sequence[str]] = None,
         prog: Optional[str] = None, description: str = "") -> int:
    prog = prog or os.path.basename(sys.argv[0] or "portal_tools")
    if reports:
        description = description or "; ".join(REPORT_HELP[r] for r in reports)
    else:
        description = description or "Run several portal reports into one workbook."
    parser = build_parser(prog, description, reports)
    args = parser.parse_args(argv)
    level = logging.DEBUG if args.verbose else logging.WARNING if args.quiet else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    try:
        opts = resolve_options(args)
        chosen = list(reports or opts.get("reports") or REPORTS.keys())
        bad = [r for r in chosen if r not in REPORTS]
        if bad:
            raise ConfigError(f"Unknown report(s): {', '.join(bad)}. Choose from {', '.join(REPORTS)}.")
        result = run(chosen, opts)
    except (ConfigError, SignInError) as exc:
        log.error("%s", exc)
        return 2
    except PortalError as exc:
        log.error("The portal refused: %s", exc)
        return 2
    except KeyboardInterrupt:
        log.error("Stopped.")
        return 130
    for t in result["tables"]:
        log.info("  %-28s %6d rows", t.title, len(t.rows))
    for f in result["files"]:
        print(f)
    if result["failed"]:
        log.warning("Failed: %s (see the Notes sheet).", ", ".join(result["failed"]))
    log.info("Done: %d requests.", result["requests"])
    return 0 if result["ok"] else 1
