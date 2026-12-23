#!/usr/bin/env node
/*
 * style-check: every style reference goes through one place.
 *
 * One copy, kept here in rp-browser. rp-browser runs it on itself; a host
 * that builds on rp-browser (Prosopia) runs this same file on its own
 * frontend, from its researcher-profiles checkout.
 *
 * Checks:
 *   tokens     no hex, rgb()/rgba() number, px or rem literal in CSS outside
 *              the token files (media-query conditions excepted: a custom
 *              property cannot be used there).
 *   inline     no inline style={{ ... }} in .tsx unless every key is a custom
 *              property (--x), which is how a value reaches a stylesheet.
 *   important  no !important, except inside @media (prefers-reduced-motion).
 *   frameworks no Tailwind or Bootstrap: neither as a dependency, an import,
 *              nor Tailwind-style class names (color scales, state variants,
 *              arbitrary [values]).
 *   classes    every static className token resolves to a selector in a
 *              stylesheet the app loads, and every `styles.x` read from a CSS
 *              module names a class that module defines.
 *   stack      React and React DOM 19, React Router 7, TypeScript 5.9, Vite 8.
 *
 * Usage:
 *   node scripts/style-check.mjs [--path DIR] [--warn-only] [--limit N]
 *
 *   --path DIR    the project to check (default: the current directory)
 *   --warn-only   report everything, always exit 0 (while literals remain)
 *   --limit N     findings listed per check (default 20; counts are always whole)
 *
 * Configuration, in the project's package.json under "styleCheck" (paths are
 * relative to the project):
 *   {
 *     "src": ["src"],                       // where .tsx/.ts/.css are checked
 *     "tokens": ["src/styles/tokens.css"],  // the files literals may live in
 *     "styles": [],                         // other stylesheet dirs whose classes count
 *     "exclude": ["src/vendor/"],           // path prefixes never checked
 *     "ignoreClasses": []                   // class names defined elsewhere
 *   }
 */

import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

/* ---------------------------------------------------------------- files */

function walk(dir, exts, out = []) {
  let entries;
  try {
    entries = readdirSync(dir);
  } catch {
    return out;
  }
  for (const name of entries) {
    if (name === "node_modules" || name === "dist" || name.startsWith(".")) continue;
    const full = join(dir, name);
    if (statSync(full).isDirectory()) walk(full, exts, out);
    else if (exts.some((e) => name.endsWith(e))) out.push(full);
  }
  return out;
}

function lineOf(text, index) {
  let n = 1;
  for (let i = 0; i < index; i++) if (text.charCodeAt(i) === 10) n++;
  return n;
}

/** Comments blanked to spaces, so positions and line numbers still hold. */
export function stripCssComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " "));
}

/** Block comments and whole-line // comments blanked, positions kept. */
export function stripJsComments(src) {
  const blank = (m) => m.replace(/[^\n]/g, " ");
  return src.replace(/\/\*[\s\S]*?\*\//g, blank).replace(/^\s*\/\/.*$/gm, blank);
}

/* --------------------------------------------------------------- checks */

const HEX = /#[0-9a-fA-F]{3,8}\b/g;
const RGB_NUM = /\brgba?\(\s*\d/g;
const LENGTH = /(?<![\w-])-?\d*\.?\d+(px|rem)\b/g;

/** Literal values in a stylesheet: [{line, text}]. */
export function cssLiterals(css) {
  const clean = stripCssComments(css);
  const found = [];
  for (const re of [HEX, RGB_NUM, LENGTH]) {
    re.lastIndex = 0;
    let m;
    while ((m = re.exec(clean))) {
      const lineStart = clean.lastIndexOf("\n", m.index) + 1;
      const lineEnd = clean.indexOf("\n", m.index);
      const line = clean.slice(lineStart, lineEnd === -1 ? undefined : lineEnd);
      if (/^\s*@(media|container)\b/.test(line)) continue;
      found.push({ at: m.index, line: lineOf(clean, m.index), text: m[0] });
    }
  }
  return found.sort((a, b) => a.at - b.at).map(({ line, text }) => ({ line, text }));
}

/** !important outside a reduced-motion block: [{line}]. */
export function importantUses(css) {
  const clean = stripCssComments(css);
  // The spans of every reduced-motion block, from its @media to its own close.
  const exempt = [];
  for (const m of clean.matchAll(/@media\s*\(prefers-reduced-motion[^{]*\{/g)) {
    let depth = 1;
    let i = m.index + m[0].length;
    for (; i < clean.length && depth > 0; i++) {
      if (clean[i] === "{") depth++;
      else if (clean[i] === "}") depth--;
    }
    exempt.push([m.index, i]);
  }
  const found = [];
  for (const m of clean.matchAll(/!important/g)) {
    if (exempt.some(([a, b]) => m.index > a && m.index < b)) continue;
    found.push({ line: lineOf(clean, m.index) });
  }
  return found;
}

/** Inline style objects with a key that is not a custom property: [{line}]. */
export function inlineStyles(source) {
  const tsx = stripJsComments(source);
  const found = [];
  const re = /style=\{\{([\s\S]*?)\}\}/g;
  let m;
  while ((m = re.exec(tsx))) {
    const keys = [...m[1].matchAll(/(?:^|,)\s*(["']?)([\w-]+)\1\s*:/g)].map((k) => k[2]);
    if (keys.length === 0 || keys.some((k) => !k.startsWith("--"))) {
      found.push({ line: lineOf(tsx, m.index) });
    }
  }
  return found;
}

const TAILWIND_COLOR =
  /^(?:[a-z]+:)*(?:bg|text|border|ring|fill|stroke|from|to|via|divide|outline|shadow)-(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|white|black)(?:-\d{2,3})?(?:\/\d+)?$/;

/** A class name only Tailwind would write. */
export function isTailwindism(cls) {
  return (
    TAILWIND_COLOR.test(cls) ||
    /^(?:hover|focus|active|disabled|dark|sm|md|lg|xl|2xl|group-hover|peer-[\w-]+):/.test(cls) ||
    /\[[^\]]*\]/.test(cls)
  );
}

/** Static class names in className attributes and navClass-style strings: [{line, cls}]. */
export function classTokens(source) {
  const tsx = stripJsComments(source);
  const found = [];
  const push = (str, index) => {
    for (const cls of str.split(/\s+/)) {
      if (cls && /^[A-Za-z_-][\w:/[\].-]*$/.test(cls)) found.push({ line: lineOf(tsx, index), cls });
    }
  };
  // className="a b" and className={"a b"}
  for (const m of tsx.matchAll(/className=(?:\{\s*)?(["'])([^"'{}]*)\1/g)) push(m[2], m.index);
  // className={`a ${x} b`}: the static parts only.
  for (const m of tsx.matchAll(/className=\{`([^`]*)`\}/g)) {
    // A word touching an interpolation is a fragment (modal--${size}), not a class.
    push(m[1].replace(/\S*\$\{[^}]*\}\S*/g, " "), m.index);
  }
  // className={cond ? "a" : "b"} and {cond && "a"}: strings that are the
  // branches, never the operands of a comparison.
  for (const m of tsx.matchAll(/className=\{([^}]*)\}/g)) {
    for (const s of m[1].matchAll(/(?:\?|:|&&|\|\|)\s*(["'])([\w\s-]+)\1/g)) push(s[2], m.index);
  }
  return found;
}

/** Class selectors a stylesheet defines. */
export function definedClasses(css) {
  const out = new Set();
  const clean = stripCssComments(css).replace(/\{[^{}]*\}/g, "{}");
  for (const m of clean.matchAll(/\.(-?[_a-zA-Z][\w-]*)/g)) out.add(m[1]);
  return out;
}

/** `X.name` / `X["name"]` reads of each CSS-module import: [{line, module, cls}]. */
export function moduleReads(source) {
  const found = [];
  const code = stripJsComments(source);
  // Reads are looked for with the import lines blanked, so a module named
  // `manage` never matches its own path "../manage.module.css".
  const tsx = code.replace(/^import\s.*$/gm, (m) => m.replace(/[^\n]/g, " "));
  for (const imp of code.matchAll(/import\s+(\w+)\s+from\s+["']([^"']+\.module\.css)["']/g)) {
    const [, name, path] = imp;
    const re = new RegExp(`\\b${name}(?:\\.([A-Za-z_][\\w]*)|\\[\\s*["']([\\w-]+)["']\\s*\\])`, "g");
    for (const m of tsx.matchAll(re)) {
      found.push({ line: lineOf(tsx, m.index), module: path, cls: m[1] ?? m[2] });
    }
  }
  return found;
}

/** Stack requirements as {dep: test}; banned deps. */
const STACK = {
  react: (v) => /^\^?19/.test(v),
  "react-dom": (v) => /^\^?19/.test(v),
  "react-router": (v) => /^\^?7/.test(v),
  typescript: (v) => /^[~^]?5\.9/.test(v),
  vite: (v) => /^\^?8/.test(v),
};
const BANNED = ["tailwindcss", "bootstrap", "postcss", "autoprefixer", "react-bootstrap"];

export function stackProblems(pkg) {
  const deps = { ...pkg.dependencies, ...pkg.devDependencies };
  const out = [];
  for (const [dep, ok] of Object.entries(STACK)) {
    if (!(dep in deps)) out.push(`${dep} is missing`);
    else if (!ok(deps[dep])) out.push(`${dep} ${deps[dep]} is outside the stack`);
  }
  for (const dep of BANNED) if (dep in deps) out.push(`${dep} is not allowed`);
  return out;
}

/* ------------------------------------------------------------------ run */

export function check(root) {
  const pkgPath = join(root, "package.json");
  const pkg = JSON.parse(readFileSync(pkgPath, "utf8"));
  const cfg = {
    src: ["src"],
    tokens: ["src/styles/tokens.css"],
    styles: [],
    exclude: [],
    ignoreClasses: [],
    ...(pkg.styleCheck ?? {}),
  };
  const abs = (p) => resolve(root, p);
  const excluded = (f) => cfg.exclude.some((e) => f.startsWith(abs(e)));
  const tokenFiles = new Set(cfg.tokens.map(abs));
  const srcFiles = cfg.src.flatMap((d) => walk(abs(d), [".tsx", ".ts", ".css"])).filter((f) => !excluded(f));
  const css = srcFiles.filter((f) => f.endsWith(".css"));
  const tsx = srcFiles.filter((f) => f.endsWith(".tsx") || f.endsWith(".ts"));
  const rel = (f) => relative(root, f);
  const results = { tokens: [], inline: [], important: [], frameworks: [], classes: [], stack: [] };

  for (const f of css) {
    const text = readFileSync(f, "utf8");
    if (!tokenFiles.has(f)) {
      for (const x of cssLiterals(text)) results.tokens.push(`${rel(f)}:${x.line} ${x.text}`);
    }
    for (const x of importantUses(text)) results.important.push(`${rel(f)}:${x.line}`);
    if (/@import\s+["'][^"']*(tailwind|bootstrap)/.test(text)) results.frameworks.push(`${rel(f)} imports a framework`);
  }

  // Every global class any loaded stylesheet defines: the project's own, the
  // extra dirs, and CSS modules' :global() selectors.
  const globalCss = [...css, ...cfg.styles.flatMap((d) => walk(abs(d), [".css"]))];
  const globals = new Set(cfg.ignoreClasses);
  for (const f of globalCss) {
    const text = readFileSync(f, "utf8");
    if (f.endsWith(".module.css")) {
      for (const m of text.matchAll(/:global\(\s*\.([\w-]+)/g)) globals.add(m[1]);
    } else {
      for (const c of definedClasses(text)) globals.add(c);
    }
  }

  for (const f of tsx) {
    const text = readFileSync(f, "utf8");
    if (f.endsWith(".tsx")) for (const x of inlineStyles(text)) results.inline.push(`${rel(f)}:${x.line}`);
    if (/from\s+["'](?:tailwindcss|bootstrap|react-bootstrap)/.test(text)) {
      results.frameworks.push(`${rel(f)} imports a framework`);
    }
    for (const { line, cls } of classTokens(text)) {
      if (isTailwindism(cls)) results.frameworks.push(`${rel(f)}:${line} ${cls}`);
      else if (!globals.has(cls)) results.classes.push(`${rel(f)}:${line} .${cls} is in no stylesheet`);
    }
    for (const { line, module, cls } of moduleReads(text)) {
      const path = resolve(dirname(f), module);
      if (!existsSync(path)) {
        results.classes.push(`${rel(f)}:${line} ${module} does not exist`);
        continue;
      }
      if (!definedClasses(readFileSync(path, "utf8")).has(cls)) {
        results.classes.push(`${rel(f)}:${line} ${module} has no .${cls}`);
      }
    }
  }

  for (const p of stackProblems(pkg)) results.stack.push(p);
  for (const dep of BANNED) {
    if (dep in { ...pkg.dependencies, ...pkg.devDependencies }) results.frameworks.push(`${dep} in package.json`);
  }
  return results;
}

function main() {
  const argv = process.argv.slice(2);
  const opt = (name) => {
    const i = argv.indexOf(name);
    return i === -1 ? null : argv[i + 1];
  };
  const root = resolve(opt("--path") ?? process.cwd());
  const limit = Number(opt("--limit") ?? 20);
  const warnOnly = argv.includes("--warn-only");
  const results = check(root);
  let total = 0;
  for (const [name, items] of Object.entries(results)) {
    total += items.length;
    const mark = items.length ? "✗" : "✓";
    console.log(`${mark} ${name}: ${items.length}`);
    for (const item of items.slice(0, limit)) console.log(`    ${item}`);
    if (items.length > limit) console.log(`    … and ${items.length - limit} more`);
  }
  console.log(total ? `\n${total} finding(s)${warnOnly ? " (warn-only)" : ""}` : "\nAll clear");
  process.exit(total && !warnOnly ? 1 : 0);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main();
