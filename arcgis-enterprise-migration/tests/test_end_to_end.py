"""Runs every step against the fake arcpy in tests/fake_arcpy.py.

This checks the toolkit's own logic and file flow end to end. It cannot
show how real ArcGIS Pro behaves; see "What is tested" in the README.
"""
import csv
import json

import pytest

from . import fake_arcpy

OLD_CI = {"server": "OLDSQL01", "instance": "sde:sqlserver:OLDSQL01", "database": "GISPROD",
          "authentication_mode": "OSA", "version": "sde.DEFAULT"}


def sde(ds):
    return {"dataset": ds, "workspace_factory": "SDE", "connection_info": dict(OLD_CI)}


MXD = {
    "maps": [{"name": "Layers", "layers": [
        {"name": "Pipes", "cp": sde("GISPROD.GISADMIN.PipeSegment")},
        {"name": "Valves", "cp": {"dataset": "Valves", "workspace_factory": "File Geodatabase",
                                  "connection_info": {"database": "\\\\oldserver\\gis\\data\\Pipeline.gdb"}}},
        {"name": "Wells", "cp": {"dataset": "wells.shp", "workspace_factory": "Shape File",
                                 "connection_info": {"database": "\\\\oldserver\\gis\\shapes\\2019"}}},
        {"name": "Pipes joined", "cp": {"join_type": "left_outer_join", "source": sde("GISPROD.GISADMIN.PipeSegment"),
                                        "destination": {"dataset": "Inspections", "workspace_factory": "File Geodatabase",
                                                        "connection_info": {"database": "//oldserver/gis/data/Pipeline.gdb"}}}},
        {"name": "Pipe query", "cp": sde("%PipeQuery"), "sql": "SELECT * FROM GISPROD.GISADMIN.PipeSegment"},
        {"name": "Elsewhere", "cp": {"dataset": "Foo", "workspace_factory": "File Geodatabase",
                                     "connection_info": {"database": "//other/x.gdb"}}},
        {"name": "Group", "group": True},
    ], "tables": [{"name": "Inspections", "cp": sde("GISPROD.GISADMIN.Inspections")}]}],
    "layouts": [{"name": "Layout"}],
}

CONFIG = """
project: {{name: Test migration, work_folder: work}}
source: {{folders: [src]}}
convert: {{template_aprx: template/Blank.aprx}}
repath:
  rules:
    - name: sde
      match: {{workspace_factory: SDE, connection_info: {{server: OLDSQL01}}}}
      target_workspace: D:/c/new.sde
      dataset_owner: {{from: GISPROD.GISADMIN, to: gisprod.gis}}
    - name: gdb
      match: {{path_prefix: //oldserver/gis/data/Pipeline.gdb}}
      target_workspace: D:/c/new.sde
      dataset_prefix: gisprod.gis.
    - name: shp
      match: {{path_prefix: //oldserver/gis/shapes}}
      replace_path_prefix: {{from: //oldserver/gis/shapes, to: //newserver/gis/shapes}}
  sql_replacements: [{{from: GISPROD.GISADMIN., to: gisprod.gis.}}]
publish:
  federated_server_url: https://gis.example.com/server
  server_folder: Migration
  default_service_type: {stype}
"""


def read_csv(path):
    with open(path, encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


@pytest.fixture
def project(tmp_path, monkeypatch):
    fake_arcpy.install()
    (tmp_path / "src" / "Pipeline").mkdir(parents=True)
    (tmp_path / "src" / "Pipeline" / "Integrity.mxd").write_text(json.dumps(MXD))
    (tmp_path / "template").mkdir()
    (tmp_path / "template" / "Blank.aprx").write_text(json.dumps({"maps": [{"name": "Map"}], "layouts": []}))
    monkeypatch.delenv("ARCGIS_PORTAL_USER", raising=False)

    import migration.portal as portal

    def fake_get_json(url, params=None, token=None, timeout=30, verify_ssl=True):
        if "/content/items/" in url:
            return {"id": url.rsplit("/", 1)[-1], "type": "Map Service", "owner": "me",
                    "access": "private", "snippet": "s", "tags": ["t"]}
        return {"layers": [{}, {}], "tables": [], "capabilities": "Map,Query"}
    monkeypatch.setattr(portal, "get_json", fake_get_json)
    return tmp_path


def run(tmp_path, *args, stype="MAP_IMAGE_WITH_FEATURE"):
    from migration.runner import main

    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG.format(stype=stype))
    return main(["--config", str(cfg), *args])


def test_full_run(project):
    work = project / "work"
    # Dry run: plans everything, saves nothing.
    assert run(project, "--steps", "inventory,convert", "--dry-run") == 0
    assert not (work / "converted").exists()
    inv = read_csv(work / "inventory" / "layers.csv")
    assert {r["layer"] for r in inv} >= {"Pipes", "Valves", "Wells", "Pipes joined", "Group", "Inspections"}
    assert "OLDSQL01" in (work / "inventory" / "suggested_rules.yaml").read_text()
    assert not any(r["map"] == "Map" for r in inv)  # template map removed

    code = run(project)
    report = read_csv(work / "reports" / "repath.csv")
    by_layer = {}
    for row in report:
        by_layer.setdefault(row["layer"], []).append(row)
    assert {r["result"] for r in by_layer["Pipes"]} == {"updated"}
    assert by_layer["Pipes"][0]["new_dataset"] == "gisprod.gis.PipeSegment"
    assert by_layer["Valves"][0]["result"] == "updated"
    assert by_layer["Wells"][0]["result"] == "updated"
    assert [r["join_part"] for r in by_layer["Pipes joined"]] == ["source", "destination"]
    assert by_layer["Pipes joined"][0]["result"] == "updated"
    assert by_layer["Pipe query"][0]["sql_changed"] == "True"
    assert by_layer["Elsewhere"][0]["result"] == "unmatched"
    assert by_layer["Inspections"][0]["result"] == "updated"

    saved = json.loads((work / "repathed" / "Pipeline" / "Integrity.aprx").read_text())
    assert [m["name"] for m in saved["maps"]] == ["Layers"]  # no probe map left behind
    q = [l for l in saved["maps"][0]["layers"] if l["name"] == "Pipe query"][0]
    assert q["sql"] == "SELECT * FROM gisprod.gis.PipeSegment"

    state = json.loads((work / "state" / "run_state.json").read_text())["items"]
    assert state["repath::Pipeline/Integrity.aprx"]["status"] == "warning"  # one unmatched layer
    assert state["validate::Pipeline/Integrity.aprx"]["status"] == "done"
    assert state["publish::Integrity"]["status"] == "warning"  # analyzer warning
    assert state["verify::Integrity"]["status"] == "done"
    sddraft = (work / "publish" / "Integrity.sddraft").read_text()
    assert "<Enabled>true</Enabled>" in sddraft
    assert (work / "reports" / "status.html").exists()
    assert code == 0

    # Resume: nothing is redone, nothing is uploaded again.
    fake_arcpy.CALLS.clear()
    assert run(project) == 0
    assert not [c for c in fake_arcpy.CALLS if c[0] in ("upload", "stage", "update")]


def test_repath_dry_run_saves_nothing(project):
    assert run(project, "--steps", "convert") == 0
    assert run(project, "--steps", "repath", "--dry-run") == 0
    assert not (project / "work" / "repathed").exists()
    rows = read_csv(project / "work" / "reports" / "repath_dry_run.csv")
    assert any(r["result"] == "updated" for r in rows)


def test_missing_target_dataset_fails_project(project, monkeypatch):
    monkeypatch.setattr(fake_arcpy, "TARGET_DATASETS", ["gisprod.gis.PipeSegment", "gisprod.gis.Valves"])
    assert run(project, "--steps", "convert,repath,validate,publish") == 1
    state = json.loads((project / "work" / "state" / "run_state.json").read_text())["items"]
    assert state["repath::Pipeline/Integrity.aprx"]["status"] == "failed"
    assert state["validate::Pipeline/Integrity.aprx"]["status"] == "failed"
    assert "publish::Integrity" not in state  # invalid projects are not published
