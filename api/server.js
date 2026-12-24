// API over the synthetic legacy bank (data/legacy_bank/legacy_bank.sqlite): read, insert, update, delete rows.
// Build the database first:  python scripts/make_legacy_bank.py   (or: npm run reset)
//
//   GET    /systems                      source systems and their tables
//   GET    /tables                       every table: system, description, column and row counts
//   GET    /tables/:table                one table: system, description, columns
//   GET    /tables/:table/rows           records. ?limit=50&offset=0, and ?COLUMN=value to filter
//   POST   /tables/:table/rows           insert a row. JSON body: { "COLUMN": value, ... }
//   GET    /tables/:table/rows/:rowid    one record
//   PATCH  /tables/:table/rows/:rowid    update the columns given in the JSON body
//   DELETE /tables/:table/rows/:rowid    delete the record
//   GET    /app                          the answer key review app (built from web/)
//          /review                       its data and saved answers, see review.js
//
// Every record comes back with "_rowid" (SQLite's row id), which is what :rowid means above.
//
// The API changes rows only. Tables, columns and systems belong to scripts/make_legacy_bank.py, because
// the answer key is generated from its spec. Rebuilding the database with that script discards every
// edit made here; stop this server first, since Windows will not delete a file that is open.
//
// Uses Node's built-in SQLite (node:sqlite), so express is the only dependency.

const fs = require("node:fs");
const path = require("node:path");
const { DatabaseSync } = require("node:sqlite");
const express = require("express");
const reviewRouter = require("./review");

const DATA_DIR = process.env.BANK_DIR || path.join(__dirname, "..", "data", "legacy_bank");
const DB_PATH = path.join(DATA_DIR, "legacy_bank.sqlite");
const REVIEW_FILE = process.env.REVIEW_FILE || path.join(__dirname, "..", "data", "reviews", "gold_review.json");
const SCHEMA_FILE = path.join(__dirname, "..", "qfc_schema.json");
const WEB_DIR = path.join(__dirname, "..", "web", "dist");
const PORT = Number(process.env.PORT) || 3000;
const HOST = process.env.HOST || "127.0.0.1"; // local only: there is no authentication
const MAX_LIMIT = 500;
const ROWID = "_rowid";

if (!fs.existsSync(DB_PATH)) {
  console.error(`Database not found: ${DB_PATH}\nBuild it with: python scripts/make_legacy_bank.py`);
  process.exit(1);
}
const db = new DatabaseSync(DB_PATH);

// SQLite has no table comments, so system and description come from the generated JSON.
const descriptionsPath = path.join(DATA_DIR, "table_descriptions.json");
const descriptions = fs.existsSync(descriptionsPath) ? JSON.parse(fs.readFileSync(descriptionsPath, "utf8")) : {};

// Table and column names are read from the database once. Requests may only use names found here,
// which is what makes it safe to put them into SQL text. Values always go in as parameters.
const tables = new Map();
for (const { name } of db.prepare("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").all()) {
  const columns = db.prepare(`PRAGMA table_info("${name}")`).all().map((c) => ({
    name: c.name,
    type: c.type,
    primary_key: c.pk > 0,
  }));
  tables.set(name, columns);
}

class HttpError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function describe(name) {
  const meta = descriptions[name] || {};
  return {
    table: name,
    system: meta.system ?? null,
    system_name: meta.system_name ?? null,
    description: meta.description ?? null,
  };
}

function rowCount(name, where = "", params = []) {
  return db.prepare(`SELECT COUNT(*) AS n FROM "${name}" ${where}`).get(...params).n;
}

function getRow(table, rowid) {
  return db.prepare(`SELECT rowid AS "${ROWID}", * FROM "${table}" WHERE rowid = ?`).get(rowid);
}

/** The table's own spelling of a column name, or a 400 when there is no such column. */
function resolveColumn(table, key) {
  const column = tables.get(table).find((c) => c.name.toLowerCase() === key.toLowerCase());
  if (!column) throw new HttpError(400, `${table} has no column named ${key}`);
  return column;
}

/** Check a JSON body of { column: value } and return it as [[column, value], ...]. */
function readBody(table, body) {
  if (body === null || typeof body !== "object" || Array.isArray(body)) {
    throw new HttpError(400, 'Send a JSON object of column values, e.g. { "COLUMN": "value" }');
  }
  const seen = new Set();
  const pairs = [];
  for (const [key, value] of Object.entries(body)) {
    if (key === ROWID) throw new HttpError(400, `${ROWID} is assigned by the database and cannot be set`);
    const column = resolveColumn(table, key);
    if (seen.has(column.name)) throw new HttpError(400, `${column.name} is given more than once`);
    seen.add(column.name);
    const ok = value === null || typeof value === "string" || (typeof value === "number" && Number.isFinite(value));
    if (!ok) throw new HttpError(400, `${column.name} must be text, a number or null`);
    // SQLite would accept a null in these key columns, so it is refused here.
    if (column.primary_key && value === null) throw new HttpError(400, `${column.name} is part of the key and cannot be null`);
    pairs.push([column.name, value]);
  }
  if (!pairs.length) throw new HttpError(400, "Give at least one column value");
  return pairs;
}

/** Run a write, turning a broken key or other constraint into a 409. */
function write(action) {
  try {
    return action();
  } catch (err) {
    if (err.code === "ERR_SQLITE_ERROR" && (err.errcode & 0xff) === 19) {
      throw new HttpError(409, `Rejected by the database: ${err.message}`);
    }
    throw err;
  }
}

const app = express();
app.use(express.json());

app.get("/", (req, res) => {
  const baseUrl = `${req.protocol}://${req.get("host")}`;
  const TableExample = `${baseUrl}/tables/TRDX_POSN`;
  res.json({
    "tables": [...tables.keys()],
    "systems": [...new Set([...tables.keys()].map((t) => describe(t).system))],
    "baseUrl": baseUrl + '/tables', "database": DB_PATH, TableExample: TableExample,
    "exampleRow": TableExample + '/rows/1',
    "exampleRows": TableExample + '/rows/?limit=10&offset=0'
  });
});

// The answer key review: data under /review, the built React app under /app.
app.use("/review", reviewRouter({ db, tables, dataDir: DATA_DIR, reviewFile: REVIEW_FILE, schemaFile: SCHEMA_FILE, HttpError }));
app.use("/app", express.static(WEB_DIR));
app.get("/app", (req, res) => {
  throw new HttpError(503, "The review app is not built yet. In the web folder, run: npm install, then npm run build");
});

app.get("/systems", (req, res) => {
  const systems = new Map();
  for (const name of tables.keys()) {
    const { system, system_name } = describe(name);
    if (!systems.has(system)) systems.set(system, { system, system_name, tables: [] });
    systems.get(system).tables.push(name);
  }
  res.json([...systems.values()]);
});

app.get("/tables", (req, res) => {
  const wanted = req.query.system;
  const list = [...tables.entries()]
    .map(([name, columns]) => ({ ...describe(name), columns: columns.length, rows: rowCount(name) }))
    .filter((t) => !wanted || t.system === wanted);
  res.json(list);
});

// Everything under /tables/:table needs a table that exists.
app.param("table", (req, res, next, name) => {
  const found = [...tables.keys()].find((t) => t.toLowerCase() === name.toLowerCase());
  if (!found) return next(new HttpError(404, `No table named ${name}`));
  req.table = found;
  next();
});

// Everything under /rows/:rowid needs a row that exists.
app.param("rowid", (req, res, next, value) => {
  if (!/^\d{1,15}$/.test(value)) return next(new HttpError(400, "The row id must be a whole number"));
  req.rowid = Number(value);
  if (!getRow(req.table, req.rowid)) return next(new HttpError(404, `${req.table} has no row with ${ROWID} ${value}`));
  next();
});

app.get("/tables/:table", (req, res) => {
  res.json({ ...describe(req.table), rows: rowCount(req.table), columns: tables.get(req.table) });
});

app.get("/tables/:table/rows", (req, res) => {
  const { limit = "50", offset = "0", ...filters } = req.query;

  const lim = Number(limit);
  const off = Number(offset);
  if (!Number.isInteger(lim) || lim < 1 || lim > MAX_LIMIT) {
    throw new HttpError(400, `limit must be a whole number from 1 to ${MAX_LIMIT}`);
  }
  if (!Number.isInteger(off) || off < 0) {
    throw new HttpError(400, "offset must be a whole number, 0 or more");
  }

  const clauses = [];
  const params = [];
  for (const [key, value] of Object.entries(filters)) {
    const column = resolveColumn(req.table, key);
    if (typeof value !== "string") throw new HttpError(400, `Give ${key} one value`);
    clauses.push(`"${column.name}" = ?`);
    params.push(value);
  }
  const where = clauses.length ? `WHERE ${clauses.join(" AND ")}` : "";

  const rows = db
    .prepare(`SELECT rowid AS "${ROWID}", * FROM "${req.table}" ${where} ORDER BY rowid LIMIT ? OFFSET ?`)
    .all(...params, lim, off);
  res.json({
    ...describe(req.table),
    total: rowCount(req.table, where, params),
    limit: lim,
    offset: off,
    rows,
  });
});

app.post("/tables/:table/rows", (req, res) => {
  const pairs = readBody(req.table, req.body);
  const given = new Set(pairs.map(([name]) => name));
  const missing = tables.get(req.table).filter((c) => c.primary_key && !given.has(c.name)).map((c) => c.name);
  if (missing.length) throw new HttpError(400, `Missing key column(s): ${missing.join(", ")}`);

  const names = pairs.map(([name]) => `"${name}"`).join(", ");
  const marks = pairs.map(() => "?").join(", ");
  const result = write(() =>
    db.prepare(`INSERT INTO "${req.table}" (${names}) VALUES (${marks})`).run(...pairs.map(([, value]) => value)),
  );
  const rowid = Number(result.lastInsertRowid);
  res.status(201).location(`/tables/${req.table}/rows/${rowid}`).json(getRow(req.table, rowid));
});

app.get("/tables/:table/rows/:rowid", (req, res) => {
  res.json(getRow(req.table, req.rowid));
});

app.patch("/tables/:table/rows/:rowid", (req, res) => {
  const pairs = readBody(req.table, req.body);
  const sets = pairs.map(([name]) => `"${name}" = ?`).join(", ");
  write(() =>
    db.prepare(`UPDATE "${req.table}" SET ${sets} WHERE rowid = ?`).run(...pairs.map(([, value]) => value), req.rowid),
  );
  res.json(getRow(req.table, req.rowid));
});

app.delete("/tables/:table/rows/:rowid", (req, res) => {
  db.prepare(`DELETE FROM "${req.table}" WHERE rowid = ?`).run(req.rowid);
  res.status(204).end();
});

app.use((req, res) => res.status(404).json({ error: "Not found" }));
app.use((err, req, res, next) => {
  if (err instanceof HttpError) return res.status(err.status).json({ error: err.message });
  if (err.type === "entity.parse.failed") return res.status(400).json({ error: "The request body is not valid JSON" });
  console.error(err);
  res.status(500).json({ error: "Server error" });
});

app.listen(PORT, HOST, () => console.log(`Legacy bank API on http://${HOST}:${PORT}  (${DB_PATH})`));
