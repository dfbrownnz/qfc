# Legacy bank API

A small Express API for reading and editing the rows of the synthetic legacy bank database
(`data/legacy_bank/legacy_bank.sqlite`).

It changes rows only. Tables, columns and source systems are defined in
[scripts/make_legacy_bank.py](../scripts/make_legacy_bank.py), which also rebuilds the database from scratch.

## Run it

Needs Node 22.13 or later and Python 3.10 or later. Run these from the `api` folder.

```
npm install        # once
npm run reset      # builds the database, if it is not there yet
npm start
```

The API listens on `http://127.0.0.1:3000`. Node prints an `ExperimentalWarning` about SQLite at startup; it
is harmless.

| Setting | Default | Purpose |
|---|---|---|
| `PORT` | `3000` | Port to listen on. |
| `HOST` | `127.0.0.1` | Address to listen on. The default accepts requests from this machine only. |
| `BANK_DIR` | `../data/legacy_bank` | Folder holding the database and its two JSON files. |
| `REVIEW_FILE` | `../data/reviews/gold_review.json` | Where review answers are saved. |

There is no authentication. Leave `HOST` alone unless you trust everything on the network.

## Endpoints

| Method | Path | Does |
|---|---|---|
| `GET` | `/systems` | Lists the source systems and the tables each one owns. |
| `GET` | `/tables` | Lists every table. `?system=CLM` keeps one system's tables. |
| `GET` | `/tables/:table` | Describes one table and its columns. |
| `GET` | `/tables/:table/rows` | Lists rows, a page at a time. |
| `POST` | `/tables/:table/rows` | Inserts a row. |
| `GET` | `/tables/:table/rows/:rowid` | Returns one row. |
| `PATCH` | `/tables/:table/rows/:rowid` | Updates some columns of a row. |
| `DELETE` | `/tables/:table/rows/:rowid` | Deletes a row. |

Table and column names are not case-sensitive.

### Row ids

Every row is returned with an extra `_rowid` field. Use that value as `:rowid`. The database assigns it, so
you cannot set or change it, and a rebuilt database assigns the ids afresh.

### Describing tables

`GET /tables/RDM_BOOK_LOC`

```json
{
  "table": "RDM_BOOK_LOC",
  "system": "RDM",
  "system_name": "Reference Data Master",
  "description": "Booking locations.",
  "rows": 5,
  "columns": [
    { "name": "LOC_CD", "type": "CHAR(4)", "primary_key": true },
    { "name": "LOC_NM", "type": "VARCHAR(60)", "primary_key": false }
  ]
}
```

`GET /tables` returns the same details for every table, with a column count in place of the column list.

### Listing rows

`GET /tables/TRDX_POSN/rows?PROD_CD=IRS&limit=10&offset=0`

| Parameter | Default | Meaning |
|---|---|---|
| `limit` | `50` | Rows per page, from 1 to 500. |
| `offset` | `0` | Rows to skip. |
| any column name | | Keeps rows where that column equals the value. Several filters must all match. |

```json
{
  "table": "TRDX_POSN",
  "system": "TRDX",
  "system_name": "TradeX Trading Platform",
  "description": "Open trade positions, end of day snapshot. Dates held as YYYYMMDD numbers.",
  "total": 35,
  "limit": 10,
  "offset": 0,
  "rows": [
    { "_rowid": 10, "BUS_DT": 20261222, "LE_CD": "US01", "TRD_REF": "US01-IRS-0000010", "PROD_CD": "IRS" }
  ]
}
```

`total` counts every row that matches the filters, not only the rows on this page. The example row is cut
short; real rows carry every column.

### Inserting a row

Send a JSON object of column values. It must include every primary-key column. Columns you leave out are
stored as null. The reply is the new row, with status 201.

```
curl -X POST http://127.0.0.1:3000/tables/RDM_BOOK_LOC/rows \
  -H "Content-Type: application/json" \
  -d '{"LOC_CD": "TKY1", "LOC_NM": "Tokyo Branch", "CTRY": "JP", "CITY": "Tokyo"}'
```

```json
{ "_rowid": 6, "LOC_CD": "TKY1", "LOC_NM": "Tokyo Branch", "CTRY": "JP", "CITY": "Tokyo", "TZ_CD": null }
```

### Updating a row

Send only the columns you want to change. The reply is the whole row after the change.

```
curl -X PATCH http://127.0.0.1:3000/tables/RDM_BOOK_LOC/rows/6 \
  -H "Content-Type: application/json" \
  -d '{"CITY": "Osaka", "TZ_CD": "Asia/Tokyo"}'
```

### Deleting a row

```
curl -X DELETE http://127.0.0.1:3000/tables/RDM_BOOK_LOC/rows/6
```

The reply is status 204 with no body.

### Calling it from PowerShell

In Windows PowerShell, `curl` is not the real curl. Use `Invoke-RestMethod`:

```powershell
$body = @{ CITY = "Osaka"; TZ_CD = "Asia/Tokyo" } | ConvertTo-Json
Invoke-RestMethod -Method Patch -Uri http://127.0.0.1:3000/tables/RDM_BOOK_LOC/rows/6 -ContentType "application/json" -Body $body
```

## Reviewing the answer key

Open `http://127.0.0.1:3000/app/` to review `gold_mappings.json` in plain English: the column matches and the
QFC fields with no source. Answers are saved as you click. Build the app once, and again after changing it:

```
cd ../web
npm install
npm run build
```

While changing the app, run `npm run dev` in `web/` with the API running, and use the address it prints.

| Method | Path | Does |
|---|---|---|
| `GET` | `/review` | Returns the QFC fields, both lists, and the saved answers. |
| `PUT` | `/review/columns/:id` | Saves an answer about a column, for example `TRDX_POSN.LE_CD`. |
| `PUT` | `/review/gaps/:id` | Saves an answer about a missing field, for example `SA.2`. |
| `DELETE` | `/review/columns/:id`, `/review/gaps/:id` | Clears an answer. |

The body of a `PUT` is `{ "answer", "correction", "comment", "shown" }`:

- `answer`: `yes`, `no` or `unsure` for a column; `yes`, `has_source`, `reword` or `unsure` for a missing field.
- `correction`: with `no`, a list of QFC field ids (an empty list means "matches nothing"). With `has_source`, a
  list of `TABLE.COLUMN` names. Otherwise null.
- `shown`: the item's `shown` text from `GET /review`. If the key has changed since, the save is refused with 409.

Answers go to `data/reviews/gold_review.json`, which a database reset does not touch. They do not change the
answer key; corrections are made in `make_legacy_bank.py`. If the key changes after an answer, the app asks for
that item to be reviewed again.

## Tests

`npm test` runs the review tests on port 3918 against a temporary copy of the bank.

## Rules for values

- A value must be text, a number or null.
- A primary-key column cannot be null.
- The database does not enforce column types or lengths. It will store `"TOKYO"` in a `CHAR(4)` column, so
  checking that is up to the caller.
- Nothing checks that related tables still agree. For example, changing `MTM_USD` on a position does not
  update the totals in `CLM_NET_SUMM`.

## Errors

Errors come back as `{ "error": "..." }` with one of these statuses.

| Status | Cause |
|---|---|
| 400 | Unknown column, invalid JSON, a value of the wrong kind, a missing or null key column, or a bad `limit`, `offset` or row id. |
| 404 | No such table, row or path. |
| 409 | The database refused the change, usually because another row already has that primary key. |
| 500 | Anything else. The details are in the server's console. |

## Resetting the database

Rebuilding puts the database back to its generated state and **discards every edit made through the API**.

1. Stop the API. Windows will not let the file be replaced while the API has it open.
2. Run `npm run reset`.
3. Start the API again.

`npm run reset` runs `python ../scripts/make_legacy_bank.py`, which also regenerates
`table_descriptions.json` and `gold_mappings.json`.

Also restart the API after adding a table or column in the script: it reads the list of tables and columns
once, at startup.
