import json

from migration import state as st
from migration.report import write_reports


def test_state_resume_and_reports(tmp_path):
    path = tmp_path / "state" / "run_state.json"
    s = st.RunState(path)
    s.begin_run("r1", ["convert"], False)
    s.start("convert", "a.mxd")
    s.finish("convert", "a.mxd", st.DONE)
    s.start("convert", "b.mxd")  # simulate a crash mid-item
    s.start("repath", "a.aprx")
    s.finish("repath", "a.aprx", st.FAILED, "2 broken")

    s2 = st.RunState(path)
    assert s2.is_finished_ok("convert", "a.mxd")
    assert not s2.is_finished_ok("convert", "b.mxd")
    assert s2.get("convert", "b.mxd")["status"] == st.PENDING
    assert s2.counts("repath") == {st.FAILED: 1}

    paths = write_reports(s2, tmp_path / "reports", "Test <run>")
    html = paths["html"].read_text(encoding="utf-8")
    assert "<svg" in html and "Test &lt;run&gt;" in html and "2 broken" in html
    data = json.loads(paths["json"].read_text(encoding="utf-8"))
    assert data["summary"]["steps"]["convert"]["total"] == 2


def test_row_cache_and_csv(tmp_path):
    cache = st.RowCache(tmp_path / "cache")
    cache.put("b", [{"x": 2}])
    cache.put("a", [{"x": 1, "y": {"k": "v"}}])
    assert cache.has("a") and not cache.has("c")
    assert [r["x"] for r in cache.all_rows()] == [1, 2]
    assert [r["x"] for r in cache.all_rows(["b", "a"])] == [2, 1]
    out = st.write_csv(tmp_path / "out.csv", cache.all_rows(), ["x", "y"])
    text = out.read_text(encoding="utf-8-sig")
    assert text.splitlines()[0] == "x,y"
    assert '"{""k"": ""v""}"' in text
