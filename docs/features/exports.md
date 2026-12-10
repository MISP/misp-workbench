# Exports

Exports turn an OpenSearch query into a downloadable file. You supply a Lucene
query against the attributes or events index plus a target format; the export
runs asynchronously in a Celery task, transforms the matching documents, and
stores the artifact in local/Garage (S3) storage. The exports list tracks each
job's state and lets you download the produced file.

Exports can also be **scheduled** to re-run regularly. A scheduled export
re-runs in place — each run overwrites its own file — so a downstream consumer
can always fetch the same URL for the latest results.

## Concepts

| Term | Description |
|---|---|
| **Query** | Lucene query run against the selected index |
| **Detection profile** | Optional: a [detection profile](detection-profiles.md) decides what the export holds (indicators or attributes), and the query only narrows it. NDJSON, plain text, Wazuh CDB and the [detection engine formats](detection-formats.md) only |
| **Index target** | Which index to export: `attributes`, `events` or `indicators` ([consolidated](indicators.md): one record per type and value; `ndjson`, `text`, `cdb`, `suricata`, `zeek` and `rpz` only) |
| **Format** | `json`, `misp` (MISP JSON), `csv`, `stix` (STIX 2.1), `ndjson`, `text`, `cdb` (Wazuh CDB list), `suricata` (Suricata rules), `zeek` (Zeek Intel) or `rpz` (DNS RPZ zone) |
| **Format options** | `suricata` and `rpz` only: the rules' action and the zone's answer (see [Detection engine formats](detection-formats.md)) |
| **Incremental** | `ndjson` attribute and indicator exports only: every run also stores a delta of what changed since the previous run (see [Incremental feeds](#incremental-feeds)) |
| **Status** | `queued`, `running`, `completed`, or `failed` |
| **Schedule** | Optional recurring cadence (crontab). When set, the export re-runs automatically and overwrites its previous file |
| **Schedule enabled** | Whether the schedule is active (`enabled`) or paused |

## Formats

| Format | Output | Notes |
|---|---|---|
| `json` | Raw OpenSearch `_source` documents | Passthrough dump |
| `csv` | Flattened rows of the most useful fields | Tags joined with `|` |
| `misp` | A single [MISP-schema](https://github.com/MISP/misp-rfc) event | All matches are merged into one event named after the export |
| `stix` | A STIX 2.1 bundle | Attributes are grouped into events and converted via the [misp-stix](https://github.com/MISP/misp-stix) library |
| `ndjson` | One `_source` document per line | Streamed; no record cap. Can be [incremental](#incremental-feeds) |
| `text` | One value per line | Attributes and indicators. Streamed; no record cap. Each value once, however many attributes or types share it. Multi-line values are skipped |
| `cdb` | A [Wazuh CDB list](https://documentation.wazuh.com/current/user-manual/ruleset/cdb-list.html), `value:type` per line | Attributes and indicators. Streamed; no record cap. Each value once; a value with several types lists them all (`203.0.113.5:ip-dst,ip-src`; values over 256 characters list the first one found). Keys containing `:` are quoted |
| `suricata` | [Suricata](https://suricata.io) rules | Attributes and indicators. Streamed; no record cap. IP, DNS, TLS SNI, HTTP and JA3 rules with stable SIDs; see [Detection engine formats](detection-formats.md) |
| `zeek` | A [Zeek Intel](https://docs.zeek.org/en/master/frameworks/intel.html) file | Attributes and indicators. Streamed; no record cap. Addresses, networks, domains, URLs, hashes, file names, e-mail addresses |
| `rpz` | A DNS Response Policy Zone | Attributes and indicators. Streamed; no record cap. Domain, hostname and `rpz-ip` triggers, answered NXDOMAIN, NODATA, dropped or sent to a walled garden |

`ndjson`, `text`, `cdb`, `suricata`, `zeek` and `rpz` are streamed out of OpenSearch straight into storage, so they have no record cap and use constant memory however much matches. The other formats are built in memory and capped at 100,000 records.

!!! tip "Splunk lookups"
    The `csv` export has a header row and one indicator per row, so it can be
    used directly as a Splunk lookup table file.

!!! note "MISP format"
    The `misp` format collects every matching attribute into a **single MISP
    event** (named after the export), even when the attributes come from
    different misp-workbench events. It requires a **distribution** level and
    keeps correlation enabled. The `uuid` and `id` fields are stripped from the
    event and its attributes, so importing the file always creates fresh
    records rather than colliding with existing ones. `first_seen`/`last_seen`
    are emitted as microsecond ISO-8601 strings
    (e.g. `2026-06-19T00:00:00.000000+00:00`), and any field with a `null`
    value is omitted to keep the output compact.

!!! note "STIX limits"
    STIX 2.1 conversion is CPU-intensive, so STIX exports are capped at
    **10,000 records** — narrow the query (or use JSON/CSV) for larger result
    sets. All export jobs also have a server-side time limit; a job that exceeds
    it is marked `failed` rather than left running.

## Creating an _Export_

1. Go to ***Share*** → ***Exports*** and click the ***+ New Export*** button.
2. Give the export a name, pick the search index and format, and enter the
   Lucene query. New exports default to **Indicators** in NDJSON: each value
   once, with its [consolidated context](indicators.md), which is what
   security controls usually want. Switch to *Attributes* or *Events* for
   raw records. (Optional) Toggle ***Run on a schedule*** to make the export
   recurring — see [Scheduling](#scheduling) below.

    <img src="../../screenshots/exports/misp-workbench-1_exports_new-export.png#only-light" style="height: 500px;">
    <img src="../../screenshots/exports/misp-workbench-1_exports_new-export-dark.png#only-dark" style="height: 500px;">

3. Check the **Preview** under the form: how many records the query (and
   profile) select, and the first lines of the output in the chosen format:
   the Suricata rules, RPZ records, CDB lines, CSV or NDJSON rows the file
   will hold. It follows every change, so a wrong query or format option
   shows before anything is created; a query OpenSearch refuses shows its
   error there.

    <img src="../../screenshots/exports/misp-workbench-8_exports_preview.png#only-light" alt="The preview of a Suricata export, its rules in drop mode" style="max-width: 100%; height: auto;">
    <img src="../../screenshots/exports/misp-workbench-8_exports_preview-dark.png#only-dark" alt="The preview of a Suricata export, its rules in drop mode" style="max-width: 100%; height: auto;">

4. Click ***Create Export***. The job is queued and runs immediately; the list
   polls until it settles to `completed` or `failed`.
5. Once `completed`, click ***Download*** to fetch the file.

Use ***Run now*** on any row to re-run an export on demand — it re-executes the
stored query and overwrites the existing file in place.

Alternatively, from the ***explore*** view use the ***Save as export…*** option
in the Download menu — it opens the same form, preview included, pre-filled
with the current query.

<img src="../../screenshots/exports/misp-workbench-2_exports_save-as-export-menu.png#only-light" style="max-width: 100%; height: auto;">
<img src="../../screenshots/exports/misp-workbench-2_exports_save-as-export-menu-dark.png#only-dark" style="max-width: 100%; height: auto;">

<img src="../../screenshots/exports/misp-workbench-3_exports_save-as-export-modal.png#only-light" style="height: 500px;">
<img src="../../screenshots/exports/misp-workbench-3_exports_save-as-export-modal-dark.png#only-dark" style="height: 500px;">

### Previewing

The preview is what a run would write, by the same code, from the first
records (20 for the formats built in memory, about as many lines for the
streamed ones). Nothing is created or stored. It shows the warninglist
filtering a run applies, and a profile's indicators as the profile last
released them: a run of a [gated](detection-profiles.md) profile releases its
held changes first, so its file can differ by those. JSON, MISP and STIX are
shown indented; the file itself may be compact.

The API is `POST /exports/preview`, with the body of a new export (no name or
schedule needed). It answers `matching` (how many records the query selects),
`unit`, `sample` (the beginning of the output), `truncated`, `capped_at` (the
record cap, when a format built in memory exceeds it) and `error` (a query
OpenSearch refuses, a missing profile). Parameters a new export would be
refused for get a `422`.

## Editing an _Export_

***Edit*** on a row opens the same form, preview included, on that export.
Saving keeps its id, its download and feed URLs and its tokens:

- a rename keeps the stored file;
- changing what it holds (query, profile, index, format, format options,
  distribution, incremental) discards the file and runs the export again. An
  incremental export's deltas go too, and feed consumers are told to start
  over from the full feed. While a run is in progress, only renaming is
  possible.

The schedule is changed with ***Edit schedule***. The API is
`PATCH /exports/{id}` with only the fields that change.

Creating, editing, rescheduling and deleting an export are audited
(`export.created`, `export.updated` with each changed field's old and new
value, `export.schedule_updated`, `export.deleted`).

## Scheduling

When ***Run on a schedule*** is enabled, the export is registered with the
periodic scheduler (redbeat) and re-runs on the chosen cadence. Each run reuses
the same storage location, so the **previous file is overwritten** and no extra
rows accumulate.

The schedule widget offers presets plus a custom option:

| Frequency | Runs |
|---|---|
| **Hourly** | Every hour at the chosen minute |
| **Daily** | Every day at the chosen time |
| **Weekly** | Every week on the chosen day and time |
| **Monthly** | Every month on the chosen day-of-month and time |
| **Custom** | A raw crontab expression (minute / hour / day-of-month / month / day-of-week) for full control |

Times are interpreted in the server timezone (UTC).

From the exports list you can manage a schedule at any time:

- **Pause / Resume** — temporarily stop a schedule without losing it.
- **Edit schedule** — change the cadence (or add one to an existing export).
- **Unschedule** — remove the schedule entirely; the export remains as a
  one-off and its last file is kept.

The list shows a summary of each schedule (e.g. `Daily · 02:00`), whether it is
paused, and when it last ran.

<img src="../../screenshots/exports/misp-workbench-4_exports_list.png#only-light" style="max-width: 100%; height: auto;">
<img src="../../screenshots/exports/misp-workbench-4_exports_list-dark.png#only-dark" style="max-width: 100%; height: auto;">

The ***Edit schedule*** action opens a dialog where you can change the cadence
(or add a schedule to a previously one-off export):

<img src="../../screenshots/exports/misp-workbench-5_exports_edit-schedule.png#only-light" style="height: 400px;">
<img src="../../screenshots/exports/misp-workbench-5_exports_edit-schedule-dark.png#only-dark" style="height: 400px;">

## Creating an _Export_ using the API

```json
POST /exports/
{
  "name": "Network IOCs — daily",
  "query": "type:ip-dst AND to_ids:true",
  "index_target": "attributes",
  "format": "json",
  "schedule": {
    "type": "crontab",
    "minute": "0",
    "hour": "2",
    "day_of_week": "*",
    "day_of_month": "*",
    "month_of_year": "*"
  },
  "schedule_enabled": true
}
```

`schedule` is optional — omit it (or send `null`) for a one-off export. For an
interval-based schedule instead of a crontab, use `{"type": "interval", "every": 3600}`.

Required scopes: `exports:create`

## Downloading an _Export_

```
GET /exports/{export_id}/download
```

Streams the stored artifact. Only `completed` exports can be downloaded;
otherwise the endpoint returns `409 Conflict`.

The response carries an `ETag` (the artifact's SHA-256) and `Last-Modified`
(the run that produced it). Send them back as `If-None-Match` /
`If-Modified-Since` to get a `304 Not Modified` when nothing changed. A
re-run that produces identical bytes keeps the same ETag.

Required scopes: `exports:read`

## Incremental feeds

A scheduled export is how to hand a curated indicator set to many SIEMs,
sensors or scripts. OpenSearch is queried once per run, and every consumer
downloads the stored file, so polling load on OpenSearch doesn't grow with the
number of consumers.

A [detection profile](detection-profiles.md)'s incremental feed works
differently: its deltas say which indicators joined the profile, changed, or
left it, and why. That holds whatever made them leave, including score decay,
age, or edits to the profile. See
[membership deltas](detection-profiles.md#membership-deltas-telling-consumers-what-left).

With **Incremental feed** enabled (`"incremental": true`; `ndjson` attribute
exports only), each run also stores a **delta**. It contains every matching
attribute written since the previous run, with soft-deleted ones included as
tombstones (`"deleted": true`). Consumers then download the full file once and
only the changes after that:

```
GET /exports/{export_id}/feed              # full feed
GET /exports/{export_id}/feed?since=CURSOR # changes since CURSOR
```

1. Fetch the full feed and keep its `X-Feed-Cursor` response header.
2. Poll with `?since=<cursor>`:
    - `200` (`X-Feed-Type: delta`): apply the records, upserting by `uuid` and removing those with `"deleted": true`. Then keep the new `X-Feed-Cursor`.
    - `304 Not Modified`: nothing new since the cursor.
    - `410 Gone`: the cursor is older than the oldest delta kept. Fetch the full feed again (step 1).

```bash
curl -s -D h.txt -H "Authorization: $API_KEY" "$API/exports/42/feed" > feed.ndjson
CURSOR=$(grep -i '^x-feed-cursor' h.txt | cut -d' ' -f2 | tr -d '\r')

curl -s -D h.txt -H "Authorization: $API_KEY" "$API/exports/42/feed?since=$CURSOR" > changes.ndjson
```

A record can appear in two consecutive deltas when it was written during a run.
Applying deltas is an upsert, so that is harmless.

Each export keeps the newest **96** deltas by default (runtime setting
`exports.delta_retention`). With an hourly schedule, a consumer can therefore
be offline for four days and still catch up from deltas.

!!! warning "What deltas can't see"
    Deltas track attribute writes. Hard deletes (force-deleting an event,
    retention purges) remove documents outright. Re-download the full feed
    periodically to resynchronise. Soft-deleting an event marks its
    attributes deleted too, so deltas report those. The [streaming exports](api/streaming-exports.md#incremental-pulls)
    API has the same caveat.

To create one, pick the **NDJSON** format, switch on **Incremental feed** and
give it a schedule:

<img src="../../screenshots/exports/misp-workbench-6_exports_new-incremental-feed.png#only-light" alt="New incremental NDJSON feed" style="height: 600px;">
<img src="../../screenshots/exports/misp-workbench-6_exports_new-incremental-feed-dark.png#only-dark" alt="New incremental NDJSON feed" style="height: 600px;">

The **Exports** list shows a copy button with the feed URL for incremental
exports that have run at least once:

<img src="../../screenshots/exports/misp-workbench-7_exports_incremental-feed-list.png#only-light" alt="Exports list with an incremental feed and its feed URL" style="max-width: 100%; height: auto;">
<img src="../../screenshots/exports/misp-workbench-7_exports_incremental-feed-list-dark.png#only-dark" alt="Exports list with an incremental feed and its feed URL" style="max-width: 100%; height: auto;">

## Security tools: fetching with a token

Some SIEMs, proxies and IDS feeds can only fetch a URL: they can't send an
`Authorization` header. Give them a **token** for one export, as firewalls
get one for an [external dynamic list](edl.md#tokens), and they fetch it with
a plain `GET`:

```
GET /export/{token}
GET /export/{token}?since=CURSOR   # incremental exports
```

Create tokens with **Tokens** on the export's row, or through the API:

```json
POST /exports/{export_id}/tokens
{
  "name": "siem-01",
  "allowed_ips": ["192.0.2.10", "198.51.100.0/24"],
  "expires_at": "2027-06-30T23:59:59Z"
}
```

The response's `path` (`/export/exp_...`), appended to the API's base URL, is
what the tool fetches. A token:

- fetches its export only, read-only: no other endpoint accepts it, and it is
  no API key;
- is shown once, when it is created. Only its SHA-256 is kept;
- can expire, and can be limited to addresses or networks. Behind a reverse
  proxy, the address is the one uvicorn sees, which honours `X-Forwarded-For`
  only from `API_PROXY_IP`;
- is revoked at once (`DELETE /exports/{export_id}/tokens/{token_id}`), and
  goes with its export when the export is deleted;
- reads with its export's owner's rights: it stops working while the owner's
  account is disabled or their role lacks `exports:read`, and works again once
  they regain it;
- is audited on every use (`export.fetched`, and `export.fetch_refused` when
  it is revoked, expired, used from elsewhere or its owner lost access). The
  tokens list shows each token's last use, address and count.

What it gets is what `/download` serves (or, for an
[incremental feed](#incremental-feeds), what `/feed` serves, `?since=` and
`X-Feed-Cursor` included), from storage with the same `ETag`. While a re-run
replaces the file, the previous one is still served.

```bash
curl -s "$API/export/exp_..." > iocs.txt
```

| Status | Meaning |
|---|---|
| `200` | The export's file, or its changes since the cursor |
| `304` | Unchanged since the `ETag` (or cursor) sent |
| `403` | The token can't be used from this address |
| `404` | No such token, or it was revoked or has expired, or the export was deleted, or its owner can no longer read it |
| `409` | `since` sent for an export that isn't incremental |
| `410` | `since` is older than the oldest delta kept: fetch without it |
| `503` | The export hasn't produced a file yet (`Retry-After: 60`) |

Give each tool its own token, so one can be revoked without the others.
Tokens are kept out of the API's access log, but a proxy in front of it logs
URLs too: keep its logs as safe as the exports, or have it redact `/export/`.

Required scopes to manage tokens: `exports:read` and `exports:create`, since a
token reads the export.

## Managing a schedule

```json
PATCH /exports/{export_id}/schedule
{
  "schedule_enabled": false
}
```

- Send `schedule_enabled` to pause (`false`) or resume (`true`).
- Send a new `schedule` object to change the cadence.
- Send `"schedule": null` to remove the schedule (unschedule).

Required scopes: `exports:create`

## API reference

| Method | Path | Description | Scopes |
|---|---|---|---|
| `GET` | `/exports/` | List all exports (paginated) | `exports:read` |
| `POST` | `/exports/` | Create an export (runs immediately) | `exports:create` |
| `POST` | `/exports/preview` | What an export would hold, without creating it | `exports:create` |
| `PATCH` | `/exports/{id}` | Rename an export or change what it holds (re-runs it) | `exports:create` |
| `POST` | `/exports/{id}/run` | Re-run an export in place (overwrites its file) | `exports:create` |
| `GET` | `/exports/{id}` | Get an export | `exports:read` |
| `PATCH` | `/exports/{id}/schedule` | Set, pause/resume, or clear the schedule | `exports:create` |
| `GET` | `/exports/{id}/download` | Download the stored artifact | `exports:read` |
| `GET` | `/exports/{id}/feed` | Full feed or, with `?since=`, the deltas after a cursor (incremental exports) | `exports:read` |
| `DELETE` | `/exports/{id}` | Delete the export (removes its schedule and file) | `exports:delete` |
| `GET` | `/exports/{id}/tokens` | List the export's URL tokens | `exports:read`, `exports:create` |
| `POST` | `/exports/{id}/tokens` | Create a URL token (its value is shown once) | `exports:read`, `exports:create` |
| `DELETE` | `/exports/{id}/tokens/{token_id}` | Revoke a URL token | `exports:read`, `exports:create` |
| `GET` | `/export/{token}` | The export, for security tools: the token is the credential | — |
