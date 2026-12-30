import { createBrowserRouter, type RouteObject } from "react-router";
import { registerRouter, getBootstrapList } from "./router";
import { useStore, loadPersistedSources } from "./store";
import { AppLayout } from "./AppLayout";
import { Home } from "./ui/Home";
import { ProfilePage } from "./ui/ProfilePage";
import { ProfileData } from "./ui/ProfileData";
import { Browse } from "./ui/Browse";
import { Validator } from "./ui/Validator";
import { Skills } from "./ui/Skills";
import { About } from "./ui/About";

// Follow the Vite build base so sub-path mounts (`--base=/profiles/`) route correctly.
const basename = import.meta.env.BASE_URL.replace(/\/$/, "") || "/";

/**
 * One-time bootstrap: restore persisted sources, then seed any ?list= source.
 * Runs as the layout loader so it happens before first paint. Guarded because
 * the layout route matches on every navigation.
 */
let didBootstrap = false;
function bootstrapLoader() {
  if (!didBootstrap) {
    didBootstrap = true;
    loadPersistedSources();
    const listUrl = getBootstrapList();
    if (listUrl) useStore.addSource(listUrl);
  }
  return null;
}

/** Every route this app serves on its own, with no host application. */
const publicRoutes: RouteObject[] = [
  // Landing.
  { index: true, element: <Home /> },
  // Browse, in tabs: Search, and Topics when the host gives them.
  { path: "browse", element: <Browse tab="search" /> },
  { path: "browse/topics", element: <Browse tab="topics" /> },
  // Every loaded profile in one table, with the sources.
  // Profile detail, deep-linkable via ?u=<encodeURIComponent(url)>.
  { path: "p", element: <ProfilePage /> },
  // A profile's files and embeddings, linked from its About this profile.
  { path: "p/data", element: <ProfileData /> },
  // Always reachable, no data required.
  { path: "validate", element: <Validator /> },
  { path: "skills", element: <Skills /> },
  { path: "about", element: <About /> },
];

/**
 * Build the router. Host routes land inside the shell layout, before the
 * unknown-path catch-all.
 */
export function createRouter(extraRoutes: RouteObject[] = []) {
  const router = createBrowserRouter(
    [
      {
        element: <AppLayout />,
        loader: bootstrapLoader,
        children: [
          ...publicRoutes,
          ...extraRoutes,
          // Unknown path -> landing.
          { path: "*", element: <Home /> },
        ],
      },
    ],
    { basename },
  );
  // Let plain (non-hook) event handlers navigate via `navigate()` in router.ts.
  registerRouter(router);
  return router;
}
