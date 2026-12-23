/**
 * Light, dark, or follow the system. The choice resolves to `data-theme` on
 * <html>, which is the only thing the dark tokens in tokens.css key off.
 * `mountApp` applies it before the first render, so a dark page never flashes
 * light. The rail's ThemeRow switches it.
 */

export type ThemeChoice = "light" | "dark" | "auto";

const KEY = "rp-theme";

function systemDark(): MediaQueryList | null {
  return typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-color-scheme: dark)")
    : null;
}

/** The stored choice; auto (follow the system) until the person picks one. */
export function storedTheme(): ThemeChoice {
  try {
    const v = localStorage.getItem(KEY);
    return v === "light" || v === "dark" ? v : "auto";
  } catch {
    return "auto";
  }
}

/** Keep a choice. Auto is the default, so it is stored as no entry. */
export function storeTheme(choice: ThemeChoice): void {
  try {
    if (choice === "auto") localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, choice);
  } catch {
    // Storage refused (private mode): the choice lasts for this page only.
  }
}

/** Set `data-theme` on <html> to the light or dark that `choice` resolves to. */
export function applyTheme(choice: ThemeChoice = storedTheme()): void {
  const resolved = choice === "auto" ? (systemDark()?.matches ? "dark" : "light") : choice;
  document.documentElement.dataset.theme = resolved;
}

/**
 * While the choice is auto, follow the system as it changes, not only at load.
 * Returns the unsubscribe.
 */
export function followSystem(): () => void {
  const mq = systemDark();
  if (!mq) return () => {};
  const follow = () => {
    if (storedTheme() === "auto") applyTheme("auto");
  };
  mq.addEventListener("change", follow);
  return () => mq.removeEventListener("change", follow);
}
