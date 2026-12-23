"""seedorder core: validate CSV/JSON seed data and compute a safe insert order.

Standard library only. No database connection, no network, read-only.
"""
from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from heapq import heappop, heappush
from pathlib import Path
from typing import Any, Optional

__all__ = ["Finding", "Report", "SchemaError", "check", "load_schema"]

TYPES = {"string", "int", "number", "bool", "date"}
_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_NUM_RE = re.compile(r"^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_TABLE_KEYS = {"file", "format", "primary_key", "columns", "unique", "foreign_keys"}
_COLUMN_KEYS = {"type", "required", "unique", "enum"}
_FK_KEYS = {"columns", "references", "nullable"}


class SchemaError(Exception):
    """Schema or input is unusable (CLI exit 2)."""


@dataclass(frozen=True)
class Finding:
    code: str
    message: str
    table: Optional[str] = None
    row: Optional[int] = None  # 1-based data row
    column: Optional[str] = None
    severity: str = "error"  # error | warning

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "table": self.table,
            "row": self.row,
            "column": self.column,
            "message": self.message,
        }


@dataclass
class Report:
    findings: list = field(default_factory=list)
    order: list = field(default_factory=list)  # [{"table":..,"row":..,"key":..}]
    table_order: list = field(default_factory=list)
    counts: dict = field(default_factory=dict)

    @property
    def errors(self) -> list:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list:
        return [f for f in self.findings if f.severity == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "counts": self.counts,
            "findings": [f.to_dict() for f in self.findings],
            "table_order": self.table_order,
            "order": self.order,
        }


# ---------------------------------------------------------------- schema

def _no_dupes(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise SchemaError(f"duplicate JSON key: {k!r}")
        obj[k] = v
    return obj


def _reject_constant(name):
    raise SchemaError(f"invalid JSON constant: {name}")


def _parse_json_text(text: str, what: str):
    try:
        return json.loads(
            text, object_pairs_hook=_no_dupes, parse_constant=_reject_constant
        )
    except SchemaError:
        raise
    except (json.JSONDecodeError, RecursionError) as exc:
        raise SchemaError(f"{what}: invalid JSON: {exc}") from exc


def _str_list(value, what):
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, str) and v for v in value)
    ):
        raise SchemaError(f"{what} must be a non-empty list of column names")
    if len(set(value)) != len(value):
        raise SchemaError(f"{what} contains a repeated column")
    return list(value)


def load_schema(path) -> dict:
    """Load and structurally validate a schema file. Returns normalized dict."""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise SchemaError(f"cannot read schema {p}: {exc.strerror or exc}") from exc
    raw = _parse_json_text(text, f"schema {p}")
    if not isinstance(raw, dict):
        raise SchemaError("schema must be a JSON object")
    unknown = set(raw) - {"tables", "name", "$schema"}
    if unknown:
        raise SchemaError(f"schema has unknown keys: {sorted(unknown)}")
    tables_raw = raw.get("tables")
    if isinstance(tables_raw, list):  # [{"name": ..., ...}, ...]
        tables = {}
        for i, entry in enumerate(tables_raw):
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                raise SchemaError(f"tables[{i}] must be an object with a name")
            name = entry["name"]
            if name in tables:
                raise SchemaError(f"duplicate table name: {name!r}")
            tables[name] = {k: v for k, v in entry.items() if k != "name"}
    elif isinstance(tables_raw, dict) and tables_raw:
        tables = tables_raw
    else:
        raise SchemaError("schema.tables must be a non-empty object or list")

    normalized = {}
    for name, spec in tables.items():
        if not isinstance(name, str) or not name:
            raise SchemaError("table names must be non-empty strings")
        if not isinstance(spec, dict):
            raise SchemaError(f"table {name!r} must be an object")
        unknown = set(spec) - _TABLE_KEYS
        if unknown:
            raise SchemaError(f"table {name!r} has unknown keys: {sorted(unknown)}")
        if not isinstance(spec.get("file"), str) or not spec["file"]:
            raise SchemaError(f"table {name!r} needs a non-empty 'file'")
        fmt = spec.get("format")
        if fmt is not None and fmt not in ("csv", "json", "jsonl"):
            raise SchemaError(f"table {name!r}: format must be csv, json or jsonl")
        columns = spec.get("columns") or {}
        if not isinstance(columns, dict):
            raise SchemaError(f"table {name!r}: columns must be an object")
        for col, cspec in columns.items():
            if not isinstance(cspec, dict):
                raise SchemaError(f"{name}.{col} must be an object")
            unknown = set(cspec) - _COLUMN_KEYS
            if unknown:
                raise SchemaError(f"{name}.{col} has unknown keys: {sorted(unknown)}")
            if cspec.get("type") is not None and cspec["type"] not in TYPES:
                raise SchemaError(
                    f"{name}.{col}: type must be one of {sorted(TYPES)}"
                )
            for flag in ("required", "unique"):
                if flag in cspec and not isinstance(cspec[flag], bool):
                    raise SchemaError(f"{name}.{col}.{flag} must be true or false")
            if "enum" in cspec and (
                not isinstance(cspec["enum"], list) or not cspec["enum"]
            ):
                raise SchemaError(f"{name}.{col}.enum must be a non-empty list")
        pk = spec.get("primary_key")
        if pk is not None:
            pk = _str_list(pk, f"table {name!r} primary_key")
        unique = []
        for i, entry in enumerate(spec.get("unique") or []):
            unique.append(_str_list(entry, f"table {name!r} unique[{i}]"))
        fks = []
        for i, fk in enumerate(spec.get("foreign_keys") or []):
            if not isinstance(fk, dict) or set(fk) - _FK_KEYS:
                raise SchemaError(f"table {name!r} foreign_keys[{i}] is malformed")
            cols = _str_list(fk.get("columns"), f"{name} foreign_keys[{i}].columns")
            ref = fk.get("references")
            if not isinstance(ref, dict) or set(ref) - {"table", "columns"}:
                raise SchemaError(f"{name} foreign_keys[{i}].references is malformed")
            if not isinstance(ref.get("table"), str) or not ref["table"]:
                raise SchemaError(f"{name} foreign_keys[{i}] needs references.table")
            ref_cols = _str_list(
                ref.get("columns"), f"{name} foreign_keys[{i}].references.columns"
            )
            if len(cols) != len(ref_cols):
                raise SchemaError(
                    f"{name} foreign_keys[{i}]: {len(cols)} columns reference "
                    f"{len(ref_cols)} columns"
                )
            nullable = fk.get("nullable", True)
            if not isinstance(nullable, bool):
                raise SchemaError(f"{name} foreign_keys[{i}].nullable must be boolean")
            fks.append(
                {
                    "columns": cols,
                    "ref_table": ref["table"],
                    "ref_columns": ref_cols,
                    "nullable": nullable,
                }
            )
        normalized[name] = {
            "file": spec["file"],
            "format": fmt,
            "primary_key": pk or [],
            "columns": columns,
            "unique": unique,
            "foreign_keys": fks,
        }

    # Cross-table references must resolve inside the schema.
    for name, spec in normalized.items():
        declared = set(spec["columns"])
        for col in spec["primary_key"]:
            if declared and col not in declared:
                raise SchemaError(f"{name}: primary_key column {col!r} not in columns")
        for fk in spec["foreign_keys"]:
            if fk["ref_table"] not in normalized:
                raise SchemaError(
                    f"{name}: foreign key references unknown table "
                    f"{fk['ref_table']!r}"
                )
            ref_declared = set(normalized[fk["ref_table"]]["columns"])
            for col in fk["ref_columns"]:
                if ref_declared and col not in ref_declared:
                    raise SchemaError(
                        f"{name}: referenced column "
                        f"{fk['ref_table']}.{col} not in its columns"
                    )
    return {"tables": normalized}


# ---------------------------------------------------------------- values

def _is_null(value, source_format: str) -> bool:
    if value is None:
        return True
    # CSV has no null literal: an empty field is null. JSON "" is a real
    # empty string and is NOT null. This asymmetry is deliberate/documented.
    return source_format == "csv" and value == ""


def _coerce(value, type_name):
    """Return (ok, canonical). Canonical is a tagged, hashable tuple.

    Tags keep True distinct from 1 and "001" distinct from "1", while
    1 and 1.0 (both JSON numbers) compare equal.
    """
    if type_name == "int":
        if isinstance(value, bool):
            return False, None
        if isinstance(value, int):
            return True, ("int", value)
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            return True, ("int", int(value))
        if isinstance(value, str) and _INT_RE.match(value):
            return True, ("int", int(value))
        return False, None
    if type_name == "number":
        if isinstance(value, bool):
            return False, None
        if isinstance(value, (int, float)):
            if isinstance(value, float) and not math.isfinite(value):
                return False, None
            return True, ("num", Decimal(str(value)).normalize())
        if isinstance(value, str) and _NUM_RE.match(value):
            try:
                return True, ("num", Decimal(value).normalize())
            except InvalidOperation:
                return False, None
        return False, None
    if type_name == "bool":
        if isinstance(value, bool):
            return True, ("bool", value)
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return True, ("bool", value.lower() == "true")
        return False, None
    if type_name == "date":
        if isinstance(value, str) and _DATE_RE.match(value):
            try:
                return True, ("date", date.fromisoformat(value).isoformat())
            except ValueError:
                return False, None
        return False, None
    if type_name == "string":
        if isinstance(value, str):
            return True, ("str", value)
        return False, None
    # No declared type: infer, but never merge bool with int, nor a
    # numeric string with a number ("001" and 1 stay different keys).
    if isinstance(value, bool):
        return True, ("bool", value)
    if isinstance(value, int):
        return True, ("int", value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return False, None
        if value.is_integer():
            return True, ("int", int(value))
        return True, ("num", Decimal(str(value)).normalize())
    if isinstance(value, str):
        return True, ("str", value)
    return False, None  # nested list/object cannot be a key or scalar column


def _short(value) -> str:
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


# ---------------------------------------------------------------- loading

def _load_rows(table: str, spec: dict, base: Path, allow_outside: bool, findings):
    fmt = spec["format"] or Path(spec["file"]).suffix.lower().lstrip(".")
    if fmt not in ("csv", "json", "jsonl"):
        raise SchemaError(
            f"table {table!r}: cannot infer format from {spec['file']!r}; "
            "set \"format\": \"csv\"|\"json\"|\"jsonl\""
        )
    path = (base / spec["file"]).resolve()
    if not allow_outside and base.resolve() not in path.parents and path != base.resolve():
        findings.append(
            Finding(
                "path-outside-base",
                f"file {spec['file']!r} resolves outside the schema directory; "
                "pass --allow-outside if that is intended",
                table=table,
            )
        )
        return fmt, []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        findings.append(
            Finding(
                "missing-file",
                f"cannot read {spec['file']!r}: {exc.strerror or exc}",
                table=table,
            )
        )
        return fmt, []
    except UnicodeDecodeError as exc:
        findings.append(
            Finding("bad-encoding", f"{spec['file']!r} is not UTF-8: {exc}", table=table)
        )
        return fmt, []

    if fmt == "csv":
        reader = csv.reader(text.splitlines())
        try:
            rows = list(reader)
        except csv.Error as exc:
            findings.append(Finding("bad-csv", f"{spec['file']!r}: {exc}", table=table))
            return fmt, []
        if not rows:
            findings.append(
                Finding("empty-file", f"{spec['file']!r} has no header row", table=table)
            )
            return fmt, []
        header = rows[0]
        if len(set(header)) != len(header):
            dupes = sorted({h for h in header if header.count(h) > 1})
            findings.append(
                Finding(
                    "duplicate-column",
                    f"CSV header repeats column(s): {', '.join(dupes)}",
                    table=table,
                )
            )
        out = []
        for i, row in enumerate(rows[1:], start=1):
            if not row or all(cell == "" for cell in row):
                continue  # blank line
            if len(row) != len(header):
                findings.append(
                    Finding(
                        "ragged-row",
                        f"row has {len(row)} fields, header has {len(header)}",
                        table=table,
                        row=i,
                    )
                )
                continue
            out.append((i, dict(zip(header, row))))
        return fmt, out

    if fmt == "jsonl":
        out = []
        for i, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                value = _parse_json_text(line, f"{spec['file']} line {i}")
            except SchemaError as exc:
                findings.append(Finding("bad-json", str(exc), table=table, row=i))
                continue
            if not isinstance(value, dict):
                findings.append(
                    Finding("bad-row", "each JSONL line must be an object",
                            table=table, row=i)
                )
                continue
            out.append((len(out) + 1, value))
        return fmt, out

    # json: a list of objects
    try:
        value = _parse_json_text(text, spec["file"])
    except SchemaError as exc:
        findings.append(Finding("bad-json", str(exc), table=table))
        return fmt, []
    if not isinstance(value, list):
        findings.append(
            Finding("bad-json", "top level must be a list of objects", table=table)
        )
        return fmt, []
    out = []
    for i, entry in enumerate(value, start=1):
        if not isinstance(entry, dict):
            findings.append(
                Finding("bad-row", "each entry must be an object", table=table, row=i)
            )
            continue
        out.append((i, entry))
    return fmt, out


# ---------------------------------------------------------------- check

def check(schema_path, allow_outside: bool = False) -> Report:
    schema = load_schema(schema_path)
    base = Path(schema_path).resolve().parent
    tables = schema["tables"]
    table_names = list(tables)
    table_index = {name: i for i, name in enumerate(table_names)}
    report = Report()
    findings = report.findings

    data = {}   # table -> [(row_no, dict)]
    formats = {}
    for name, spec in tables.items():
        fmt, rows = _load_rows(name, spec, base, allow_outside, findings)
        formats[name] = fmt
        data[name] = rows
        report.counts[name] = len(rows)

    def col_type(table, col):
        return (tables[table]["columns"].get(col) or {}).get("type")

    def canonical(table, col, value, type_override=None):
        """Canonical form or None if null/uncoercible. Null -> ('null',)."""
        if _is_null(value, formats[table]):
            return ("null",)
        ok, canon = _coerce(value, type_override or col_type(table, col))
        return canon if ok else None

    # Per-table column presence, types, required, enum.
    for name, spec in tables.items():
        declared = spec["columns"]
        seen_columns = set()
        for _, row in data[name]:
            seen_columns.update(row)
        if declared:
            for col in declared:
                if data[name] and col not in seen_columns:
                    findings.append(
                        Finding("missing-column",
                                f"declared column {col!r} is absent from the data",
                                table=name, column=col)
                    )
            for col in sorted(seen_columns - set(declared)):
                findings.append(
                    Finding("unknown-column",
                            f"column {col!r} is not declared in the schema",
                            table=name, column=col, severity="warning")
                )
        for row_no, row in data[name]:
            for col, cspec in declared.items():
                if col not in row:
                    if cspec.get("required"):
                        findings.append(
                            Finding("required-null", "required column is missing",
                                    table=name, row=row_no, column=col)
                        )
                    continue
                value = row[col]
                if _is_null(value, formats[name]):
                    if cspec.get("required"):
                        findings.append(
                            Finding("required-null", "required value is null/empty",
                                    table=name, row=row_no, column=col)
                        )
                    continue
                ok, canon = _coerce(value, cspec.get("type"))
                if not ok:
                    findings.append(
                        Finding(
                            "type-error",
                            f"value {_short(value)} is not a valid "
                            f"{cspec.get('type') or 'scalar'}",
                            table=name, row=row_no, column=col,
                        )
                    )
                    continue
                if "enum" in cspec:
                    allowed = set()
                    for entry in cspec["enum"]:
                        eok, ecanon = _coerce(entry, cspec.get("type"))
                        if eok:
                            allowed.add(ecanon)
                    if canon not in allowed:
                        findings.append(
                            Finding(
                                "enum-error",
                                f"value {_short(value)} is not one of "
                                f"{[_short(e) for e in cspec['enum']]}",
                                table=name, row=row_no, column=col,
                            )
                        )

    # Primary keys and unique constraints.
    def key_of(table, cols, row, type_overrides=None):
        parts = []
        for j, col in enumerate(cols):
            if col not in row:
                return None
            canon = canonical(
                table, col, row[col],
                (type_overrides or [None] * len(cols))[j],
            )
            if canon is None:
                return None
            parts.append(canon)
        return tuple(parts)

    for name, spec in tables.items():
        pk = spec["primary_key"]
        if pk:
            seen = {}
            for row_no, row in data[name]:
                if any(col not in row or _is_null(row[col], formats[name])
                       for col in pk):
                    findings.append(
                        Finding("pk-null", "primary key column is missing or null",
                                table=name, row=row_no, column=",".join(pk))
                    )
                    continue
                key = key_of(name, pk, row)
                if key is None:
                    continue  # type-error already reported
                if key in seen:
                    findings.append(
                        Finding(
                            "pk-duplicate",
                            f"primary key duplicates row {seen[key]}",
                            table=name, row=row_no, column=",".join(pk),
                        )
                    )
                else:
                    seen[key] = row_no
        unique_sets = list(spec["unique"])
        for col, cspec in spec["columns"].items():
            if cspec.get("unique"):
                unique_sets.append([col])
        for cols in unique_sets:
            seen = {}
            for row_no, row in data[name]:
                if any(col not in row or _is_null(row[col], formats[name])
                       for col in cols):
                    continue  # SQL: nulls do not collide under UNIQUE
                key = key_of(name, cols, row)
                if key is None:
                    continue
                if key in seen:
                    findings.append(
                        Finding(
                            "unique-duplicate",
                            f"unique value duplicates row {seen[key]}",
                            table=name, row=row_no, column=",".join(cols),
                        )
                    )
                else:
                    seen[key] = row_no

    # Foreign keys + row dependency graph.
    # node = (table, position in data[table]); edge child -> parent row.
    deps = {(name, i): set() for name in table_names for i in range(len(data[name]))}
    for name, spec in tables.items():
        for fk in spec["foreign_keys"]:
            ref_table, ref_cols, cols = fk["ref_table"], fk["ref_columns"], fk["columns"]
            # Referenced columns must identify at most one row, otherwise
            # "the parent" is ambiguous and an insert order is meaningless.
            ref_types = [col_type(ref_table, c) or col_type(name, cols[j])
                         for j, c in enumerate(ref_cols)]
            parent_index = {}
            ambiguous = False
            for pos, (row_no, row) in enumerate(data[ref_table]):
                key = key_of(ref_table, ref_cols, row, ref_types)
                if key is None or any(part == ("null",) for part in key):
                    continue
                if key in parent_index:
                    ambiguous = True
                else:
                    parent_index[key] = pos
            if ambiguous:
                findings.append(
                    Finding(
                        "ref-not-unique",
                        f"referenced columns {ref_table}({', '.join(ref_cols)}) "
                        "contain duplicates; declare them primary_key/unique "
                        "and fix the data",
                        table=name, column=",".join(cols),
                    )
                )
            for pos, (row_no, row) in enumerate(data[name]):
                values = [row.get(col) for col in cols]
                nulls = [_is_null(v, formats[name]) or col not in row
                         for v, col in zip(values, cols)]
                if all(nulls):
                    if not fk["nullable"]:
                        findings.append(
                            Finding("fk-null",
                                    "foreign key is null but nullable is false",
                                    table=name, row=row_no, column=",".join(cols))
                        )
                    continue
                if any(nulls):
                    findings.append(
                        Finding(
                            "fk-partial-null",
                            "composite foreign key is partly null; seed data "
                            "must be all-null or fully set",
                            table=name, row=row_no, column=",".join(cols),
                        )
                    )
                    continue
                key = key_of(name, cols, row, ref_types)
                if key is None:
                    continue  # type-error already reported
                parent_pos = parent_index.get(key)
                if parent_pos is None:
                    findings.append(
                        Finding(
                            "fk-orphan",
                            f"no row in {ref_table}({', '.join(ref_cols)}) "
                            f"matches {_short(values)}",
                            table=name, row=row_no, column=",".join(cols),
                        )
                    )
                elif not ambiguous:
                    deps[(name, pos)].add((ref_table, parent_pos))

    # Table-level cycle warning (distinct tables only; row cycle is the error).
    table_deps = {name: set() for name in table_names}
    for name, spec in tables.items():
        for fk in spec["foreign_keys"]:
            if fk["ref_table"] != name:
                table_deps[name].add(fk["ref_table"])
    report.table_order = _topo_tables(table_deps, table_index)
    if len(report.table_order) != len(table_names):
        stuck = [n for n in table_names if n not in report.table_order]
        findings.append(
            Finding(
                "table-cycle",
                f"foreign keys form a cycle between tables: {', '.join(stuck)}; "
                "row-level order may still exist if some links are null",
                severity="warning",
            )
        )
        report.table_order = []

    # Row-level insert order (Kahn, deterministic).
    order, cycle = _topo_rows(deps, table_index)
    if cycle:
        label = " -> ".join(_node_label(n, data, tables) for n in cycle)
        findings.append(
            Finding("row-cycle", f"rows reference each other in a cycle: {label}")
        )
    else:
        # Acyclic: the relative order is valid even if other findings
        # exist, but only trust it as an insert plan when report.ok.
        report.order = [
            {
                "table": name,
                "row": data[name][pos][0],
                "key": _key_label(name, data[name][pos][1], tables[name]),
            }
            for name, pos in order
        ]

    findings.sort(key=lambda f: (f.severity != "error", f.table or "",
                                 f.row or 0, f.code, f.column or ""))
    return report


def _key_label(table, row, spec):
    pk = spec["primary_key"]
    if pk and all(col in row for col in pk):
        return {col: row[col] for col in pk}
    return None


def _node_label(node, data, tables):
    name, pos = node
    row_no, row = data[name][pos]
    key = _key_label(name, row, tables[name])
    return f"{name}#{row_no}" + (f" {key}" if key else "")


def _topo_tables(deps, index):
    indegree = {n: len(d) for n, d in deps.items()}
    children = {n: [] for n in deps}
    for node, parents in deps.items():
        for parent in parents:
            children[parent].append(node)
    heap = [(index[n], n) for n in deps if indegree[n] == 0]
    heap.sort()
    out = []
    while heap:
        _, node = heappop(heap)
        out.append(node)
        for child in children[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heappush(heap, (index[child], child))
    return out


def _topo_rows(deps, table_index):
    indegree = {node: len(parents) for node, parents in deps.items()}
    children = {node: [] for node in deps}
    for node, parents in deps.items():
        for parent in parents:
            children[parent].append(node)

    def rank(node):
        return (table_index[node[0]], node[1])

    heap = [(rank(n), n) for n in deps if indegree[n] == 0]
    heap.sort()
    out = []
    while heap:
        _, node = heappop(heap)
        out.append(node)
        for child in children[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heappush(heap, (rank(child), child))
    if len(out) == len(deps):
        return out, None
    stuck = {n for n in deps if indegree[n] > 0}
    # Walk parent links inside the stuck set until a node repeats: a cycle.
    start = min(stuck, key=rank)
    path, seen_at, node = [], {}, start
    while node not in seen_at:
        seen_at[node] = len(path)
        path.append(node)
        parents = [p for p in deps[node] if p in stuck]
        node = min(parents, key=rank)
    cycle = path[seen_at[node]:] + [node]
    return out, cycle
