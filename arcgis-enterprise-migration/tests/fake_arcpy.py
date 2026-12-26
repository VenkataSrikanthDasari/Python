"""A small stand-in for arcpy, used only by the end-to-end test.

It is NOT arcpy. Projects and documents are JSON files, and only the calls
this toolkit makes are imitated, so the test proves the step logic and the
file flow, not ArcGIS behaviour.
"""
import copy
import json
import os
import sys
import types
import uuid

NEW_CI = {"server": "NEWSQL01", "instance": "sde:sqlserver:NEWSQL01", "database": "gisprod",
          "authentication_mode": "OSA", "version": "sde.DEFAULT"}
TARGET_SDE = "D:/c/new.sde"
TARGET_DATASETS = ["gisprod.gis.PipeSegment", "gisprod.gis.Valves", "gisprod.gis.Inspections"]
# Workspaces that "exist" for non-SDE sources: (normalized path, dataset lower)
FILE_WORLD = {("//newserver/gis/shapes/2019", "wells.shp"), ("//other/x.gdb", "foo")}

CALLS = []


def _norm(p):
    return str(p or "").replace("\\", "/").rstrip("/").lower()


def leaf_valid(leaf):
    if "source" in leaf:
        return leaf_valid(leaf["source"]) and leaf_valid(leaf["destination"])
    ci = leaf.get("connection_info") or {}
    ds = str(leaf.get("dataset") or "")
    if leaf.get("workspace_factory") == "SDE":
        if ci.get("server") != "NEWSQL01":
            return False
        return ds.startswith("%") or ds.lower() in [d.lower() for d in TARGET_DATASETS]
    return (_norm(ci.get("database")), ds.lower()) in FILE_WORLD


class _Def:
    def __init__(self, uri, sql=None):
        self.uRI = uri
        if sql is not None:
            dc = type("CIMSqlQueryDataConnection", (), {})()
            dc.sqlQuery = sql
            self.featureTable = types.SimpleNamespace(dataConnection=dc)


class Layer:
    def __init__(self, d):
        self.d = d
        self.name = d["name"]
        self.longName = d.get("long_name", d["name"])
        self.isGroupLayer = d.get("group", False)
        self.isWebLayer = False
        self.isBasemapLayer = False

    def supports(self, prop):
        return not self.isGroupLayer

    @property
    def isBroken(self):
        return False if self.isGroupLayer else not leaf_valid(self.d["cp"])

    @property
    def connectionProperties(self):
        return None if self.isGroupLayer else copy.deepcopy(self.d["cp"])

    @property
    def dataSource(self):
        return json.dumps(self.d.get("cp"))

    definitionQuery = ""

    def updateConnectionProperties(self, cur, new, auto=True, validate=True):
        CALLS.append(("update", self.name))
        if cur != self.d["cp"]:
            return
        if validate and not leaf_valid(new):
            return
        self.d["cp"] = copy.deepcopy(new)

    def getDefinition(self, version):
        return _Def(self.d.setdefault("uri", str(uuid.uuid4())), self.d.get("sql"))

    def setDefinition(self, cim):
        self.d["sql"] = cim.featureTable.dataConnection.sqlQuery


class Map:
    def __init__(self, d):
        self.d = d
        self.name = d["name"]

    def listLayers(self, wildcard=None):
        return [Layer(x) for x in self.d.setdefault("layers", [])]

    def listTables(self, wildcard=None):
        return [Layer(x) for x in self.d.setdefault("tables", [])]

    def getDefinition(self, version):
        return _Def(self.d.setdefault("uri", str(uuid.uuid4())))

    def addDataFromPath(self, path):
        base = str(path).replace("\\", "/").rsplit("/", 1)[-1]
        d = {"name": base, "cp": {"dataset": base, "workspace_factory": "SDE",
                                  "connection_info": copy.deepcopy(NEW_CI)}}
        self.d.setdefault("layers", []).append(d)
        return Layer(d)

    def getWebLayerSharingDraft(self, server_type, service_type, name):
        return Draft(name, service_type)


class Layout:
    def __init__(self, d):
        self.d = d
        self.name = d["name"]

    def getDefinition(self, version):
        return _Def(self.d.setdefault("uri", str(uuid.uuid4())))


class ArcGISProject:
    def __init__(self, path):
        if not os.path.isfile(path):
            raise OSError(path)
        with open(path, encoding="utf-8") as fh:
            self.d = json.load(fh)

    def listMaps(self, wildcard=None):
        return [Map(m) for m in self.d["maps"]]

    def listLayouts(self, wildcard=None):
        return [Layout(l) for l in self.d.setdefault("layouts", [])]

    def listBrokenDataSources(self):
        return [l for m in self.listMaps() for l in m.listLayers() + m.listTables() if l.isBroken]

    def importDocument(self, path, include_layout=True):
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        for m in doc["maps"]:
            m = copy.deepcopy(m)
            m["uri"] = str(uuid.uuid4())
            self.d["maps"].append(m)
        if include_layout:
            for l in doc.get("layouts", []):
                self.d.setdefault("layouts", []).append(dict(l, uri=str(uuid.uuid4())))

    def createMap(self, name, map_type="MAP"):
        d = {"name": name, "layers": [], "uri": str(uuid.uuid4())}
        self.d["maps"].append(d)
        return Map(d)

    def deleteItem(self, item):
        for key in ("maps", "layouts"):
            self.d[key] = [x for x in self.d.get(key, []) if x is not item.d]

    def saveACopy(self, path):
        if os.path.exists(path):
            raise OSError("exists")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.d, fh)

    def save(self):
        raise AssertionError("the toolkit must never call save()")


SDDRAFT = ("<SVCManifest><SVCExtension><Enabled>false</Enabled><Info><PropertyArray>"
           "<PropertySetProperty><Key>WebCapabilities</Key><Value>Query</Value></PropertySetProperty>"
           "</PropertyArray></Info><TypeName>FeatureServer</TypeName></SVCExtension></SVCManifest>")


class Draft:
    def __init__(self, name, service_type):
        self.serviceName = name
        self.service_type = service_type
        for attr in ("federatedServerUrl", "copyDataToServer", "serverFolder", "portalFolder",
                     "overwriteExistingService", "summary", "tags", "description", "credits", "useLimitations"):
            setattr(self, attr, None)

    def exportToSDDraft(self, path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(SDDRAFT)


class Result:
    def __init__(self, outputs=(), warnings=""):
        self.outputs = list(outputs)
        self.outputCount = len(self.outputs)
        self.warnings = warnings

    def getOutput(self, i):
        return self.outputs[i]

    def getMessages(self, severity=0):
        return self.warnings if severity == 1 else ""


def StageService(sddraft, sd):
    CALLS.append(("stage", sddraft))
    with open(sd, "w") as fh:
        fh.write("sd")
    return Result(warnings="WARNING 24041: Layer's data source does not have a spatial index")


def UploadServiceDefinition(sd, server, **kwargs):
    name = os.path.splitext(os.path.basename(sd))[0]
    CALLS.append(("upload", name, server, kwargs))
    return Result([f"https://gis.example.com/server/rest/services/Migration/{name}/MapServer",
                   "0123456789abcdef0123456789abcdef"])


def Exists(path):
    p = _norm(path)
    if p == _norm(TARGET_SDE):
        return True
    return any(p == _norm(f"{TARGET_SDE}/{d}") for d in TARGET_DATASETS)


def Walk(workspace, datatype=None):
    yield workspace, [], list(TARGET_DATASETS)


def install():
    """Register the fake as ``arcpy`` in sys.modules."""
    CALLS.clear()
    arcpy = types.ModuleType("arcpy")
    arcpy.mp = types.SimpleNamespace(ArcGISProject=ArcGISProject)
    arcpy.da = types.SimpleNamespace(Walk=Walk)
    arcpy.server = types.SimpleNamespace(StageService=StageService,
                                         UploadServiceDefinition=UploadServiceDefinition)
    arcpy.Exists = Exists
    arcpy.SignInToPortal = lambda *a: CALLS.append(("signin",) + a)
    arcpy.GetActivePortalURL = lambda: "https://gis.example.com/portal/"
    arcpy.GetSigninToken = lambda: {"token": "t", "referer": "r", "expires": 0}
    arcpy.GetMessages = lambda severity=0: ""
    sys.modules["arcpy"] = arcpy
    return arcpy
