from migration import rules as r

SDE_LEAF = {
    "dataset": "GISPROD.GISADMIN.PipeSegment",
    "workspace_factory": "SDE",
    "connection_info": {"server": "OLDSQL01", "instance": "sde:sqlserver:OLDSQL01",
                        "database": "GISPROD", "authentication_mode": "OSA", "version": "sde.DEFAULT"},
}
GDB_LEAF = {
    "dataset": "Valves",
    "workspace_factory": "File Geodatabase",
    "connection_info": {"database": "\\\\oldserver\\gis\\data\\Pipeline.gdb"},
}
SHP_LEAF = {
    "dataset": "wells.shp",
    "workspace_factory": "Shape File",
    "connection_info": {"database": "\\\\oldserver\\gis\\shapes\\2019"},
}
RULES = [
    {"name": "sde", "match": {"workspace_factory": "sde", "connection_info": {"server": "oldsql01"}},
     "target_workspace": "D:/c/new.sde", "dataset_owner": {"from": "GISPROD.GISADMIN", "to": "gisprod.gis"}},
    {"name": "gdb", "match": {"path_prefix": "//oldserver/gis/data/Pipeline.gdb"},
     "target_workspace": "D:/c/new.sde", "dataset_prefix": "gisprod.gis."},
    {"name": "shp", "match": {"path_prefix": "//oldserver/gis/shapes"},
     "replace_path_prefix": {"from": "//oldserver/gis/shapes", "to": "\\\\newserver\\gis\\shapes"}},
]


def test_path_prefix_respects_folder_boundary():
    assert r.path_has_prefix("\\\\srv\\gis\\data.gdb", "//srv/gis")
    assert r.path_has_prefix("//srv/gis", "//SRV/GIS/")
    assert not r.path_has_prefix("//srv/gis2/x", "//srv/gis")


def test_replace_path_prefix():
    out = r.replace_path_prefix("\\\\oldserver\\gis\\shapes\\2019", "//oldserver/gis/shapes", "\\\\newserver\\gis\\shapes")
    assert out == "\\\\newserver\\gis\\shapes\\2019"
    assert r.replace_path_prefix("C:/a/b", "c:/a/b", "D:/x") == "D:/x"


def test_rule_order_and_matching():
    assert r.find_rule(SDE_LEAF, RULES)[0] == 0
    assert r.find_rule(GDB_LEAF, RULES)[0] == 1
    assert r.find_rule(SHP_LEAF, RULES)[0] == 2
    other = dict(SDE_LEAF, connection_info={"server": "OTHER"})
    assert r.find_rule(other, RULES) is None


def test_dataset_names():
    assert r.new_dataset_name("GISPROD.GISADMIN.PipeSegment", RULES[0], {}) == "gisprod.gis.PipeSegment"
    assert r.new_dataset_name("Valves", RULES[1], {}) == "gisprod.gis.Valves"
    assert r.new_dataset_name("Valves", RULES[1], {"GISPROD.GIS.VALVES": "gisprod.gis.Valve"}) == "gisprod.gis.Valve"
    # Owner swap only touches the matching qualifier.
    assert r.new_dataset_name("OTHER.OWNER.X", RULES[0], {}) == "OTHER.OWNER.X"


def test_plan_leaf_actions():
    p = r.plan_leaf(SDE_LEAF, RULES, {})
    assert p.status == "planned" and p.action == r.ACTION_TARGET_WORKSPACE
    assert p.new_dataset == "gisprod.gis.PipeSegment" and p.new_leaf is None

    p = r.plan_leaf(SHP_LEAF, RULES, {})
    assert p.action == r.ACTION_REPLACE_PREFIX
    assert p.new_leaf["connection_info"]["database"] == "\\\\newserver\\gis\\shapes\\2019"
    assert SHP_LEAF["connection_info"]["database"].startswith("\\\\oldserver")  # input untouched

    rule = {"match": {"connection_info": {"server": "OLDSQL01"}},
            "set_connection_info": {"server": "NEWSQL01", "instance": "sde:sqlserver:NEWSQL01"}}
    p = r.plan_leaf(SDE_LEAF, [rule], {})
    assert p.new_leaf["connection_info"]["server"] == "NEWSQL01"
    assert p.new_leaf["connection_info"]["database"] == "GISPROD"

    assert r.plan_leaf({"workspace_factory": "FeatureService", "connection_info": {}}, RULES, {}).status == "not_applicable"
    assert r.plan_leaf(dict(SDE_LEAF, connection_info={"server": "X"}), RULES, {}).status == "unmatched"


def test_joins_are_walked_and_rebuilt():
    joined = {"join_type": "left_outer_join", "source": SDE_LEAF, "destination": GDB_LEAF,
              "primary_key": "ID", "foreign_key": "ID"}
    leaves = list(r.iter_leaves(joined))
    assert [loc for loc, _ in leaves] == [("source",), ("destination",)]
    rebuilt = r.replace_leaves(joined, lambda loc, leaf: dict(leaf, dataset=leaf["dataset"].upper()))
    assert rebuilt["destination"]["dataset"] == "VALVES"
    assert rebuilt["join_type"] == "left_outer_join"
    assert joined["destination"]["dataset"] == "Valves"


def test_resolve_dataset_in_index():
    index = r.build_name_index([
        "D:/c/new.sde/gisprod.gis.Pipeline/gisprod.gis.PipeSegment",
        "D:/c/new.sde/gisprod.gis.Valves",
        "D:/c/new.sde/gisprod.other.Valves",
    ])
    assert r.resolve_dataset("GISPROD.GIS.PIPESEGMENT", index)[0].endswith("PipeSegment")
    full, note = r.resolve_dataset("old.owner.PipeSegment", index)
    assert full and "unqualified" in note
    full, note = r.resolve_dataset("x.y.Valves", index)
    assert full is None and "ambiguous" in note
    assert r.resolve_dataset("x.y.PipeSegment", index, match_unqualified=False)[0] is None


def test_sql_replacements_and_markers():
    sql = "SELECT * FROM gisprod.gisadmin.PipeSegment WHERE x=1"
    assert r.apply_sql_replacements(sql, [{"from": "GISPROD.GISADMIN.", "to": "gisprod.gis."}]) == \
        "SELECT * FROM gisprod.gis.PipeSegment WHERE x=1"
    markers = r.old_source_markers(RULES, ["Legacy"])
    assert "oldsql01" in markers and "//oldserver/gis/shapes" in markers and "legacy" in markers
    assert r.leaf_mentions(SHP_LEAF, markers) == ["//oldserver/gis/shapes"]


def test_workspace_key_groups_sources():
    a = r.workspace_key(SDE_LEAF)
    b = r.workspace_key(dict(SDE_LEAF, dataset="other"))
    assert a == b
    assert r.workspace_key(GDB_LEAF) != a
