/**
 * The app's entry point, as a function. No options is the standalone app; a
 * host passes its own routes and providers (see `slots.tsx`).
 */
import React, { type ReactNode } from "react";
import ReactDOM from "react-dom/client";
import { RouterProvider } from "react-router";
import type { RouteObject } from "react-router";
import { createRouter } from "./routes";
import { ErrorBoundary } from "./ui/ErrorBoundary";
import { applyTheme, followSystem } from "./theme";
import "./styles/main.css";

export interface MountOptions {
  /** Routes a host application adds, mounted inside the shell layout. */
  routes?: RouteObject[];
  /**
   * Wrap the routed tree. A host puts its own providers here, including
   * <ShellSlotsProvider>, so slot values may read the host's own contexts.
   */
  wrap?: (children: ReactNode) => ReactNode;
}

export function mountApp(container: HTMLElement, opts: MountOptions = {}): void {
  // Before the first render, so a dark page never flashes light.
  applyTheme();
  followSystem();
  const router = createRouter(opts.routes ?? []);
  const tree = <RouterProvider router={router} />;
  ReactDOM.createRoot(container).render(
    <ErrorBoundary>
      <React.StrictMode>{opts.wrap ? opts.wrap(tree) : tree}</React.StrictMode>
    </ErrorBoundary>,
  );
}
