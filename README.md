# seedorder

**Your seed data has a broken foreign key. Find out in CI, not during the demo.**

Validate CSV/JSON **seed, demo, and fixture data** against a small declared
schema — primary keys, foreign keys, unique, required, enum, and types —
and print a **safe row-level insert order**, so you can load the data into a
database with foreign-key checks **on** instead of disabling them and hoping.

Pure Python standard library. Read-only, offline, no database connection.

![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)

## Who this helps

Small teams, students, and solo developers who keep seed/demo data as
CSV/JSON files in git and discover a broken foreign key, a duplicated id, or
a child row listed before its parent only when the seed script crashes —
often in CI or in front of a demo audience. One command in CI catches it
before any database exists.

## Why not an existing tool?

- **Frictionless** (Table Schema / Data Package) validates tabular data
  including primary/foreign keys, but it is a broad data-package framework
  and does not emit an insert order for your rows.
- **dbt data tests** (`unique`, `not_null`, `accepted_values`,
  `relationships`) check the same ideas, but run as SQL inside a warehouse
  or adapter — you need dbt plus a database before you can check a file.
- **Seed-data generators** (e.g. SeedWeaver) create new synthetic data;
  they do not validate or order the seed files you already have.

seedorder is the small missing piece: existing files in, findings plus a
deterministic parent-before-child row order out. It is deliberately not a
data-quality platform, a generator, or a database loader.

| | seedorder | Frictionless | dbt data tests | Seed generators |
|---|---|---|---|---|
| Validates files you already have | ✅ | ✅ | ❌ warehouse tables | ❌ creates new data |
| Needs a database / warehouse | ❌ | ❌ | ✅ | varies |
| Emits row-level insert order | ✅ | ❌ | ❌ | ❌ |
| Self-referencing FK ordering (manager chains) | ✅ | ❌ | ❌ | ❌ |
| Dependencies | none (stdlib) | framework | dbt + adapter | varies |

## Quick start

No install needed from a checkout:

```bash
PYTHONPATH=src python3 -m seedorder check examples/shop/schema.json --order
```

```
seedorder: OK - 3 table(s), 7 row(s), 0 error(s), 0 warning(s)
table order: users -> employees -> orders
insert order:
  1. users row 1 {'id': '1'}
  ...
  5. employees row 1 {'id': '3'}   # intern listed first in the file,
                                   # ordered after their manager chain
```

Or install it (once published / from a local checkout):

```bash
pip install .
seedorder check path/to/schema.json --order
seedorder check path/to/schema.json --format json   # for CI tooling
```

Exit codes: `0` clean, `1` findings (or warnings with `--strict`),
`2` schema/usage error.

## Schema format

One JSON file next to your data. Paths are relative to the schema file and
must stay inside its directory unless `--allow-outside` is passed.

```json
{
  "tables": {
    "users": {
      "file": "data/users.csv",
      "primary_key": ["id"],
      "columns": {
        "id":    {"type": "int", "required": true},
        "email": {"type": "string", "required": true, "unique": true},
        "plan":  {"type": "string", "enum": ["free", "pro"]}
      }
    },
    "orders": {
      "file": "data/orders.json",
      "primary_key": ["id"],
      "columns": {
        "id": {"type": "int"}, "user_id": {"type": "int"},
        "total": {"type": "number"}
      },
      "foreign_keys": [
        {"columns": ["user_id"],
         "references": {"table": "users", "columns": ["id"]},
         "nullable": false}
      ]
    }
  }
}
```

- Formats: `csv`, `json` (list of objects), `jsonl`; inferred from the
  extension or set with `"format"`.
- Types: `string`, `int`, `number`, `bool`, `date` (`YYYY-MM-DD`).
  Declaring a type is what lets a CSV `"1"` match a JSON `1`.
- Composite `primary_key`, composite foreign keys, table-level
  `"unique": [["a", "b"]]`, and self-referencing foreign keys
  (e.g. `employees.manager_id -> employees.id`) are supported.
- `tables` may also be a list of `{"name": ..., ...}` objects.

See [`examples/shop/`](examples/shop/) for a runnable example with a
self-referencing table whose rows are deliberately out of order.

## What it checks

Errors: missing/unreadable file, path escaping the schema directory,
duplicate JSON keys, duplicate CSV header, ragged CSV row, missing declared
column, type errors, required nulls, enum violations, primary-key
null/duplicates, unique duplicates, foreign-key orphans, null or
partly-null composite foreign keys, referenced columns that are not unique,
and row reference cycles (reported with the exact cycle path).

Warnings: undeclared columns in the data, and foreign-key cycles between
tables (row order can still exist if some links are null — use `--strict`
to fail on warnings too).

## Semantics worth knowing

- CSV empty field = null. JSON `""` is a real empty string, not null.
- `true` is never equal to `1`; `1` equals `1.0`; string keys are exact,
  so `"001"` and `"1"` are different keys.
- Ints must be plain ASCII digits: `"1_0"`, `" 1"`, and non-ASCII digits
  are type errors. `NaN`/`Infinity` in JSON are rejected.
- Nulls do not collide under `unique` (SQL semantics).
- A partly-null composite foreign key is an error: seed data should be
  all-null or fully set.
- The insert order is deterministic (schema table order, then row number)
  and is only a trustworthy insert plan when the report is `OK`.

## CI

```yaml
- uses: actions/setup-python@v5
  with: {python-version: "3.12"}
- run: pip install .
- run: seedorder check seeds/schema.json
```

This repository's own workflow (`.github/workflows/ci.yml`) runs the test
suite and the example on Python 3.9–3.12.

## Development

```bash
python3 -m unittest discover -s tests -v
```

No third-party dependencies, for the tool or the tests.

## Limits

- It validates the schema you declare; it does not infer one from a
  database, generate data, or load anything into a database.
- Files are read fully into memory; this is for seed-sized data, not
  warehouse extracts.
- A clean report means the files satisfy the declared rules. It does not
  prove the data is correct, complete, or safe to use in production.

## License

MIT — see [LICENSE](LICENSE).
