/**
 * A profile's fields under one set of names. The API sends the model's
 * snake_case names (`job_title`); a browser reading `profile.jsonld` itself
 * gets the document's JSON-LD names (`jobTitle`, `rp:therapeuticAreas`).
 * The viewer reads the snake_case names, filled from the document's when
 * missing. The pairs are `ProfileDocument`'s aliases in rp-sdk.
 */
import type { ProfileMetadataPayload } from "../types";

const ALIASES: readonly [string, string][] = [
  ["job_title", "jobTitle"],
  ["same_as", "sameAs"],
  ["date_modified", "dateModified"],
  ["license", "license_"],
  ["provenance_note", "provenanceNote"],
  ["research_interests", "rp:researchInterests"],
  ["therapeutic_areas", "rp:therapeuticAreas"],
  ["site_capabilities", "rp:siteCapabilities"],
  ["regulatory_experience", "rp:regulatoryExperience"],
  ["research_outputs", "researchOutputs"],
];

export type ProfileFields = ProfileMetadataPayload & Record<string, unknown>;

export function profileFields(metadata: ProfileMetadataPayload): ProfileFields {
  const m = metadata as ProfileFields;
  const out: ProfileFields = { ...m };
  for (const [name, alias] of ALIASES) {
    if ((out[name] === undefined || out[name] === null) && m[alias] !== undefined) out[name] = m[alias];
  }
  return out;
}
