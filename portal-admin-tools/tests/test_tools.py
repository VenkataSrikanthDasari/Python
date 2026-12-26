import csv
import json
import os
import types

import pytest

from fake_portal import NOW, TOKEN, FakePortal, serve
from portal_tools import auth, cli
from portal_tools.client import (PortalClient, PortalError, ReadOnlyViolation, TokenSession,
                                 UrllibTransport, is_read_endpoint, normalize_portal_url)
from portal_tools.data import PortalData
from portal_tools.output import safe_text
from portal_tools.reports import (content_report, groups_report, inactive_report, licenses_report,
                                  membership_report, roles_report, summary_report, user_type_limits,
                                  users_report)

URL = "https://gis.example.com/portal"


def make(fake=None, page_size=2, workers=3):
    fake = fake or FakePortal()
    session = TokenSession(fake, TOKEN, URL, refresh=lambda: fake.token)
    client = PortalClient(URL, session, page_size=page_size)
    return fake, client, PortalData(client, workers=workers, now=lambda: NOW)


def rows_by(table, key):
    return {r[key]: r for r in table.rows}


# -- client -------------------------------------------------------------------

def test_only_read_endpoints_are_allowed():
    base = "/portal"
    assert is_read_endpoint(f"{URL}/sharing/rest/portals/self/users", base)
    assert is_read_endpoint(f"{URL}/sharing/rest/content/users/addison", base)
    assert is_read_endpoint(f"{URL}/sharing/rest/content/users/mark_smith/f1", base)
    assert is_read_endpoint(f"{URL}/portaladmin/license", base)
    for bad in ("sharing/rest/content/users/x/deleteItems", "sharing/rest/community/groups/g1/share",
                "sharing/rest/portals/self/updateUserRole", "sharing/rest/content/users/x/items/i1/export",
                "sharing/rest/community/createGroup", "portaladmin/security/users/createUser",
                "sharing/rest/content/users/x/delete", "sharing/rest/community/groups/g1/removeUsers"):
        assert not is_read_endpoint(f"{URL}/{bad}", base), bad


def test_client_refuses_write_before_sending():
    fake, client, _ = make()
    with pytest.raises(ReadOnlyViolation):
        client.get("content/users/jsmith/items/i6/delete")
    with pytest.raises(ReadOnlyViolation):
        client.get("community/groups/g1/addUsers", users="x")
    assert fake.calls == []


def test_paging_reads_every_user():
    fake, client, data = make(page_size=2)
    names = [u["username"] for u in data.users()]
    assert len(names) == 7 and names[0] == "gisadmin"
    assert len([c for c in fake.calls if c["path"].endswith("/portals/self/users")]) == 4


def test_users_fall_back_to_community_search():
    fake, client, data = make(FakePortal(refuse={"/sharing/rest/portals/self/users"}))
    assert len(data.users()) == 7


def test_expired_token_signs_in_again():
    fake = FakePortal(expire_once=True)
    _, client, _ = make(fake)
    assert client.get("portals/self")["id"]


def test_portal_error_has_message():
    fake, client, _ = make(FakePortal(refuse={"/sharing/rest/portals/self/servers"}))
    with pytest.raises(PortalError) as exc:
        client.get("portals/self/servers")
    assert exc.value.is_permission


def test_normalize_portal_url():
    assert normalize_portal_url("gis.example.com/portal/home/") == URL
    assert normalize_portal_url(URL + "/sharing/rest") == URL


# -- reports ------------------------------------------------------------------

def test_users_report():
    _, _, data = make()
    [t] = users_report(data, {"item_counts": True})
    rows = rows_by(t, "username")
    assert rows["viewer1"]["role"] == "Viewer" and rows["viewer1"]["never_logged_in"] is True
    assert rows["viewer1"]["last_login_utc"] == "" and rows["viewer1"]["days_since_last_login"] == ""
    assert rows["fieldtech"]["role"] == "Field Editor" and rows["fieldtech"]["user_type"] == "Mobile Worker"
    assert rows["fieldtech"]["days_since_last_login"] == 200
    assert rows["jsmith"]["user_type"] == "GIS Professional Advanced"
    assert rows["jsmith"]["groups_owned"] == "Viewers" and rows["jsmith"]["groups_managed"] == "Pipeline Editors"
    assert rows["jsmith"]["group_count"] == 2
    assert rows["olduser"]["status"] == "Disabled"
    assert rows["addison"]["login_type"].startswith("Enterprise") and rows["addison"]["idp_username"] == "CORP\\alee"
    assert rows["gisadmin"]["item_count"] == 5 and rows["jsmith"]["item_count"] == 1
    assert rows["gisadmin"]["storage_usage_mb"] == 5.0
    assert "item_count" in t.columns


def test_users_report_without_groups_makes_no_group_calls():
    fake, _, data = make()
    [t] = users_report(data, {"no_groups": True})
    assert "groups" not in t.columns
    assert not any("/community/groups" in c["path"] for c in fake.calls)


def test_groups_report():
    _, _, data = make()
    groups, members = groups_report(data, {})
    g = rows_by(groups, "group_id")
    assert g["g1"]["member_count"] == 4 and g["g1"]["manager_count"] == 2
    assert g["g1"]["managers"] == "gisadmin; jsmith" and g["g1"]["shared_update"] is True
    assert g["g1"]["item_count"] == 2 and g["g3"]["member_count"] == 1
    assert g["g2"]["linked_enterprise_group"] == "CN=GIS Viewers"
    assert g["g1"]["group_page"] == URL + "/home/group.html?id=g1"
    ex = [r for r in members.rows if r["username"] == "exuser"][0]
    assert ex["status"] == "Not in this organization"
    kinds = {(r["group_id"], r["username"]): r["member_type"] for r in members.rows}
    assert kinds[("g1", "gisadmin")] == "Owner" and kinds[("g1", "jsmith")] == "Manager"
    assert kinds[("g1", "fieldtech")] == "Member"


def test_membership_matrix_keeps_groups_with_the_same_title_apart():
    _, _, data = make()
    [t] = membership_report(data, {})
    group_cols = t.columns[6:]
    assert len(group_cols) == 3 and len(set(group_cols)) == 3
    assert any(c.startswith("Viewers [jsmith") for c in group_cols)
    rows = rows_by(t, "username")
    assert rows["jsmith"]["Pipeline Editors"] == "Manager"
    assert rows["mark_smith"]["group_count"] == 0
    assert rows["exuser"]["status"] == "Not in this organization"
    [t2] = membership_report(data, {"members_only": True})
    assert "mark_smith" not in rows_by(t2, "username")


def test_roles_report():
    _, _, data = make()
    roles, privs = roles_report(data, {})
    r = rows_by(roles, "role_id")
    assert r["rCustom1"]["user_count"] == 1 and r["rCustom1"]["privilege_count"] == 3
    assert r["org_user"]["user_count"] == 3 and r["iAAAAAAAAAAAAAAA"]["user_count"] == 1
    assert {p["area"] for p in privs.rows} == {"portal", "features"}


def test_licenses_report():
    _, _, data = make()
    types_, addons, assign = licenses_report(data, {})
    t = rows_by(types_, "user_type_id")
    assert t["creatorUT"]["assigned_active"] == 3 and t["creatorUT"]["assigned_disabled"] == 1
    assert t["creatorUT"]["maximum"] == 10 and t["creatorUT"]["available"] == 6
    assert t["viewerUT"]["maximum"] == 50
    assert t["fieldWorkerUT"]["maximum"] == ""
    a = {(r["product"], r["entitlement"]): r for r in addons.rows}
    assert a[("ArcGIS Pro", "desktopAdvN")]["purchased"] == 3
    assert a[("ArcGIS Pro", "desktopAdvN")]["assigned"] == 2 and a[("ArcGIS Pro", "desktopAdvN")]["available"] == 1
    assert ("Free app", "desktopAdvN") not in a
    assert {r["username"] for r in assign.rows} == {"jsmith", "gisadmin"}


def test_license_report_without_portaladmin_leaves_a_note():
    _, _, data = make(FakePortal(refuse={"/portaladmin"}))
    types_, _, _ = licenses_report(data, {})
    assert rows_by(types_, "user_type_id")["creatorUT"]["maximum"] == ""
    assert any("portaladmin" in n["note"] for n in data.notes)


def test_user_type_limits_walks_any_shape():
    assert user_type_limits({"a": [{"id": "creatorUT", "maxUsers": "7"}, {"id": "x", "maxUsers": 3}]}) \
        == {"creatorUT": 7}


def test_content_report():
    _, _, data = make(page_size=2)
    items, owners, types_ = content_report(data, {"item_sharing": True})
    i = rows_by(items, "item_id")
    assert len(i) == 6
    assert i["i4"]["folder"] == "Ops" and i["i1"]["folder"] == ""
    assert i["i5"]["shared_with_groups"] == "Pipeline Editors; Viewers"
    assert i["i1"]["access"] == "Everyone (public)" and i["i3"]["size_mb"] == 0
    assert i["i1"]["item_page"] == URL + "/home/item.html?id=i1"
    o = rows_by(owners, "owner")
    assert o["gisadmin"]["item_count"] == 5 and o["gisadmin"]["groups"] == 2 and o["gisadmin"]["public"] == 1
    assert o["viewer1"]["item_count"] == 0
    assert types_.rows[0]["type"] == "Web Map" and types_.rows[0]["item_count"] == 2


def test_content_for_some_owners_only():
    fake, _, data = make()
    items, owners, _ = content_report(data, {"owners": ["jsmith"]})
    assert [r["item_id"] for r in items.rows] == ["i6"]
    assert "shared_with_groups" not in items.columns
    assert not any("/content/items/" in c["path"] for c in fake.calls)


def test_inactive_report():
    _, _, data = make()
    [t] = inactive_report(data, {"days": 90})
    names = [r["username"] for r in t.rows]
    assert names == ["viewer1", "fieldtech", "addison", "mark_smith"]
    assert rows_by(t, "username")["fieldtech"]["group_count"] == 1
    [t2] = inactive_report(data, {"days": 150, "include_disabled": True})
    assert [r["username"] for r in t2.rows] == ["viewer1", "olduser", "fieldtech"]
    assert t2.slug == "inactive_150_days"


def test_summary_report():
    _, _, data = make()
    portal, by_role, by_type, servers = summary_report(data, {"days": 90, "_me": {"username": "gisadmin"}})
    facts = {r["setting"]: r["value"] for r in portal.rows}
    assert facts["Users"] == 7 and facts["Users, disabled"] == 1 and facts["Users, never signed in"] == 1
    assert facts["Users, no sign-in for 90+ days"] == 3 and facts["Groups"] == 3
    assert facts["Items (search index)"] == 6 and facts["Federated servers"] == 1
    assert rows_by(by_role, "role")["User"]["users"] == 3
    assert servers.rows[0]["server_role"] == "HOSTING_SERVER"


def test_formula_text_is_made_safe():
    assert safe_text("=Jane Smith") == "'=Jane Smith"
    assert safe_text("-12.5") == "-12.5"
    assert safe_text(True) == "Yes" and safe_text(None) == ""


# -- command line and files ---------------------------------------------------

def test_run_all_writes_csv_and_excel(tmp_path):
    fake, client, data = make()
    opts = dict(cli.DEFAULTS, out_dir=str(tmp_path), prefix="t")
    result = cli.run(list(cli.REPORTS), opts, client=client, data=data)
    assert result["failed"] == []
    names = sorted(os.path.basename(f) for f in result["files"])
    assert "t.xlsx" in names and "t_users.csv" in names and "t_membership_matrix.csv" in names
    with open(tmp_path / "t_users.csv", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[1]["full_name"] == "'=Jane Smith"
    from openpyxl import load_workbook
    wb = load_workbook(tmp_path / "t.xlsx")
    assert wb.sheetnames[:2] == ["Portal", "Users by role"]
    assert "Users" in wb.sheetnames and "Inactive 90+ days" in wb.sheetnames
    assert wb["Users"]["A2"].value == "gisadmin"


def test_run_notes_sheet_when_something_is_refused(tmp_path):
    fake, client, data = make(FakePortal(refuse={"/portaladmin", "/sharing/rest/portals/self/purchases"}))
    opts = dict(cli.DEFAULTS, out_dir=str(tmp_path), prefix="n", format="csv")
    result = cli.run(["licenses"], opts, client=client, data=data)
    assert result["ok"] == ["licenses"]
    with open(tmp_path / "n_notes.csv", encoding="utf-8-sig") as fh:
        notes = list(csv.DictReader(fh))
    assert len(notes) == 2


def test_config_refuses_passwords(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"portal": URL, "password": "x"}))
    with pytest.raises(cli.ConfigError):
        cli.load_config(str(p))


def test_non_admin_gets_a_warning(caplog):
    _, client, _ = make(FakePortal(admin=False))
    me = auth.check_admin(client)
    assert me["is_admin"] is False
    assert "not an administrator" in caplog.text


# -- sign-in ------------------------------------------------------------------

def test_pick_auth(monkeypatch):
    monkeypatch.delenv(auth.ENV_USER, raising=False)
    assert auth.pick_auth("auto") == "pro"
    assert auth.pick_auth("auto", user="x") == "builtin"
    assert auth.pick_auth("auto", profile="p") == "profile"


def test_builtin_sign_in_wrong_password(monkeypatch):
    fake = FakePortal()
    monkeypatch.setenv(auth.ENV_PASSWORD, "wrong")
    with pytest.raises(auth.SignInError) as exc:
        auth.connect({"auth": "builtin", "portal": URL, "user": "gisadmin"}, transport=fake)
    assert "Invalid username or password" in str(exc.value)


def test_pro_sign_in_with_fake_arcpy():
    fake = FakePortal()
    arcpy = types.SimpleNamespace(GetActivePortalURL=lambda: URL + "/",
                                  GetSigninToken=lambda: {"token": TOKEN, "referer": URL})
    client = auth.connect({"auth": "pro"}, transport=fake, arcpy_loader=lambda: arcpy)
    assert client.get("portals/self")["id"]
    with pytest.raises(auth.SignInError):
        auth.connect({"auth": "pro", "portal": "https://other.example.com/portal"}, transport=fake,
                     arcpy_loader=lambda: arcpy)
    signed_out = types.SimpleNamespace(GetActivePortalURL=lambda: URL, GetSigninToken=lambda: None)
    with pytest.raises(auth.SignInError):
        auth.connect({"auth": "pro"}, transport=fake, arcpy_loader=lambda: signed_out)


def test_arcgis_session_with_fake_gis():
    fake = FakePortal()

    class Con:
        def post(self, url, params):
            return fake.post(url, dict(params, token=TOKEN))

    class GIS:
        def __init__(self, *a, **k):
            self.url = URL
            self._con = Con()
            self.users = types.SimpleNamespace(me={"username": "gisadmin"})

    client = auth.connect({"auth": "profile", "profile": "mine"}, gis_loader=lambda: GIS)
    data = PortalData(client, now=lambda: NOW)
    assert len(data.users()) == 7


# -- over real HTTP -----------------------------------------------------------

def test_end_to_end_over_http(tmp_path, monkeypatch):
    fake = FakePortal()
    server, base, seen = serve(fake)
    try:
        monkeypatch.setenv(auth.ENV_PASSWORD, "s3cret")
        monkeypatch.setenv(auth.ENV_USER, "gisadmin")
        code = cli.main(["--portal", base, "--out-dir", str(tmp_path), "--prefix", "e2e",
                         "--page-size", "3", "--item-sharing", "-q"], prog="run_all_reports.py")
    finally:
        server.shutdown()
    assert code == 0
    assert (tmp_path / "e2e.xlsx").exists() and (tmp_path / "e2e_items.csv").exists()
    assert all(s["method"] == "POST" for s in seen)
    assert all("token" not in s["path"] and "s3cret" not in s["path"] for s in seen)
    paths = {s["path"].split("?")[0] for s in seen}
    assert any(p.endswith("/content/users/addison") for p in paths)
    others = [p for p in paths if not p.endswith("/sharing/rest/generateToken")]
    assert others and all(is_read_endpoint(p, "/portal") for p in others)


def test_transport_retries_then_gives_up():
    sleeps = []
    t = UrllibTransport(timeout=1, retries=2, sleep=sleeps.append)
    with pytest.raises(PortalError):
        t.post("http://127.0.0.1:9/portal/sharing/rest/portals/self", {"f": "json"})
    assert sleeps == [1]
