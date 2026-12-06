import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .source import PipelineError, RULES_VERSION, gbp, normalize, parse_rows, source_snapshot


SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
BUFFER_ROWS = 2_000
SUMMARY = """
    SELECT
        (SELECT COUNT(*) FROM transactions WHERE batch_id = :batch) AS accepted_rows,
        (SELECT COUNT(*) FROM quarantine WHERE batch_id = :batch) AS quarantine_rows,
        COALESCE(SUM(kind = 'sale'), 0) AS sale_lines,
        COALESCE(SUM(kind = 'return'), 0) AS return_lines,
        COUNT(DISTINCT CASE WHEN kind = 'sale' THEN invoice_no END) AS sale_invoices,
        COUNT(DISTINCT CASE WHEN kind = 'return' THEN invoice_no END) AS return_invoices,
        COUNT(DISTINCT customer_id) AS customers,
        COALESCE(SUM(CASE WHEN kind = 'sale' THEN amount_units END), 0) AS gross_units,
        COALESCE(SUM(CASE WHEN kind = 'return' THEN -amount_units END), 0) AS return_units,
        COALESCE(SUM(amount_units), 0) AS net_units
    FROM transactions WHERE batch_id = :batch
"""
ROLLUP = """
    SELECT COALESCE(SUM(sale_lines), 0), COALESCE(SUM(return_lines), 0),
           COALESCE(SUM(gross_units), 0), COALESCE(SUM(return_units), 0), COALESCE(SUM(net_units), 0)
    FROM daily_country WHERE batch_id = ?
"""


@contextmanager
def database(path, *, write=False):
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path.as_uri() + ("?mode=rwc" if write else "?mode=ro"), uri=True,
                           timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        if write:
            conn.executescript(SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
        else:
            conn.execute("BEGIN")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def ledger_row(batch, record, seen):
    """Business identity plus the occurrence number inside the batch.

    Two identical invoice lines in one batch are real, so the occurrence number keeps them
    apart; the same two lines in a later batch are the same business facts and collapse.
    """
    invoice, stock, _, sold_at, customer, country, kind, quantity, price, amount = record
    material = "\x1f".join((invoice, stock, sold_at, customer, country, kind, str(quantity), str(price)))
    seen[material] += 1
    key = hashlib.sha256(f"{material}\x1f{seen[material]}".encode("utf-8")).hexdigest()
    return (key, batch, invoice, stock, sold_at, customer, country, kind, quantity, price, amount)


def write_rows(conn, accepted, rejected, ledger):
    before = conn.total_changes
    considered = len(ledger)
    conn.executemany("INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", accepted)
    conn.executemany("INSERT INTO quarantine VALUES (?, ?, ?, ?, ?, ?)", rejected)
    seen_rows = len(accepted) + len(rejected)
    if ledger:
        conn.executemany("INSERT OR IGNORE INTO ledger VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", ledger)
    inserted = conn.total_changes - before - seen_rows
    accepted.clear()
    rejected.clear()
    ledger.clear()
    return inserted, considered


def load_file(db_path, source):
    if db_path.exists() and source.samefile(db_path):
        raise PipelineError("CSV input and database must use different files")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with source_snapshot(source, db_path.parent) as (batch, size, encoding, text):
        with database(db_path, write=True) as conn:
            existing = conn.execute("SELECT rules_version FROM batches WHERE batch_id = ?", (batch,)).fetchone()
            if existing:
                if existing["rules_version"] != RULES_VERSION:
                    raise PipelineError("this file was loaded under different rules; use a separate database")
                return {"status": "replayed", "batch": batch}
            conn.execute("INSERT INTO batches VALUES (?, ?, ?, ?, ?, ?, 0)", (
                batch, source.name, size, encoding, RULES_VERSION, datetime.now(timezone.utc).isoformat(),
            ))
            accepted, rejected, ledger = [], [], []
            seen, duplicates, input_rows = defaultdict(int), 0, 0
            for position, fields in parse_rows(text):
                input_rows = position[0]
                reason, record = normalize(fields)
                if reason:
                    rejected.append((batch, *position, reason, json.dumps(fields, ensure_ascii=False)))
                else:
                    accepted.append((batch, *position, *record))
                    ledger.append(ledger_row(batch, record, seen))
                if len(accepted) + len(rejected) >= BUFFER_ROWS:
                    inserted, considered = write_rows(conn, accepted, rejected, ledger)
                    duplicates += considered - inserted
            inserted, considered = write_rows(conn, accepted, rejected, ledger)
            duplicates += considered - inserted
            conn.execute("UPDATE batches SET input_rows = ? WHERE batch_id = ?", (input_rows, batch))
            conn.execute("INSERT INTO daily_country SELECT * FROM expected_daily_country WHERE batch_id = ?", (batch,))
            conn.execute("INSERT INTO batch_summary SELECT :batch, summary.* FROM (" + SUMMARY + ") AS summary",
                         {"batch": batch})
            refresh_daily(conn, batch)
            reconcile(conn, batch)
    return {"status": "loaded", "batch": batch, "duplicates": duplicates}


def reconcile(conn, batch):
    params = {"batch": batch}
    meta = conn.execute("SELECT input_rows FROM batches WHERE batch_id = :batch", params).fetchone()
    summary = conn.execute("SELECT * FROM batch_summary WHERE batch_id = :batch", params).fetchone()
    expected = conn.execute(SUMMARY, params).fetchone()
    if summary is None or tuple(summary)[1:] != tuple(expected):
        raise PipelineError(f"batch_summary does not match transaction and quarantine rows for {batch}")
    if summary["accepted_rows"] + summary["quarantine_rows"] != meta["input_rows"]:
        raise PipelineError(f"input row count does not match dispositions for {batch}")
    invalid_record = conn.execute("""
        SELECT 1 FROM transactions AS t JOIN quarantine AS q USING (batch_id, source_record)
        WHERE t.batch_id = :batch
        UNION ALL
        SELECT 1 FROM transactions WHERE batch_id = :batch AND source_record > :count
        UNION ALL
        SELECT 1 FROM quarantine WHERE batch_id = :batch AND source_record > :count
        LIMIT 1
    """, {"batch": batch, "count": meta["input_rows"]}).fetchone()
    if invalid_record:
        raise PipelineError(f"invalid or overlapping record positions in {batch}")
    for actual, reference in (
        ("daily_country", "expected_daily_country"), ("expected_daily_country", "daily_country"),
    ):
        difference = conn.execute(f"""
            SELECT * FROM {actual} WHERE batch_id = :batch
            EXCEPT
            SELECT * FROM {reference} WHERE batch_id = :batch
        """, params).fetchone()
        if difference:
            raise PipelineError(f"daily_country does not match transaction rows for {batch}")
    rollup_keys = ("sale_lines", "return_lines", "gross_units", "return_units", "net_units")
    if tuple(conn.execute(ROLLUP, (batch,)).fetchone()) != tuple(summary[key] for key in rollup_keys):
        raise PipelineError(f"daily_country rollup does not match batch totals for {batch}")
    if summary["gross_units"] - summary["return_units"] != summary["net_units"]:
        raise PipelineError(f"gross minus returns does not match net for {batch}")


DAILY_AGG = """
    SELECT substr(sold_at, 1, 10) AS day, country,
           SUM(kind = 'sale'), SUM(kind = 'return'),
           SUM(CASE WHEN kind = 'sale' THEN amount_units ELSE 0 END),
           SUM(CASE WHEN kind = 'return' THEN -amount_units ELSE 0 END),
           SUM(amount_units)
    FROM ledger GROUP BY 1, 2
"""
DAILY_MISMATCH = f"SELECT * FROM daily_totals EXCEPT SELECT * FROM ({DAILY_AGG})"
DAILY_MISSING = f"SELECT * FROM ({DAILY_AGG}) EXCEPT SELECT * FROM daily_totals"


def refresh_daily(conn, batch):
    """Recompute only the day/country groups this batch touched."""
    groups = conn.execute(
        "SELECT DISTINCT substr(sold_at, 1, 10), country FROM transactions WHERE batch_id = ?", (batch,)
    ).fetchall()
    for day, country in groups:
        conn.execute("DELETE FROM daily_totals WHERE day = ? AND country = ?", (day, country))
        conn.execute(f"""
            INSERT INTO daily_totals
            SELECT substr(sold_at, 1, 10), country,
                   SUM(kind = 'sale'), SUM(kind = 'return'),
                   SUM(CASE WHEN kind = 'sale' THEN amount_units ELSE 0 END),
                   SUM(CASE WHEN kind = 'return' THEN -amount_units ELSE 0 END),
                   SUM(amount_units)
            FROM ledger WHERE substr(sold_at, 1, 10) = ? AND country = ?
            GROUP BY 1, 2
        """, (day, country))


def daily_totals(db_path):
    with database(db_path) as conn:
        rows = conn.execute("SELECT * FROM daily_totals ORDER BY day, country")
        return {
            "status": "daily",
            "groups": [{
                "day": row["day"], "country": row["country"], "sale_lines": row["sale_lines"],
                "return_lines": row["return_lines"], "gross_gbp": gbp(row["gross_units"]),
                "return_gbp": gbp(row["return_units"]), "net_gbp": gbp(row["net_units"]),
            } for row in rows],
        }


def rebuild_ledger(db_path):
    """Backfill ledger and daily totals from batches loaded before the merge tables existed."""
    with database(db_path, write=True) as conn:
        conn.execute("DELETE FROM ledger")
        conn.execute("DELETE FROM daily_totals")
        seen = defaultdict(int)
        buffer = []
        total = 0
        rows = conn.execute("""
            SELECT batch_id, invoice_no, stock_code, description, sold_at, customer_id, country,
                   kind, quantity, unit_price_units, amount_units
            FROM transactions ORDER BY batch_id, source_record
        """)
        for row in rows:
            record = (row[1], row[2], row[3], row[4], row[5], row[6], row[7], row[8], row[9], row[10])
            buffer.append(ledger_row(row[0], record, seen))
            total += 1
            if len(buffer) >= BUFFER_ROWS:
                conn.executemany("INSERT OR IGNORE INTO ledger VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", buffer)
                buffer.clear()
        if buffer:
            conn.executemany("INSERT OR IGNORE INTO ledger VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", buffer)
        conn.execute("INSERT INTO daily_totals " + DAILY_AGG)
        rows_written = conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]
        groups = conn.execute("SELECT COUNT(*) FROM daily_totals").fetchone()[0]
        if conn.execute(DAILY_MISMATCH).fetchone() or conn.execute(DAILY_MISSING).fetchone():
            raise PipelineError("daily totals do not match the merged ledger after rebuild")
    return {"status": "rebuilt", "transaction_rows": total, "ledger_rows": rows_written, "daily_groups": groups}



    row = conn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch,)).fetchone()
    if row is None:
        raise PipelineError(f"unknown batch: {batch}")
    return dict(row)


def get_batch(conn, batch):
    row = conn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch,)).fetchone()
    if row is None:
        raise PipelineError(f"unknown batch: {batch}")
    return dict(row)


def report(db_path, batch):
    with database(db_path) as conn:
        meta = get_batch(conn, batch)
        summary = conn.execute("SELECT * FROM batch_summary WHERE batch_id = ?", (batch,)).fetchone()
        if summary is None:
            raise PipelineError(f"missing batch_summary for {batch}")
        daily = conn.execute("SELECT * FROM daily_country WHERE batch_id = ? ORDER BY day, country", (batch,))
        reasons = conn.execute("""
            SELECT reason, COUNT(*) FROM quarantine WHERE batch_id = ? GROUP BY reason ORDER BY reason
        """, (batch,))
        return {
            "batch": batch,
            "source": {k: meta[k] for k in ("source_name", "source_bytes", "encoding", "rules_version", "loaded_utc")},
            "rows": {"input": meta["input_rows"], "accepted": summary["accepted_rows"],
                     "quarantined": summary["quarantine_rows"]},
            "orders": {k: summary[k] for k in (
                "sale_invoices", "return_invoices", "customers", "sale_lines", "return_lines",
            )},
            "amount_gbp": {"gross": gbp(summary["gross_units"]), "returns": gbp(summary["return_units"]),
                           "net": gbp(summary["net_units"])},
            "quarantine": dict(reasons),
            "daily_country": [{
                "day": row["day"], "country": row["country"], "sale_lines": row["sale_lines"],
                "return_lines": row["return_lines"], "gross_gbp": gbp(row["gross_units"]),
                "return_gbp": gbp(row["return_units"]), "net_gbp": gbp(row["net_units"]),
            } for row in daily],
        }


def verify(db_path):
    with database(db_path) as conn:
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise PipelineError("foreign key violations found")
        batches = [row[0] for row in conn.execute("SELECT batch_id FROM batches ORDER BY batch_id")]
        for batch in batches:
            reconcile(conn, batch)
        transactions = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        ledger = conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]
        if transactions and not ledger:
            raise PipelineError("merged ledger is empty; run 'rebuild' to backfill it")
        if conn.execute(DAILY_MISSING).fetchone() or conn.execute(DAILY_MISMATCH).fetchone():
            raise PipelineError("daily totals do not match the merged ledger")
        merged = conn.execute("SELECT COUNT(*) FROM daily_totals").fetchone()[0]
    return {"status": "verified", "verified_batches": len(batches), "batches": batches, "daily_groups": merged}
