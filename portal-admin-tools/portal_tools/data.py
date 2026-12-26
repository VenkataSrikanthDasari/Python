"""Reads portal data once and keeps it, so several reports can share it."""
from __future__ import annotations

import datetime as dt
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .client import PortalClient, PortalError

log = logging.getLogger("portal_tools")

# Built-in roles. Custom roles come from portals/self/roles.
BUILTIN_ROLES = {
    "org_admin": "Administrator",
    "org_publisher": "Publisher",
    "org_user": "User",
    "iAAAAAAAAAAAAAAA": "Viewer",
    "iBBBBBBBBBBBBBBB": "Data Editor",
}

# Used when the portal does not list its user types (older releases).
USER_TYPE_NAMES = {
    "creatorUT": "Creator",
    "viewerUT": "Viewer",
    "editorUT": "Editor",
    "contributorUT": "Contributor",
    "fieldWorkerUT": "Mobile Worker",
    "storytellerUT": "Storyteller",
    "insightsAnalystUT": "Insights Analyst",
    "GISProfessionalBasicUT": "GIS Professional Basic",
    "GISProfessionalStdUT": "GIS Professional Standard",
    "GISProfessionalAdvUT": "GIS Professional Advanced",
}

MEMBER_LABELS = {"owner": "Owner", "admin": "Manager", "member": "Member"}


def to_utc(ms: Any) -> str:
    """Portal time (milliseconds since 1970) as 'YYYY-MM-DD HH:MM' UTC; '' for none."""
    try:
        value = int(ms)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    return dt.datetime.fromtimestamp(value / 1000, tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M")


def mb(value: Any) -> Any:
    try:
        return round(int(value) / (1024 * 1024), 2)
    except (TypeError, ValueError):
        return ""


class PortalData:
    """Lazily loaded, cached portal data shared by the reports."""

    def __init__(self, client: PortalClient, workers: int = 4,
                 now: Optional[Callable[[], dt.datetime]] = None):
        self.client = client
        self.workers = max(1, int(workers))
        self._now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self._cache: Dict[str, Any] = {}
        self._lock = threading.Lock()
        self.notes: List[Dict[str, str]] = []

    # -- helpers ----------------------------------------------------------------
    def now(self) -> dt.datetime:
        return self._now()

    def days_since(self, ms: Any) -> Any:
        try:
            value = int(ms)
        except (TypeError, ValueError):
            return ""
        if value <= 0:
            return ""
        then = dt.datetime.fromtimestamp(value / 1000, tz=dt.timezone.utc)
        return max(0, (self.now() - then).days)

    def note(self, report: str, message: str) -> None:
        with self._lock:
            entry = {"report": report, "note": message}
            if entry not in self.notes:
                self.notes.append(entry)
        log.warning("%s: %s", report, message)

    def _cached(self, key: str, load: Callable[[], Any]) -> Any:
        if key not in self._cache:
            self._cache[key] = load()
        return self._cache[key]

    def parallel(self, func: Callable[[Any], Any], items: Sequence[Any], what: str,
                 report: str) -> List[Any]:
        """Run ``func`` for each item (in a few threads); failures become notes and None."""
        items = list(items)
        results: List[Any] = [None] * len(items)
        failures: List[str] = []

        def work(i: int) -> None:
            try:
                results[i] = func(items[i])
            except PortalError as exc:
                failures.append(f"{items[i]}: {exc}")

        if self.workers == 1 or len(items) < 2:
            for i in range(len(items)):
                work(i)
        else:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                list(pool.map(work, range(len(items))))
        if failures:
            sample = "; ".join(failures[:3])
            more = f" (and {len(failures) - 3} more)" if len(failures) > 3 else ""
            self.note(report, f"Could not read {what} for {len(failures)} of {len(items)}: {sample}{more}")
        return results

    # -- portal -------------------------------------------------------------------
    def portal_self(self) -> Dict[str, Any]:
        return self._cached("self", lambda: self.client.get("portals/self"))

    def org_id(self) -> str:
        return self.portal_self().get("id") or ""

    def org_query(self) -> str:
        oid = self.org_id()
        return f"orgid:{oid}" if oid else "*"

    # -- users ----------------------------------------------------------------------
    def users(self) -> List[Dict[str, Any]]:
        def load() -> List[Dict[str, Any]]:
            try:
                users = self.client.all("portals/self/users", "users", sortField="username",
                                        sortOrder="asc")
            except PortalError as exc:
                log.info("portals/self/users failed (%s); trying community/users.", exc)
                users = self.client.all("community/users", "results", q=self.org_query(),
                                        sortField="username", sortOrder="asc")
            seen, unique = set(), []
            for u in users:
                name = u.get("username")
                if name and name not in seen:
                    seen.add(name)
                    unique.append(u)
            log.info("Read %d users.", len(unique))
            return unique
        return self._cached("users", load)

    def user_by_name(self) -> Dict[str, Dict[str, Any]]:
        return self._cached("users_by_name", lambda: {u["username"]: u for u in self.users()})

    def roles(self) -> List[Dict[str, Any]]:
        def load() -> List[Dict[str, Any]]:
            try:
                return self.client.all("portals/self/roles", "roles")
            except PortalError as exc:
                self.note("roles", f"Could not read custom roles: {exc}")
                return []
        return self._cached("roles", load)

    def role_names(self) -> Dict[str, str]:
        def load() -> Dict[str, str]:
            names = dict(BUILTIN_ROLES)
            for r in self.roles():
                if r.get("id"):
                    names[r["id"]] = r.get("name") or r["id"]
            return names
        return self._cached("role_names", load)

    def role_of(self, user: Dict[str, Any]) -> Tuple[str, str]:
        """(role id, role name). roleId names a custom role; role is the base role."""
        rid = user.get("roleId") or user.get("role") or ""
        names = self.role_names()
        return rid, names.get(rid) or names.get(user.get("role") or "", rid)

    def user_types(self) -> List[Dict[str, Any]]:
        def load() -> List[Dict[str, Any]]:
            try:
                res = self.client.get("portals/self/userLicenseTypes", start=1, num=100)
                return res.get("userLicenseTypes") or []
            except PortalError as exc:
                log.info("portals/self/userLicenseTypes not available (%s).", exc)
                return []
        return self._cached("user_types", load)

    def user_type_name(self, type_id: str) -> str:
        names = self._cached("user_type_names", lambda: {
            **USER_TYPE_NAMES,
            **{t["id"]: t.get("name") or t["id"] for t in self.user_types() if t.get("id")}})
        return names.get(type_id, type_id or "")

    # -- groups ---------------------------------------------------------------------
    def groups(self) -> List[Dict[str, Any]]:
        def load() -> List[Dict[str, Any]]:
            groups = self.client.all("community/groups", "results", q=self.org_query(),
                                     sortField="title", sortOrder="asc")
            log.info("Read %d groups.", len(groups))
            if len(groups) >= 10000:
                self.note("groups", "The portal search returns at most 10,000 groups, so some may be missing.")
            return groups
        return self._cached("groups", load)

    def group_members(self) -> Dict[str, List[Tuple[str, str]]]:
        """group id -> [(username, 'owner'|'admin'|'member')], owner first."""
        def load() -> Dict[str, List[Tuple[str, str]]]:
            groups = self.groups()

            def read(gid: str) -> List[Tuple[str, str]]:
                res = self.client.get(f"community/groups/{gid}/users")
                owner = res.get("owner") or ""
                admins = [a for a in res.get("admins") or [] if a]
                users = [u for u in res.get("users") or [] if u]
                out: List[Tuple[str, str]] = []
                seen = set()
                for name, kind in ([(owner, "owner")] if owner else []) + \
                        [(a, "admin") for a in admins] + [(u, "member") for u in users]:
                    if name not in seen:
                        seen.add(name)
                        out.append((name, kind))
                return out

            ids = [g["id"] for g in groups if g.get("id")]
            results = self.parallel(read, ids, "group members", "groups")
            return {gid: (res if res is not None else []) for gid, res in zip(ids, results)}
        return self._cached("group_members", load)

    def user_groups(self) -> Dict[str, List[Tuple[str, str]]]:
        """username -> [(group title, 'owner'|'admin'|'member')]."""
        def load() -> Dict[str, List[Tuple[str, str]]]:
            titles = {g["id"]: g.get("title") or g["id"] for g in self.groups()}
            out: Dict[str, List[Tuple[str, str]]] = {}
            for gid, members in self.group_members().items():
                for name, kind in members:
                    out.setdefault(name, []).append((titles.get(gid, gid), kind))
            for v in out.values():
                v.sort(key=lambda x: x[0].lower())
            return out
        return self._cached("user_groups", load)

    def group_item_counts(self) -> Dict[str, Any]:
        def load() -> Dict[str, Any]:
            ids = [g["id"] for g in self.groups() if g.get("id")]
            counts = self.parallel(lambda gid: self.client.total(f"content/groups/{gid}"),
                                   ids, "group item counts", "groups")
            return {gid: ("" if c is None else c) for gid, c in zip(ids, counts)}
        return self._cached("group_item_counts", load)

    # -- content --------------------------------------------------------------------
    def user_item_counts(self, usernames: Iterable[str]) -> Dict[str, Any]:
        """Item counts from the search index (owner:"name")."""
        names = [n for n in usernames if n]
        cache = self._cache.setdefault("user_item_counts", {})
        todo = [n for n in names if n not in cache]
        if todo:
            counts = self.parallel(lambda n: self.client.total("search", q=f'owner:"{n}"'),
                                   todo, "item counts", "users")
            for n, c in zip(todo, counts):
                cache[n] = "" if c is None else c
        return {n: cache.get(n, "") for n in names}

    def user_content(self, usernames: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
        """username -> every item they own, in the root folder and in folders.

        Each item gets an extra ``_folder`` key with the folder title.
        """
        cache = self._cache.setdefault("user_content", {})
        todo = [n for n in usernames if n not in cache]

        def read(name: str) -> List[Dict[str, Any]]:
            items: List[Dict[str, Any]] = []
            folders: List[Dict[str, Any]] = []

            def keep_folders(page: Dict[str, Any]) -> None:
                if not folders:
                    folders.extend(page.get("folders") or [])

            for it in self.client.pages(f"content/users/{name}", "items", on_page=keep_folders):
                it = dict(it)
                it["_folder"] = ""
                items.append(it)
            for f in folders:
                fid = f.get("id")
                if not fid:
                    continue
                for it in self.client.pages(f"content/users/{name}/{fid}", "items"):
                    it = dict(it)
                    it["_folder"] = f.get("title") or fid
                    items.append(it)
            return items

        if todo:
            results = self.parallel(read, todo, "content", "content")
            for n, r in zip(todo, results):
                cache[n] = r if r is not None else []
        return {n: cache.get(n, []) for n in usernames}

    def item_groups(self, item_ids: Sequence[str]) -> Dict[str, List[str]]:
        """item id -> titles of the groups it is shared with."""
        cache = self._cache.setdefault("item_groups", {})
        todo = [i for i in item_ids if i not in cache]

        def read(iid: str) -> List[str]:
            res = self.client.get(f"content/items/{iid}/groups")
            titles = []
            for key in ("admin", "member", "other"):
                for g in res.get(key) or []:
                    t = g.get("title") or g.get("id")
                    if t and t not in titles:
                        titles.append(t)
            return sorted(titles, key=str.lower)

        if todo:
            results = self.parallel(read, todo, "item sharing", "content")
            for i, r in zip(todo, results):
                cache[i] = r if r is not None else []
        return {i: cache.get(i, []) for i in item_ids}
