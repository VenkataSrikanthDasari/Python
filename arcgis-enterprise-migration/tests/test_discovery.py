from pathlib import Path

from migration.discovery import discover_documents, filter_items, find_projects, plan_output_names


def touch(p: Path):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")


def test_discover_and_plan(tmp_path):
    src = tmp_path / "maps"
    for rel in ["Pipeline/Integrity.mxd", "Pipeline/Integrity.mapx", "Pipeline/Valves.MXD",
                "archive/Old.mxd", "Pipeline/.backups/x.aprx", "Pipeline/notes.txt", "Top.aprx"]:
        touch(src / rel)
    docs = discover_documents([src], ["*.mxd", "*.mapx", "*.aprx"], ["*/archive/*", "*/.backups/*"])
    rels = [d.rel for d in docs]
    assert rels == ["Pipeline/Integrity.mapx", "Pipeline/Integrity.mxd", "Pipeline/Valves.MXD", "Top.aprx"]
    plan = plan_output_names(docs)
    assert plan["Pipeline/Integrity.mxd"] == "Pipeline/Integrity_mxd.aprx"
    assert plan["Pipeline/Integrity.mapx"] == "Pipeline/Integrity_mapx.aprx"
    assert plan["Pipeline/Valves.MXD"] == "Pipeline/Valves.aprx"
    assert plan["Top.aprx"] == "Top.aprx"


def test_multiple_roots_get_prefixes(tmp_path):
    a, b = tmp_path / "a" / "maps", tmp_path / "b" / "maps"
    touch(a / "x.mxd")
    touch(b / "x.mxd")
    docs = discover_documents([a, b], ["*.mxd"], [])
    assert [d.rel for d in docs] == ["maps/x.mxd", "maps_2/x.mxd"]


def test_find_projects_and_filter(tmp_path):
    touch(tmp_path / "A/one.aprx")
    touch(tmp_path / "A/.backups/one_backup.aprx")
    touch(tmp_path / "B/two.aprx")
    projects = find_projects(tmp_path)
    assert projects == ["A/one.aprx", "B/two.aprx"]
    assert filter_items(projects, ["A/*"]) == ["A/one.aprx"]
    assert filter_items(projects, []) == projects
    assert find_projects(tmp_path / "missing") == []
