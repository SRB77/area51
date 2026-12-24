#!/usr/bin/env node
/**
 * Idempotently seeds a validated sheet JSON file into Supabase PostgreSQL:
 *   1. Upserts `sheets` (conflict on `slug`)
 *   2. Upserts `problems` (conflict on `canonical_key`) preserving UUIDs
 *   3. Upserts `sheet_items` (conflict on `sheet_id,order_index`)
 *
 * Usage:
 *   node scripts/seed_sheet.js [path/to/sheet.json] [--dry-run]
 *
 * Environment variables (read from .env if present):
 *   SUPABASE_URL
 *   SUPABASE_SERVICE_ROLE_KEY   (service role key required to bypass RLS for seeding)
 *
 * Pass --dry-run to preview the exact records locally with zero Supabase connection.
 */

import fs from "node:fs";
import path from "node:path";

const DEFAULT_FILE = "data/sheets/striver_a2z.v1.0.json";
const BATCH_SIZE = 100;

function loadEnvIfExists() {
  const envPath = path.resolve(".env");
  if (fs.existsSync(envPath) && typeof process.loadEnvFile === "function") {
    process.loadEnvFile(envPath);
  }
}

function parseArgs(argv) {
  let filePath = DEFAULT_FILE;
  let dryRun = false;

  for (const arg of argv) {
    if (arg === "--dry-run") {
      dryRun = true;
    } else if (!arg.startsWith("--")) {
      filePath = arg;
    }
  }

  return { filePath, dryRun };
}

function chunk(list, size) {
  const out = [];
  for (let i = 0; i < list.length; i += size) {
    out.push(list.slice(i, i + size));
  }
  return out;
}

function preparePayloads(doc) {
  const sheet = doc.sheet;
  const items = doc.items;

  if (!sheet || !Array.isArray(items) || items.length === 0) {
    throw new Error("Invalid sheet document: missing 'sheet' metadata or non-empty 'items'.");
  }

  const sheetRow = {
    slug: sheet.slug,
    name: sheet.name,
    description: sheet.description || "",
    source_name: sheet.source_name || "TakeUForward",
    version: sheet.version || "v1.0",
    total_problems: items.length,
    is_active: true,
  };

  // Deduplicate canonical problems while keeping the richest link set
  const problemMap = new Map();
  for (const item of items) {
    const existing = problemMap.get(item.canonical_key);
    const candidate = {
      canonical_key: item.canonical_key,
      title: item.title,
      leetcode_slug: item.leetcode_slug || null,
      difficulty: item.difficulty,
      primary_platform: item.primary_platform,
      practice_url: item.practice_url,
      leetcode_url: item.leetcode_url || null,
      tuf_url: item.tuf_url || null,
      gfg_url: item.gfg_url || null,
      youtube_url: item.youtube_url || null,
      article_url: item.article_url || null,
    };

    if (!existing) {
      problemMap.set(item.canonical_key, candidate);
    } else {
      problemMap.set(item.canonical_key, {
        ...existing,
        leetcode_url: existing.leetcode_url || candidate.leetcode_url,
        tuf_url: existing.tuf_url || candidate.tuf_url,
        gfg_url: existing.gfg_url || candidate.gfg_url,
        youtube_url: existing.youtube_url || candidate.youtube_url,
        article_url: existing.article_url || candidate.article_url,
      });
    }
  }

  const problemRows = [...problemMap.values()];
  return { sheetRow, problemRows, items };
}

async function seedToSupabase({ sheetRow, problemRows, items }) {
  const supabaseUrl = process.env.SUPABASE_URL;
  const serviceRoleKey = process.env.SUPABASE_SERVICE_ROLE_KEY;

  if (!supabaseUrl || !serviceRoleKey) {
    throw new Error(
      "Missing SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY. " +
        "Set them in .env (see .env.example) or run with --dry-run."
    );
  }

  const { createClient } = await import("@supabase/supabase-js");
  const supabase = createClient(supabaseUrl, serviceRoleKey, {
    auth: { persistSession: false, autoRefreshToken: false },
  });

  // 1. Upsert sheet
  console.log(`Upserting sheet '${sheetRow.slug}' (${sheetRow.version})...`);
  const { data: upsertedSheet, error: sheetError } = await supabase
    .from("sheets")
    .upsert(sheetRow, { onConflict: "slug" })
    .select("id, slug, version")
    .single();

  if (sheetError) throw new Error(`Failed to upsert sheet: ${sheetError.message}`);

  // 2. Upsert canonical problems in batches and collect canonical_key -> id map
  console.log(`Upserting ${problemRows.length} canonical problems...`);
  const keyToId = new Map();
  for (const batch of chunk(problemRows, BATCH_SIZE)) {
    const { data, error } = await supabase
      .from("problems")
      .upsert(batch, { onConflict: "canonical_key" })
      .select("id, canonical_key");

    if (error) throw new Error(`Failed to upsert problems batch: ${error.message}`);
    for (const row of data) {
      keyToId.set(row.canonical_key, row.id);
    }
  }

  // 3. Upsert ordered sheet_items
  const sheetItemRows = items.map((item) => {
    const problemId = keyToId.get(item.canonical_key);
    if (!problemId) {
      throw new Error(`Missing problem ID for canonical_key '${item.canonical_key}'.`);
    }
    return {
      sheet_id: upsertedSheet.id,
      problem_id: problemId,
      step_number: item.step_number,
      step_title: item.step_title,
      lec_number: item.lec_number,
      lec_title: item.lec_title,
      order_index: item.order_index,
    };
  });

  console.log(`Upserting ${sheetItemRows.length} sheet_items...`);
  for (const batch of chunk(sheetItemRows, BATCH_SIZE)) {
    const { error } = await supabase
      .from("sheet_items")
      .upsert(batch, { onConflict: "sheet_id,order_index" });

    if (error) throw new Error(`Failed to upsert sheet_items batch: ${error.message}`);
  }

  console.log(
    `Done! Seeded sheet '${upsertedSheet.slug}' (${upsertedSheet.version}) with ` +
      `${problemRows.length} unique problems and ${sheetItemRows.length} ordered items.`
  );
}

async function main() {
  loadEnvIfExists();
  const { filePath, dryRun } = parseArgs(process.argv.slice(2));
  const resolved = path.resolve(filePath);

  if (!fs.existsSync(resolved)) {
    console.error(`Error: Sheet file not found: ${resolved}`);
    console.error("Run scripts/extract_a2z.py first, then validate with scripts/validate_sheet.js.");
    process.exit(1);
  }

  const doc = JSON.parse(fs.readFileSync(resolved, "utf8"));
  const payloads = preparePayloads(doc);

  if (dryRun) {
    const dupes = payloads.items.length - payloads.problemRows.length;
    console.log("=== DRY RUN (no database writes) ===");
    console.log("Sheet row     :", payloads.sheetRow);
    console.log(`Unique probs  : ${payloads.problemRows.length} (${dupes} deduplicated)`);
    console.log(`Sheet items   : ${payloads.items.length}`);
    console.log("Sample problem:", payloads.problemRows[0]);
    return;
  }

  await seedToSupabase(payloads);
}

main().catch((err) => {
  console.error(`Seed failed: ${err.message}`);
  process.exit(1);
});
