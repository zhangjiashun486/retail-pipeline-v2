"""Reconcile the bundled project dataset independently of the ETL implementation."""
import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path


SOURCE_SHA256 = "0862b07f7181718695fdaeafa11b2a104de545465020ec58972bcb19f9b7f9a2"


def require(condition, message):
    if not condition:
        raise SystemExit(f"reconciliation failed: {message}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--parquet", type=Path)
    args = parser.parse_args()

    with args.source.open("rb") as binary:
        digest = hashlib.file_digest(binary, "sha256").hexdigest()
    require(digest == SOURCE_SHA256, "this check expects the original OnlineRetail.csv bytes")
    report = json.loads(args.report.read_text(encoding="utf-8-sig"))
    require(report["batch"] == digest, "source checksum differs from report batch id")

    sales, returns, customers = set(), set(), set()
    counts = Counter()
    groups = defaultdict(Decimal)
    gross = refunded = Decimal(0)
    with args.source.open(encoding="utf-8-sig", newline="") as text:
        for record in csv.DictReader(text):
            counts["input"] += 1
            if not record["CustomerID"].strip():
                counts["quarantined"] += 1
                continue
            counts["accepted"] += 1
            customers.add(int(Decimal(record["CustomerID"])))
            date = datetime.strptime(record["InvoiceDate"], "%m/%d/%Y %H:%M").date().isoformat()
            invoice = record["InvoiceNo"]
            quantity = int(record["Quantity"])
            price = Decimal(record["UnitPrice"])
            value = price * quantity
            key = date, record["Country"]
            groups[key] += value
            if invoice.startswith("C"):
                require(quantity < 0 and price >= 0, "unexpected quantity or price on a cancellation")
                counts["return_lines"] += 1
                returns.add(invoice)
                refunded -= value
            else:
                require(quantity > 0 and price >= 0, "unexpected quantity or price on a sale")
                counts["sale_lines"] += 1
                sales.add(invoice)
                gross += value

    require(report["rows"] == {k: counts[k] for k in ("input", "accepted", "quarantined")}, "row counts")
    require(report["quarantine"] == {"missing_customer": counts["quarantined"]}, "quarantine reasons")
    require(report["orders"] == {
        "sale_invoices": len(sales), "return_invoices": len(returns), "customers": len(customers),
        "sale_lines": counts["sale_lines"], "return_lines": counts["return_lines"],
    }, "invoice, line or customer counts")
    require({k: Decimal(v) for k, v in report["amount_gbp"].items()} == {
        "gross": gross, "returns": refunded, "net": gross - refunded,
    }, "gross, returns or net")
    require({(row["day"], row["country"]): Decimal(row["net_gbp"]) for row in report["daily_country"]} == groups
            and len(report["daily_country"]) == len(groups), "daily/country groups")

    result = {
        "sha256": digest, "rows": report["rows"], "orders": report["orders"],
        "amount_gbp": report["amount_gbp"], "daily_country_groups": len(groups),
    }
    if args.parquet:
        import pyarrow as pa
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
        parquet = pq.read_table(args.parquet, columns=["kind", "amount_gbp"])
        require(parquet.schema.metadata[b"batch_id"].decode() == digest, "Parquet batch id")
        require(parquet.num_rows == counts["accepted"], "Parquet row count")
        require(parquet.schema.field("amount_gbp").type == pa.decimal128(19, 4), "Parquet decimal type")
        amounts = parquet["amount_gbp"]
        require(pc.sum(amounts).as_py() == gross - refunded, "Parquet net")
        require(pc.sum(pc.filter(amounts, pc.equal(parquet["kind"], "sale"))).as_py() == gross, "Parquet gross")
        require(pc.sum(pc.filter(amounts, pc.equal(parquet["kind"], "return"))).as_py() == -refunded,
                "Parquet returns")
        result["parquet_rows"] = parquet.num_rows
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
