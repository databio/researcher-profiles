/**
 * The theme switch, a row at the bottom of the rail: each click moves auto ->
 * light -> dark -> auto, applied and kept through theme.ts. The label names
 * the theme in use; on auto it is whichever the system gives, marked "(auto)".
 */
import { useEffect, useState } from "react";
import { Moon, Sun, SunMoon } from "lucide-react";
import { RailButton } from "../AppLayout";
import { applyTheme, storedTheme, storeTheme, type ThemeChoice } from "../theme";

const NEXT: Record<ThemeChoice, ThemeChoice> = { auto: "light", light: "dark", dark: "auto" };
const ICON = { auto: SunMoon, light: Sun, dark: Moon };
const LABEL = { light: "Light theme", dark: "Dark theme" };

function systemIsDark(): boolean {
  return typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-color-scheme: dark)").matches
    : false;
}

export function ThemeRow() {
  const [choice, setChoice] = useState<ThemeChoice>(storedTheme);
  const [systemDark, setSystemDark] = useState(systemIsDark);

  // On auto the label follows the system as it changes.
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const follow = () => setSystemDark(mq.matches);
    mq.addEventListener("change", follow);
    return () => mq.removeEventListener("change", follow);
  }, []);

  const shown = choice === "auto" ? (systemDark ? "dark" : "light") : choice;
  return (
    <RailButton
      label={choice === "auto" ? `${LABEL[shown]} (auto)` : LABEL[shown]}
      icon={ICON[choice]}
      onClick={() => {
        const next = NEXT[choice];
        storeTheme(next);
        applyTheme(next);
        setChoice(next);
      }}
    />
  );
}
