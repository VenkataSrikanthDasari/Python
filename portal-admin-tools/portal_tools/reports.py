"""The reports. Each takes a PortalData and options and returns Tables.

All of them only read from the portal.
"""
from __future__ import annotations

import logging
from collections import Counter, OrderedDict
from typing import Any, Callable, Dict, List

from .client import PortalError
from .data import BUILTIN_ROLES, MEMBER_LABELS, PortalData, mb, to_utc
from .output import Table

log = logging.getLogger("portal_tools")

LOGIN_TYPES = {"arcgis": "Built-in", "enterprise": "Enterprise (SAML, AD or LDAP)"}


def _join(values: Any, sep: str = "; ") -> str:
    return sep.join(str(v) for v in values or [] if v not in (None, ""))


def _never_signed_in(last: Any) -> bool:
    try:
        return int(last) <= 0
    except (TypeError, ValueError):
        return True


def _user_basics(data: PortalData, u: Dict[str, Any]) -> Dict[str, Any]:
    role_id, role = data.role_of(u)
    type_id = u.get("userLicenseTypeId") or ""
    last = u.get("lastLogin")
    never = _never_signed_in(last)
    return {
        "username": u.get("username", ""),
        "full_name": u.get("fullName", ""),
        "email": u.get("email", ""),
        "status": "Disabled" if u.get("disabled") else "Active",
        "role": role,
        "role_id": role_id,
        "user_type": data.user_type_name(type_id),
        "user_type_id": type_id,
        "login_type": LOGIN_TYPES.get(u.get("provider") or "", u.get("provider") or ""),
        "idp_username": u.get("idpUsername") or "",
        "created_utc": to_utc(u.get("created")),
        "modified_utc": to_utc(u.get("modified")),
        "last_login_utc": to_utc(last),
        "days_since_last_login": data.days_since(last),
        "never_logged_in": never,
        "storage_usage_mb": mb(u.get("storageUsage")),
    }


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

USER_COLUMNS = ["username", "full_name", "email", "status", "role", "role_id", "user_type",
                "user_type_id", "login_type", "idp_username", "level", "mfa_enabled", "created_utc",
                "last_login_utc", "days_since_last_login", "never_logged_in", "modified_utc",
                "storage_usage_mb", "storage_quota_mb", "group_count", "groups_owned",
                "groups_managed", "groups", "tags"]


def users_report(data: PortalData, opts: Dict[str, Any]) -> List[Table]:
    with_groups = not opts.get("no_groups")
    with_items = bool(opts.get("item_counts"))
    columns = list(USER_COLUMNS)
    if with_items:
        columns.insert(columns.index("group_count"), "item_count")
    if not with_groups:
        for c in ("group_count", "groups_owned", "groups_managed", "groups"):
            columns.remove(c)
    users = data.users()
    memberships = data.user_groups() if with_groups else {}
    counts = data.user_item_counts([u["username"] for u in users]) if with_items else {}
    rows = []
    for u in users:
        row = _user_basics(data, u)
        row.update({
            "level": u.get("level", ""),
            "mfa_enabled": u.get("mfaEnabled", "") if "mfaEnabled" in u else "",
            "storage_quota_mb": mb(u.get("storageQuota")),
            "tags": _join(u.get("tags")),
        })
        if with_groups:
            mine = memberships.get(u["username"], [])
            row.update({
                "group_count": len(mine),
                "groups_owned": _join(t for t, k in mine if k == "owner"),
                "groups_managed": _join(t for t, k in mine if k == "admin"),
                "groups": _join(t for t, _ in mine),
            })
        if with_items:
            row["item_count"] = counts.get(u["username"], "")
        rows.append(row)
    return [Table("Users", "users", columns, rows)]


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------

GROUP_COLUMNS = ["group_id", "title", "owner", "access", "member_count", "manager_count",
                 "managers", "item_count", "created_utc", "modified_utc", "invitation_only",
                 "view_only", "shared_update", "membership_access", "linked_enterprise_group",
                 "protected", "tags", "summary", "group_page"]
MEMBER_COLUMNS = ["group_id", "group", "username", "full_name", "member_type", "user_type",
                  "role", "status", "last_login_utc"]


def groups_report(data: PortalData, opts: Dict[str, Any]) -> List[Table]:
    groups = data.groups()
    members = data.group_members()
    with_items = not opts.get("no_group_item_counts")
    item_counts = data.group_item_counts() if with_items else {}
    columns = [c for c in GROUP_COLUMNS if with_items or c != "item_count"]
    by_name = data.user_by_name()
    group_rows, member_rows = [], []
    for g in groups:
        gid = g.get("id", "")
        mem = members.get(gid, [])
        managers = [n for n, k in mem if k in ("owner", "admin")]
        caps = g.get("capabilities") or []
        if isinstance(caps, str):
            caps = caps.split(",")
        group_rows.append({
            "group_id": gid,
            "title": g.get("title", ""),
            "owner": g.get("owner", ""),
            "access": g.get("access", ""),
            "member_count": len(mem),
            "manager_count": len(managers),
            "managers": _join(managers),
            "item_count": item_counts.get(gid, ""),
            "created_utc": to_utc(g.get("created")),
            "modified_utc": to_utc(g.get("modified")),
            "invitation_only": bool(g.get("isInvitationOnly")),
            "view_only": bool(g.get("isViewOnly")),
            "shared_update": "updateitemcontrol" in [c.strip().lower() for c in caps],
            "membership_access": g.get("membershipAccess") or "",
            "linked_enterprise_group": g.get("providerGroupName") or "",
            "protected": bool(g.get("protected")),
            "tags": _join(g.get("tags")),
            "summary": g.get("snippet") or "",
            "group_page": f"{data.client.portal_url}/home/group.html?id={gid}" if gid else "",
        })
        for name, kind in mem:
            u = by_name.get(name)
            basics = _user_basics(data, u) if u else {}
            member_rows.append({
                "group_id": gid,
                "group": g.get("title", ""),
                "username": name,
                "full_name": basics.get("full_name", ""),
                "member_type": MEMBER_LABELS[kind],
                "user_type": basics.get("user_type", ""),
                "role": basics.get("role", ""),
                "status": basics.get("status", "" if u else "Not in this organization"),
                "last_login_utc": basics.get("last_login_utc", ""),
            })
    return [Table("Groups", "groups", columns, group_rows),
            Table("Group members", "group_members", MEMBER_COLUMNS, member_rows)]


# ---------------------------------------------------------------------------
# Group membership matrix
# ---------------------------------------------------------------------------

def membership_report(data: PortalData, opts: Dict[str, Any]) -> List[Table]:
    groups = data.groups()
    members = data.group_members()
    titles: "OrderedDict[str, str]" = OrderedDict()
    used: Counter = Counter(g.get("title", "") for g in groups)
    for g in groups:
        title = g.get("title") or g.get("id")
        if used[g.get("title", "")] > 1:  # two groups with the same title
            title = f"{title} [{g.get('owner', '')}, {g.get('id', '')[:6]}]"
        titles[g["id"]] = title
    by_user: Dict[str, Dict[str, str]] = {}
    for gid, mem in members.items():
        for name, kind in mem:
            by_user.setdefault(name, {})[titles.get(gid, gid)] = MEMBER_LABELS[kind]
    base = ["username", "full_name", "user_type", "role", "status", "group_count"]
    rows = []
    known = data.user_by_name()
    names = [u["username"] for u in data.users()] + sorted(n for n in by_user if n not in known)
    for name in names:
        u = known.get(name)
        basics = _user_basics(data, u) if u else {"status": "Not in this organization"}
        cells = by_user.get(name, {})
        if opts.get("members_only") and not cells:
            continue
        row = {"username": name, "full_name": basics.get("full_name", ""),
               "user_type": basics.get("user_type", ""), "role": basics.get("role", ""),
               "status": basics.get("status", ""), "group_count": len(cells)}
        row.update(cells)
        rows.append(row)
    return [Table("Membership matrix", "membership_matrix", base + list(titles.values()), rows)]


# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------

ROLE_COLUMNS = ["role_id", "role", "built_in", "description", "user_count", "privilege_count",
                "created_utc", "modified_utc"]
PRIVILEGE_COLUMNS = ["role", "role_id", "privilege", "area", "privilege_level", "action"]


def roles_report(data: PortalData, opts: Dict[str, Any]) -> List[Table]:
    custom = data.roles()
    users = data.users()
    counts = Counter(data.role_of(u)[0] for u in users)
    privileges: Dict[str, List[str]] = {}
    ids = [r["id"] for r in custom if r.get("id")]
    if ids:
        res = data.parallel(lambda rid: data.client.get(f"portals/self/roles/{rid}/privileges"),
                            ids, "role privileges", "roles")
        for rid, r in zip(ids, res):
            privileges[rid] = list((r or {}).get("privileges") or [])
    role_rows, priv_rows = [], []
    for rid, name in BUILTIN_ROLES.items():
        role_rows.append({"role_id": rid, "role": name, "built_in": True, "description": "",
                          "user_count": counts.get(rid, 0), "privilege_count": ""})
    for r in custom:
        rid = r.get("id", "")
        privs = privileges.get(rid, [])
        role_rows.append({"role_id": rid, "role": r.get("name", ""), "built_in": False,
                          "description": r.get("description") or "",
                          "user_count": counts.get(rid, 0), "privilege_count": len(privs),
                          "created_utc": to_utc(r.get("created")),
                          "modified_utc": to_utc(r.get("modified"))})
        for p in sorted(privs):
            parts = p.split(":")
            priv_rows.append({"role": r.get("name", ""), "role_id": rid, "privilege": p,
                              "area": parts[0] if parts else "",
                              "privilege_level": parts[1] if len(parts) > 1 else "",
                              "action": ":".join(parts[2:]) if len(parts) > 2 else ""})
    # Roles that users have but that neither list knows about.
    known = {r["role_id"] for r in role_rows}
    for rid, n in counts.items():
        if rid and rid not in known:
            role_rows.append({"role_id": rid, "role": rid, "built_in": "", "user_count": n,
                              "description": "Not listed by the portal"})
    return [Table("Roles", "roles", ROLE_COLUMNS, role_rows),
            Table("Role privileges", "role_privileges", PRIVILEGE_COLUMNS, priv_rows)]


# ---------------------------------------------------------------------------
# Licenses
# ---------------------------------------------------------------------------

USER_TYPE_COLUMNS = ["user_type_id", "user_type", "assigned_active", "assigned_disabled",
                     "assigned_total", "maximum", "available"]
ADDON_COLUMNS = ["product", "listing_id", "entitlement", "purchased", "assigned", "available"]
ASSIGNMENT_COLUMNS = ["product", "listing_id", "username", "full_name", "user_type", "status",
                      "entitlements", "last_login_utc", "days_since_last_login"]

_MAX_KEYS = ("maxUsers", "maximum", "max", "maxCount", "count", "num", "totalUsers")


def user_type_limits(obj: Any) -> Dict[str, int]:
    """Find {user type id: maximum} anywhere in a license answer.

    The shape of portaladmin/license and userLicenseTypes differs by release,
    so this walks the JSON for objects with an id ending in 'UT' and a number.
    """
    found: Dict[str, int] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            tid = node.get("id") or node.get("userLicenseTypeId") or node.get("userTypeId")
            if isinstance(tid, str) and tid.endswith("UT"):
                for key in _MAX_KEYS:
                    v = node.get(key)
                    if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
                        found[tid] = max(found.get(tid, 0), int(v))
                        break
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(obj)
    return found


def licenses_report(data: PortalData, opts: Dict[str, Any]) -> List[Table]:
    users = data.users()
    by_name = data.user_by_name()

    # User types
    active, disabled = Counter(), Counter()
    for u in users:
        (disabled if u.get("disabled") else active)[u.get("userLicenseTypeId") or ""] += 1
    limits = user_type_limits(data.user_types())
    try:
        limits.update({k: v for k, v in user_type_limits(data.client.admin_get("license")).items()
                       if k not in limits or v})
    except PortalError as exc:
        data.note("licenses", f"Could not read the portal license (portaladmin/license), so the "
                              f"maximum per user type is blank: {exc}")
    type_ids = sorted(set(active) | set(disabled) | set(limits) |
                      {t.get("id") for t in data.user_types() if t.get("id")}, key=str.lower)
    type_rows = []
    for tid in type_ids:
        total = active.get(tid, 0) + disabled.get(tid, 0)
        maximum = limits.get(tid, "")
        type_rows.append({"user_type_id": tid or "(none)", "user_type": data.user_type_name(tid) or "(none)",
                          "assigned_active": active.get(tid, 0), "assigned_disabled": disabled.get(tid, 0),
                          "assigned_total": total, "maximum": maximum,
                          "available": (maximum - total) if isinstance(maximum, int) else ""})

    # Add-on licenses (ArcGIS Pro, extensions, apps licensed per user)
    addon_rows, assign_rows = [], []
    try:
        purchases = data.client.get("portals/self/purchases").get("purchases") or []
    except PortalError as exc:
        purchases = []
        data.note("licenses", f"Could not read add-on licenses (portals/self/purchases): {exc}")
    products = []
    for p in purchases:
        listing = p.get("listing") or {}
        prov = p.get("provision") or {}
        lid = listing.get("itemId") or prov.get("itemId") or ""
        title = listing.get("title") or prov.get("title") or lid
        ents = ((prov.get("orgEntitlements") or {}).get("entitlements")) or {}
        if lid and isinstance(ents, dict) and ents:
            products.append((lid, title, ents))

    def read_assignments(lid: str) -> List[Dict[str, Any]]:
        return data.client.all(f"content/listings/{lid}/userEntitlements", "userEntitlements")

    assignments = data.parallel(read_assignments, [p[0] for p in products], "license assignments",
                                "licenses") if products else []
    for (lid, title, ents), assigned in zip(products, assignments):
        assigned = assigned or []
        per_code = Counter()
        for a in assigned:
            codes = a.get("entitlements") or []
            for c in codes:
                per_code[c] += 1
            u = by_name.get(a.get("username", ""))
            basics = _user_basics(data, u) if u else {}
            assign_rows.append({"product": title, "listing_id": lid, "username": a.get("username", ""),
                                "full_name": basics.get("full_name", ""),
                                "user_type": basics.get("user_type", ""),
                                "status": basics.get("status", "" if u else "Not in this organization"),
                                "entitlements": _join(sorted(codes)),
                                "last_login_utc": basics.get("last_login_utc", ""),
                                "days_since_last_login": basics.get("days_since_last_login", "")})
        for code in sorted(set(ents) | set(per_code)):
            info = ents.get(code) or {}
            num = info.get("num") if isinstance(info, dict) else None
            try:
                num = int(num)
            except (TypeError, ValueError):
                num = ""
            addon_rows.append({"product": title, "listing_id": lid, "entitlement": code,
                               "purchased": num, "assigned": per_code.get(code, 0),
                               "available": (num - per_code.get(code, 0)) if isinstance(num, int) else ""})
    return [Table("User types", "user_types", USER_TYPE_COLUMNS, type_rows),
            Table("Add-on licenses", "addon_licenses", ADDON_COLUMNS, addon_rows),
            Table("License assignments", "license_assignments", ASSIGNMENT_COLUMNS, assign_rows)]


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------

ITEM_COLUMNS = ["item_id", "title", "type", "owner", "owner_full_name", "folder", "access",
                "shared_with_groups", "created_utc", "modified_utc", "days_since_modified",
                "size_mb", "views", "content_status", "protected", "url", "tags", "summary",
                "item_page"]
OWNER_COLUMNS = ["owner", "full_name", "status", "item_count", "size_mb", "public", "organization",
                 "groups", "private", "last_modified_utc"]
TYPE_COLUMNS = ["type", "item_count", "size_mb", "owner_count"]


def content_report(data: PortalData, opts: Dict[str, Any]) -> List[Table]:
    wanted = [o for o in (opts.get("owners") or []) if o]
    by_name = data.user_by_name()
    owners = wanted or [u["username"] for u in data.users()]
    unknown = [o for o in wanted if o not in by_name]
    if unknown:
        data.note("content", f"Not users of this organization (still tried): {', '.join(unknown)}")
    content = data.user_content(owners)
    with_sharing = bool(opts.get("item_sharing"))
    all_items = [it for o in owners for it in content.get(o, [])]
    sharing = data.item_groups([it["id"] for it in all_items if it.get("id")
                                and it.get("access") not in ("private",)]) if with_sharing else {}
    columns = [c for c in ITEM_COLUMNS if with_sharing or c != "shared_with_groups"]
    access_label = {"public": "Everyone (public)", "org": "Organization", "shared": "Groups",
                    "private": "Owner only"}
    rows, by_owner, by_type = [], OrderedDict(), OrderedDict()
    for o in owners:
        u = by_name.get(o)
        basics = _user_basics(data, u) if u else {}
        stats = {"owner": o, "full_name": basics.get("full_name", ""), "status": basics.get("status", ""),
                 "item_count": 0, "size_mb": 0.0, "public": 0, "organization": 0, "groups": 0,
                 "private": 0, "_last": 0}
        for it in content.get(o, []):
            size = mb(it.get("size")) if (it.get("size") or 0) > 0 else 0
            access = it.get("access") or ""
            iid = it.get("id", "")
            rows.append({
                "item_id": iid, "title": it.get("title", ""), "type": it.get("type", ""),
                "owner": it.get("owner") or o, "owner_full_name": stats["full_name"],
                "folder": it.get("_folder", ""), "access": access_label.get(access, access),
                "shared_with_groups": _join(sharing.get(iid, [])),
                "created_utc": to_utc(it.get("created")), "modified_utc": to_utc(it.get("modified")),
                "days_since_modified": data.days_since(it.get("modified")),
                "size_mb": size, "views": it.get("numViews", ""),
                "content_status": it.get("contentStatus") or "", "protected": bool(it.get("protected")),
                "url": it.get("url") or "", "tags": _join(it.get("tags")),
                "summary": it.get("snippet") or "",
                "item_page": f"{data.client.portal_url}/home/item.html?id={iid}" if iid else "",
            })
            stats["item_count"] += 1
            stats["size_mb"] += size or 0
            key = {"public": "public", "org": "organization", "shared": "groups"}.get(access, "private")
            stats[key] += 1
            stats["_last"] = max(stats["_last"], int(it.get("modified") or 0))
            t = by_type.setdefault(it.get("type", ""), {"type": it.get("type", ""), "item_count": 0,
                                                        "size_mb": 0.0, "_owners": set()})
            t["item_count"] += 1
            t["size_mb"] += size or 0
            t["_owners"].add(o)
        stats["size_mb"] = round(stats["size_mb"], 2)
        stats["last_modified_utc"] = to_utc(stats.pop("_last"))
        by_owner[o] = stats
    type_rows = []
    for t in sorted(by_type.values(), key=lambda x: (-x["item_count"], x["type"].lower())):
        type_rows.append({"type": t["type"], "item_count": t["item_count"],
                          "size_mb": round(t["size_mb"], 2), "owner_count": len(t["_owners"])})
    owner_rows = sorted(by_owner.values(), key=lambda x: (-x["item_count"], x["owner"].lower()))
    return [Table("Items", "items", columns, rows),
            Table("Content by owner", "content_by_owner", OWNER_COLUMNS, owner_rows),
            Table("Content by type", "content_by_type", TYPE_COLUMNS, type_rows)]


# ---------------------------------------------------------------------------
# Inactive users
# ---------------------------------------------------------------------------

INACTIVE_COLUMNS = ["username", "full_name", "email", "status", "user_type", "role", "login_type",
                    "created_utc", "last_login_utc", "days_since_last_login", "never_logged_in",
                    "days_since_created", "item_count", "storage_usage_mb", "group_count",
                    "groups_owned"]


def inactive_report(data: PortalData, opts: Dict[str, Any]) -> List[Table]:
    days = int(opts.get("days") or 90)
    include_disabled = bool(opts.get("include_disabled"))
    picked = []
    for u in data.users():
        if u.get("disabled") and not include_disabled:
            continue
        b = _user_basics(data, u)
        since = b["days_since_last_login"]
        if b["never_logged_in"] or (isinstance(since, int) and since >= days):
            picked.append((u, b))
    memberships = data.user_groups() if not opts.get("no_groups") else {}
    counts = data.user_item_counts([u["username"] for u, _ in picked]) \
        if not opts.get("no_item_counts") else {}
    rows = []
    for u, b in picked:
        mine = memberships.get(u["username"], [])
        row = {k: b.get(k, "") for k in INACTIVE_COLUMNS}
        row.update({"days_since_created": data.days_since(u.get("created")),
                    "item_count": counts.get(u["username"], ""),
                    "group_count": len(mine) if memberships else "",
                    "groups_owned": _join(t for t, k in mine if k == "owner")})
        rows.append(row)

    def order(r: Dict[str, Any]) -> Any:
        d = r["days_since_last_login"]
        return (0 if r["never_logged_in"] else 1, -(d if isinstance(d, int) else 0), r["username"].lower())

    rows.sort(key=order)
    columns = [c for c in INACTIVE_COLUMNS
               if not (c == "item_count" and opts.get("no_item_counts"))
               and not (c in ("group_count", "groups_owned") and opts.get("no_groups"))]
    title = f"Inactive {days}+ days"
    return [Table(title, f"inactive_{days}_days", columns, rows)]


# ---------------------------------------------------------------------------
# Portal summary
# ---------------------------------------------------------------------------

SERVER_COLUMNS = ["name", "url", "admin_url", "server_role", "server_function", "server_type",
                  "is_hosted", "server_id"]


def summary_report(data: PortalData, opts: Dict[str, Any]) -> List[Table]:
    me = opts.get("_me") or {}
    info = data.portal_self()
    users = data.users()
    days = int(opts.get("days") or 90)
    active = [u for u in users if not u.get("disabled")]
    never = [u for u in active if _never_signed_in(u.get("lastLogin"))]
    inactive = [u for u in active if u not in never and isinstance(data.days_since(u.get("lastLogin")), int)
                and data.days_since(u.get("lastLogin")) >= days]
    try:
        groups = len(data.groups())
    except PortalError as exc:
        groups = ""
        data.note("summary", f"Could not count groups: {exc}")
    try:
        items = data.client.total("search", q=data.org_query())
    except PortalError as exc:
        items = ""
        data.note("summary", f"Could not count items: {exc}")
    try:
        servers = data.client.get("portals/self/servers").get("servers") or []
    except PortalError as exc:
        servers = []
        data.note("summary", f"Could not list federated servers: {exc}")
    facts = [
        ("Portal name", info.get("name", "")),
        ("Portal URL", data.client.portal_url),
        ("Organization id", info.get("id", "")),
        ("Portal host", info.get("portalHostname", "")),
        ("Portal REST API version", info.get("currentVersion", "")),
        ("Is ArcGIS Enterprise", bool(info.get("isPortal"))),
        ("Portal mode", info.get("portalMode", "")),
        ("Signed in as", me.get("username", "")),
        ("Report time (UTC)", data.now().strftime("%Y-%m-%d %H:%M")),
        ("Users", len(users)),
        ("Users, active", len(active)),
        ("Users, disabled", len(users) - len(active)),
        ("Users, never signed in", len(never)),
        (f"Users, no sign-in for {days}+ days", len(inactive)),
        ("Groups", groups),
        ("Items (search index)", items),
        ("Custom roles", len(data.roles())),
        ("Federated servers", len(servers)),
    ]
    portal_rows = [{"setting": k, "value": v} for k, v in facts]
    role_counts = Counter(data.role_of(u)[1] for u in users)
    type_counts = Counter(data.user_type_name(u.get("userLicenseTypeId") or "") or "(none)" for u in users)
    role_rows = [{"role": r, "users": n} for r, n in sorted(role_counts.items(), key=lambda x: (-x[1], x[0]))]
    type_rows = [{"user_type": t, "users": n} for t, n in sorted(type_counts.items(), key=lambda x: (-x[1], x[0]))]
    server_rows = [{"name": s.get("name", ""), "url": s.get("url", ""), "admin_url": s.get("adminUrl", ""),
                    "server_role": s.get("serverRole", ""), "server_function": s.get("serverFunction", ""),
                    "server_type": s.get("serverType", ""), "is_hosted": bool(s.get("isHosted")),
                    "server_id": s.get("id", "")} for s in servers]
    return [Table("Portal", "portal", ["setting", "value"], portal_rows),
            Table("Users by role", "users_by_role", ["role", "users"], role_rows),
            Table("Users by user type", "users_by_user_type", ["user_type", "users"], type_rows),
            Table("Federated servers", "federated_servers", SERVER_COLUMNS, server_rows)]


REPORTS: "OrderedDict[str, Callable[[PortalData, Dict[str, Any]], List[Table]]]" = OrderedDict([
    ("summary", summary_report),
    ("users", users_report),
    ("groups", groups_report),
    ("membership", membership_report),
    ("roles", roles_report),
    ("licenses", licenses_report),
    ("content", content_report),
    ("inactive", inactive_report),
])

REPORT_HELP = {
    "summary": "Portal facts, user counts by role and user type, federated servers",
    "users": "Every user: role, user type, last sign-in, storage, groups",
    "groups": "Every group: owner, sharing, members, managers, items; plus one row per member",
    "membership": "Users x groups matrix (Owner / Manager / Member)",
    "roles": "Built-in and custom roles, user counts, custom role privileges",
    "licenses": "User types in use vs. licensed, add-on licenses (ArcGIS Pro, extensions) and who has them",
    "content": "Every item by owner and folder, with summaries by owner and by item type",
    "inactive": "Users who never signed in or not for N days (default 90)",
}
