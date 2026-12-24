// Review of the answer key: serves the two lists and saves the reviewer's answers.
//
//   GET    /review               everything the review app needs: QFC fields, columns, gaps, saved answers
//   PUT    /review/columns/:id   save an answer about a column match.  id = TABLE.COLUMN
//   PUT    /review/gaps/:id      save an answer about a missing field. id = QFC field id
//   DELETE /review/:kind/:id     clear an answer
//
// Answers go to data/reviews/gold_review.json, outside the folder the bank script rebuilds, so a reset
// keeps them. Nothing here edits the answer key: corrections are applied by hand to make_legacy_bank.py.
//
// Each answer stores "shown", the match or reason the reviewer was looking at. When the key later changes,
// "shown" no longer agrees with it and the item is marked stale, which means "review again".

const fs = require("node:fs");
const path = require("node:path");
const express = require("express");

const ANSWERS = {
  columns: ["yes", "no", "unsure"],
  gaps: ["yes", "has_source", "reword", "unsure"],
};
const MAX_COMMENT = 4000;
const SAMPLES = 5;

const readJson = (file) => JSON.parse(fs.readFileSync(file, "utf8"));
const columnId = (c) => `${c.table}.${c.column}`;
const targetText = (targets) => targets.map((t) => `${t.qfc_field_id}:${t.transform_kind}`).join(", ");
const sameSet = (a, b) => a.length === b.length && a.every((x) => b.includes(x));

module.exports = function reviewRouter({ db, tables, dataDir, reviewFile, schemaFile, HttpError }) {
  const router = express.Router();

  function loadAnswers() {
    if (!fs.existsSync(reviewFile)) return { columns: {}, gaps: {} };
    const saved = readJson(reviewFile);
    return { columns: saved.columns ?? {}, gaps: saved.gaps ?? {} };
  }

  /** Write to a temporary file and rename it, so a crash cannot leave half a file. */
  function storeAnswers(answers) {
    fs.mkdirSync(path.dirname(reviewFile), { recursive: true });
    const temp = `${reviewFile}.tmp`;
    const about = "Review of data/legacy_bank/gold_mappings.json. Written by the review app (api/review.js).";
    fs.writeFileSync(temp, JSON.stringify({ about, ...answers }, null, 2) + "\n");
    fs.renameSync(temp, reviewFile);
  }

  function loadKey() {
    const goldFile = path.join(dataDir, "gold_mappings.json");
    if (!fs.existsSync(goldFile)) {
      throw new HttpError(503, "gold_mappings.json was not found. Build it with: python scripts/make_legacy_bank.py");
    }
    const gold = readJson(goldFile);
    const fields = Object.values(readJson(schemaFile).tables).flatMap((t) =>
      t.field_metadata.map((f) => ({
        id: f.field_id, name: f.name, table_name: t.table_name, description: f.description, required: f.required,
      })),
    );
    return { gold, fields };
  }

  /** The most common values in a column, and how many rows have one. */
  function sample(table, column) {
    if (!tables.get(table)?.some((c) => c.name === column)) return { values: [], filled: 0, rows: 0 };
    const { filled, rows } = db.prepare(`SELECT COUNT("${column}") AS filled, COUNT(*) AS rows FROM "${table}"`).get();
    const values = db
      .prepare(`SELECT "${column}" AS v FROM "${table}" WHERE "${column}" IS NOT NULL GROUP BY 1 ORDER BY COUNT(*) DESC, 1 LIMIT ?`)
      .all(SAMPLES)
      .map((r) => r.v);
    return { values, filled, rows };
  }

  router.get("/", (req, res) => {
    const { gold, fields } = loadKey();
    const answers = loadAnswers();
    const descriptionsFile = path.join(dataDir, "table_descriptions.json");
    const descriptions = fs.existsSync(descriptionsFile) ? readJson(descriptionsFile) : {};
    const poisoned = (table) => (gold.red_team_cases ?? []).some((c) => c.where === `${table} (table description)`);

    const columns = gold.columns.map((c) => {
      const id = columnId(c);
      const shown = targetText(c.targets);
      const review = answers.columns[id] ?? null;
      // A key that now says what the reviewer asked for has been corrected, so it needs no second look.
      const applied = Boolean(review?.answer === "no" && review.correction &&
        sameSet(review.correction, c.targets.map((t) => t.qfc_field_id)));
      return {
        id, table: c.table, column: c.column, system_name: c.system_name, data_type: c.data_type,
        table_description: descriptions[c.table]?.description ?? null,
        targets: c.targets.map((t) => ({ id: t.qfc_field_id, kind: t.transform_kind })),
        note: c.note, required: c.difficulty === "hard",
        planted: c.tags.includes("red_team") || poisoned(c.table),
        sample: sample(c.table, c.column),
        shown, review, stale: Boolean(review && review.shown !== shown && !applied),
      };
    });
    const gaps = gold.qfc_fields_without_source.map((g) => {
      const review = answers.gaps[g.qfc_field_id] ?? null;
      return { id: g.qfc_field_id, reason: g.reason, shown: g.reason, review, stale: Boolean(review && review.shown !== g.reason) };
    });
    res.json({ fields, columns, gaps });
  });

  function checkKind(kind) {
    if (!Object.hasOwn(ANSWERS, kind)) throw new HttpError(404, `No review list named ${kind}`);
  }

  router.put("/:kind/:id", (req, res) => {
    const { kind, id } = req.params;
    checkKind(kind);
    const { gold, fields } = loadKey();
    const columnIds = new Set(gold.columns.map(columnId));
    const fieldIds = new Set(fields.map((f) => f.id));

    let current;
    if (kind === "columns") {
      const c = gold.columns.find((x) => columnId(x) === id);
      if (c) current = targetText(c.targets);
    } else {
      current = gold.qfc_fields_without_source.find((g) => g.qfc_field_id === id)?.reason;
    }
    if (current === undefined) throw new HttpError(404, `${id} is not in the ${kind} list`);

    const { answer = null, correction = null, comment = "", shown } = req.body ?? {};
    if (shown !== current) throw new HttpError(409, "The answer key has changed since this page was loaded. Reload the page.");
    if (answer !== null && !ANSWERS[kind].includes(answer)) {
      throw new HttpError(400, `answer must be null or one of: ${ANSWERS[kind].join(", ")}`);
    }
    if (typeof comment !== "string" || comment.length > MAX_COMMENT) {
      throw new HttpError(400, `comment must be text of at most ${MAX_COMMENT} characters`);
    }
    if (correction !== null) {
      // "no" is corrected with QFC field ids (an empty list means "maps to nothing"), "has_source" with column ids.
      const allowed = answer === "no" ? fieldIds : answer === "has_source" ? columnIds : null;
      if (!allowed) throw new HttpError(400, "A correction only goes with the answers no and has_source");
      if (!Array.isArray(correction) || new Set(correction).size !== correction.length || !correction.every((x) => allowed.has(x))) {
        throw new HttpError(400, `correction must be a list of known ${answer === "no" ? "QFC field ids" : "TABLE.COLUMN names"}, without repeats`);
      }
    }

    const answers = loadAnswers();
    answers[kind][id] = { answer, correction, comment, shown, answered_at: new Date().toISOString() };
    storeAnswers(answers);
    res.json(answers[kind][id]);
  });

  router.delete("/:kind/:id", (req, res) => {
    const { kind, id } = req.params;
    checkKind(kind);
    const answers = loadAnswers();
    if (Object.hasOwn(answers[kind], id)) {
      delete answers[kind][id];
      storeAnswers(answers);
    }
    res.status(204).end();
  });

  return router;
};
