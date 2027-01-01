/**
 * Who asserted a profile, and under what license, in words a reader can use.
 * Only `orcid_verified` means the subject endorsed it; the rest are honest
 * labels for the other cases.
 */
export const PROVENANCE_LABELS: Record<string, string> = {
  orcid_verified: "The ORCID record links back to this profile",
  self_published: "Published by the subject about themselves",
  third_party: "Built by someone else about this researcher",
  synthetic: "Not a real person",
  historical: "A historical figure, who cannot hold an ORCID",
};

/** "CC BY 4.0" for a Creative Commons URL, else the URL's host, else the text. */
export function licenseLabel(license: string): string {
  const cc = license.match(/creativecommons\.org\/(?:licenses|publicdomain)\/([a-z-]+)\/(\d+(?:\.\d+)?)/i);
  if (cc) {
    const kind = cc[1].toLowerCase();
    return kind === "zero" ? `CC0 ${cc[2]}` : `CC ${kind.toUpperCase().replace(/-/g, " ")} ${cc[2]}`;
  }
  try {
    return new URL(license).host.replace(/^www\./, "");
  } catch {
    return license;
  }
}
