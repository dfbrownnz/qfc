// Runs the real server against a temporary copy of the bank, so no real data or answers are touched.
const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const { spawn, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const API = path.join(__dirname, "..");
const SCRIPT = path.join(API, "..", "scripts", "make_legacy_bank.py");
const PORT = 3918;
const BASE = `http://127.0.0.1:${PORT}`;
let dir, bank, reviewFile, server;

function buildBank() {
  const r = spawnSync("python", [SCRIPT, "--out", bank], { encoding: "utf8" });
  assert.equal(r.status, 0, r.stderr);
}
function start() {
  return new Promise((resolve, reject) => {
    server = spawn(process.execPath, ["server.js"], {
      cwd: API, env: { ...process.env, PORT, HOST: "127.0.0.1", BANK_DIR: bank, REVIEW_FILE: reviewFile },
    });
    server.stdout.on("data", (d) => String(d).includes("Legacy bank API") && resolve());
    server.once("exit", (code) => reject(new Error(`server exited early: ${code}`)));
  });
}
function stop() {
  return new Promise((resolve) => {
    server.removeAllListeners("exit");
    server.once("exit", resolve);
    server.kill();
  });
}
const load = async () => (await fetch(`${BASE}/review`)).json();
const put = (url, body) =>
  fetch(BASE + url, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const find = (list, id) => list.find((x) => x.id === id);

before(async () => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "review-"));
  bank = path.join(dir, "bank");
  reviewFile = path.join(dir, "reviews", "gold_review.json");
  buildBank();
  await start();
});
after(async () => {
  await stop();
  fs.rmSync(dir, { recursive: true, force: true });
});

test("lists every column and gap, with an explanation for each one that must be reviewed", async () => {
  const { columns, gaps, fields } = await load();
  assert.equal(fields.length, 129);
  assert.equal(columns.length, 118);
  const required = columns.filter((c) => c.required);
  assert.equal(required.length, 30);
  assert.ok(required.every((c) => c.note));
  assert.equal(gaps.length, 33);
  assert.ok(gaps.every((g) => g.reason));
  assert.ok(find(columns, "TRDX_POSN.LE_CD").sample.values.includes("US01"));
});

test("answers survive a restart and a database reset", async () => {
  const { columns, gaps } = await load();
  const col = find(columns, "TRDX_POSN.LE_CD");
  const gap = find(gaps, "SA.2");
  assert.equal((await put("/review/columns/TRDX_POSN.LE_CD", { answer: "no", correction: ["A1.3"], comment: "hm", shown: col.shown })).status, 200);
  assert.equal((await put("/review/gaps/SA.2", { answer: "has_source", correction: ["CLM_COLL_ITEM.HELD_AT"], shown: gap.shown })).status, 200);
  await stop();
  buildBank();
  await start();
  const again = await load();
  const saved = find(again.columns, "TRDX_POSN.LE_CD");
  assert.deepEqual([saved.review.answer, saved.review.correction, saved.review.comment, saved.stale], ["no", ["A1.3"], "hm", false]);
  assert.equal(find(again.gaps, "SA.2").review.answer, "has_source");
});

test("a changed key asks for a second look, unless the change is the reviewer's own correction", async () => {
  const file = path.join(bank, "gold_mappings.json");
  const original = fs.readFileSync(file, "utf8");
  const setTarget = (id) => {
    const gold = JSON.parse(original);
    gold.columns.find((c) => c.table === "TRDX_POSN" && c.column === "LE_CD").targets =
      [{ qfc_field_id: id, qfc_field_name: "", transform_kind: "direct" }];
    fs.writeFileSync(file, JSON.stringify(gold));
  };
  try {
    setTarget("A1.4");
    assert.equal(find((await load()).columns, "TRDX_POSN.LE_CD").stale, true);
    setTarget("A1.3"); // what the reviewer asked for in the test above
    assert.equal(find((await load()).columns, "TRDX_POSN.LE_CD").stale, false);
  } finally {
    fs.writeFileSync(file, original);
  }
});

test("refuses bad answers", async () => {
  const { shown } = find((await load()).columns, "TRDX_POSN.PROD_CD");
  const url = "/review/columns/TRDX_POSN.PROD_CD";
  assert.equal((await put(url, { answer: "maybe", shown })).status, 400);
  assert.equal((await put(url, { answer: "no", correction: ["Z9"], shown })).status, 400);
  assert.equal((await put(url, { answer: "yes", correction: ["A1.3"], shown })).status, 400);
  assert.equal((await put(url, { answer: "yes", shown: "something older" })).status, 409);
  assert.equal((await put("/review/columns/NO.SUCH", { answer: "yes", shown })).status, 404);
  assert.equal((await put("/review/__proto__/x", { answer: "yes", shown })).status, 404);
  assert.equal(find((await load()).columns, "TRDX_POSN.PROD_CD").review, null);
});

test("an answer can be cleared", async () => {
  assert.equal((await fetch(`${BASE}/review/gaps/SA.2`, { method: "DELETE" })).status, 204);
  assert.equal(find((await load()).gaps, "SA.2").review, null);
});

test("the root page is reachable", async () => {
  assert.equal((await fetch(BASE + "/")).status, 200);
});
