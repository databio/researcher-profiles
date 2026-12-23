// @vitest-environment jsdom
/**
 * "Use with your AI" under the profile's links: a button that opens a dialog
 * holding the Skills page's "Talk to a profile" prompt with this profile's
 * base URL filled in, a Copy button, and whatever the host adds through
 * `aiExtra`.
 */
import { describe, it, expect, beforeAll, afterEach } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { UseWithAiButton } from "../src/ui/ProfilePage";
import { talkToProfilePrompt } from "../src/ui/Skills";
import { ShellSlotsProvider, type ProfileTabContext } from "../src/slots";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const BASE = "https://profiles.example.org/api/v1/profiles/doe-jane/content/";
const CTX: ProfileTabContext = { url: BASE, slug: "doe-jane", rid: null, sameOrigin: false };

let root: Root | null = null;
let container: HTMLElement | null = null;

beforeAll(() => {
  // jsdom has no modal dialog; stand in for opening and closing one.
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});

afterEach(() => {
  act(() => root?.unmount());
  root = null;
  container?.remove();
  container = null;
  window.history.replaceState(null, "", "/");
});

function render(aiExtra: ((ctx: ProfileTabContext) => React.ReactNode) | null = null): HTMLElement {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() =>
    root?.render(
      <ShellSlotsProvider value={{ aiExtra }}>
        <UseWithAiButton ctx={CTX} />
      </ShellSlotsProvider>,
    ),
  );
  return container;
}

const button = (el: HTMLElement, text: string) =>
  [...el.querySelectorAll("button")].find((b) => b.textContent === text) as HTMLButtonElement;

describe("Use with your AI", () => {
  it("fills the Talk to a profile prompt with the profile's base URL", () => {
    const prompt = talkToProfilePrompt(BASE);
    expect(prompt).toMatch(/^Read \S+\/skills\/researcher-profile\/SKILL\.md, then follow it/);
    expect(prompt).toContain(`read the researcher profile at ${BASE},`);
    expect(prompt).not.toContain("<");
  });

  it("points at the skill from the app's root, whatever page it is on", () => {
    window.history.replaceState(null, "", "/manage/doe-jane/view");
    expect(talkToProfilePrompt(BASE)).toMatch(
      new RegExp(`^Read ${window.location.origin}/skills/researcher-profile/SKILL\\.md,`),
    );
  });

  it("opens a dialog named for it, holding the prompt and a Copy button", () => {
    const el = render();
    const open = button(el, "Use with your AI");
    expect(open.getAttribute("aria-haspopup")).toBe("dialog");
    const dialog = document.querySelector("dialog") as HTMLDialogElement;
    expect(el.contains(dialog)).toBe(false);
    expect(dialog.open).toBe(false);
    act(() => open.click());
    expect(dialog.open).toBe(true);
    const title = document.getElementById(dialog.getAttribute("aria-labelledby") ?? "");
    expect(title?.textContent).toBe("Use with your AI");
    expect(dialog.querySelector("pre")?.textContent).toBe(talkToProfilePrompt(BASE));
    expect(button(dialog, "Copy")).toBeTruthy();
    act(() => button(dialog, "Close").click());
    expect(dialog.open).toBe(false);
  });

  it("adds the host's aiExtra inside the dialog", () => {
    render((ctx) => <p className="extra">for {ctx.slug}</p>);
    expect(document.querySelector("dialog .extra")?.textContent).toBe("for doe-jane");
  });
});
