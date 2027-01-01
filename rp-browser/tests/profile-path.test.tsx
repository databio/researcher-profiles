// @vitest-environment jsdom
import { describe, it, expect, afterEach } from "vitest";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { buildPath, setHostProfilePath } from "../src/router";
import { ShellSlotsProvider } from "../src/slots";

afterEach(() => setHostProfilePath(null));

describe("the profilePath slot", () => {
  const url = "https://example.org/api/v1/profiles/jane-doe/profile.jsonld";

  it("leaves /p?u= alone with no host", () => {
    expect(buildPath({ page: "profile", url })).toBe(`/p?u=${encodeURIComponent(url)}`);
  });

  it("sends profile links to the host's address once the provider renders", async () => {
    const host = document.createElement("div");
    const root = createRoot(host);
    const profilePath = (u: string) => (u.includes("/jane-doe/") ? "/profile/jane-doe" : null);
    await act(async () =>
      root.render(
        <ShellSlotsProvider value={{ profilePath }}>
          <span />
        </ShellSlotsProvider>,
      ),
    );
    expect(buildPath({ page: "profile", url })).toBe("/profile/jane-doe");
    // A profile the host leaves alone keeps /p, and so does its Files page.
    const other = "https://elsewhere.org/p.jsonld";
    expect(buildPath({ page: "profile", url: other })).toBe(`/p?u=${encodeURIComponent(other)}`);
    expect(buildPath({ page: "profileData", url })).toBe(`/p/data?u=${encodeURIComponent(url)}`);
    act(() => root.unmount());
  });
});
