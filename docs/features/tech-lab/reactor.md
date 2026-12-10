# Reactor Scripts

Reactor scripts are user-defined Python functions that run in response to platform events — when an event is published, an attribute is created, a correlation appears, etc. They are the misp-workbench equivalent of "rules" or "automations": small bits of code that watch the data stream and react to it.

Each script declares one or more **triggers** (resource type + action, optionally filtered by tag, organisation, attribute type, or object template). When a matching event happens, the platform queues a run and executes the script's `handle(ctx, payload, trigger)` function inside an isolated sandbox worker.

!!! info "Where to find it"
    The **Tech lab** → **Reactor scripts** view in the UI lists your scripts, lets you create / edit / pause them, run them against sample payloads, and inspect run history with logs.

## Concepts

### Trigger

A trigger is a `(resource_type, action)` pair plus optional filters. A script fires once per matching event.

| `resource_type` | `action`s |
|---|---|
| `event` | `created`, `updated`, `deleted`, `published`, `unpublished` |
| `attribute` | `created`, `updated`, `deleted` |
| `object` | `created`, `updated`, `deleted` |
| `correlation` | `created` |
| `sighting` | `created` |
| `alert_webhook` | `received` |

Filters narrow down when the script fires. Filters are AND-ed within a single trigger; values within a filter list are OR-ed.

| Filter key | Applies to | Effect |
|---|---|---|
| `tags` | event, attribute | Fires only if the resource carries at least one of the listed tag names |
| `orgs` | event, attribute | Fires only if `orgc.name` matches one of the listed organisations |
| `types` | attribute | Restricts to specific attribute types (e.g. `ip-src`, `sha256`) |
| `templates` | object | Restricts to specific object template names (e.g. `file`, `url`) |
| `receivers` | alert_webhook | Restricts to specific [alert webhooks](../alert-webhooks.md), by id |
| `presets` | alert_webhook | Restricts to webhooks of specific senders: `splunk`, `elastic`, `graylog`, `wazuh`, `sentinel`, `generic` |
| `sighting_types` | alert_webhook | Restricts to the sighting types the mapping read: `positive`, `false-positive`, `expiration` |
| `only_known` | alert_webhook | `true`: fires only when at least one of the alert's values is known |

The singular forms (`tag`, `org`, `type`, `template`, `receiver`, `preset`, `sighting_type`) are also accepted for one-off matches.

#### Alert webhook triggers

`alert_webhook · received` fires once for each alert record an [alert webhook](../alert-webhooks.md) accepts: once for each record its mapping reads, so a Splunk request with several rows fires once per row. It fires whether or not the alert's values became sightings, so a script also hears of alerts that hit only values nobody reported.

- **After the response.** The runs are queued once the sender has had its answer: a slow or failing script never delays or fails the sender's request, and the response stays `{"records": n}`.
- **Rate.** At most 60 alerts a minute from one webhook reach scripts. Past that, the rest of the minute's are dropped and logged, so an alert storm can't flood the reactor queue. The webhook's own *At most (requests a minute)* limit still applies first.
- **Who hears.** Adding the trigger takes the `alert_receivers:read` scope. A script only hears of the alerts of webhooks its owner can read: their own organisation's, or every one for an admin. This is checked again for every alert, so a script stops hearing once its owner loses the scope or is disabled.

### Run

A run is one execution of a script for one matching event. Runs are persisted with their status (`queued`, `running`, `success`, `failed`, `timed_out`), timestamps, error message, write count, and a captured stdout/stderr log. The Reactor view's **Run history** panel shows them, with filter chips for *succeeded* / *failed* and a *Load more* button for older runs.

### Quotas and isolation

| Bound | Default | Where set |
|---|---|---|
| `timeout_seconds` | 60 | per script |
| `max_writes` | 10 | per script |

`max_writes` caps writes — `add_attribute`, `tag_event`, `tag_attribute`, and `enrich` (because enrichments hit external services) all count. Exceeding the quota raises `ReactorWriteQuotaExceeded`. Reads are not counted.

Scripts run on a dedicated `reactor_sandbox` Celery queue served by a separate worker container so a runaway script can't take down the API process. Each run gets a restricted `__builtins__` set and a wall-clock `time_limit`.

### Audit log

Every write done through `ctx` is recorded in the audit log under the script's owner identity, with the action namespaced as `reactor.write.<verb>` and metadata including the run id, script id, script name, and the affected resource UUIDs. This is how admins trace any side-effect back to a specific run.

## The `handle` function

Your script must define a `handle` function (or whatever you set as `entrypoint` on the script):

```python
def handle(ctx, payload, trigger):
    ...
```

| Parameter | Type | Description |
|---|---|---|
| `ctx` | `ReactorContext` | SDK for reads, writes, enrichment, and logging. Methods listed below. |
| `payload` | `dict` | The resource that fired the trigger. Shape depends on `trigger["resource_type"]` (see below). |
| `trigger` | `dict` | `{"resource_type": str, "action": str}` — identifies which configured trigger fired the run. |

### `payload` shapes

| `resource_type` | Top-level keys |
|---|---|
| `event` | full event document plus `event_uuid` |
| `attribute` | attribute document plus `attribute_uuid`, `object_uuid`, `event_uuid` |
| `object` | object document plus `object_uuid` and `event_uuid`; nested `Attribute[]` |
| `correlation` | `source_attribute_uuid`, `source_event_uuid`, `target_event_uuid`, `target_attribute_uuid`, `target_attribute_type`, `target_attribute_value` |
| `sighting` | `type`, `value`, `organisation`, `timestamp` |
| `alert_webhook` | `receiver`, `record`, `mapped`, `known`, `unknown`, `attributes`, `sightings`, `received_at`, `remote_addr` (see below) |

An `alert_webhook` payload describes one alert record:

| Key | |
|---|---|
| `receiver` | The webhook: `id`, `name`, `preset` |
| `record` | The alert record as the sender posted it: the part the mapping read from, with every field the sender included (rule, severity, host, …) |
| `mapped` | What the mapping read from it: `values`, `attribute_uuid` (for mappings naming an attribute), `type` (`positive`, `false-positive` or `expiration`), `source`, `timestamp` |
| `known` / `unknown` | Its values that some attribute holds, and the others, whatever *Only values an attribute holds* decided |
| `attributes` | The attributes holding the known values: `uuid`, `type`, `value`, `event_uuid`; at most 20 a value |
| `sightings` | The sightings this record created: `value`, `type`, `source`, `timestamp`, `attribute_uuid`, `event_uuid` |
| `received_at`, `remote_addr` | When the request came, and the address it came from |

`record` and `unknown` can hold internal host names and addresses that never become sightings. Only the script's owner sees them, through the run's log.

The Reactor editor's **Test sandbox** has a *Load sample* dropdown that pretty-prints a realistic payload for each resource type so you can iterate without waiting for a real event. For `alert_webhook` it has one sample for each webhook preset, read from the preset's example alert.

## `ctx` reference

### Properties

| Name | Returns | Description |
|---|---|---|
| `ctx.run_id` | `int` | ID of the current run row |
| `ctx.script_id` | `int` | ID of this reactor script |

### Reads

| Method | Returns |
|---|---|
| `ctx.get_event(event_uuid)` | `dict | None` — the event document, or `None` if not found |
| `ctx.get_attribute(attribute_uuid)` | `dict | None` |
| `ctx.get_object(object_uuid)` | `dict | None` |

### Writes

Each write counts against `max_writes`. Tags that don't yet exist are auto-created with sensible defaults (deterministic hex colour from the name, exportable, non-galaxy, visible).

| Method | Description |
|---|---|
| `ctx.add_attribute(event_uuid, type, value, category="External analysis", comment=None, to_ids=None)` | Create an attribute on an event. Returns the new attribute as a dict. |
| `ctx.tag_event(event_uuid, tag_name)` | Attach a tag to an event. |
| `ctx.tag_attribute(attribute_uuid, tag_name)` | Attach a tag to an attribute. |
| `ctx.tag_indicator(indicator, tag_name)` | Put a [local tag](../indicators.md#local-tags) on an indicator: the value itself, kept through rebuilds. `indicator` is its uuid, or a dict with `type` and `value` (an attribute, an alert's `attributes` entry). Needs the script owner's role to hold `indicators:tag`. |
| `ctx.untag_indicator(indicator, tag_name)` | Take a local tag off an indicator. Same rules as `tag_indicator`. |

### Enrichment

| Method | Description |
|---|---|
| `ctx.enrich(value, type, module, config=None)` | Run a [misp-module](https://github.com/MISP/misp-modules) on a single indicator. The module must be enabled in admin settings. Returns the module's raw response dict. **Counts against `max_writes`** because each call hits an external service with its own quotas. |
| `ctx.list_modules(enabled_only=True)` | Return available modules with `name`, `type`, `enabled`, `input`/`output` types and description. Read-only. |

Pass the canonical module name to `enrich` (e.g. `"mmdb_lookup"`, `"whois"`, `"virustotal"`) — there are no aliases.

### Sinks

| Method | Description |
|---|---|
| `ctx.sinks()` | The [sinks](../sinks.md) the script's owner can send to: `id`, `name`, `type`, `enabled`. Read-only. |
| `ctx.send_to_sink(sink, *, attributes=None, event_uuid=None, records=None, apply_filters=True)` | Queue a delivery to a sink. **Counts against `max_writes`.** |

`sink` is a sink id or name. Pass exactly one of:

- `attributes`: attribute uuids, or dicts with a `uuid` (search results work as-is). They're sent with their event context.
- `event_uuid`: the event's attributes, as a publish would send them.
- `records`: your own indicators, dicts with `value` and `type`, plus optional `category`, `comment`, `to_ids` and `tags`.

The sink's filters apply by default. `apply_filters=False` skips its *selection* (IDS-only, types, include tags), but never its *exclusions*: excluded tags such as `tlp:red`, and warninglisted values.

Delivery is queued on the sinks worker, with the usual retries. Its outcome shows on the sink under ***Share*** → ***Sinks***. The call returns `{"sink", "mode", "queued", "task_ids"}` right away.

Requirements and limits:

- The owner's role needs the **`sinks:send`** scope. Admins have it. Grant it to other roles to allow sending without access to sink configuration.
- At most 10,000 attributes or records per call.
- At most `sinks.sends_per_minute` calls per user and minute (runtime setting, default 30).
- Every send is written to the audit log (`sink.send`), naming the user, the notebook or script, the sink and the item count.
- Code only names a sink. The SDK never returns a sink's configuration or credentials.

For example, forward fresh high-confidence IPs to the SIEM as soon as they're created, rather than at publish time:

```python
def handle(ctx, payload, trigger):
    if payload.get("type") in ("ip-src", "ip-dst") and payload.get("to_ids"):
        ctx.send_to_sink("Splunk prod", attributes=[payload["uuid"]])
```

### Logging

| Method | Description |
|---|---|
| `ctx.log(*args)` | Like `print` — joins args with spaces and writes to both the run log and the worker log. |

## Examples

### Tag suspicious IPs amber

```python
def handle(ctx, payload, trigger):
    if payload.get("type") != "ip-src":
        return
    ctx.tag_attribute(payload["attribute_uuid"], "tlp:amber")
```

### Migrate `tlp:white` events to `tlp:clear`

```python
def handle(ctx, payload, trigger):
    """Add tlp:clear to events tagged tlp:white (TLP rename)."""
    tag_names = {
        t.get("name") for t in payload.get("tags", []) if isinstance(t, dict)
    }
    if "tlp:white" in tag_names and "tlp:clear" not in tag_names:
        ctx.tag_event(payload["event_uuid"], "tlp:clear")
        ctx.log("added tlp:clear to", payload["event_uuid"])
```

### Geolocate IPs via `mmdb_lookup`

```python
def handle(ctx, payload, trigger):
    if payload.get("type") not in ("ip-src", "ip-dst"):
        return

    result = ctx.enrich(
        value=payload["value"],
        type=payload["type"],
        module="mmdb_lookup",
    )

    # mmdb_lookup returns:
    #   {"results": {"Attribute": [echo], "Object": [
    #     {"name": "geolocation", "Attribute": [{object_relation, value, ...}]},
    #     {"name": "asn", "Attribute": [...]},
    #   ]}}
    for obj in (result.get("results") or {}).get("Object", []):
        for attr in obj.get("Attribute", []):
            relation = attr.get("object_relation") or attr.get("type")
            ctx.log(
                "mmdb_lookup",
                payload["value"],
                f"{obj.get('name')}.{relation}",
                "=",
                attr.get("value"),
            )
```

### Tag the events an alert hit

Trigger: `alert_webhook · received`.

```python
def handle(ctx, payload, trigger):
    """Tag the events an alert hit, and log the values nobody reported."""
    rule = payload["mapped"]["source"]
    for event_uuid in {a["event_uuid"] for a in payload["attributes"]}:
        ctx.tag_event(event_uuid, "alert:hit")
    if payload["unknown"]:
        ctx.log(
            "unknown values in", repr(rule), "from",
            payload["receiver"]["name"], ":", ", ".join(payload["unknown"]),
        )
```

### Tag both sides of a fresh correlation

```python
def handle(ctx, payload, trigger):
    ctx.tag_attribute(payload["source_attribute_uuid"], "correlated")
    ctx.tag_attribute(payload["target_attribute_uuid"], "correlated")
```

More examples are available in the editor's **Library** panel (open the *ctx reference* button → *Library* tab), grouped by `Event` / `Attribute` / `Object` / `Correlation` / `Sighting`. The *Use as starting point* button copies an example into the script editor.

## Test sandbox

The Reactor editor has a **Test sandbox** alongside the code editor:

1. Pick a trigger from your script's configured triggers.
2. Edit the JSON payload (or click *Load sample* for a realistic shape per resource type).
3. Click *Run*.

Clicking *Run* saves the script (creating it on first run, patching it on subsequent runs) and then executes it synchronously against your payload, displaying the run status, write count, and captured log inline. The selected trigger and payload are persisted to `localStorage` so they survive a page refresh.

## Permissions

| Scope | Allows |
|---|---|
| `reactor:read` | List / view scripts, view run history and logs |
| `reactor:create` | Create new scripts |
| `reactor:update` | Edit scripts, pause / enable, change source |
| `reactor:delete` | Delete scripts |
| `reactor:run` | Use the synchronous test endpoint |

The Test sandbox's *Run* button is gated on `reactor:run`. Async runs triggered by real platform events do not require any per-user scope — they execute under the script owner's identity.

Adding or keeping an `alert_webhook` trigger also takes `alert_receivers:read`, and its runs need the owner's role to keep it (see [Alert webhook triggers](#alert-webhook-triggers)).

## Screenshots

### Creating or editing a Reactor Script
<img src="../../../screenshots/tech-lab/reactor-scripts/misp-workbench-1_tech-lab_reactor-scripts_edit.png#only-light">
<img src="../../../screenshots/tech-lab/reactor-scripts/misp-workbench-1_tech-lab_reactor-scripts_edit-dark.png#only-dark">

### View details and run log of a Reactor Script
<img src="../../../screenshots/tech-lab/reactor-scripts/misp-workbench-2_tech-lab_reactor-scripts_view.png#only-light">
<img src="../../../screenshots/tech-lab/reactor-scripts/misp-workbench-2_tech-lab_reactor-scripts_view-dark.png#only-dark">

### See Reactor Scripts reference docs
<img src="../../../screenshots/tech-lab/reactor-scripts/misp-workbench-3_tech-lab_reactor-scripts_reference_docs.png#only-light">
<img src="../../../screenshots/tech-lab/reactor-scripts/misp-workbench-3_tech-lab_reactor-scripts_reference_docs-dark.png#only-dark">

### See Reactor Scripts library
<img src="../../../screenshots/tech-lab/reactor-scripts/misp-workbench-4_tech-lab_reactor-scripts_reference_library.png#only-light">
<img src="../../../screenshots/tech-lab/reactor-scripts/misp-workbench-4_tech-lab_reactor-scripts_reference_library-dark.png#only-dark">
