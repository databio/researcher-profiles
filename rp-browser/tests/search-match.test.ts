import { describe, expect, it } from "vitest";
import { matchPeople } from "../src/model/people";
import type { ProfileCard } from "../src/store";

const card = (slug: string, name: string, over: Partial<ProfileCard> = {}): ProfileCard => ({
  slug, rid: null, name, level: "full", affiliation: null, field: null,
  paperCount: 0, summaryCount: 0, fulltextPct: 0,
  base: `https://h.org/api/v1/profiles/${slug}/content/`,
  sourceUrl: "https://h.org/api/v1/collection.json", backendSpec: null, ...over,
});

describe("search matching", () => {
  const cards = [
    card("ann", "Ann Lee", { field: "Genomics" }),
    card("bob", "Bob Ray", { affiliation: "University of Virginia" }),
  ];

  it("matches people on name, field and affiliation, case ignored", () => {
    expect(matchPeople(cards, "ANN").map((c) => c.slug)).toEqual(["ann"]);
    expect(matchPeople(cards, "genom").map((c) => c.slug)).toEqual(["ann"]);
    expect(matchPeople(cards, "virginia").map((c) => c.slug)).toEqual(["bob"]);
    expect(matchPeople(cards, "  ")).toEqual(cards);
  });
});
