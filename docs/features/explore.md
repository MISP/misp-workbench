# Explore

The Explore view provides an interactive search interface over the OpenSearch indices. It lets you issue ad-hoc Lucene queries against events and attributes, filter results by time, and promote any search into a persistent [Hunt](hunts.md).


<img src="../../screenshots/explore/misp-workbench-1_explore.png#only-light">
<img src="../../screenshots/explore/misp-workbench-1_explore-dark.png#only-dark">

## Search bar

Queries are written in **Lucene query syntax** and executed simultaneously against the `misp-events`, `misp-attributes` and `misp-indicators` indices (and correlations), one tab each. Results from whichever index has hits appear first.

### Events by the attributes they hold

The **Events** tab lists the events whose own fields match the query **and**
the events that hold an attribute matching it, so searching a value such as
`185.220.101.42` lists every event it appears in. The attributes are searched
as the **Attributes** tab searches them (deleted ones only with **Include
deleted**), and the events' count and the timeline follow the same rule.

Each result says why it matched, under its title: **event fields**, and/or
**N matching attributes** with a few of their values. With the results sorted
by score, events with more matching attributes come first.

A broad query (`type:ip-dst`) can match attributes in a great many events:
only the 10,000 events with the most matching attributes are brought in, and
the tab says so when the list was cut. Narrow the query to see the rest.

Turn **Events by attributes** off (under the time range) to match events by
their own fields only, for example for `info:` or `threat_level:` queries.
With no search term, only the time range selects events, as before.

The **Indicators** tab shows [consolidated indicators](indicators.md): each type and value once, with its score, sources, TLP and events. It can be sorted by score, last seen, first seen or event count. Its fields are the indicator's: `score:>=60`, `source_keys:"feed:3"`, `tlp:"tlp:amber"`, `tags:"tlp:green"`. A [detection profile](detection-profiles.md#exploring-a-profile) opens here as a query.

Press **Enter** or click the search button to run the query.

### Example queries

| Query | What it finds |
|---|---|
| `info:banking` | Events whose title contains "banking" |
| `type.keyword:ip*` | Attributes whose type starts with `ip` |
| `expanded.ip2geo.country_iso_code:"RU"` | Attributes whose enriched geo data resolves to Russia |
| `@timestamp:[2026-01-01 TO *]` | Documents indexed from 2026 onwards |
| `"admin@example.com"` | Exact phrase match across all fields |
| `tags.name.keyword:"tlp:amber"` | Events or attributes tagged TLP:AMBER |
| `uuid:"094cecb9-..."` | Lookup by UUID |

Clicking on ***Lucene query syntax supported*** button opens a Lucene cheatsheet.

<img src="../../screenshots/explore/misp-workbench-2_explore_lucene_cheatsheet.png#only-light">
<img src="../../screenshots/explore/misp-workbench-2_explore_lucene_cheatsheet-dark.png#only-dark">


## Time range filter

The time range picker constrains results to a specific window. It appends a `@timestamp` range clause to your query automatically, and on the Indicators tab, which has no `@timestamp`, a `last_seen` one.

**Relative** mode offers quick presets (Last 15 minutes → Last 1 year) or a custom value + unit picker.

<img src="../../screenshots/explore/misp-workbench-3_explore_time-filter-relative.png#only-light" style="height: 400px;">
<img src="../../screenshots/explore/misp-workbench-3_explore_time-filter-relative-dark.png#only-dark" style="height: 400px;">

**Absolute** mode lets you pick exact from/to timestamps with a date-time picker.

<img src="../../screenshots/explore/misp-workbench-4_explore_time-filter-absolute.png#only-light" style="height: 400px;">
<img src="../../screenshots/explore/misp-workbench-4_explore_time-filter-absolute-dark.png#only-dark" style="height: 400px;">

To remove the time filter, choose **All time**, or click the × next to the
active range label.

Explore opens on the **Last 30 days**, unless the link that opened it says
otherwise:

| Query string | Time range |
|---|---|
| `range=all` | All time |
| `from=now-90d` (`to` defaults to `now`) | A relative range: `now-<n><unit>`, with the units `m`, `h`, `d`, `w`, `M`, `y` |
| `from=2026-01-01&to=2026-02-01` | An absolute range, from dates |

Links whose query is complete on its own open on **All time**, so the page
shows exactly what they select: a [detection profile](detection-profiles.md)'s
**Explore them** (a profile's query carries its own age rule, if it has one),
a hunt's **Open in Explore**, the quick switcher's **Find indicators** and an
attribute's JA4 pivot. Choosing a range afterwards narrows the results as
usual.

## Deleted results

**Include deleted** (under the time range) adds soft-deleted events and
attributes to the results, each marked *deleted*.

Deleting an event from its result card updates the results at once: the
event leaves the **Events** tab, its attributes the **Attributes** tab and
its correlations the **Correlations** tab, and the counts and timeline
follow. Each tab stays on the page it shows, or the last page left if the
event was the last thing on it. With **Include deleted** on, the event
stays, marked *deleted*. Indicators drop the event at the next indicator
sync.

## Search history

The sidebar panel tracks two lists:

| List | Storage | Max entries |
|---|---|---|
| **Recent** | Browser `localStorage` | 10 |
| **Saved** | User settings (`explore.saved_searches`) | Unlimited |

<img src="../../screenshots/explore/misp-workbench-5_explore_search-history.png#only-light" style="height: 400px;">
<img src="../../screenshots/explore/misp-workbench-5_explore_search-history-dark.png#only-dark" style="height: 400px;">

Recent searches are added automatically when you run a new query. You can promote a recent search to saved (persisted server-side) by clicking the :fontawesome-solid-floppy-disk: icon next to it.

You can re-run a search by clicking on it from the search history panel.

## Saving a search as a Hunt

Any query — including the active time range filter — can be turned into a Hunt directly from the search bar.

1. Type or select a query.
2. Click the :fontawesome-solid-floppy-disk: dropdown → **Save as Hunt**.
        <img src="../../screenshots/explore/misp-workbench-6_explore_save-search-as-hunt.png#only-light">
        <img src="../../screenshots/explore/misp-workbench-6_explore_save-search-as-hunt-dark.png#only-dark">
3. The current query (plus any `@timestamp` range clause) is pre-filled in the Hunt creation modal.
4. Give the hunt a name and confirm. The hunt is immediately available in the [Hunts](hunts.md) view.

This lets you graduate an ad-hoc investigation into a recurring, scheduled search with match-count tracking and notifications.


## Exporting results

Each result section (Events, Attributes) has a download button that exports **all matching documents** (not just the current page) as a JSON file.

<img src="../../screenshots/explore/misp-workbench-7_explore_save-search-results.png#only-light" style="height: 400px;">
<img src="../../screenshots/explore/misp-workbench-7_explore_save-search-results-dark.png#only-dark" style="height: 400px;">

The filename includes the entity type and a timestamp, e.g. `misp-workbench-attributes-2026-03-11T10-00-00.json`.

## API

The Explore view drives two search endpoints:

| Method | Path | Description | Scopes |
|---|---|---|---|
| `GET` | `/events/search` | Search the `misp-events` index | `events:read` |
| `GET` | `/attributes/search` | Search the `misp-attributes` index | `attributes:read` |

Both accept a `query` parameter (Lucene string) and standard `page` / `size` pagination.

`/events/search` and `/events/histogram` also accept `match_attributes`
(default `true`): `false` searches the events' own fields only. With it on,
the search response carries `attribute_match` (`enabled`, `events`, `capped`,
`cap`) and each result a `match` entry (`event_fields`, `attribute_count`,
`attribute_values`). The MCP `search_events` tool behaves the same way.
Hunts and the events export still search the events' own fields only.
