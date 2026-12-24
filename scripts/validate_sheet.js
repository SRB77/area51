#!/usr/bin/env node
/**
 * Validates a normalized sheet JSON file before seeding into Supabase.
 *
 * Usage:
 *   node scripts/validate_sheet.js [path/to/sheet.json] [--expected-count 455] [--check-links] [--concurrency 5]
 *
 * Defaults:
 *   - File: data/sheets/striver_a2z.v1.0.json
 *   - Structural errors (gaps, invalid URLs, bad difficulty/platform) exit with code 1.
 *   - Count mismatch vs --expected-count (default 455) warns without failing.
 *   - Live HTTP link checks are opt-in via --check-links.
 */

import fs from "node:fs";
import path from "node:path";

const DEFAULT_FILE = "data/sheets/striver_a2z.v1.0.json";
const DEFAULT_EXPECTED_COUNT = 455;
const VALID_DIFFICULTIES = new Set(["Basic", "Easy", "Medium", "Hard"]);
const VALID_PLATFORMS = new Set(["leetcode", "tuf", "gfg"]);
const PLATFORM_DOMAINS = {
  leetcode: "leetcode.com",
  tuf: "takeuforward.org",
  gfg: "geeksforgeeks.org",
};

function parseArgs(argv) {
  let filePath = DEFAULT_FILE;
  let expectedCount = DEFAULT_EXPECTED_COUNT;
  let checkLinks = false;
  let concurrency = 5;

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--check-links") {
      checkLinks = true;
    } else if (arg === "--expected-count" && argv[i + 1]) {
      expectedCount = Number.parseInt(argv[++i], 10);
    } else if (arg === "--concurrency" && argv[i + 1]) {
      concurrency = Math.max(1, Number.parseInt(argv[++i], 10) || 5);
    } else if (!arg.startsWith("--")) {
      filePath = arg;
    }
  }

  return { filePath, expectedCount, checkLinks, concurrency };
}

function isValidHttpsUrl(value) {
  if (typeof value !== "string" || !value.startsWith("https://")) return false;
  try {
    const parsed = new URL(value);
    return parsed.protocol === "https:" && Boolean(parsed.hostname);
  } catch {
    return false;
  }
}

function extractLeetCodeSlug(url) {
  if (!isValidHttpsUrl(url)) return null;
  const match = url.match(/leetcode\.com\/problems\/([^/?#]+)/i);
  return match ? match[1].toLowerCase().replace(/\/+$/, "") : null;
}

async function checkUrl(url, timeoutMs = 8000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    let res = await fetch(url, {
      method: "HEAD",
      redirect: "follow",
      signal: controller.signal,
    });
    if (res.status === 405 || res.status === 403) {
      res = await fetch(url, {
        method: "GET",
        redirect: "follow",
        signal: controller.signal,
      });
    }
    return { url, status: res.status, ok: res.ok || res.status === 403 || res.status === 429 };
  } catch (err) {
    return { url, status: 0, ok: false, error: err?.name || String(err) };
  } finally {
    clearTimeout(timer);
  }
}

async function runLinkChecks(urls, concurrency) {
  const results = [];
  let cursor = 0;

  async function worker() {
    while (cursor < urls.length) {
      const idx = cursor++;
      results[idx] = await checkUrl(urls[idx]);
    }
  }

  await Promise.all(
    Array.from({ length: Math.min(concurrency, urls.length) }, () => worker())
  );
  return results;
}

function printBreakdown(items) {
  const steps = new Set();
  const lecs = new Set();
  const platforms = { leetcode: 0, tuf: 0, gfg: 0 };
  const difficulties = { Basic: 0, Easy: 0, Medium: 0, Hard: 0 };
  let lcCount = 0;
  let tufCount = 0;
  let gfgCount = 0;
  let ytCount = 0;

  for (const item of items) {
    steps.add(item.step_number);
    lecs.add(`${item.step_number}.${item.lec_number}`);
    if (item.primary_platform in platforms) platforms[item.primary_platform] += 1;
    if (item.difficulty in difficulties) difficulties[item.difficulty] += 1;
    if (item.leetcode_url) lcCount += 1;
    if (item.tuf_url) tufCount += 1;
    if (item.gfg_url) gfgCount += 1;
    if (item.youtube_url) ytCount += 1;
  }

  console.log("\n=== Sheet Summary ===");
  console.log(`Problems       : ${items.length}`);
  console.log(`Steps / Lecs   : ${steps.size} steps / ${lecs.size} lectures`);
  console.log(`Primary        : leetcode=${platforms.leetcode}, tuf=${platforms.tuf}, gfg=${platforms.gfg}`);
  console.log(`Link coverage  : leetcode=${lcCount}, tuf=${tufCount}, gfg=${gfgCount}, youtube=${ytCount}`);
  console.log(`Difficulties   : Basic=${difficulties.Basic}, Easy=${difficulties.Easy}, Medium=${difficulties.Medium}, Hard=${difficulties.Hard}`);
}

async function main() {
  const { filePath, expectedCount, checkLinks, concurrency } = parseArgs(process.argv.slice(2));
  const resolved = path.resolve(filePath);

  if (!fs.existsSync(resolved)) {
    console.error(`Error: Sheet file not found: ${resolved}`);
    console.error("Run scripts/extract_a2z.py first to generate it.");
    process.exit(1);
  }

  let doc;
  try {
    doc = JSON.parse(fs.readFileSync(resolved, "utf8"));
  } catch (err) {
    console.error(`Error: Failed to parse JSON in ${resolved}: ${err.message}`);
    process.exit(1);
  }

  const errors = [];
  const warnings = [];

  const sheet = doc?.sheet;
  const items = doc?.items;

  if (!sheet || typeof sheet !== "object") {
    errors.push("Missing top-level 'sheet' metadata object.");
  } else {
    for (const field of ["slug", "name", "source_name", "version"]) {
      if (typeof sheet[field] !== "string" || !sheet[field].trim()) {
        errors.push(`sheet.${field} must be a non-empty string.`);
      }
    }
    if (!Number.isInteger(sheet.total_problems) || sheet.total_problems < 1) {
      errors.push("sheet.total_problems must be a positive integer.");
    }
  }

  if (!Array.isArray(items) || items.length === 0) {
    errors.push("Top-level 'items' must be a non-empty array.");
  } else {
    if (sheet && Number.isInteger(sheet.total_problems) && items.length !== sheet.total_problems) {
      errors.push(
        `items.length (${items.length}) does not match sheet.total_problems (${sheet.total_problems}).`
      );
    }

    if (Number.isFinite(expectedCount) && items.length !== expectedCount) {
      warnings.push(
        `Total count is ${items.length} (expected reference count: ${expectedCount}). Confirm if Take You Forward updated the sheet.`
      );
    }

    const seenOrders = new Set();
    const seenSlugs = new Map();
    const seenKeys = new Map();
    let prevStep = 0;

    items.forEach((item, idx) => {
      const label = `items[${idx}] (order=${item?.order_index}, title=${JSON.stringify(item?.title)})`;
      const expectedOrder = idx + 1;

      if (item.order_index !== expectedOrder) {
        errors.push(`${label}: expected sequential order_index ${expectedOrder}, got ${item.order_index}.`);
      }
      if (seenOrders.has(item.order_index)) {
        errors.push(`${label}: duplicate order_index ${item.order_index}.`);
      }
      seenOrders.add(item.order_index);

      if (!Number.isInteger(item.step_number) || item.step_number < 1) {
        errors.push(`${label}: step_number must be a positive integer.`);
      } else if (item.step_number < prevStep) {
        errors.push(`${label}: step_number went backwards (${item.step_number} after ${prevStep}).`);
      } else {
        prevStep = item.step_number;
      }

      if (!Number.isInteger(item.lec_number) || item.lec_number < 1) {
        errors.push(`${label}: lec_number must be a positive integer.`);
      }

      for (const strField of ["step_title", "lec_title", "title", "canonical_key"]) {
        if (typeof item[strField] !== "string" || !item[strField].trim()) {
          errors.push(`${label}: ${strField} must be a non-empty string.`);
        }
      }

      if (!VALID_DIFFICULTIES.has(item.difficulty)) {
        errors.push(
          `${label}: invalid difficulty '${item.difficulty}' (expected Basic | Easy | Medium | Hard).`
        );
      }

      if (!VALID_PLATFORMS.has(item.primary_platform)) {
        errors.push(
          `${label}: invalid primary_platform '${item.primary_platform}' (expected leetcode | tuf | gfg).`
        );
      }

      // Required practice URL & domain match
      if (!isValidHttpsUrl(item.practice_url)) {
        errors.push(`${label}: practice_url must be a valid https:// URL (got ${JSON.stringify(item.practice_url)}).`);
      } else if (PLATFORM_DOMAINS[item.primary_platform]) {
        const host = new URL(item.practice_url).hostname.toLowerCase();
        const expectedDomain = PLATFORM_DOMAINS[item.primary_platform];
        if (!host.includes(expectedDomain)) {
          errors.push(
            `${label}: practice_url host '${host}' does not match primary_platform '${item.primary_platform}' (${expectedDomain}).`
          );
        }
      }

      // Validate all optional URLs when present
      for (const urlField of ["leetcode_url", "tuf_url", "gfg_url", "youtube_url", "article_url"]) {
        const val = item[urlField];
        if (val !== null && val !== undefined && !isValidHttpsUrl(val)) {
          errors.push(`${label}: ${urlField} must be null or a valid https:// URL (got ${JSON.stringify(val)}).`);
        }
      }

      if (item.leetcode_url) {
        const urlSlug = extractLeetCodeSlug(item.leetcode_url);
        if (!urlSlug) {
          warnings.push(`${label}: leetcode_url does not match /problems/<slug> pattern.`);
        } else if (item.leetcode_slug !== urlSlug) {
          errors.push(
            `${label}: leetcode_slug '${item.leetcode_slug}' does not match URL slug '${urlSlug}'.`
          );
        }
      }

      if (item.leetcode_slug) {
        const prev = seenSlugs.get(item.leetcode_slug);
        if (prev !== undefined) {
          warnings.push(
            `Duplicate leetcode_slug '${item.leetcode_slug}' at order_index ${prev} and ${item.order_index}.`
          );
        } else {
          seenSlugs.set(item.leetcode_slug, item.order_index);
        }
      }

      if (item.canonical_key) {
        const prev = seenKeys.get(item.canonical_key);
        if (prev !== undefined) {
          warnings.push(
            `Duplicate canonical_key '${item.canonical_key}' at order_index ${prev} and ${item.order_index}.`
          );
        } else {
          seenKeys.set(item.canonical_key, item.order_index);
        }
      }

      if (!item.leetcode_url && !item.tuf_url) {
        warnings.push(`${label}: missing both leetcode_url and tuf_url.`);
      }
      if (!item.youtube_url) {
        warnings.push(`${label}: missing youtube_url.`);
      }
    });

    printBreakdown(items);

    if (checkLinks) {
      const urlSet = new Set();
      for (const item of items) {
        for (const f of ["practice_url", "leetcode_url", "tuf_url", "gfg_url", "youtube_url"]) {
          if (isValidHttpsUrl(item[f])) urlSet.add(item[f]);
        }
      }
      const urls = [...urlSet];
      console.log(`\nChecking ${urls.length} unique URLs (concurrency=${concurrency})...`);
      const results = await runLinkChecks(urls, concurrency);
      const broken = results.filter((r) => !r.ok);
      if (broken.length > 0) {
        warnings.push(`${broken.length} link(s) failed reachability checks (see sample below).`);
        for (const b of broken.slice(0, 15)) {
          console.warn(`  [BROKEN] status=${b.status} ${b.url} ${b.error || ""}`);
        }
      } else {
        console.log("All checked URLs responded cleanly (or returned 403/429 bot gates).");
      }
    }
  }

  console.log(`\nValidation finished: ${errors.length} error(s), ${warnings.length} warning(s).`);

  if (warnings.length > 0) {
    console.log("\nWarnings (first 20):");
    for (const w of warnings.slice(0, 20)) console.warn(`  - ${w}`);
    if (warnings.length > 20) console.warn(`  ... and ${warnings.length - 20} more.`);
  }

  if (errors.length > 0) {
    console.error("\nErrors (first 25):");
    for (const e of errors.slice(0, 25)) console.error(`  - ${e}`);
    if (errors.length > 25) console.error(`  ... and ${errors.length - 25} more.`);
    process.exit(1);
  }

  console.log("Sheet JSON passed structural validation.");
}

main();
