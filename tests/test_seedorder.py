"""Adversarial tests for seedorder. Run: python -m unittest discover -s tests"""
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from seedorder import SchemaError, check  # noqa: E402
from seedorder.cli import main  # noqa: E402


class SeedCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def run_schema(self, tables, files):
        for name, text in files.items():
            self.write(name, text)
        schema = self.write("schema.json", json.dumps({"tables": tables}))
        return check(schema)

    def codes(self, report):
        return [f.code for f in report.findings]


def users_orders(**order_over):
    tables = {
        "users": {
            "file": "users.csv", "primary_key": ["id"],
            "columns": {"id": {"type": "int", "required": True},
                        "email": {"type": "string", "unique": True}},
        },
        "orders": {
            "file": "orders.json", "primary_key": ["id"],
            "columns": {"id": {"type": "int"}, "user_id": {"type": "int"}},
            "foreign_keys": [{"columns": ["user_id"],
                              "references": {"table": "users",
                                             "columns": ["id"]}}],
        },
    }
    tables["orders"].update(order_over)
    return tables


class TestHappyAndOrder(SeedCase):
    def test_csv_parent_json_child_cross_format_int_keys(self):
        report = self.run_schema(users_orders(), {
            "users.csv": "id,email\n1,a@x.invalid\n2,b@x.invalid\n",
            "orders.json": '[{"id": 9, "user_id": 2}]',
        })
        self.assertTrue(report.ok, report.findings)
        self.assertEqual(report.table_order, ["users", "orders"])
        tables_in_order = [e["table"] for e in report.order]
        self.assertLess(tables_in_order.index("users"),
                        tables_in_order.index("orders"))

    def test_self_reference_rows_reordered(self):
        report = self.run_schema(
            {"emp": {"file": "emp.csv", "primary_key": ["id"],
                     "columns": {"id": {"type": "int"},
                                 "manager_id": {"type": "int"}},
                     "foreign_keys": [{"columns": ["manager_id"],
                                       "references": {"table": "emp",
                                                      "columns": ["id"]}}]}},
            {"emp.csv": "id,manager_id\n3,2\n2,1\n1,\n"})
        self.assertTrue(report.ok, report.findings)
        self.assertEqual([e["key"]["id"] for e in report.order], ["1", "2", "3"])

    def test_random_dag_order_respects_every_edge(self):
        rng = random.Random(20261223)
        n = 120
        rows = []
        edges = []
        for i in range(1, n + 1):
            parent = rng.choice([None] + list(range(1, i))) if i > 1 else None
            rows.append({"id": i, "parent_id": parent})
            if parent:
                edges.append((parent, i))
        rng.shuffle(rows)
        report = self.run_schema(
            {"node": {"file": "node.json", "primary_key": ["id"],
                      "columns": {"id": {"type": "int"},
                                  "parent_id": {"type": "int"}},
                      "foreign_keys": [{"columns": ["parent_id"],
                                        "references": {"table": "node",
                                                       "columns": ["id"]}}]}},
            {"node.json": json.dumps(rows)})
        self.assertTrue(report.ok, report.findings)
        position = {e["key"]["id"]: i for i, e in enumerate(report.order)}
        for parent, child in edges:
            self.assertLess(position[parent], position[child])


class TestKeysAndTypes(SeedCase):
    def test_bool_is_not_int_one(self):
        # Python hashes True == 1; a naive set-based checker merges them.
        report = self.run_schema(
            {"t": {"file": "t.json", "primary_key": ["id"],
                   "columns": {"id": {}}}},
            {"t.json": '[{"id": true}, {"id": 1}]'})
        self.assertNotIn("pk-duplicate", self.codes(report))

    def test_int_one_equals_float_one_point_zero(self):
        report = self.run_schema(
            {"t": {"file": "t.json", "primary_key": ["id"],
                   "columns": {"id": {}}}},
            {"t.json": '[{"id": 1}, {"id": 1.0}]'})
        self.assertIn("pk-duplicate", self.codes(report))

    def test_leading_zero_string_keys_stay_distinct(self):
        report = self.run_schema(
            {"t": {"file": "t.csv", "primary_key": ["sku"],
                   "columns": {"sku": {"type": "string"}}}},
            {"t.csv": "sku\n001\n1\n"})
        self.assertTrue(report.ok, report.findings)

    def test_underscore_and_unicode_digits_rejected_as_int(self):
        for bad in ("1_0", "١٢", " 1", "1 ", "+-1", "1e3"):
            with self.subTest(bad=bad):
                report = self.run_schema(
                    {"t": {"file": "t.csv", "primary_key": ["id"],
                           "columns": {"id": {"type": "int"}}}},
                    {"t.csv": f"id\n{bad}\n"})
                self.assertIn("type-error", self.codes(report))

    def test_nan_and_infinity_json_rejected(self):
        for bad in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(bad=bad):
                report = self.run_schema(
                    {"t": {"file": "t.json", "columns": {"v": {"type": "number"}}}},
                    {"t.json": f'[{{"v": {bad}}}]'})
                self.assertIn("bad-json", self.codes(report))

    def test_invalid_calendar_date_rejected(self):
        report = self.run_schema(
            {"t": {"file": "t.csv", "columns": {"d": {"type": "date"}}}},
            {"t.csv": "d\n2026-02-31\n"})
        self.assertIn("type-error", self.codes(report))

    def test_csv_empty_is_null_but_json_empty_string_is_not(self):
        report = self.run_schema(
            {"t": {"file": "t.json",
                   "columns": {"name": {"type": "string", "required": True}}}},
            {"t.json": '[{"name": ""}]'})
        self.assertTrue(report.ok, report.findings)
        report = self.run_schema(
            {"t": {"file": "t.csv",
                   "columns": {"name": {"type": "string", "required": True}}}},
            {"t.csv": "name\n\n"})  # blank line skipped, no rows at all
        self.assertEqual(report.counts["t"], 0)

    def test_unique_nulls_do_not_collide(self):
        report = self.run_schema(
            {"t": {"file": "t.json",
                   "columns": {"email": {"type": "string", "unique": True}}}},
            {"t.json": '[{"email": null}, {"email": null}]'})
        self.assertTrue(report.ok, report.findings)

    def test_composite_pk_and_fk(self):
        tables = {
            "parent": {"file": "p.csv", "primary_key": ["a", "b"],
                       "columns": {"a": {"type": "int"}, "b": {"type": "string"}}},
            "child": {"file": "c.json", "primary_key": ["id"],
                      "columns": {"id": {"type": "int"}, "pa": {"type": "int"},
                                  "pb": {"type": "string"}},
                      "foreign_keys": [{"columns": ["pa", "pb"],
                                        "references": {"table": "parent",
                                                       "columns": ["a", "b"]}}]},
        }
        report = self.run_schema(tables, {
            "p.csv": "a,b\n1,x\n1,y\n",
            "c.json": '[{"id": 1, "pa": 1, "pb": "y"},'
                      ' {"id": 2, "pa": 1, "pb": "z"}]',
        })
        orphans = [f for f in report.findings if f.code == "fk-orphan"]
        self.assertEqual([f.row for f in orphans], [2])

    def test_partial_null_composite_fk_is_error(self):
        tables = {
            "parent": {"file": "p.csv", "primary_key": ["a", "b"],
                       "columns": {"a": {"type": "int"}, "b": {"type": "int"}}},
            "child": {"file": "c.json",
                      "columns": {"pa": {"type": "int"}, "pb": {"type": "int"}},
                      "foreign_keys": [{"columns": ["pa", "pb"],
                                        "references": {"table": "parent",
                                                       "columns": ["a", "b"]}}]},
        }
        report = self.run_schema(tables, {
            "p.csv": "a,b\n1,2\n",
            "c.json": '[{"pa": 1, "pb": null}]',
        })
        self.assertIn("fk-partial-null", self.codes(report))


class TestFindings(SeedCase):
    def test_orphan_pk_duplicate_enum_required(self):
        tables = users_orders()
        tables["orders"]["columns"]["status"] = {
            "type": "string", "enum": ["placed"], "required": True}
        report = self.run_schema(tables, {
            "users.csv": "id,email\n1,a@x.invalid\n1,a@x.invalid\n",
            "orders.json": '[{"id": 1, "user_id": 99, "status": "lost"},'
                           ' {"id": 2, "user_id": null, "status": null}]',
        })
        for code in ("pk-duplicate", "unique-duplicate", "fk-orphan",
                     "enum-error", "required-null"):
            self.assertIn(code, self.codes(report), code)

    def test_non_nullable_fk_null(self):
        tables = users_orders()
        tables["orders"]["foreign_keys"][0]["nullable"] = False
        report = self.run_schema(tables, {
            "users.csv": "id,email\n1,a@x.invalid\n",
            "orders.json": '[{"id": 1, "user_id": null}]',
        })
        self.assertIn("fk-null", self.codes(report))

    def test_referenced_columns_must_be_unique(self):
        tables = {
            "parent": {"file": "p.csv",
                       "columns": {"code": {"type": "string"}}},
            "child": {"file": "c.csv",
                      "columns": {"code": {"type": "string"}},
                      "foreign_keys": [{"columns": ["code"],
                                        "references": {"table": "parent",
                                                       "columns": ["code"]}}]},
        }
        report = self.run_schema(tables, {
            "p.csv": "code\nx\nx\n", "c.csv": "code\nx\n"})
        self.assertIn("ref-not-unique", self.codes(report))

    def test_self_cycle_and_self_loop_reported_with_path(self):
        spec = {"emp": {"file": "emp.csv", "primary_key": ["id"],
                        "columns": {"id": {"type": "int"},
                                    "manager_id": {"type": "int"}},
                        "foreign_keys": [{"columns": ["manager_id"],
                                          "references": {"table": "emp",
                                                         "columns": ["id"]}}]}}
        report = self.run_schema(spec, {"emp.csv": "id,manager_id\n1,2\n2,1\n"})
        self.assertIn("row-cycle", self.codes(report))
        self.assertEqual(report.order, [])
        report = self.run_schema(spec, {"emp.csv": "id,manager_id\n1,1\n"})
        self.assertIn("row-cycle", self.codes(report))

    def test_mutual_table_cycle_warns_but_null_link_orders_rows(self):
        tables = {
            "a": {"file": "a.json", "primary_key": ["id"],
                  "columns": {"id": {"type": "int"}, "b_id": {"type": "int"}},
                  "foreign_keys": [{"columns": ["b_id"],
                                    "references": {"table": "b",
                                                   "columns": ["id"]}}]},
            "b": {"file": "b.json", "primary_key": ["id"],
                  "columns": {"id": {"type": "int"}, "a_id": {"type": "int"}},
                  "foreign_keys": [{"columns": ["a_id"],
                                    "references": {"table": "a",
                                                   "columns": ["id"]}}]},
        }
        report = self.run_schema(tables, {
            "a.json": '[{"id": 1, "b_id": 1}]',
            "b.json": '[{"id": 1, "a_id": null}]',
        })
        self.assertIn("table-cycle", self.codes(report))
        self.assertTrue(report.ok, report.findings)  # warning only
        self.assertEqual([e["table"] for e in report.order], ["b", "a"])


class TestMalformedInput(SeedCase):
    def test_duplicate_json_keys_in_data_and_schema(self):
        report = self.run_schema(
            {"t": {"file": "t.json", "columns": {"id": {"type": "int"}}}},
            {"t.json": '[{"id": 1, "id": 2}]'})
        self.assertIn("bad-json", self.codes(report))
        schema = self.write(
            "dup.json",
            '{"tables": {"t": {"file": "t.json"}, "t": {"file": "x.json"}}}')
        with self.assertRaises(SchemaError):
            check(schema)

    def test_duplicate_csv_header_and_ragged_row_and_bom(self):
        report = self.run_schema(
            {"t": {"file": "t.csv", "columns": {"id": {"type": "int"}}}},
            {"t.csv": "id,id\n1,2\n"})
        self.assertIn("duplicate-column", self.codes(report))
        report = self.run_schema(
            {"t": {"file": "t.csv", "columns": {"id": {"type": "int"},
                                                "x": {"type": "string"}}}},
            {"t.csv": "id,x\n1\n"})
        self.assertIn("ragged-row", self.codes(report))
        path = self.dir / "bom.csv"
        path.write_bytes(b"\xef\xbb\xbfid\n1\n")
        schema = self.write("schema.json", json.dumps({"tables": {
            "t": {"file": "bom.csv", "primary_key": ["id"],
                  "columns": {"id": {"type": "int"}}}}}))
        self.assertTrue(check(schema).ok)

    def test_missing_file_and_path_traversal_blocked(self):
        report = self.run_schema(
            {"t": {"file": "nope.csv", "columns": {}}}, {})
        self.assertIn("missing-file", self.codes(report))
        outside = self.dir.parent / "outside-secret.csv"
        report = self.run_schema(
            {"t": {"file": "../outside-secret.csv", "columns": {}}}, {})
        self.assertIn("path-outside-base", self.codes(report))
        self.assertFalse(outside.exists() and report.ok)

    def test_unknown_fk_table_and_bad_schema_shapes(self):
        with self.assertRaises(SchemaError):
            self.run_schema(
                {"t": {"file": "t.csv",
                       "foreign_keys": [{"columns": ["x"],
                                         "references": {"table": "ghost",
                                                        "columns": ["id"]}}]}},
                {"t.csv": "x\n1\n"})
        schema = self.write("bad.json", '{"tables": {}}')
        with self.assertRaises(SchemaError):
            check(schema)

    def test_nested_value_in_scalar_column(self):
        report = self.run_schema(
            {"t": {"file": "t.json", "columns": {"v": {"type": "string"}}}},
            {"t.json": '[{"v": {"nested": 1}}]'})
        self.assertIn("type-error", self.codes(report))

    def test_jsonl_and_empty_table(self):
        report = self.run_schema(
            {"t": {"file": "t.jsonl", "primary_key": ["id"],
                   "columns": {"id": {"type": "int"}}}},
            {"t.jsonl": '{"id": 1}\n\n{"id": 2}\n'})
        self.assertTrue(report.ok, report.findings)
        self.assertEqual(report.counts["t"], 2)


class TestCli(SeedCase):
    def test_exit_codes_and_json_output(self):
        self.write("users.csv", "id,email\n1,a@x.invalid\n")
        self.write("orders.json", '[{"id": 1, "user_id": 99}]')
        schema = self.write("schema.json",
                            json.dumps({"tables": users_orders()}))
        self.assertEqual(main(["check", str(schema)]), 1)
        self.write("orders.json", '[{"id": 1, "user_id": 1}]')
        self.assertEqual(main(["check", str(schema), "--format", "json"]), 0)
        self.assertEqual(main(["check", str(self.dir / "missing.json")]), 2)

    def test_module_entrypoint_on_example(self):
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, "-m", "seedorder", "check",
             str(root / "examples" / "shop" / "schema.json"), "--order"],
            capture_output=True, text=True,
            env={"PYTHONPATH": str(root / "src"), "PATH": "/usr/bin:/bin"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("insert order:", proc.stdout)


if __name__ == "__main__":
    unittest.main()
