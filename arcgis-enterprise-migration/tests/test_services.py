from migration.services import (classify_outputs, enable_feature_access, guess_service_url,
                                plan_services, sanitize_service_name, service_urls_for)

SDDRAFT = """<?xml version="1.0" encoding="utf-8"?>
<SVCManifest><Configurations><SVCConfiguration><Definition><Extensions>
<SVCExtension><Enabled>false</Enabled><Info><PropertyArray>
<PropertySetProperty><Key>WebCapabilities</Key><Value>Query</Value></PropertySetProperty>
</PropertyArray></Info><TypeName>FeatureServer</TypeName></SVCExtension>
<SVCExtension><Enabled>false</Enabled><TypeName>WMSServer</TypeName></SVCExtension>
</Extensions></Definition></SVCConfiguration></Configurations></SVCManifest>"""


def test_sanitize():
    assert sanitize_service_name("Pipeline Integrity (2024)") == "Pipeline_Integrity_2024"
    assert sanitize_service_name("2024 maps") == "S_2024_maps"
    assert sanitize_service_name("***") == "Service"
    assert len(sanitize_service_name("x" * 300)) == 120


def test_plan_auto_services():
    projects = [("Pipeline/Integrity.aprx", ["Layers"]),
                ("Ops/Integrity.aprx", ["Main", "Inset"])]
    svcs = plan_services(projects, [], {"service_type": "map_image",
                                        "metadata": {"tags": ["a", "b"], "summary": "s"}})
    names = [s["service_name"] for s in svcs]
    assert names == ["Integrity", "Integrity_Main", "Integrity_Inset"]
    assert svcs[0]["service_type"] == "MAP_IMAGE"
    assert svcs[0]["metadata"]["tags"] == "a, b"


def test_plan_duplicates_and_explicit():
    svcs = plan_services([("A/x.aprx", ["m"]), ("B/x.aprx", ["m"])], [], {})
    assert [s["service_name"] for s in svcs] == ["x", "x_2"]
    explicit = [{"aprx": "P\\a.aprx", "map": "Main", "service_name": "Svc One",
                 "service_type": "hosted_feature", "summary": "custom"}]
    svcs = plan_services([], explicit, {"metadata": {"summary": "default", "tags": "t"}})
    assert svcs[0]["service_name"] == "Svc_One"
    assert svcs[0]["aprx"] == "P/a.aprx"
    assert svcs[0]["service_type"] == "HOSTED_FEATURE"
    assert svcs[0]["metadata"]["summary"] == "custom" and svcs[0]["metadata"]["tags"] == "t"


def test_enable_feature_access(tmp_path):
    path = tmp_path / "s.sddraft"
    path.write_text(SDDRAFT, encoding="utf-8")
    assert enable_feature_access(str(path), "Query,Update")
    text = path.read_text(encoding="utf-8")
    assert "<Enabled>true</Enabled><Info>" in text
    assert "<Value>Query,Update</Value>" in text
    assert "<Enabled>false</Enabled><TypeName>WMSServer" in text  # other extensions untouched


def test_outputs_and_urls():
    out = classify_outputs(["https://gis/server/rest/services/F/x/MapServer", "0123456789abcdef0123456789ABCDEF", "", None])
    assert out["urls"] == ["https://gis/server/rest/services/F/x/MapServer"]
    assert out["item_ids"] == ["0123456789abcdef0123456789abcdef"]
    assert guess_service_url("https://gis/server/", "", "x") == "https://gis/server/rest/services/x/MapServer"
    rec = {"item": "x", "server_folder": "F", "service_type": "MAP_IMAGE_WITH_FEATURE", "urls": []}
    assert service_urls_for(rec, "https://gis/server") == [
        "https://gis/server/rest/services/F/x/MapServer", "https://gis/server/rest/services/F/x/FeatureServer"]
