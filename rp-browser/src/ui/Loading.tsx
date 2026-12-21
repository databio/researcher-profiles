import type { ReactNode } from "react";

/**
 * "Loading…" while a page or panel waits for its data. It fades in after a
 * moment (`.loading-note--delayed`), so a fast load never flashes it.
 */
export function Loading({ children = "Loading…" }: { children?: ReactNode }) {
  return (
    <p className="loading-note loading-note--delayed" role="status">
      {children}
    </p>
  );
}
