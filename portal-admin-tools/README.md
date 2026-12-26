# Portal admin tools for ArcGIS Enterprise

Read-only Python tools that export what a Portal for ArcGIS administrator
usually needs in a spreadsheet: users, groups, group membership, roles,
licenses, content and inactive accounts. Each tool runs on its own, and
`run_all_reports.py` runs them all into one workbook.

> **Status:** tested against a stand-in portal (canned REST answers, also over
> real HTTP), **not yet against a real portal**. Run it once on a test or small
> portal first and look over the output.

**Read-only.** Nothing in the portal is created, changed or deleted. The
client only calls a fixed list of read endpoints (`portal_tools/client.py`,
`READ_ENDPOINTS`) and refuses anything else before a request is sent.

## The tools

| Script | Sheets / CSV files | One row per |
|---|---|---|
| `export_users.py` | Users | user: role, user type, sign-in type, created, last sign-in, days since, storage, groups owned / managed / member of |
| `export_groups.py` | Groups, Group members | group: owner, sharing, members, managers, item count, shared update, linked enterprise (SAML/AD) group. Group members: one row per group and member, with Owner / Manager / Member |
| `export_group_membership.py` | Membership matrix | user, with one column per group (Owner / Manager / Member) |
| `export_roles.py` | Roles, Role privileges | role (built-in and custom) with user counts; one row per privilege of each custom role |
| `export_licenses.py` | User types, Add-on licenses, License assignments | user type in use vs. licensed; add-on license (ArcGIS Pro, extensions) purchased vs. assigned; who has which add-on |
| `export_content.py` | Items, Content by owner, Content by type | item: owner, folder, sharing, size, views, dates, URL, item page link |
| `export_inactive_users.py` | Inactive 90+ days | user who never signed in, or not for 90 days (good for reclaiming licenses) |
| `export_portal_summary.py` | Portal, Users by role, Users by user type, Federated servers | portal facts and counts |
| `run_all_reports.py` | all of the above in one workbook | |

Every run writes one CSV per table and one `.xlsx` with a sheet per table,
into `portal_reports\` with a time stamp in the name, for example
`portal_users_20261225_0930_users.csv` and `portal_users_20261225_0930.xlsx`.
If something could not be read (no permission, an older release), the run
still finishes and adds a **Notes** sheet saying what was skipped.

A companion script, `map-services-export/export_map_services.py`, exports the
map services on your ArcGIS Server site; it is a separate tool.

## Quick start (ArcGIS Pro's Python)

1. Sign in to your portal in ArcGIS Pro, as an administrator, and make it the
   active portal.
2. Run from a Command Prompt:

```bat
cd C:\GIS\portal-admin-tools
"C:\Program Files\ArcGIS\Pro\bin\Python\scripts\propy.bat" run_all_reports.py
```

Or one tool at a time:

```bat
propy.bat export_users.py
propy.bat export_groups.py --out-dir C:\GIS\reports
propy.bat export_inactive_users.py --days 180
propy.bat export_content.py --owners jsmith gisadmin --item-sharing
propy.bat run_all_reports.py --reports users groups licenses
```

Every tool has `--help`.

## Signing in

No tool stores a password. Pick one with `--auth`:

| `--auth` | How | Needs |
|---|---|---|
| `pro` | The portal ArcGIS Pro is signed in to (its active portal). Works with SAML / Windows sign-in through Pro. | ArcGIS Pro's Python |
| `builtin` | A built-in portal account: `--user` (or `ARCGIS_PORTAL_USER`), password from `ARCGIS_PORTAL_PASSWORD` or a prompt | Python standard library only |
| `profile` | A profile saved with the ArcGIS API for Python (password kept in Windows Credential Manager) | `arcgis` package |
| `iwa` | Windows sign-in (Integrated Windows Authentication) | `arcgis` package |
| `auto` (default) | `profile` if `--profile` is given, `builtin` if a user name is given, otherwise `pro` | |

Examples:

```bat
:: built-in account, asks for the password
propy.bat run_all_reports.py --portal https://gis.example.com/portal --user portaladmin

:: built-in account, password for this Command Prompt only (not saved)
set ARCGIS_PORTAL_PASSWORD=...
propy.bat run_all_reports.py --portal https://gis.example.com/portal --user portaladmin

:: saved profile: create it once in Python, then use it
::   from arcgis.gis import GIS
::   GIS("https://gis.example.com/portal", "portaladmin", profile="prod_admin")
propy.bat run_all_reports.py --auth profile --profile prod_admin

:: Windows sign-in
propy.bat run_all_reports.py --auth iwa --portal https://gis.example.com/portal
```

If the account is not an administrator, the tools warn and carry on, but
reports only show what that account can see (no e-mail addresses, last
sign-ins, or other people's private content).

**Certificates.** If your portal uses a certificate from an internal
certificate authority, pass `--ca-bundle C:\certs\corp-ca.pem`.
`--no-verify-ssl` turns checking off entirely; use it only on a test machine.

## Options and defaults

| Option | Default | |
|---|---|---|
| `--out-dir` | `portal_reports` | output folder |
| `--prefix` | `portal_<report>_<date>_<time>` | file name prefix |
| `--format` | `both` | `csv`, `excel` or `both` |
| `--workers` | 4 | requests sent at once |
| `--timeout` | 60 | seconds per request; failed requests are retried twice |
| `--page-size` | 100 | results per page (the portal's maximum is 100) |
| `--config` | | JSON file with any option (see `config.example.json`). Passwords and tokens are refused there. |
| `-v` / `-q` | | log every request / only warnings |

Report options:

| Option | Tool | Default | |
|---|---|---|---|
| `--item-counts` | users | off | adds each user's item count (one search per user) |
| `--no-groups` | users, inactive | off | skips group memberships (saves one request per group) |
| `--no-group-item-counts` | groups | off | skips the item count per group |
| `--members-only` | membership | off | leaves out users in no group |
| `--owners a b` | content | every user | only these users' content |
| `--item-sharing` | content | off | lists the groups each shared item is shared with (one request per shared item) |
| `--days N` | inactive, summary | 90 | "inactive" means no sign-in for N days |
| `--include-disabled` | inactive | off | disabled accounts are left out unless this is set |

## What the columns mean

- **Times** are UTC, as `YYYY-MM-DD HH:MM`. A blank `last_login_utc` with
  `never_logged_in = Yes` means the account has never signed in.
- **role** is the role's name (Administrator, Publisher, User, Viewer, Data
  Editor, or your custom role); `role_id` is the id the portal uses.
- **user_type** comes from the portal's own list of user types where it
  provides one (Creator, Viewer, Mobile Worker, GIS Professional...).
- **login_type**: Built-in (portal account) or Enterprise (SAML, Active
  Directory or LDAP); `idp_username` is the identity provider's name for them.
- **Group managers** are the owner plus the group's managers (the REST API
  calls them admins). `shared_update` is Yes for shared update groups.
- **access** on items: Owner only, Groups, Organization, Everyone (public).
- **User types / maximum** comes from the portal's license
  (`portaladmin/license`). That answer differs between releases, so if
  `maximum` is blank, the tool could not find the number; `assigned_*` is
  still exact.
- **Add-on licenses** are the per-user licenses managed in the portal's
  Licenses page (ArcGIS Pro and its extensions, and similar apps).
- Text that Excel would run as a formula (starting `=`, `+`, `-`, `@`) is
  written with a leading `'`.

## Known limits

- The portal's search returns at most 10,000 results, which limits the group
  list on very large portals (the Notes sheet says so if it happens). Users and
  content are listed without that limit.
- Item counts in the users and inactive reports come from the search index,
  which can lag a few minutes behind.
- Privileges are listed for custom roles only; built-in roles have fixed
  privileges the portal does not list.
- `--auth profile`, `iwa` (and `pro` when arcpy is missing) send requests
  through the ArcGIS API for Python's connection object (`gis._con`), an
  internal but long-standing part of that API.
- Written for ArcGIS Enterprise 10.8 and later. Most reports should also work
  on ArcGIS Online (`--portal https://yourorg.maps.arcgis.com`), but that has
  not been tested either.

## Files

```
portal-admin-tools/
  export_*.py, run_all_reports.py   the tools (thin launchers)
  portal_tools/
    client.py    read-only REST client (allow-list of endpoints, retries, paging)
    auth.py      sign-in (pro, builtin, profile, iwa)
    data.py      reads users, groups, roles... once and shares them between reports
    reports.py   the reports
    output.py    CSV and Excel output
    cli.py       command line options
  tests/         stand-in portal and tests
  config.example.json, requirements.txt
```

## Running the tests

```bat
python -m pip install pytest openpyxl
python -m pytest -q tests
```

The tests run every report against `tests/fake_portal.py`, a stand-in portal
with seven users, three groups (two with the same title), a custom role, an
ArcGIS Pro license and items in folders. One test runs `run_all_reports`
end to end over HTTP with a built-in sign-in and checks that every request is
a POST to a read endpoint, with the token in the body, not the URL.
