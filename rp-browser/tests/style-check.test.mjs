import { describe, expect, it } from "vitest";
import {
  classTokens,
  cssLiterals,
  importantUses,
  inlineStyles,
  isTailwindism,
  moduleReads,
  stackProblems,
} from "../scripts/style-check.mjs";

describe("style-check", () => {
  it("finds literals outside comments and media conditions", () => {
    const css = `/* 4px in a comment */\n@media (max-width: 480px) {\n  .a { padding: 4px; color: #fff; }\n}\n.b { margin: 0.5rem; border-color: rgba(0, 0, 0, 0.1); }`;
    expect(cssLiterals(css).map((x) => x.text)).toEqual(["4px", "#fff", "0.5rem", "rgba(0"]);
  });

  it("allows !important only in a reduced-motion block", () => {
    const css = `@media (prefers-reduced-motion: reduce) { * { transition: none !important; } }\n.a { color: red !important; }`;
    expect(importantUses(css)).toEqual([{ line: 2 }]);
  });

  it("allows inline styles that only set custom properties", () => {
    expect(inlineStyles(`<div style={{ "--w": w }} />`)).toEqual([]);
    expect(inlineStyles(`<div style={{ width: w }} />`)).toHaveLength(1);
  });

  it("reads class names, skipping comparisons, comments and template fragments", () => {
    const tsx = [
      `// <div className="commented">`,
      `<div className="a b" />`,
      `<div className={on ? "c" : "d"} />`,
      `<div className={navClass(page === "validate")} />`,
      "<div className={`e modal--${size}`} />",
    ].join("\n");
    expect(classTokens(tsx).map((x) => x.cls)).toEqual(["a", "b", "e", "c", "d"]);
  });

  it("reads CSS-module classes without matching the import path", () => {
    const tsx = `import manage from "../manage.module.css";\n<div className={manage.row} />`;
    expect(moduleReads(tsx)).toEqual([{ line: 2, module: "../manage.module.css", cls: "row" }]);
  });

  it("knows Tailwind's class names from ours", () => {
    expect(isTailwindism("bg-blue-500")).toBe(true);
    expect(isTailwindism("hover:underline")).toBe(true);
    expect(isTailwindism("w-[12px]")).toBe(true);
    expect(isTailwindism("px-6")).toBe(false);
    expect(isTailwindism("btn--primary")).toBe(false);
  });

  it("checks the stack", () => {
    const ok = { dependencies: { react: "^19", "react-dom": "^19", "react-router": "^7" }, devDependencies: { typescript: "~5.9", vite: "^8" } };
    expect(stackProblems(ok)).toEqual([]);
    expect(stackProblems({ ...ok, dependencies: { ...ok.dependencies, tailwindcss: "^4" } })).toEqual(["tailwindcss is not allowed"]);
  });
});
