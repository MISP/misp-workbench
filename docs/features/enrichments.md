# Enrichments

Enrichments use [misp-modules](https://github.com/MISP/misp-modules) to add context to attributes and objects. When you enrich one, misp-workbench queries one or more enabled modules and returns additional attributes and objects that you can selectively add to the event.

misp-workbench connects to a running misp-modules instance over HTTP. The connection is configured via environment variables:

| Variable | Default | Description |
|---|---|---|
| `MODULES_HOST` | `localhost` | Hostname of the misp-modules service |
| `MODULES_PORT` | `6666` | Port of the misp-modules service |


## How it works

```
Attribute (e.g. ip-src: 1.2.3.4)
      │
      ▼
Select enabled modules to query
      │
      ▼
misp-modules service returns enrichment results
(new attributes, MISP objects, object references)
      │
      ▼
Review and select results to keep
      │
      ▼
Selected attributes/objects are added to the event
```

## Module types

misp-modules exposes three categories of modules:

| Type | Description |
|---|---|
| **Expansion** | Takes an attribute value and returns related attributes or objects (e.g. IP geolocation, DNS resolution, VirusTotal lookup) |
| **Import** | Ingests external data and returns MISP events or attributes |
| **Export** | Formats MISP data for external consumption |

misp-workbench currently uses **expansion** modules for enrichment, those using the `misp_standard` format.

## Managing modules

Modules are managed under ***Tech lab*** → ***Enrichment modules***.

### Listing modules

All modules available from the misp-modules service are listed with their name, author, version, and description. Use the search bar to filter by name or toggle **Only enabled** to see active modules.

<img src="../../screenshots/enrichments/misp-workbench-4_modules.png#only-light">
<img src="../../screenshots/enrichments/misp-workbench-4_modules-dark.png#only-dark">

### Enabling a module

Click **enable** on a module card. Disabled modules are not available for enrichment queries.

### Configuring a module

Some modules require configuration (API keys, endpoints, etc.). If a module has configurable settings, a **configure** button appears. Click it to set key-value pairs that are stored in the database and passed to the module on every query.

<img src="../../screenshots/enrichments/misp-workbench-5_module-settings.png#only-light">
<img src="../../screenshots/enrichments/misp-workbench-5_module-settings-dark.png#only-dark">

### Using your own settings

To query a module with your own API key rather than the shared one, click **my settings** on an enabled module. This needs the `modules:query` scope, not `modules:update`.

- Only credentials can be your own: API keys, tokens, usernames, passwords and the like. The rest, such as URLs, proxies and limits, is set by an administrator with **configure** and applies to everyone, so users can't choose what the misp-modules service connects to.
- Your credentials are used **instead of** all the shared ones, never mixed with them, so fill in all that the module needs.
- They apply to all your queries: enriching attributes and objects, test queries, the MCP `enrich_indicator` tool, and `ctx.enrich` in reactor scripts you own.
- Saved values are never sent back, only the names of the settings you filled in. Saving replaces them all.
- Click **Use shared credentials** to remove yours.

An administrator can enable a module without setting its credentials, so that only users with their own get results.

### Testing a module

Click **query** on an enabled module to send a test query directly from the settings page.

<img src="../../screenshots/enrichments/misp-workbench-6_module-settings-test.png#only-light">
<img src="../../screenshots/enrichments/misp-workbench-6_module-settings-test-dark.png#only-dark">

## Enriching an attribute

1. Navigate to an event's attribute list.
2. Click the :fontawesome-solid-magic-wand-sparkles: **Enrich** action on any attribute.
            <img src="../../screenshots/enrichments/misp-workbench-1_enrichment-attribute.png#only-light">
            <img src="../../screenshots/enrichments/misp-workbench-1_enrichment-attribute-dark.png#only-dark">
3. The enrichment modal shows the attribute details and a list of all enabled modules.
            <img src="../../screenshots/enrichments/misp-workbench-2_enrichment-modal.png#only-light">
            <img src="../../screenshots/enrichments/misp-workbench-2_enrichment-modal-dark.png#only-dark">
4. Only modules that take the attribute's type are listed. Select which to query (or use the checkbox in the header to select all), then click **Query**.
5. Results appear grouped by module. Each result is either:
      - **Attribute** — a single value (e.g. a resolved domain, a hash)
      - **Object** — a structured group of attributes with object references back to the source attribute
            <img src="../../screenshots/enrichments/misp-workbench-3_enrichment-results.png#only-light">
            <img src="../../screenshots/enrichments/misp-workbench-3_enrichment-results-dark.png#only-dark">
6. Use the checkboxes to select which results to keep, or click **Select All Enrichments**.
7. Click **Add** to create the selected attributes and objects in the event.

New attributes and objects inherit the source attribute's `event_uuid`, `distribution`, and `sharing_group_id`. An object keeps its references to the source and to the other results added with it.

## Enriching an object

Click :fontawesome-solid-magic-wand-sparkles: **Enrich** on an object, in the event's object list or on the object's page. It works like enriching an attribute, with these differences:

- The object's attributes are listed, all selected. Untick those you don't want to send to the modules.
- Each module is queried once for every selected attribute of a type it takes, and results are grouped by module and attribute.
- Some modules take a whole object, such as `sigmf_expand` for `sigmf-recording` objects. They are sent the full object, including its files if you hold `attachments:download`.
- What is found from an attribute that inherits its distribution gets the object's, so it isn't shared more widely than the object.

Results are added to the event next to the object; the object itself isn't changed. Files attached to a result, such as rendered plots, aren't added.

## API reference

| Method | Path | Description | Scopes |
|---|---|---|---|
| `GET` | `/modules/` | List all modules (optionally filter by `enabled`) | `modules:read` |
| `PATCH` | `/modules/{name}` | Enable/disable or configure a module | `modules:update` |
| `GET` | `/modules/user-settings` | List the modules you have your own settings for, without the values | `modules:query` |
| `PUT` | `/modules/{name}/user-settings` | Set your own settings for an enabled module | `modules:query` |
| `DELETE` | `/modules/{name}/user-settings` | Go back to the shared settings | `modules:query` |
| `POST` | `/modules/query` | Query a module with an attribute | `modules:query` |
| `POST` | `/objects/{uuid}/enrich` | Query a module that takes whole objects with an object | `objects:read`, `modules:query` |

### Listing modules

```
GET /modules/?enabled=true
```

Returns an array of module objects with metadata, input/output attribute types, and current configuration.

### Querying a module

```json
POST /modules/query
{
  "module": "dns",
  "attribute": {
    "type": "domain",
    "value": "example.com"
  }
}
```

The stored module configuration, yours if you have one and the shared one otherwise, is used automatically — you do not need to pass it in the request. The response follows the misp-modules result format with `Attribute` and `Object` arrays.

Querying a module that isn't enabled returns a 409.

### Querying a module with an object

```json
POST /objects/3f0b1c5e-6d0f-4c0e-9d53-0d2a5f0b7c11/enrich
{
  "module": "sigmf_expand"
}
```

The response has the same format. Nothing is added to the event.

### Updating a module

```json
PATCH /modules/virustotal
{
  "enabled": true,
  "config": {
    "apikey": "your-api-key"
  }
}
```

### Setting your own module settings

```json
PUT /modules/virustotal/user-settings
{
  "config": {
    "apikey": "your-personal-api-key"
  }
}
```

Returns `{"module_name": "virustotal", "keys": ["apikey"]}`. A setting that isn't a credential returns a 422, and a module that isn't enabled a 409. `GET /modules/` lists the names you can set as `user_settings`.
