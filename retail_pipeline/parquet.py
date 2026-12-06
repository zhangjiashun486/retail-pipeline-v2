import os
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

from .source import PipelineError, gbp
from .store import database, get_batch


def export_parquet(db_path, batch, destination):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise PipelineError("export-parquet requires PyArrow; install requirements-parquet.txt") from exc

    if destination.suffix.lower() != ".parquet":
        raise PipelineError("export destination must have a .parquet extension")
    if db_path == destination or (destination.exists() and db_path.exists() and destination.samefile(db_path)):
        raise PipelineError("export destination must differ from the database")
    schema = pa.schema([
        ("source_record", pa.int64()), ("line_start", pa.int64()), ("line_end", pa.int64()),
        ("invoice_no", pa.string()), ("stock_code", pa.string()), ("description", pa.string()),
        ("sold_at", pa.timestamp("s")), ("customer_id", pa.string()), ("country", pa.string()),
        ("kind", pa.string()), ("quantity", pa.int64()),
        ("unit_price_gbp", pa.decimal128(19, 4)), ("amount_gbp", pa.decimal128(19, 4)),
    ], metadata={"batch_id": batch})
    with database(db_path) as conn:
        get_batch(conn, batch)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=destination.parent, prefix=".export-", delete=False) as temporary:
            staging = Path(temporary.name)
        try:
            rows = 0
            with closing(conn.execute("""
                SELECT source_record, line_start, line_end, invoice_no, stock_code, description,
                       sold_at, customer_id, country, kind, quantity, unit_price_units, amount_units
                FROM transactions WHERE batch_id = ? ORDER BY source_record
            """, (batch,))) as cursor, pq.ParquetWriter(staging, schema, compression="snappy") as writer:
                while chunk := cursor.fetchmany(20_000):
                    records = []
                    for row in chunk:
                        record = dict(zip(schema.names, row))
                        record["sold_at"] = datetime.fromisoformat(record["sold_at"])
                        for field in ("unit_price_gbp", "amount_gbp"):
                            record[field] = Decimal(gbp(record[field]))
                        records.append(record)
                    writer.write_table(pa.Table.from_pylist(records, schema=schema))
                    rows += len(records)
            with staging.open("r+b") as file:
                os.fsync(file.fileno())
            staging.replace(destination)
        finally:
            staging.unlink(missing_ok=True)
    return {"status": "exported", "batch": batch, "rows": rows, "path": str(destination)}
