#!/usr/bin/env node
/**
 * Static frontend, CSP, Service Worker, delegated-event, and i18n gate (#83, #85).
 * Runs in CI (`frontend` job) with zero external npm dependencies.
 */

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT = path.resolve(__dirname, "..");

const JS_DIR = path.join(ROOT, "engramvault/web/static/js");
const STATIC_DIR = path.join(ROOT, "engramvault/web/static");
const SW_PATH = path.join(STATIC_DIR, "service-worker.js");
const TEMPLATES_DIR = path.join(ROOT, "engramvault/web/templates");
const CONFIG_PATH = path.join(ROOT, "engramvault/config.py");
const EN_LOCALE = path.join(ROOT, "engramvault/i18n/locales/en.json");
const IT_LOCALE = path.join(ROOT, "engramvault/i18n/locales/it.json");

const errors = [];

function walkFiles(dir, ext) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...walkFiles(full, ext));
    } else if (entry.name.endsWith(ext)) {
      out.push(full);
    }
  }
  return out.sort();
}

// 1. JS syntax check across all vanilla JS files + Service Worker
const jsFiles = [...walkFiles(JS_DIR, ".js"), SW_PATH];
for (const file of jsFiles) {
  try {
    execFileSync(process.execPath, ["--check", file], { stdio: "pipe" });
  } catch (err) {
    errors.push(`JS syntax error in ${path.relative(ROOT, file)}: ${err.stderr?.toString() || err.message}`);
  }
}

// 2. CSP compliance: zero inline <script> blocks in templates, zero inline on*= handlers
const htmlFiles = walkFiles(TEMPLATES_DIR, ".html");
const inlineScriptRe = /<script(?![^>]*\bsrc=)[^>]*>/gi;
const inlineHandlerRe = /\bon(?:click|submit|change|input|keydown|keyup|keypress|focus|blur|load|error|mouseover|mouseout|mousedown|mouseup)\s*=\s*["']/gi;

for (const file of htmlFiles) {
  const text = fs.readFileSync(file, "utf8");
  if (inlineScriptRe.test(text)) {
    errors.push(`Inline <script> found in ${path.relative(ROOT, file)}`);
  }
  inlineScriptRe.lastIndex = 0;
  const handlerMatches = text.match(inlineHandlerRe);
  if (handlerMatches) {
    errors.push(`Inline event handler(s) in ${path.relative(ROOT, file)}: ${handlerMatches.join(", ")}`);
  }
}

for (const file of walkFiles(JS_DIR, ".js")) {
  const text = fs.readFileSync(file, "utf8");
  const handlerMatches = text.match(inlineHandlerRe);
  if (handlerMatches) {
    errors.push(`Inline event handler(s) in ${path.relative(ROOT, file)}: ${handlerMatches.join(", ")}`);
  }
}

// 3. Service Worker precache asset existence + UI_VERSION alignment
const configText = fs.readFileSync(CONFIG_PATH, "utf8");
const uiVersionMatch = configText.match(/^UI_VERSION\s*=\s*["']([^"']+)["']/m);
if (!uiVersionMatch) {
  errors.push("Unable to parse UI_VERSION from engramvault/config.py");
} else {
  const uiVersion = uiVersionMatch[1];
  const swText = fs.readFileSync(SW_PATH, "utf8");
  if (!swText.includes(`engramvault-shell-v${uiVersion}`)) {
    errors.push(`service-worker.js CACHE_NAME does not match UI_VERSION (${uiVersion})`);
  }
  const precacheBlock = swText.match(/PRECACHE_ASSETS\s*=\s*\[([\s\S]*?)\]/);
  if (!precacheBlock) {
    errors.push("PRECACHE_ASSETS array not found in service-worker.js");
  } else {
    const assetRe = /['"]([^'"]+)['"]/g;
    let m;
    while ((m = assetRe.exec(precacheBlock[1])) !== null) {
      const urlPath = m[1];
      if (urlPath.startsWith("/static/")) {
        const diskPath = path.join(STATIC_DIR, urlPath.slice("/static/".length));
        if (!fs.existsSync(diskPath)) {
          errors.push(`Missing PRECACHE_ASSETS file on disk: ${urlPath}`);
        }
      }
    }
  }
}

// 4. Delegated action name validation against core_query.js dispatch maps
const coreQueryText = fs.readFileSync(path.join(JS_DIR, "core_query.js"), "utf8");
function parseActionKeys(mapName) {
  const blockMatch = coreQueryText.match(new RegExp(`const\\s+${mapName}\\s*=\\s*\\{([\\s\\S]*?)\\n\\s*\\};`));
  if (!blockMatch) {
    errors.push(`Could not parse ${mapName} map in core_query.js`);
    return new Set();
  }
  const keys = new Set();
  const keyRe = /^\s*([A-Za-z0-9_]+)\s*:/gm;
  let m;
  while ((m = keyRe.exec(blockMatch[1])) !== null) {
    keys.add(m[1]);
  }
  return keys;
}

const actionMaps = {
  "data-click": parseActionKeys("CLICK_ACTIONS"),
  "data-enter": parseActionKeys("CLICK_ACTIONS"),
  "data-change": parseActionKeys("CHANGE_ACTIONS"),
  "data-input": parseActionKeys("INPUT_ACTIONS"),
  "data-submit": parseActionKeys("SUBMIT_ACTIONS"),
};

for (const file of [...htmlFiles, ...walkFiles(JS_DIR, ".js")]) {
  const text = fs.readFileSync(file, "utf8");
  for (const [attr, validKeys] of Object.entries(actionMaps)) {
    const re = new RegExp(`${attr}=["']([A-Za-z0-9_]+)["']`, "g");
    let m;
    while ((m = re.exec(text)) !== null) {
      if (!validKeys.has(m[1])) {
        errors.push(`Unregistered ${attr}="${m[1]}" in ${path.relative(ROOT, file)}`);
      }
    }
  }
}

// 5. i18n key completeness across templates
const enKeys = new Set(Object.keys(JSON.parse(fs.readFileSync(EN_LOCALE, "utf8")).ui || {}));
const itKeys = new Set(Object.keys(JSON.parse(fs.readFileSync(IT_LOCALE, "utf8")).ui || {}));
for (const file of htmlFiles) {
  const text = fs.readFileSync(file, "utf8");
  const keyRe = /data-i18n(?:-placeholder)?=["']([^"']+)["']/g;
  let m;
  while ((m = keyRe.exec(text)) !== null) {
    const key = m[1];
    if (!enKeys.has(key)) errors.push(`Missing EN i18n key '${key}' referenced in ${path.relative(ROOT, file)}`);
    if (!itKeys.has(key)) errors.push(`Missing IT i18n key '${key}' referenced in ${path.relative(ROOT, file)}`);
  }
}

if (errors.length > 0) {
  console.error(`Frontend validation failed (${errors.length} issue(s)):`);
  for (const e of errors) console.error(`  - ${e}`);
  process.exit(1);
}

console.log(
  `Frontend check OK: ${jsFiles.length} JS files parsed, ${htmlFiles.length} templates verified (CSP, SW, delegated events, i18n).`
);
