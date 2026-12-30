// Enriching attributes and objects with misp-modules: which modules apply,
// what to ask them, and turning what they answer into what the API creates.

const INHERIT = 5;

export const enrichmentHelper = {
  applicable,
  queries,
  readResponse,
  toAttribute,
  toObject,
  attachmentCount,
};

function inputs(module) {
  return module.misp_attributes?.input || [];
}

// Only these take an attribute or object as a whole and answer with
// attributes and objects; the older format is asked and answers differently.
function isExpansion(module) {
  const types = module.meta?.module_type || [];
  return (
    module.misp_attributes?.format === "misp_standard" &&
    (types.includes("expansion") || types.includes("hover"))
  );
}

function takesAttribute(module, attribute) {
  return inputs(module).includes(attribute.type);
}

// Some modules list the objects they take by name, among the attribute types.
// Several names are both ("vulnerability", "yara"), so the object is only
// for modules with no use for its attributes.
function takesWholeObject(module, attributes, object) {
  return (
    !!object &&
    inputs(module).includes(object.name) &&
    !attributes.some((attribute) => takesAttribute(module, attribute))
  );
}

/** The modules that can enrich some of these attributes, or their object. */
function applicable(modules, attributes, object = null) {
  return modules.filter(
    (module) =>
      isExpansion(module) &&
      (attributes.some((attribute) => takesAttribute(module, attribute)) ||
        takesWholeObject(module, attributes, object)),
  );
}

/**
 * What to ask the chosen modules: `{ module, attribute }` for each chosen
 * attribute a module takes, `{ module, object }` for those taking the object.
 */
function queries(modules, attributes, chosenUuids, object = null) {
  return modules.flatMap((module) => {
    if (takesWholeObject(module, attributes, object)) {
      return [{ module: module.name, object }];
    }
    return attributes
      .filter(
        (attribute) =>
          chosenUuids.includes(attribute.uuid) &&
          takesAttribute(module, attribute),
      )
      .map((attribute) => ({ module: module.name, attribute }));
  });
}

/**
 * A module's answer as `{ attributes, objects, error }`, without what was
 * sent to it: modules return their input along with what they found.
 */
function readResponse(response, sentUuids) {
  const results = response?.results;
  const isNew = (entity) => !sentUuids.includes(entity.uuid);
  return {
    attributes: (results?.Attribute || []).filter(isNew),
    objects: (results?.Object || []).filter(isNew),
    error: response?.error ? String(response.error) : null,
  };
}

function now() {
  return Math.floor(Date.now() / 1000);
}

// MISP writes these as ISO dates, the API takes seconds.
function seconds(date) {
  if (date === null || date === undefined || date === "") return null;
  const value = isNaN(date) ? Date.parse(date) / 1000 : Number(date);
  return isNaN(value) ? null : Math.floor(value);
}

// What is found is shared like what it was found from. An attribute that
// inherits does so from its object, which a new entity isn't part of.
function sharing(source, object) {
  const from =
    object && (source.distribution ?? INHERIT) === INHERIT ? object : source;
  return {
    distribution: from.distribution,
    sharing_group_id: from.sharing_group_id,
  };
}

function common(found, source, object) {
  return {
    uuid: found.uuid,
    event_uuid: source.event_uuid ?? object?.event_uuid,
    comment: found.comment,
    timestamp: now(),
    deleted: false,
    first_seen: seconds(found.first_seen),
    last_seen: seconds(found.last_seen),
    ...sharing(source, object),
  };
}

/** The attribute to create from one a module found from `source`. */
function toAttribute(found, source, object = null) {
  return {
    ...common(found, source, object),
    category: found.category,
    type: found.type,
    value: String(found.value),
    to_ids: found.to_ids,
    disable_correlation: found.disable_correlation,
    object_relation: found.object_relation,
  };
}

/**
 * The object to create from one a module found from `source`. Keeps its
 * references to `knownUuids`: one to a result that isn't added would point
 * nowhere. Attached files aren't kept (see attachmentCount).
 */
function toObject(found, source, knownUuids, object = null) {
  return {
    ...common(found, source, object),
    name: found.name,
    meta_category: found["meta-category"],
    description: found.description,
    template_uuid: found.template_uuid,
    template_version: Number(found.template_version) || 1,
    attributes: (found.Attribute || [])
      .filter((attribute) => !attribute.data)
      .map((attribute) => toAttribute(attribute, source, object)),
    object_references: (found.ObjectReference || [])
      .filter((reference) => knownUuids.includes(reference.referenced_uuid))
      .map((reference) => ({
        uuid: reference.uuid,
        object_uuid: found.uuid,
        source_uuid: found.uuid,
        referenced_uuid: reference.referenced_uuid,
        relationship_type: reference.relationship_type,
        comment: reference.comment,
        timestamp: now(),
        deleted: false,
      })),
  };
}

/** How many attached files of a found object adding it leaves out. */
function attachmentCount(found) {
  return (found.Attribute || []).filter((attribute) => attribute.data).length;
}
