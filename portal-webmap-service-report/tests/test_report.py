"""Tests against a stand-in portal over real HTTP. No live portal is used."""
from __future__ import annotations

import csv
import glob
import json
import os

import pytest

import webmap_service_report as w
from fake_portal import PASSWORD, USER, Site


@pytest.fixture()
def site():
    s = Site()
    yield s
    s.close()


@pytest.fixture(autouse=True)
def password(monkeypatch):
    monkeypatch.setenv(w.ENV_PASSWORD, PASSWORD)
    monkeypatch.delenv(w.ENV_USER, raising=False)
    monkeypatch.delenv(w.ENV_URL, raising=False)


def run_cli(site, tmp_path, *extra):
    argv = ["--portal", site.portal_url + "/home/", "--auth", "builtin", "--user", USER,
            "--out-dir", str(tmp_path), "--prefix", "r", "--check-timeout", "0.6",
            "--slow-ms", "300", "-q", *extra]
    assert w.main(argv) == 0
    return tmp_path


def read(tmp_path, slug):
    with open(os.path.join(tmp_path, f"r_{slug}.csv"), encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def test_end_to_end(site, tmp_path):
    run_cli(site, tmp_path)
    layers = read(tmp_path, "layers")
    services = read(tmp_path, "services")
    maps = read(tmp_path, "web_maps")
    summary = {r["metric"]: r["value"] for r in read(tmp_path, "summary")}

    # Only exact "Web Map" items; the Web Mapping Application is left out.
    assert sorted(m["id"] for m in maps) == ["m1", "m2", "m4"]
    locked = next(m for m in maps if m["id"] == "m4")
    assert "Could not read the web map" in locked["error"]
    m1 = next(m for m in maps if m["id"] == "m1")
    assert m1["folder"] == "Ops" and m1["sharing"] == "Organization"
    assert m1["item_page"].endswith("/portal/home/item.html?id=m1")
    # Formula-looking titles are escaped for Excel.
    assert next(m for m in maps if m["id"] == "m2")["title"] == "'=Field Map"

    by = {(l["web_map_id"], l["layer_title"]): l for l in layers}
    # Group layers become "Group / Layer"; basemap and reference layers and tables are listed.
    assert by[("m1", "Assets / Valves")]["status"] == "OK"
    assert by[("m1", "Company Basemap / Labels")]["section"] == "Basemap (reference)"
    assert by[("m1", "Inspections")]["section"] == "Table"
    # A layer that only names an item gets the item's URL.
    vt = by[("m1", "Company Basemap / Streets")]
    assert vt["layer_url"].endswith("/Hosted/Basemap/VectorTileServer") and vt["status"] == "OK"
    assert vt["service_type"] == "VectorTileServer"
    # Stored-in-map and no-URL layers are listed, not checked.
    assert by[("m1", "Sketch")]["status"] == "Not checked"
    assert "stored in the web map" in by[("m1", "Sketch")]["error"]
    assert by[("m2", "OSM / OpenStreetMap")]["status"] == "Not checked"
    # Operation URLs are never called.
    edits = by[("m1", "Edits")]
    assert edits["status"] == "Not checked" and "operation" in edits["error"]
    assert not any(r["path"].endswith("applyEdits") for r in site.requests)

    # The secured service works because the token went along; others behave as built.
    assert by[("m1", "Assets / Secure")]["status"] == "OK"
    assert by[("m1", "Slow")]["status"] == "Slow"
    assert float(by[("m1", "Slow")]["response_ms"]) >= 300
    assert by[("m1", "Missing")]["status"] == "Error" and "400: Invalid URL" in by[("m1", "Missing")]["error"]
    assert by[("m2", "Broken")]["http_status"] == "500" and by[("m2", "Broken")]["status"] == "Error"
    assert "sign-in page" in by[("m2", "Login")]["error"]
    assert by[("m2", "Hang")]["status"] == "Timed out"
    assert by[("m2", "Gone")]["status"] == "Unreachable"
    assert by[("m2", "Hang")]["response_ms"] == "" and "timed out" in by[("m2", "Hang")]["error"]
    # A redirect to another host is followed without the token.
    assert by[("m2", "Moved")]["status"] == "OK"
    moved = [r for r in site.requests if r["host"] == "localhost" and "/Public/MapServer" in r["path"]]
    assert moved and all(not r["params"].get("token") for r in moved)
    assert by[("m1", "Weather")]["status"] == "OK"
    assert "REQUEST=GetCapabilities" in by[("m1", "Weather")]["checked_url"]
    assert by[("m1", "Company Basemap / Labels")]["checked_url"].endswith("/tiles/0/0/0.png")
    assert by[("m2", "Wells KML")]["status"] == "OK"
    assert by[("m2", "Public")]["status"] == "OK"
    assert by[("m1", "Pipes")]["service_url"].endswith("/Pipes/FeatureServer")
    assert by[("m1", "Pipes")]["service_type"] == "FeatureServer"

    # The URL used by both maps is timed once and lists both maps.
    pipes0 = [s for s in services if s["checked_url"].endswith("/Pipes/FeatureServer/0")]
    assert len(pipes0) == 1 and pipes0[0]["web_map_count"] == "2"
    assert "Pipeline Ops" in pipes0[0]["web_maps"]
    hits = [r for r in site.requests if r["path"].endswith("/Pipes/FeatureServer/0")]
    assert len(hits) == 1
    # The trailing slash in a layer URL doesn't make a second entry.
    assert sum(1 for s in services if "/Pipes/FeatureServer/1" in s["checked_url"]) == 1

    # Tokens go to the portal's own host, never to the third-party host.
    assert site.tokens_seen("localhost") == []
    assert any(p.endswith("/Secure/MapServer") for p in site.tokens_seen("127.0.0.1"))
    secure = next(s for s in services if s["checked_url"].endswith("/Secure/MapServer"))
    assert secure["token_sent"] == "Yes"
    public = next(s for s in services if "/Public/MapServer" in s["checked_url"])
    assert public["token_sent"] == "No"
    # Tokens travel in the POST body, never in a URL.
    assert not any("token=" in s["checked_url"] for s in services)

    # Summary and the failing/slowest sheets agree.
    assert summary["Web maps"] == "3"
    assert summary["Web maps that could not be read"] == "1"
    assert int(summary["Errors"]) == 3 and summary["Timed out"] == "1" and summary["Unreachable"] == "1"
    failing = read(tmp_path, "failing")
    assert len(failing) == 5
    slowest = read(tmp_path, "slowest")
    assert slowest[0]["checked_url"].endswith("/Slow/MapServer")
    assert summary["Slowest URL"].startswith(site.server + "/Slow/MapServer")
    times = [float(r["response_ms"]) for r in slowest]
    assert times == sorted(times, reverse=True)
    notes = read(tmp_path, "notes")
    assert any("Locked map" in n["note"] for n in notes)


def test_excel_workbook(site, tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    run_cli(site, tmp_path, "--format", "excel")
    wb = openpyxl.load_workbook(os.path.join(tmp_path, "r.xlsx"))
    assert wb.sheetnames == ["Summary", "Slowest services", "Failing services", "Web maps",
                             "Layers", "Services", "Notes"]
    ws = wb["Layers"]
    header = [c.value for c in ws[1]]
    assert header[:4] == ["web_map_title", "web_map_id", "owner", "folder"]
    ms_col = header.index("response_ms")
    values = [r[ms_col] for r in ws.iter_rows(min_row=2, values_only=True) if r[ms_col] not in (None, "")]
    assert values and all(isinstance(v, (int, float)) for v in values)
    assert not glob.glob(os.path.join(tmp_path, "*.csv"))


def test_service_level_and_samples(site, tmp_path):
    run_cli(site, tmp_path, "--check-level", "service", "--samples", "2")
    services = read(tmp_path, "services")
    pipes = [s for s in services if "/Pipes/FeatureServer" in s["checked_url"]]
    assert len(pipes) == 1 and pipes[0]["checked_url"].endswith("/Pipes/FeatureServer")
    assert pipes[0]["layer_count"] == "5" and pipes[0]["samples"] == "2"
    assert pipes[0]["response_ms_max"] != ""


def test_no_check_lists_only(site, tmp_path):
    run_cli(site, tmp_path, "--no-check")
    assert not any("/rest/services/" in r["path"] for r in site.requests)
    assert all(l["status"] == "Not checked" for l in read(tmp_path, "layers"))


def test_filters(site, tmp_path):
    run_cli(site, tmp_path, "--item-ids", "m2", "--no-basemaps", "--no-check")
    layers = read(tmp_path, "layers")
    assert {l["web_map_id"] for l in layers} == {"m2"}
    assert not any(l["section"].startswith("Basemap") for l in layers)


def test_token_refresh(site, tmp_path):
    site.expire_first_search = True
    run_cli(site, tmp_path, "--no-check")
    assert site.tokens_issued == 2
    assert len(read(tmp_path, "web_maps")) == 3


def test_search_over_10000_goes_owner_by_owner(site, tmp_path):
    site.search_total_override = 20000
    run_cli(site, tmp_path, "--no-check")
    searches = [r["params"]["q"] for r in site.requests if r["path"].endswith("/search")]
    assert any('owner:"jsmith"' in q for q in searches)
    assert len(read(tmp_path, "web_maps")) == 3


def test_bad_password(site, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv(w.ENV_PASSWORD, "wrong")
    argv = ["--portal", site.portal_url, "--user", USER, "--out-dir", str(tmp_path)]
    assert w.main(argv) == 2
    assert "Invalid username or password" in caplog.text


def test_config_refuses_secrets(tmp_path):
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"portal": "https://x/portal", "password": "no"}))
    with pytest.raises(w.ReportError):
        w.load_config(str(cfg))
    cfg.write_text(json.dumps({"portal": "https://x/portal", "token_hosts": ["gis.example.com"]}))
    assert w.load_config(str(cfg))["token_hosts"] == ["gis.example.com"]


def test_read_only_guard():
    http = w.Http(timeout=1)
    portal = w.Portal("https://gis.example.com/portal", http)
    with pytest.raises(w.PortalError):
        portal.get("content/users/bob/items/abc/delete")
    with pytest.raises(w.PortalError):
        portal.get("content/items/abc/update")


@pytest.mark.parametrize("url,root,stype", [
    ("https://h/server/rest/services/A/B/FeatureServer/3", "https://h/server/rest/services/A/B/FeatureServer",
     "FeatureServer"),
    ("https://services.arcgis.com/x/arcgis/rest/services/P/FeatureServer/0?token=1",
     "https://services.arcgis.com/x/arcgis/rest/services/P/FeatureServer", "FeatureServer"),
    ("https://h/arcgis/services/W/MapServer/WMSServer", "https://h/arcgis/services/W/MapServer/WMSServer",
     "WMSServer"),
    ("https://basemaps.arcgis.com/arcgis/rest/services/World_Basemap_v2/VectorTileServer/resources/styles/root.json",
     "https://basemaps.arcgis.com/arcgis/rest/services/World_Basemap_v2/VectorTileServer", "VectorTileServer"),
    ("https://example.com/data.kml", "https://example.com/data.kml", ""),
])
def test_service_root(url, root, stype):
    assert w.service_root(url) == (root, stype)


def test_token_hosts_rules():
    http = w.Http(timeout=1)
    portal = w.Portal("https://gis.example.com/portal", http, token="t")
    portal.server_hosts = ["gisserver.example.com"]
    c = w.Checker(http, portal, token_hosts=["*.corp.example.com"])
    assert c.is_trusted("https://gis.example.com/server/rest/services/A/MapServer")
    assert c.is_trusted("https://gisserver.example.com/arcgis/rest/services/A/MapServer")
    assert c.is_trusted("https://maps.corp.example.com/arcgis/rest/services/A/MapServer")
    assert not c.is_trusted("http://gis.example.com/server/rest/services/A/MapServer")
    assert not c.is_trusted("https://services.arcgis.com/x/arcgis/rest/services/P/FeatureServer")
    assert not c.is_trusted("https://evil-gis.example.com.attacker.net/x")
    agol = w.Portal("https://pipeco.maps.arcgis.com", http, token="t")
    agol.info = {"isPortal": False}
    ca = w.Checker(http, agol)
    assert ca.is_trusted("https://services3.arcgis.com/x/arcgis/rest/services/P/FeatureServer/0")
    assert ca.is_trusted("https://tiles.arcgis.com/tiles/x/arcgis/rest/services/T/MapServer")
    assert not ca.is_trusted("https://services.arcgis.com.evil.net/x")


def test_pro_sign_in_uses_active_portal():
    class FakeArcpy:
        @staticmethod
        def GetActivePortalURL():
            return "https://gis.example.com/portal/"

        @staticmethod
        def GetSigninToken():
            return {"token": "protoken", "referer": "https://gis.example.com/portal"}

    portal = w.connect({"auth": "pro"}, w.Http(timeout=1), arcpy_loader=lambda: FakeArcpy)
    assert portal.url == "https://gis.example.com/portal" and portal.token == "protoken"
    with pytest.raises(w.ReportError):
        w.connect({"auth": "pro", "portal": "https://other/portal"}, w.Http(timeout=1),
                  arcpy_loader=lambda: FakeArcpy)


def test_plan_check_kinds():
    row = w.LayerRow("Operational", "t", "WMTS", url="https://ogc.example.com/wmts/1.0.0/WMTSCapabilities.xml")
    chk = w.plan_check(row)
    assert chk.kind == "wmts" and "REQUEST=GetCapabilities" in chk.request_url
    row = w.LayerRow("Operational", "t", "CSV", url="https://example.com/wells.csv")
    assert w.plan_check(row).kind == "file"
    assert w.plan_check(w.LayerRow("Operational", "t", "ArcGISFeatureLayer")) is None
