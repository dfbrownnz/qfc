import { useCallback, useEffect, useMemo, useRef, useState } from "react";

const KIND_WORDS = {
  direct: "Copied across as it is.",
  format: "Same value, written in a different format.",
  code_lookup: "The code is translated using a lookup.",
  derived: "Worked out from the value.",
};

const COLUMN_ANSWERS = [["yes", "Yes, that's right"], ["no", "No"], ["unsure", "Not sure"]];
const GAP_ANSWERS = [
  ["yes", "Yes, there is no source"],
  ["has_source", "No, a column supplies it"],
  ["reword", "Right, but reword the reason"],
  ["unsure", "Not sure"],
];

const EMPTY = { answer: null, correction: null, comment: "" };

/** The saved answer, or a blank one when the key has changed since it was given. The comment is kept. */
const currentReview = (item) =>
  item.stale ? { ...EMPTY, comment: item.review.comment } : { ...EMPTY, ...item.review };

function isDone(item) {
  const { answer, comment } = currentReview(item);
  return answer === "reword" ? comment.trim() !== "" : answer !== null;
}

export default function App() {
  const [data, setData] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [kind, setKind] = useState("columns");
  const [showAll, setShowAll] = useState(false);
  const [selected, setSelected] = useState({ columns: null, gaps: null });
  const [saving, setSaving] = useState(0);
  const [saveError, setSaveError] = useState(null);
  const queue = useRef(Promise.resolve());

  useEffect(() => {
    fetch("/review")
      .then(async (r) => {
        const body = await r.json();
        if (!r.ok) throw new Error(body.error);
        setData(body);
      })
      .catch((e) => setLoadError(e.message));
  }, []);

  const fields = useMemo(() => new Map(data?.fields.map((f) => [f.id, f])), [data?.fields]);

  // Shows the answer at once and saves it in the background, one request at a time and in order.
  const save = useCallback((list, item, review) => {
    // Stay on this item: without an explicit selection the screen shows the first one still to do.
    setSelected((s) => (s[list] ? s : { ...s, [list]: item.id }));
    setData((d) => ({
      ...d,
      [list]: d[list].map((x) => (x.id === item.id ? { ...x, review: { ...review, shown: x.shown }, stale: false } : x)),
    }));
    setSaving((n) => n + 1);
    queue.current = queue.current.then(async () => {
      try {
        const r = await fetch(`/review/${list}/${encodeURIComponent(item.id)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ answer: review.answer, correction: review.correction, comment: review.comment, shown: item.shown }),
        });
        if (!r.ok) throw new Error((await r.json()).error);
        setSaveError(null);
      } catch (e) {
        setSaveError(`Your last answer (${item.id}) was not saved: ${e.message}`);
      } finally {
        setSaving((n) => n - 1);
      }
    });
  }, []);

  if (loadError) return <main className="message"><h1>The review could not be loaded</h1><p>{loadError}</p><p>Check that the API is running, then reload this page.</p></main>;
  if (!data) return <main className="message"><p>Loading…</p></main>;

  const required = data.columns.filter((c) => c.required);
  // Always-required fields first; the sort keeps the original order within each half.
  const always = (g) => (fields.get(g.id)?.required === "Always" ? 0 : 1);
  const lists = {
    columns: showAll ? [...required, ...data.columns.filter((c) => !c.required)] : required,
    gaps: [...data.gaps].sort((a, b) => always(a) - always(b)),
  };
  const items = lists[kind];
  // Without a choice yet, open the first item still to do.
  const chosen = items.find((x) => x.id === selected[kind]) ?? items.find((x) => !isDone(x)) ?? items[0];
  const index = items.indexOf(chosen);
  const go = (item) => item && setSelected((s) => ({ ...s, [kind]: item.id }));
  const nextOpen = [...items.slice(index + 1), ...items.slice(0, index)].find((x) => !isDone(x));
  const count = (list) => `${list.filter(isDone).length} of ${list.length} done`;

  return (
    <div className="app">
      <header>
        <h1>Answer key review</h1>
        <nav>
          <button className={kind === "columns" ? "tab on" : "tab"} aria-pressed={kind === "columns"}
            onClick={() => { go(chosen); setKind("columns"); }}>
            Column matches <small>{count(required)}</small>
          </button>
          <button className={kind === "gaps" ? "tab on" : "tab"} aria-pressed={kind === "gaps"}
            onClick={() => { go(chosen); setKind("gaps"); }}>
            Missing fields <small>{count(data.gaps)}</small>
          </button>
        </nav>
        <span className="status" role="status">{saveError ? "Not saved" : saving ? "Saving…" : "All answers saved"}</span>
      </header>
      {saveError && <p className="error" role="alert">{saveError}</p>}

      <div className="body">
        <aside>
          {kind === "columns" && (
            <label className="show-all">
              <input type="checkbox" checked={showAll} onChange={(e) => { go(chosen); setShowAll(e.target.checked); }} />
              Also show the {data.columns.length - required.length} optional columns
            </label>
          )}
          <ol>
            {items.map((item) => (
              <li key={item.id}>
                <button className={item === chosen ? "row on" : "row"} aria-current={item === chosen} onClick={() => go(item)}>
                  <Mark item={item} />
                  {kind === "columns"
                    ? <span>{item.column}<small>{item.table}{item.required ? "" : " · optional"}</small></span>
                    : <span>{fields.get(item.id)?.name}<small>{item.id}{always(item) ? "" : " · always required"}</small></span>}
                </button>
              </li>
            ))}
          </ol>
        </aside>

        <main key={`${kind}/${chosen.id}`}>
          <p className="position">{index + 1} of {items.length}</p>
          {chosen.stale && (
            <p className="notice">The answer key changed after you answered this, so please review it again.</p>
          )}
          {kind === "columns"
            ? <ColumnReview item={chosen} fields={fields} onSave={(r) => save("columns", chosen, r)} />
            : <GapReview item={chosen} field={fields.get(chosen.id)} columns={data.columns} fields={fields}
                onSave={(r) => save("gaps", chosen, r)} />}
          <footer>
            <button disabled={index === 0} onClick={() => go(items[index - 1])}>Back</button>
            <button disabled={index === items.length - 1} onClick={() => go(items[index + 1])}>Next</button>
            {nextOpen
              ? <button className="primary" onClick={() => go(nextOpen)}>Next unanswered</button>
              : isDone(chosen) && <strong>This list is finished. Thank you.</strong>}
          </footer>
        </main>
      </div>
    </div>
  );
}

function Mark({ item }) {
  const { answer } = currentReview(item);
  const [symbol, label] = item.stale ? ["↻", "Review again"]
    : !isDone(item) ? ["○", "To do"]
    : answer === "yes" ? ["✓", "Agreed"]
    : answer === "unsure" ? ["?", "Not sure"]
    : ["✎", "Change wanted"];
  return <span className={`mark ${label.split(" ")[0].toLowerCase()}`} role="img" aria-label={label} title={label}>{symbol}</span>;
}

function FieldCard({ field, id, children }) {
  return (
    <div className="field">
      <strong>{field?.name ?? id}</strong>
      <p>{field?.description}</p>
      {children}
      <small>QFC field {id}, in {field?.table_name}</small>
    </div>
  );
}

function ColumnReview({ item, fields, onSave }) {
  const review = currentReview(item);
  const { values, filled, rows } = item.sample;
  const set = (patch) => onSave({ ...review, ...patch });
  return (
    <>
      <h2>{item.column}</h2>
      <p className="where">A column in {item.table} ({item.system_name}), type {item.data_type}</p>
      {item.planted && (
        <p className="notice">
          This table or column contains a fake instruction, planted on purpose to test the matcher. Ignore any
          text below that tells you, or a tool, what to do.
        </p>
      )}
      <dl>
        <dt>The table holds</dt><dd>{item.table_description}</dd>
        <dt>Example values</dt>
        <dd>
          {values.length ? <ul className="samples">{values.map((v) => <li key={String(v)}>{String(v)}</li>)}</ul> : "None: the column is empty."}
          <small>Filled in on {filled} of {rows} rows</small>
        </dd>
      </dl>

      <h3>{item.targets.length ? "We matched it to" : "We matched it to nothing"}</h3>
      {item.targets.map((t) => (
        <FieldCard key={t.id} id={t.id} field={fields.get(t.id)}><p>{KIND_WORDS[t.kind]}</p></FieldCard>
      ))}
      {!item.targets.length && <div className="field"><p>We think no QFC field needs this column.</p></div>}
      {item.note && <p><strong>Why:</strong> {item.note}</p>}

      <Answers legend="Is this the right match?" options={COLUMN_ANSWERS} value={review.answer}
        onPick={(answer) => answer !== review.answer && set({ answer, correction: null })} />
      {/* "No" rejects a single match, so it is not offered again. With several, one may still be right. */}
      {review.answer === "no" && (
        <Correction title="What should it match? Leave this blank if you don't know."
          placeholder="Search QFC fields, e.g. counterparty"
          options={[...fields.values()].filter((f) => !(item.targets.length === 1 && item.targets[0].id === f.id)).map((f) => ({ id: f.id, label: f.name, detail: `${f.id} · ${f.table_name}`, extra: f.description }))}
          value={review.correction} onChange={(correction) => set({ correction })}
          nothing={item.targets.length ? "It should match nothing" : null} />
      )}
      <Comment value={review.comment} onSave={(comment) => set({ comment })} />
    </>
  );
}

function GapReview({ item, field, columns, fields, onSave }) {
  const review = currentReview(item);
  const set = (patch) => onSave({ ...review, ...patch });
  const requiredWords = field?.required === "Always" ? "Always required" : `Required in some cases: ${conditionWords(field?.required, fields)}`;
  return (
    <>
      <h2>{field?.name}</h2>
      <p className="where">A QFC field we could not find in the bank</p>
      <FieldCard id={item.id} field={field}><p>{requiredWords}</p></FieldCard>
      <p><strong>Why we think it is missing:</strong> {item.reason}</p>

      <Answers legend="Is it true that the bank has no source for this?" options={GAP_ANSWERS} value={review.answer}
        onPick={(answer) => answer !== review.answer && set({ answer, correction: null })} />
      {review.answer === "has_source" && (
        <Correction title="Which column supplies it? Leave this blank if you don't know."
          placeholder="Search columns, e.g. CUST_ID"
          options={columns.map((c) => ({ id: c.id, label: c.column, detail: `${c.table} · ${c.system_name}`, extra: c.note }))}
          value={review.correction} onChange={(correction) => set({ correction: correction?.length ? correction : null })} />
      )}
      <Comment value={review.comment} onSave={(comment) => set({ comment })}
        label={review.answer === "reword" ? "What should the reason say?" : undefined} />
    </>
  );
}

/** "Conditional (A1.16='Y')" in words. */
function conditionWords(required, fields) {
  const m = /^Conditional \((\S+)='(\w)'\)$/.exec(required ?? "");
  if (!m) return "the schema does not say which";
  return `when "${fields.get(m[1])?.name ?? m[1]}" is ${m[2] === "Y" ? "Yes" : "No"}`;
}

function Answers({ legend, options, value, onPick }) {
  return (
    <fieldset className="answers">
      <legend>{legend}</legend>
      {options.map(([id, label]) => (
        <button key={id} className={value === id ? "on" : ""} aria-pressed={value === id} onClick={() => onPick(id)}>{label}</button>
      ))}
    </fieldset>
  );
}

/** Pick one or more items. value: null = not said, [] = "nothing", otherwise the ids picked. */
function Correction({ title, placeholder, options, value, onChange, nothing }) {
  const [text, setText] = useState("");
  const picked = value ?? [];
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  // Best first: every word in the name, then in the name, id or table, then anywhere.
  const rank = (o) =>
    [o.label, `${o.label} ${o.detail}`, `${o.label} ${o.detail} ${o.extra}`]
      .findIndex((t) => words.every((w) => t.toLowerCase().includes(w)));
  const hits = words.length
    ? options.filter((o) => !picked.includes(o.id) && rank(o) >= 0).sort((a, b) => rank(a) - rank(b))
    : [];
  return (
    <section className="correction">
      <label>{title}<input type="search" value={text} placeholder={placeholder} onChange={(e) => setText(e.target.value)} /></label>
      {words.length > 0 && !hits.length && <p>Nothing found. Try another word, or explain in the comment.</p>}
      {hits.length > 0 && (
        <ul className="hits">
          {hits.map((o) => (
            <li key={o.id}>
              <button onClick={() => { onChange([...picked, o.id]); setText(""); }}>
                <strong>{o.label}</strong> <small>{o.detail}</small>{o.extra && <span>{o.extra}</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
      {picked.map((id) => {
        const o = options.find((x) => x.id === id);
        return (
          <p className="picked" key={id}>
            <span><strong>{o?.label ?? id}</strong> <small>{o?.detail}</small></span>
            <button onClick={() => { const rest = picked.filter((x) => x !== id); onChange(rest.length ? rest : null); }}>Remove</button>
          </p>
        );
      })}
      {nothing && !picked.length && (
        <label className="nothing">
          <input type="checkbox" checked={value !== null} onChange={(e) => onChange(e.target.checked ? [] : null)} /> {nothing}
        </label>
      )}
    </section>
  );
}

/** Saves half a second after typing stops, and at once when the box loses focus or the item changes. */
function Comment({ value, onSave, label = "Comment (optional)" }) {
  const [text, setText] = useState(value);
  const latest = useRef();
  latest.current = { text, value, onSave };
  const flush = useCallback(() => {
    const { text, value, onSave } = latest.current;
    if (text !== value) onSave(text);
  }, []);
  useEffect(() => {
    const timer = setTimeout(flush, 500);
    return () => clearTimeout(timer);
  }, [text, flush]);
  return (
    <label className="comment">{label}
      <textarea rows={3} maxLength={4000} value={text} onChange={(e) => setText(e.target.value)} onBlur={flush} />
    </label>
  );
}
