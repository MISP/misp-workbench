// @vitest-environment node
import { describe, expect, it } from "vitest";
import { enrichmentHelper } from "@/helpers/enrichment";

const { applicable, queries, readResponse, toAttribute, toObject } =
  enrichmentHelper;

function module(name, input, overrides = {}) {
  return {
    name,
    misp_attributes: { input, format: "misp_standard" },
    meta: { module_type: ["expansion"] },
    ...overrides,
  };
}

const ip = { uuid: "a-ip", type: "ip-dst", value: "1.2.3.4" };
const md5 = { uuid: "a-md5", type: "md5", value: "d41d" };
const file = { uuid: "o-1", name: "file" };
const names = (modules) => modules.map((m) => m.name);

describe("applicable", () => {
  it("keeps modules taking one of the types", () => {
    const all = [module("geo", ["ip-dst"]), module("cve", ["vulnerability"])];
    expect(names(applicable(all, [ip, md5]))).toEqual(["geo"]);
  });

  it("leaves out other kinds and the older format", () => {
    const all = [
      module("export", ["md5"], { meta: { module_type: ["export"] } }),
      module("old", ["md5"], { misp_attributes: { input: ["md5"] } }),
      module("hover", ["md5"], { meta: { module_type: ["hover"] } }),
      {},
    ];
    expect(names(applicable(all, [md5]))).toEqual(["hover"]);
  });

  it("offers modules taking the object by name, for objects only", () => {
    const all = [module("whole", ["file"])];
    expect(names(applicable(all, [ip], file))).toEqual(["whole"]);
    expect(applicable(all, [ip])).toEqual([]);
  });
});

describe("queries", () => {
  it("asks once per chosen attribute a module takes", () => {
    const all = [module("geo", ["ip-dst"]), module("both", ["ip-dst", "md5"])];
    const asked = queries(all, [ip, md5], [ip.uuid], file);
    expect(asked).toEqual([
      { module: "geo", attribute: ip },
      { module: "both", attribute: ip },
    ]);
  });

  it("sends the object only when no attribute will do", () => {
    // "vulnerability" is an attribute type and an object name.
    const object = { uuid: "o", name: "vulnerability" };
    const cve = { uuid: "a", type: "vulnerability", value: "CVE-2024-1" };
    const all = [module("cve", ["vulnerability"])];
    expect(queries(all, [cve], [cve.uuid], object)).toEqual([
      { module: "cve", attribute: cve },
    ]);
    expect(queries(all, [cve], [], object)).toEqual([]);
    expect(queries(all, [ip], [], object)).toEqual([{ module: "cve", object }]);
  });
});

describe("readResponse", () => {
  it("leaves out what was sent", () => {
    const response = {
      results: { Attribute: [ip, md5], Object: [{ uuid: "o-1" }] },
    };
    expect(readResponse(response, ["a-ip", "o-1"])).toEqual({
      attributes: [md5],
      objects: [],
      error: null,
    });
  });

  it("copes with errors and empty answers", () => {
    expect(readResponse({ error: "NXDOMAIN" }, []).error).toBe("NXDOMAIN");
    for (const nothing of [null, {}, { results: [] }]) {
      expect(readResponse(nothing, [])).toEqual({
        attributes: [],
        objects: [],
        error: null,
      });
    }
  });
});

describe("what is created", () => {
  const source = {
    ...ip,
    event_uuid: "e-1",
    distribution: 1,
    sharing_group_id: null,
  };

  it("belongs to the source's event and is shared alike", () => {
    const created = toAttribute(
      {
        uuid: "n",
        type: "AS",
        category: "Network activity",
        value: 15169,
        first_seen: "2024-01-01T00:00:00+00:00",
        selected: true,
      },
      source,
    );
    expect(created).toMatchObject({
      event_uuid: "e-1",
      distribution: 1,
      value: "15169",
      first_seen: 1704067200,
      last_seen: null,
    });
    expect(created).not.toHaveProperty("selected");
  });

  it("takes the object's sharing when the source inherits it", () => {
    const object = { distribution: 4, sharing_group_id: 7 };
    const inherits = { ...source, distribution: 5 };
    const found = { uuid: "n", type: "AS", value: "1" };
    expect(toAttribute(found, inherits, object)).toMatchObject(object);
    expect(toAttribute(found, source, object).distribution).toBe(1);
  });

  it("keeps an object's references to what exists, and not its files", () => {
    const found = {
      uuid: "n",
      name: "geolocation",
      "meta-category": "misc",
      template_version: "3",
      Attribute: [
        { uuid: "x", type: "text", value: "US", object_relation: "country" },
        { uuid: "y", type: "attachment", value: "p.png", data: "AAAA" },
      ],
      ObjectReference: [
        { uuid: "r1", referenced_uuid: ip.uuid, relationship_type: "locates" },
        { uuid: "r2", referenced_uuid: "left-out" },
      ],
    };
    const created = toObject(found, source, [ip.uuid]);
    expect(created).toMatchObject({
      event_uuid: "e-1",
      meta_category: "misc",
      template_version: 3,
    });
    expect(created.attributes.map((a) => a.object_relation)).toEqual([
      "country",
    ]);
    expect(created.object_references).toHaveLength(1);
    // The event graph reads references by source_uuid.
    expect(created.object_references[0]).toMatchObject({
      source_uuid: "n",
      referenced_uuid: ip.uuid,
    });
    expect(enrichmentHelper.attachmentCount(found)).toBe(1);
  });
});
