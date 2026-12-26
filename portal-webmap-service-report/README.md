# Portal web map service report

One Python script, `webmap_service_report.py`, that lists every web map in an
ArcGIS Enterprise portal (or an ArcGIS Online organization), every layer in
each map with the service URL it uses, and how long each service takes to
answer. The result is a set of CSV files and one Excel workbook.

> **Status:** tested against a stand-in portal, ArcGIS Server and third-party
> web server running over real HTTP (and HTTPS with a client certificate),
> **not yet against a real portal**. Try it first on a test portal, or with
> `--max-maps 20`, and look over the output.

**Read-only.** Nothing in the portal or in any service is created, changed or
deleted. Portal requests are limited to a fixed list of read endpoints
(`READ_ENDPOINTS` in the script), and a layer URL that is itself an operation
(`applyEdits`, `submitJob`, `exportTiles` ...) is listed but never called.

## What you get

Files go to `webmap_reports\`, named `webmap_services_<date>_<time>_<sheet>.csv`
plus `webmap_services_<date>_<time>.xlsx`:

| Sheet / CSV | One row per | Columns |
|---|---|---|
| **Summary** | figure | portal, signed-in user, web maps, layers, distinct URLs, OK / slow / errors / timed out / unreachable / not checked, median and 95th percentile response, slowest URL |
| **Slowest services** | URL (top 25) | response_ms, status, service type, URL, how many maps use it, which maps |
| **Failing services** | URL that failed | status, HTTP status, error, URL, maps and layers affected (most-used first) |
| **Web maps** | web map | title, item id, owner, folder, sharing, created, modified, views, layer count, distinct services, failing layers, slowest ms, item page link, read error |
| **Layers** | web map × layer | web map title, item id, owner, folder, sharing, section (Operational / Basemap / Basemap (reference) / Table), layer title (`Group / Layer` inside group layers), layer type, layer item id, layer URL, service URL, service type, host, checked URL, **status, HTTP status, response time in ms, error** |
| **Services** | distinct URL | URL, service URL, type, host, status, HTTP status, response_ms, error, whether a token was sent, how many maps and layers use it, the map titles |
| **Notes** | problem | web maps that could not be read, search limits hit |

In Excel, the status cell is yellow for Slow and red for errors, time-outs
and unreachable hosts.

**Status values**

| Status | Meaning |
|---|---|
| OK | Answered, and for ArcGIS services the answer was JSON without an error |
| Slow | OK, but slower than `--slow-ms` (default 2000 ms) |
| Error | HTTP 4xx/5xx, an ArcGIS error inside an HTTP 200 answer (e.g. `499: Token Required`, `400: Invalid URL`), an HTML page instead of JSON (often a sign-in page), or a WMS/WMTS service exception |
| Timed out | No answer within `--check-timeout` (default 30 s) |
| Unreachable | Connection refused, unknown host, certificate problem |
| Not checked | Nothing to call: data stored in the map, OpenStreetMap/Bing basemaps, an item with no URL, an operation URL, or `--no-check` |

## How each layer is timed

| Layer | Request |
|---|---|
| ArcGIS services (Feature, Map, Image, Vector Tile, Scene, ... `.../FeatureServer/3`) | `POST <url>?f=json`, token in the body when the host is trusted |
| Vector tile layer pointing at a style (`.../VectorTileServer/resources/styles/root.json`) | the VectorTileServer itself, `?f=json` |
| Layer that only names a portal item (`itemId`, no URL) | the item's URL, looked up once per item |
| WMS / WMTS | `GetCapabilities` |
| Web tiled layer (`{level}/{col}/{row}` template) | one tile at level 0 |
| KML, CSV, GeoRSS, other files | `GET` the file |

The time is measured from sending the request to reading the whole answer,
in milliseconds. `--samples 3` sends three requests per URL and reports the
median and the slowest.

**De-duplication.** A URL used by many maps is timed once; every layer row
still shows the result, and the Services sheet lists every map that uses it.
`--check-level layer` (default) times each layer URL the maps use
(`.../FeatureServer/0`, `.../FeatureServer/1`), which also catches a layer
that was removed from its service. `--check-level service` times each service
once (`.../FeatureServer`), which is fewer requests on big portals.

**Load on your servers.** At most `--check-workers` (8) requests run at once
in total and `--per-host` (4) to any one host; portal reads use `--workers`
(4). The ceiling is 32. Each URL gets one request (or `--samples`).

## Quick start (ArcGIS Pro's Python)

1. Sign in to your portal in ArcGIS Pro as an administrator, and make it the
   active portal.
2. From a Command Prompt:

```bat
cd C:\GIS\portal-webmap-service-report
"C:\Program Files\ArcGIS\Pro\bin\Python\scripts\propy.bat" webmap_service_report.py
```

Other examples:

```bat
:: a trial run on the first 20 web maps
propy.bat webmap_service_report.py --max-maps 20

:: only some owners, or a search filter
propy.bat webmap_service_report.py --owners jsmith gisadmin
propy.bat webmap_service_report.py --query "tags:pipeline"

:: specific web maps
propy.bat webmap_service_report.py --item-ids 0a1b2c3d4e5f... 9f8e7d6c...

:: fewer requests: one per service, slow means over 1 second
propy.bat webmap_service_report.py --check-level service --slow-ms 1000

:: just the inventory of maps and URLs, no timing
propy.bat webmap_service_report.py --no-check

:: everything from a config file
propy.bat webmap_service_report.py --config config.json
```

`--help` lists every option.

## Signing in

No password is stored. Pick a method with `--auth`:

| `--auth` | How | Needs |
|---|---|---|
| `pro` | ArcGIS Pro's active portal and its sign-in (works for SAML and Windows sign-in through Pro) | ArcGIS Pro's Python (arcpy) |
| `builtin` | Built-in portal account: `--user` (or `ARCGIS_PORTAL_USER`), password from `ARCGIS_PORTAL_PASSWORD` or a prompt | standard library only |
| `profile` | Profile saved with the ArcGIS API for Python (password kept in Windows Credential Manager) | `arcgis` package |
| `iwa` | Windows sign-in (Integrated Windows Authentication) | `arcgis` package |
| `pki` | Client certificate: `--cert-file client.pem --key-file client.key` (PEM). Convert a .pfx with `openssl pkcs12 -in me.pfx -out client.pem -nodes` | standard library only |
| `none` | Anonymous: public web maps and services only | |
| `auto` (default) | `profile` if `--profile`, `pki` if `--cert-file`, `builtin` if a user name is given, otherwise `pro` | |

```bat
:: built-in account, asks for the password
propy.bat webmap_service_report.py --portal https://gis.example.com/portal --user portaladmin

:: password for this Command Prompt only (not saved)
set ARCGIS_PORTAL_PASSWORD=...
propy.bat webmap_service_report.py --portal https://gis.example.com/portal --user portaladmin

:: ArcGIS Online
propy.bat webmap_service_report.py --portal https://pipeco.maps.arcgis.com --user pipeco_admin

:: saved profile (create once in Python: GIS("https://gis.example.com/portal", "portaladmin", profile="prod"))
propy.bat webmap_service_report.py --auth profile --profile prod
```

Sign in as an **administrator** to see every web map in the organization.
Any other account sees only the maps shared with it, and maps it can't open
show up in the Notes sheet.

**Certificates.** For a certificate from an internal certificate authority,
pass `--ca-bundle C:\certs\corp-ca.pem`. `--no-verify-ssl` turns checking off;
use it only on a test machine.

**Proxies.** The script uses the `HTTPS_PROXY` / `NO_PROXY` environment
variables like other Python tools.

### Where your token goes

The token is sent in the POST body (never in a URL, so it isn't written to
web server or proxy logs), and only to hosts that should accept it:

* the portal's own host,
* the portal's federated servers (read from the portal),
* for an ArcGIS Online organization, ArcGIS Online's service hosts
  (`services*.arcgis.com`, `tiles*.arcgis.com`, `*.maps.arcgis.com` ...),
* hosts you name with `--token-hosts gisserver2.example.com "*.corp.example.com"`.

Every other service is timed without a token. If a stand-alone (not
federated) ArcGIS Server is secured, its layers show `499: Token Required`;
add its host with `--token-hosts` only if it trusts your portal's tokens.
Tokens are never sent over plain http, unless the portal itself runs on http
(a test machine) and the service is on the same host. Redirects are followed
without the token. The client certificate (`--auth pki`) is offered only to
the same trusted hosts. The Services sheet has a `token_sent` column.

With `--auth iwa` (no token), services on trusted hosts are timed through the
ArcGIS API for Python's own Windows-sign-in session.

## Options

| Option | Default | |
|---|---|---|
| `--owners` | all | only maps owned by these users |
| `--query` | | extra search terms, e.g. `tags:pipeline` |
| `--item-ids` | | only these web maps (no search) |
| `--max-maps` | all | stop after this many maps |
| `--no-basemaps` | off | leave out basemap layers |
| `--check-level` | `layer` | `layer` or `service` (see above) |
| `--no-check` | off | list maps and URLs only |
| `--samples` | 1 | requests per URL (1-10); the median is reported |
| `--slow-ms` | 2000 | answers slower than this are marked Slow |
| `--check-timeout` | 30 | seconds to wait for a service |
| `--check-workers` | 8 | services timed at once |
| `--per-host` | 4 | requests at once to one host |
| `--token-hosts` | | extra hosts that may receive the token |
| `--workers` | 4 | portal requests at once while reading maps |
| `--timeout` | 60 | seconds per portal request (retried twice on network errors and 5xx) |
| `--top` | 25 | rows in the Slowest services sheet |
| `--out-dir` | `webmap_reports` | output folder |
| `--prefix` | `webmap_services_<date>_<time>` | file name prefix |
| `--format` | `both` | `csv`, `excel` or `both` |
| `--config` | | JSON file with any option (see `config.example.json`). Passwords and tokens are refused there. |
| `-v` / `-q` | | log every request / only warnings |

## Good to know

* **Only real web maps.** The portal's search for `type:"Web Map"` also
  returns Web Mapping Applications; the script keeps only items whose type is
  exactly `Web Map`.
* **More than 10,000 web maps.** The search API stops at 10,000 results. When
  the portal reports more, the script searches owner by owner instead (this
  needs an administrator, to list users) and notes anything it still couldn't
  list.
* **Folders** come from each owner's folder list; if that can't be read, the
  folder id is shown.
* **Response times are from where you run it.** Run from a machine on the
  same network as your users for numbers that mean something to them. The
  first request to a service that was idle can be slow while ArcGIS Server
  starts an instance; `--samples 3` evens that out.
* **ArcGIS Online basemaps** (`basemaps.arcgis.com`, `services.arcgisonline.com`)
  are timed like any other service, without your portal's token unless your
  portal is ArcGIS Online.
* **Excel** escapes text that starts with `=`, `+`, `-` or `@` so a layer
  title can't run as a formula.
* Exit code 0 when the report was written, 2 for a sign-in or option problem.

## Files

```
webmap_service_report.py   the script (standard library + optional openpyxl)
config.example.json        sample config (no passwords)
requirements.txt           openpyxl for Excel; arcgis only for profile / iwa
tests/                     pytest suite with a stand-in portal over HTTP
```

## Tests

```bat
python -m pip install pytest openpyxl
python -m pytest tests
```

The tests start local HTTP servers that act as a portal, a federated ArcGIS
Server and a third-party host (WMS, tiles, KML, a public ArcGIS service), plus
an HTTPS portal that requires a client certificate. They cover: exact type
filtering, group/basemap/reference layers and tables, item-only layers,
de-duplication, token only to trusted hosts (and dropped on redirects), slow,
timed-out, unreachable, HTTP 500, ArcGIS JSON errors and sign-in pages,
WMS GetCapabilities and tile templates, operation URLs never called, token
refresh, the 10,000-result search limit, PKI sign-in, config files refusing
passwords, and the Excel workbook.

**Not tested against a live portal.** The `pro` sign-in was tested with a
stand-in for arcpy; `profile` and `iwa` (which go through the ArcGIS API for
Python) were not run at all.
