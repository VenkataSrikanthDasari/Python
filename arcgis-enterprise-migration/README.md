# ArcGIS Enterprise migration toolkit

Python (arcpy) scripts for moving ArcMap-era map documents and services to
ArcGIS Pro and ArcGIS Enterprise:

| Step | What it does | Changes anything? |
|---|---|---|
| `inventory` | Scans folders for `.mxd`, `.mapx`, `.aprx`; lists every map, layer, table, data source and broken link | No (read only) |
| `convert` | Imports each MXD/MAPX into a blank Pro project and saves it as `.aprx`; copies existing `.aprx` | Writes new projects under the work folder |
| `repath` | Points layers and tables at the new enterprise geodatabase (or new folders) using your rules; before/after report | Writes repathed copies |
| `validate` | Finds broken sources and anything still pointing at the old servers | No (read only) |
| `publish` | Builds sharing drafts, analyzes and stages, then uploads map image / feature services | Publishes to your portal |
| `verify` | Checks each published service answers and its portal item exists | No (read only) |

A runner chains the steps, keeps per-item status so a batch can be stopped
and resumed, and writes a status report (CSV, JSON and an HTML page with a
constellation-style status graph).

Source documents and the template project are never modified. Every step
works on copies under the work folder.

---

## Requirements

* ArcGIS Pro 3.x (Standard or Advanced for publishing), signed in to your
  ArcGIS Enterprise portal, with the Python environment that ships with it
  (Python 3.9 or later).
* An enterprise geodatabase `.sde` connection file for the new database.
* For referenced map image services: the new database registered as a data
  store with the federated ArcGIS Server.
* PyYAML for YAML configs (or use the JSON config, which needs nothing extra).

## Setup

1. Clone the repository onto the machine with ArcGIS Pro.
2. Check that Pro's Python has PyYAML:

   ```bat
   "C:\Program Files\ArcGIS\Pro\bin\Python\scripts\propy.bat" -c "import yaml; print('ok')"
   ```

   If that fails, clone the default environment in Pro (Package Manager) and
   add `pyyaml`, or copy `config/config.example.json` instead of the YAML.
3. Create the blank template project once: in ArcGIS Pro, create a new
   project from the **Catalog** template (no maps) and save it, for example
   `D:\migration_work\template\Blank.aprx`. Any maps or layouts it does have
   are removed from each converted project.
4. Copy `config/config.example.yaml` to `config/config.yaml` and edit it.
   `config.yaml` is in `.gitignore`, so server names stay out of the repo.

To keep typing short, the examples below use `propy` for
`"C:\Program Files\ArcGIS\Pro\bin\Python\scripts\propy.bat"`.

## Signing in

No password ever goes in the config. Either:

* sign in to your portal in ArcGIS Pro (or use Windows / IWA sign-in) and
  make it the active portal, then run the scripts; or
* set these for the session, and set `publish.portal_url`:

  ```bat
  set ARCGIS_PORTAL_USER=your_user
  set ARCGIS_PORTAL_PASSWORD=...
  ```

Database credentials live in your `.sde` connection files, which are
ignored by git.

## Recommended order of operations

```bat
:: 1. See what you have. Read inventory\sources_summary.csv and
::    inventory\suggested_rules.yaml, then write repath.rules in the config.
propy run_migration.py -c config\config.yaml --steps inventory

:: 2. Convert MXD/MAPX to APRX (dry run first lists the planned outputs).
propy run_migration.py -c config\config.yaml --steps convert --dry-run
propy run_migration.py -c config\config.yaml --steps convert

:: 3. Test the rules in memory, read reports\repath_dry_run.csv, adjust, repeat.
propy run_migration.py -c config\config.yaml --steps repath --dry-run

:: 4. Repath for real, then validate.
propy run_migration.py -c config\config.yaml --steps repath,validate

:: 5. Analyze and stage every service without publishing; read
::    reports\publish_dry_run.csv for analyzer errors and warnings.
propy run_migration.py -c config\config.yaml --steps publish --dry-run

:: 6. Publish and verify.
propy run_migration.py -c config\config.yaml --steps publish,verify
```

Or run everything in one go once the rules are right:

```bat
propy run_migration.py -c config\config.yaml
```

### Options

| Option | Meaning |
|---|---|
| `--steps a,b` | Steps to run. They always run in the standard order. |
| `--dry-run` | Plan and analyze only: nothing is saved or published. |
| `--force` | Redo items that finished in an earlier run. |
| `--only GLOB` | Only items whose id matches, e.g. `--only "Pipeline/*"` or a service name. Repeatable. |
| `--continue-on-error` | Keep going to the next step if a step crashes outright. |
| `--report-only` | Rewrite the status report from the saved state. |
| `-v` | Debug output on the console (the log file always has it). |

Exit code: 0 when nothing failed, 1 when an item or step failed, 2 for a
config error.

## Outputs

Everything goes under `project.work_folder`:

```
migration_work/
  inventory/   documents.csv, layers.csv, sources_summary.csv, suggested_rules.yaml
  converted/   .aprx per source document, same folder structure
  repathed/    repathed copies of the converted projects
  publish/     .sddraft and .sd files
  reports/     convert.csv, repath.csv (before/after per data source),
               validation.csv, publish.csv, verify.csv,
               status.csv, status.json, status.html
  state/       run_state.json (what finished, for resuming)
  logs/        run_<timestamp>.log
```

Open `reports/status.html` in a browser for the overview. While a run is
going it is rewritten after each step and reloads itself every 30 seconds.

## How repath rules work

Each layer's data source (each side of a join counts on its own) is checked
against `repath.rules` in order; the first matching rule wins.

**Match** on any combination of:

* `workspace_factory`: `SDE`, `File Geodatabase`, `Shape File`, ...
* `connection_info`: e.g. `{server: OLDSQL01, database: GISPROD}`
* `path_prefix`: a folder or `.gdb` the source lies in (UNC paths fine)
* `dataset_regex`: a regex on the dataset name

**Then do one of:**

* `target_workspace: D:/connections/NEW.sde` — the dataset is looked up in
  the new workspace (including inside feature datasets) and the layer gets
  the exact connection arcpy builds for it. Name changes:
  * `dataset_owner: {from: GISPROD.GISADMIN, to: gisprod.gis}` swaps the
    database/owner qualifier;
  * `dataset_prefix: "gisprod.gis."` adds one to unqualified names (file
    geodatabase and shapefile sources);
  * if the full name is not found, a unique match on the bare name is
    accepted (`match_unqualified_names`), and the report says so.
* `replace_path_prefix: {from: ..., to: ...}` — the data only moved folders.
* `set_connection_info: {server: ..., instance: ...}` — same database and
  schema, renamed server or database.

`repath.dataset_renames` handles tables that were renamed, and
`repath.sql_replacements` rewrites text in query layer SQL.

Every change goes through `updateConnectionProperties(old, new,
auto_update_joins_and_relates=True, validate=True)`, so arcpy refuses a new
source that does not open. Results in `reports/repath.csv`:

| Result | Meaning |
|---|---|
| `updated` | Changed and draws |
| `already_ok` | Already pointed at the target (a re-run) |
| `unmatched` | No rule matched (warning; error with `fail_on_unmatched: true`) |
| `rejected` | arcpy refused the new source |
| `broken` | Changed but does not draw |
| `error` | Target dataset not found, ambiguous, or an arcpy error |
| `not_applicable` | Web, basemap or group layer |

A project with any `rejected`, `broken` or `error` layer is still saved (so
you can fix it in Pro) but is marked failed, and `publish` skips projects
that did not validate clean (`publish.skip_invalid_projects`).

## Publishing

Service types (`publish.default_service_type` or per service):

* `MAP_IMAGE` — map image layer on the federated server, referencing
  registered data (`copy_data_to_server: false`).
* `MAP_IMAGE_WITH_FEATURE` — the same with feature access enabled
  (`feature_capabilities`, e.g. `Query` or `Query,Create,Update,Delete`).
* `HOSTED_FEATURE` — hosted feature layer; the data is copied.

With `auto_services: true` and no `services` list, every map of every valid
project becomes a service named after the project (plus the map name when a
project has several maps). An explicit `services` list publishes only those.

`overwrite_existing: false` (the default) makes publishing fail rather than
replace a service with the same name.

## What is tested, and what is not

* **Tested here:** every module compiles under Python 3.11 (the version in
  current ArcGIS Pro releases) and passes `pyflakes`. The unit tests cover
  config loading, rule matching, dataset naming, join handling, output
  naming, service planning, the `.sddraft` feature-access edit, resume
  state and reports. An end-to-end test runs all six steps against a fake
  `arcpy` (`tests/fake_arcpy.py`) to check the flow, resuming and reports.
* **Not tested:** none of this has been run against real ArcGIS Pro, a real
  geodatabase or a real portal yet. The arcpy calls follow Esri's documented
  API for Pro 3.x, but behaviour can differ by version and data. Start with
  `--dry-run` and a small `--only` subset, and open the converted and
  repathed projects in Pro to check them before publishing for real.

Run the tests (no ArcGIS Pro needed):

```bat
python -m pip install pytest pyyaml
python -m pytest -q
```

## Known limits

* Map conversion uses Esri's `importDocument`. What Pro cannot import (or
  imports differently, such as some labeling and symbology) is as Esri
  documents it; check converted maps by eye.
* Data types ArcGIS Pro does not support (for example geometric networks
  and coverages) stay broken after import; the inventory lists them.
* Query layers: the workspace is swapped, and SQL text changes only through
  `sql_replacements`. Review those layers.
* Relates are updated by arcpy along with their layer when they share the
  updated source; relates to other sources may need a manual fix.
* The target `.sde` file decides the version/branch and authentication of
  the new connections. With database authentication, save the password in
  that `.sde` file (it stays out of git).
* Only layers and standalone tables are repathed. Layout elements and
  layer files on disk are not.
* Layouts are converted but not published (only maps become services).
* Close the projects in ArcGIS Pro while the scripts run, or they may be
  locked.

## Putting it on GitHub

1. Put your name in `LICENSE` (replace `[YOUR NAME]`).
2. Create an empty repository on GitHub (no README, so the first push is
   clean).
3. From this folder:

   ```bat
   git init -b main
   git add .
   git commit -m "ArcGIS Enterprise migration toolkit"
   git remote add origin https://github.com/<your-account>/arcgis-enterprise-migration.git
   git push -u origin main
   ```

Before each commit, check that no real config, `.sde` file or output
folder is staged (`git status`); `.gitignore` already excludes them.

## Layout

```
run_migration.py          entry point
migration/
  runner.py               CLI and orchestration
  config.py               config loading, defaults, validation
  inventory.py            step 1
  convert.py              step 2
  repath.py               step 3
  validate.py             step 4
  publish.py              step 5
  verify.py               step 6
  rules.py                repath rule matching (pure Python)
  services.py             service naming, .sddraft edit (pure Python)
  discovery.py            finding documents, output names (pure Python)
  arcpy_helpers.py        shared arcpy wrappers
  portal.py               sign-in and REST checks
  state.py                resumable status, CSV helpers
  report.py               status.json / .csv / .html
  log.py                  logging
config/                   example configs (YAML and JSON)
tests/                    unit and end-to-end tests
```

## License

MIT. See `LICENSE`.
