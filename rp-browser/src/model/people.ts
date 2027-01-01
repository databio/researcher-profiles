/** The people match the Search box uses. */
import type { ProfileCard } from "../store";

/** People whose name, affiliation or field contains the text, case ignored:
 * the plain substring match Browse's Search uses, no model. Everyone when the
 * text is blank. */
export function matchPeople(cards: ProfileCard[], text: string): ProfileCard[] {
  const q = text.trim().toLowerCase();
  if (!q) return cards;
  return cards.filter(
    (c) =>
      c.name.toLowerCase().includes(q) ||
      (c.affiliation || "").toLowerCase().includes(q) ||
      (c.field || "").toLowerCase().includes(q),
  );
}
