/**
 * Guard for Browse's tabs: with nothing loaded, show the first-run screen
 * (`Welcome`, or the host's `emptyScreen`) instead.
 */
import type { ReactNode } from "react";
import { Welcome } from "./Welcome";
import { useStore } from "../store";
import { useShellSlots } from "../slots";

export function AnalysisRoute({ children }: { children: ReactNode }) {
  const { cards } = useStore();
  const slots = useShellSlots();
  if (cards.length === 0) return <>{slots.emptyScreen ?? <Welcome />}</>;
  return <>{children}</>;
}
