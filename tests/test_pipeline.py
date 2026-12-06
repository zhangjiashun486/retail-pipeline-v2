import importlib.util
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "retail.csv"
HEADER = FIXTURE.read_text(encoding="utf-8").splitlines()[0]


class RetailPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.db = self.path / "pipeline.sqlite3"

    def command(self, *args):
        return [sys.executable, "-B", "-X", "utf8", "-m", "retail_pipeline", "--db", str(self.db), *map(str, args)]

    def run_cli(self, *args, ok=True):
        result = subprocess.run(self.command(*args), cwd=ROOT, capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return json.loads(result.stdout) if ok else result

    def new_source(self, name, csv_text):
        path = self.path / name
        path.write_text(csv_text, encoding="utf-8")
        return path

    def test_exact_accounting_and_row_provenance(self):
        load = self.run_cli("load", FIXTURE)
        report = self.run_cli("report", load["batch"], "--json")
        self.assertEqual(report["rows"], {"input": 10, "accepted": 5, "quarantined": 5})
        self.assertEqual(report["amount_gbp"], {"gross": "3.2104", "returns": "0.2468", "net": "2.9636"})
        self.assertEqual(report["quarantine"], {
            "missing_customer": 1, "invalid_quantity": 1, "invalid_price": 1,
            "wrong_column_count": 1, "invalid_date": 1,
        })
        self.assertEqual(report["orders"], {
            "sale_invoices": 3, "return_invoices": 1, "customers": 2,
            "sale_lines": 4, "return_lines": 1,
        })
        self.assertEqual([(r["day"], r["country"], r["net_gbp"]) for r in report["daily_country"]], [
            ("2010-12-01", "United Kingdom", "0.4936"), ("2010-12-02", "France", "2.4700")
        ])
        with closing(sqlite3.connect(self.db, isolation_level=None)) as conn:
            self.assertEqual(conn.execute(
                "SELECT source_record, line_start, line_end, description FROM transactions WHERE source_record = 4"
            ).fetchone(), (4, 5, 6, "Multiline\ndescription"))
            row = conn.execute("SELECT raw_fields FROM quarantine WHERE source_record = 8").fetchone()
            self.assertEqual(json.loads(row[0]), ["1006", "A6", "Wrong width", "1", "12/2/2010 9:19", "1.00", "102"])
        self.assertEqual(self.run_cli("verify")["verified_batches"], 1)
        self.assertEqual(self.run_cli("report", load["batch"], "--json"), report)
        text = subprocess.check_output(self.command("report", load["batch"]), cwd=ROOT, encoding="utf-8")
        self.assertIn("2.9636", text)

    def test_concurrent_same_bytes_and_renamed_file_publish_once(self):
        copy = self.path / "copy.csv"
        shutil.copyfile(FIXTURE, copy)
        command1 = self.command("load", FIXTURE)
        command2 = self.command("load", copy)
        with subprocess.Popen(command1, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              encoding="utf-8") as first, subprocess.Popen(
                                  command2, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  encoding="utf-8"
                              ) as second:
            results = []
            for process in (first, second):
                stdout, stderr = process.communicate(timeout=30)
                self.assertEqual(process.returncode, 0, stderr)
                results.append(json.loads(stdout))
        self.assertEqual({r["status"] for r in results}, {"loaded", "replayed"})
        self.assertEqual(results[0]["batch"], results[1]["batch"])
        self.assertEqual(self.run_cli("verify")["verified_batches"], 1)
        with closing(sqlite3.connect(self.db, isolation_level=None)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 5)

    def test_changed_contents_are_a_new_batch(self):
        source = self.path / "same-name.csv"
        shutil.copyfile(FIXTURE, source)
        first = self.run_cli("load", source)
        source.write_bytes(source.read_bytes() + b"1010,A1,Extra,1,12/1/2010 8:26,1,101,France\n")
        changed = self.run_cli("load", source)
        self.assertNotEqual(first["batch"], changed["batch"])
        self.assertEqual(self.run_cli("verify")["verified_batches"], 2)
        self.assertEqual(self.run_cli("report", first["batch"], "--json")["rows"]["input"], 10)
        self.assertEqual(self.run_cli("report", changed["batch"], "--json")["rows"]["input"], 11)

    def test_late_database_failure_preserves_committed_batch_and_allows_retry(self):
        first = self.run_cli("load", FIXTURE)
        before = self.run_cli("report", first["batch"], "--json")
        source = self.new_source("next.csv", HEADER + "\n999,X,Extra,2,12/3/2010 9:00,1.50,101,France\n")
        with closing(sqlite3.connect(self.db, isolation_level=None)) as conn:
            conn.execute("""
                CREATE TRIGGER fail_batch_publication BEFORE INSERT ON batch_summary
                BEGIN SELECT RAISE(ABORT, 'publication failed'); END
            """)
        failed = self.run_cli("load", source, ok=False)
        self.assertIn("publication failed", failed.stderr)
        self.assertEqual(self.run_cli("report", first["batch"], "--json"), before)
        with closing(sqlite3.connect(self.db, isolation_level=None)) as conn:
            for table, expected in {"batches": 1, "transactions": 5, "quarantine": 5,
                                    "daily_country": 2, "batch_summary": 1}.items():
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], expected)
            conn.execute("DROP TRIGGER fail_batch_publication")
        second = self.run_cli("load", source)
        self.assertEqual(second["status"], "loaded")
        self.assertEqual(self.run_cli("report", second["batch"], "--json")["amount_gbp"]["net"], "3.0000")
        self.assertEqual(self.run_cli("verify")["verified_batches"], 2)

    def test_unrecoverable_csv_aborts_batch_after_valid_records(self):
        source = self.new_source("bad.csv", HEADER + "\n999,X,Valid,1,12/3/2010 9:00,1.00,101,France\n" * 2050
                                 + '1000,X,"open quote,1,12/3/2010 9:01,1.00,101,France\n')
        self.assertIn("CSV", self.run_cli("load", source, ok=False).stderr)
        self.assertEqual(self.run_cli("verify")["verified_batches"], 0)

    def test_missing_header_and_header_only_have_distinct_outcomes(self):
        invalid = self.new_source("bad-header.csv", "wrong,header\n")
        self.assertIn("header", self.run_cli("load", invalid, ok=False).stderr)
        empty = self.new_source("no-rows.csv", HEADER + "\n")
        load = self.run_cli("load", empty)
        report = self.run_cli("report", load["batch"], "--json")
        self.assertEqual(report["rows"], {"input": 0, "accepted": 0, "quarantined": 0})
        self.assertEqual(report["amount_gbp"]["net"], "0.0000")

    def test_verify_detects_same_total_with_wrong_daily_distribution(self):
        batch = self.run_cli("load", FIXTURE)["batch"]
        with closing(sqlite3.connect(self.db, isolation_level=None)) as conn:
            conn.execute("""
                UPDATE daily_country SET gross_units = gross_units + CASE WHEN country = 'France' THEN 1 ELSE -1 END
                WHERE batch_id = ?
            """, (batch,))
        self.assertIn("daily_country", self.run_cli("verify", ok=False).stderr)


    def test_html_shows_aggregate_report_and_treats_input_as_text(self):
        source = self.new_source("markup.csv", HEADER + "\n1,A,PRIVATE LINE ITEM,2,12/1/2010 8:26,0.10,101,<b>country</b>\n")
        batch = self.run_cli("load", source)["batch"]
        page = subprocess.check_output(self.command("report", batch, "--html"), cwd=ROOT, encoding="utf-8")
        self.assertIn("<!doctype html>", page.lower())
        self.assertIn("&lt;b&gt;country&lt;/b&gt;", page)
        self.assertNotIn("<b>country</b>", page)
        self.assertNotIn("PRIVATE LINE ITEM", page)
        self.assertIn("0.2000", page)

    @unittest.skipUnless(importlib.util.find_spec("pyarrow"), "PyArrow is optional")
    def test_parquet_uses_typed_decimal_and_preserves_published_file_on_error(self):
        import pyarrow as pa
        import pyarrow.parquet as pq

        batch = self.run_cli("load", FIXTURE)["batch"]
        target = self.path / "batch.parquet"
        self.assertEqual(self.run_cli("export-parquet", batch, target)["rows"], 5)
        table = pq.read_table(target)
        self.assertEqual(table.schema.field("amount_gbp").type, pa.decimal128(19, 4))
        self.assertEqual(table.schema.metadata[b"batch_id"], batch.encode())
        self.assertEqual(table["source_record"].to_pylist(), [1, 2, 3, 4, 10])
        self.assertEqual(sum(table["amount_gbp"].to_pylist()), Decimal("2.9636"))
        published = target.read_bytes()
        failure = self.run_cli("export-parquet", "missing", target, ok=False)
        self.assertIn("unknown batch", failure.stderr)
        self.assertEqual(target.read_bytes(), published)
        blocked = self.path / "directory.parquet"
        blocked.mkdir()
        self.run_cli("export-parquet", batch, blocked, ok=False)
        self.assertTrue(blocked.is_dir())
        self.assertEqual(list(self.path.glob(".export-*")), [])
    def daily(self):
        return {(row["day"], row["country"]): row["net_gbp"] for row in self.run_cli("daily", "--json")["groups"]}

    def test_overlapping_batches_merge_once_but_keep_in_batch_duplicates(self):
        first = self.run_cli("load", FIXTURE)
        self.assertEqual(first["duplicates"], 0)
        overlap = self.new_source(
            "overlap.csv",
            FIXTURE.read_text(encoding="utf-8") + "2001,B1,Extra France,1,12/2/2010 9:30,0.5000,102,France\n",
        )
        second = self.run_cli("load", overlap)
        self.assertEqual(second["duplicates"], 5)
        report = self.run_cli("report", second["batch"], "--json")
        self.assertEqual(report["rows"]["accepted"], 6)
        self.assertEqual(self.daily(), {
            ("2010-12-01", "United Kingdom"): "0.4936",
            ("2010-12-02", "France"): "2.9700",
        })
        self.assertEqual(self.run_cli("verify")["daily_groups"], 2)

    def test_replayed_file_leaves_merged_totals_untouched(self):
        self.run_cli("load", FIXTURE)
        before = self.daily()
        self.assertEqual(self.run_cli("load", FIXTURE)["status"], "replayed")
        self.assertEqual(self.daily(), before)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0], 5)

    def test_rebuild_reproduces_merged_totals_after_backfill(self):
        self.run_cli("load", FIXTURE)
        expected = self.daily()
        with closing(sqlite3.connect(self.db, isolation_level=None)) as conn:
            conn.execute("DELETE FROM daily_totals")
            conn.execute("DELETE FROM ledger")
        self.assertIn("rebuild", self.run_cli("verify", ok=False).stderr)
        rebuilt = self.run_cli("rebuild")
        self.assertEqual(rebuilt["ledger_rows"], 5)
        self.assertEqual(self.daily(), expected)
        self.assertEqual(self.run_cli("verify")["daily_groups"], 2)

    def test_verify_rejects_tampered_merged_totals(self):
        self.run_cli("load", FIXTURE)
        with closing(sqlite3.connect(self.db, isolation_level=None)) as conn:
            conn.execute("UPDATE daily_totals SET net_units = net_units + 1 WHERE country = 'France'")
        self.assertIn("merged ledger", self.run_cli("verify", ok=False).stderr)


if __name__ == "__main__":
    unittest.main()
