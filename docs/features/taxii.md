# TAXII 2.1 server

!!! warning "Beta"
    The TAXII server is new, and the UI marks it so. It follows the TAXII 2.1
    and STIX 2.1 specifications, but it has yet to be run against every
    client. Check what a client imports before relying on it, and please
    report what doesn't work.

Many security products read threat intelligence over **TAXII 2.1**: Microsoft
Sentinel, IBM QRadar, Splunk ES, Anomali and a number of EDRs and
NDRs. They poll a TAXII server's collections for STIX indicators. With the
TAXII server, each of those polls misp-workbench directly, with no connector of
its own.

A **collection** serves one [detection profile](detection-profiles.md)'s
indicators. It is kept in step with the profile, so what a client imports
follows the profile's rules, its review and its approval gate. Find
collections under ***Share*** → ***TAXII collections***.

## Creating a collection

| Setting | Meaning |
|---|---|
| **Title** | what TAXII clients list it as; unique within your organisation |
| **Detection profile** | the indicators it serves |
| **Valid for** | days after an indicator was last seen: its `valid_until` (30 by default) |
| **Synced every** | minutes between syncs with the profile (15 by default) |
| **Enabled** | a disabled collection isn't listed or served |

Its **collection id**, which clients ask for, is on the collections page,
together with the API root and discovery URLs to give them.

## What a collection holds

Each indicator the profile selects becomes a STIX 2.1 `indicator`, one per
value it holds. A `domain|ip` gives two, a `filename|sha256` its hash and its
name.

| STIX | From |
|---|---|
| `pattern` | the value: `[ipv4-addr:value = '…']`, `[domain-name:value = '…']`, `[url:value = '…']`, `[file:hashes.'SHA-256' = '…']`, `[email-addr:value = '…']`, `[file:name = '…']`, `[x509-certificate:hashes.'SHA-1' = '…']` |
| `confidence` | the indicator's score |
| `valid_from` | when it was first seen |
| `valid_until` | *Valid for* days after it was last seen, and at least a day from the sync |
| `labels` | its tags (those analysts gave it alone are left out, as in [sinks](sinks.md)) |
| `object_marking_refs` | its TLP, as the STIX TLP marking |
| `created_by_ref` | an `identity` for the organisation reporting it most, also in the collection |
| `external_references` | the indicator's uuid in misp-workbench |

Values that a security control mustn't block are never written, whatever the
profile selects. These are the same as for [EDLs](edl.md#creating-a-list):
non-public addresses, networks broader than a `/16`, and public suffixes.

### Keeping in step

Each sync compares what the profile selects now with what the collection
holds:

- an indicator that **joins** is added;
- one that **changed** (its score, tags, or when it was last seen) gets a new
  version;
- one that **leaves** gets a new version that has expired: its `valid_until`
  is the time of the sync, and its `description` says which rule it now
  fails. It isn't revoked, because revoking is final in STIX and the value may
  come back. If it does, it gets a new version, valid again.

Clients see these changes as objects added since they last polled. An
indicator that nobody reports any more also drops out on its own when its
`valid_until` passes.

A sync is a run of the profile, as an export's is. What an
[approval gate](detection-profiles.md#change-preview-and-approval-gate) holds
stays out until it is approved. Changing a collection's profile or validity
makes the next sync look at every indicator again.

Only an object's current version is kept. An expired object is served for
90 days after it expired, and is then dropped.

## Credentials

TAXII clients authenticate with an [API key](api/api-keys.md) holding the
`taxii:read` scope, which is meant for this purpose alone:

- **HTTP Basic**, which most clients ask for as a username and password: the
  key is the password, and the username can be anything. A user's own
  password is never accepted;
- or **Bearer**: `Authorization: Bearer <key>`.

A client sees the collections of its key's organisation (every organisation's,
for an admin's key). Every use of the key is audited, as for any API key.

## Endpoints

The API root is `/taxii2/api/`.

| Endpoint | |
|---|---|
| `GET /taxii2/` | Discovery |
| `GET /taxii2/api/` | API root information |
| `GET /taxii2/api/collections/` | The collections you can read |
| `GET /taxii2/api/collections/{id}/` | One collection |
| `GET /taxii2/api/collections/{id}/objects/` | Its objects, oldest added first |
| `GET /taxii2/api/collections/{id}/manifest/` | The same, without the objects |
| `GET /taxii2/api/collections/{id}/objects/{object_id}/` | One object |
| `GET /taxii2/api/collections/{id}/objects/{object_id}/versions/` | Its version (only the current one is kept) |

Responses are `application/taxii+json;version=2.1`. Objects and manifests take
these filters:

- `added_after`;
- `limit` (500 by default, at most 1,000);
- `next`, which continues from where a response with `more: true` stopped;
- `match[id]`, `match[type]`, `match[version]` and `match[spec_version]`.

`X-TAXII-Date-Added-First` and `X-TAXII-Date-Added-Last` give the range a page
covers. Every object in a collection has a distinct `date_added`, so polling
with `added_after` set to the last one a client got never skips an object.

Collections are read only: adding or deleting objects is answered `403`.

## Microsoft Sentinel

1. Create a collection, and an API key with the `taxii:read` scope only.
2. In Sentinel, install the **Threat Intelligence** solution from the
   **Content hub**, then open the **Threat Intelligence - TAXII** data
   connector.
3. Fill in:
    - the **API root URL** (`https://<your API>/taxii2/api/`);
    - the **collection ID**;
    - any **username**;
    - the API key as the **password**.

    Pick how far back to import and how often to poll, then **Add**.
4. The indicators appear under **Threat intelligence** as they are polled.
   Those a collection expires are expired there too.

## API

| Endpoint | Scope | |
|---|---|---|
| `GET /taxii/collections` | `taxii:read` | Your organisation's collections (every one, for admins) |
| `GET /taxii/endpoints` | `taxii:read` | The discovery and API root URLs |
| `POST /taxii/collections`, `PATCH /taxii/collections/{id}`, `DELETE /taxii/collections/{id}` | `taxii:manage` | Create, edit, delete. Creating and editing start a sync |
| `POST /taxii/collections/{id}/sync` | `taxii:manage` | Sync now, rather than at the next refresh |

Org Admin and Publisher hold `taxii:manage`; User and Read Only,
`taxii:read`. Creating, editing and deleting a collection are audited
(`taxii_collection.created`, `.updated`, `.deleted`). A detection profile that
a collection reads can't be deleted until the collection is.
