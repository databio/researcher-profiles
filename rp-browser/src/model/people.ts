/** The people match the Search box uses. */
import type { ProfileCard } from "../store";

/** People whose name, affiliation or field contains the text, case ignored:
 * the plain substring match Browse's filter uses, no model. */
export function matchPeople(cards: ProfileCard[], text: string): ProfileCard[] {
  const q = text.trim().toLowerCase();
  if (!q) return [];
  return cards.filter(
    (c) =>
      c.name.toLowerCase().includes(q) ||
      (c.affiliation || "").toLowerCase().includes(q) ||
      (c.field || "").toLowerCase().includes(q),
  );
}
