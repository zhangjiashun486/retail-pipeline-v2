"""ODS 层：把原始 CSV 原样落地，只加批次号和行号，不做任何清洗。"""

import codecs
import csv
import hashlib
import json
from datetime import datetime, timezone

FIELDS = (
    "InvoiceNo", "StockCode", "Description", "Quantity", "InvoiceDate", "UnitPrice",
    "CustomerID", "Country",
)
CHUNK = 1 << 20


class DwhError(Exception):
    pass


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def detect_encoding(path):
    """整份文件按 utf-8 试解码，失败就退回 cp1252（原数据集是 Windows 编码）。"""
    detector = codecs.getincrementaldecoder("utf-8-sig")()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            try:
                detector.decode(chunk)
            except UnicodeDecodeError:
                return "cp1252"
    try:
        detector.decode(b"", final=True)
    except UnicodeDecodeError:
        return "cp1252"
    return "utf-8-sig"


def read_rows(path):
    encoding = detect_encoding(path)
    with open(path, "r", encoding=encoding, newline="") as handle:
        reader = csv.reader(handle, strict=True)
        header = tuple(next(reader, ()))
        if header != FIELDS:
            raise DwhError("表头不符合预期：" + ",".join(header))
        for number, fields in enumerate(reader, 1):
            yield number, fields


def load(conn, path, source_name=None):
    batch_id = sha256_file(path)
    existing = conn.execute("SELECT rows FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
    if existing is not None:
        return {"batch_id": batch_id, "rows": existing[0], "loaded": 0, "skipped": True}

    conn.execute(
        "INSERT INTO batches (batch_id, source_name, source_sha256, rows, loaded_at) VALUES (?, ?, ?, 0, ?)",
        (batch_id, source_name or str(path), batch_id, datetime.now(timezone.utc).isoformat(timespec="seconds")),
    )
    batch = []
    total = 0
    for number, fields in read_rows(path):
        padded = list(fields) + [None] * max(0, len(FIELDS) - len(fields))
        batch.append((batch_id, number, len(fields), json.dumps(fields[8:], ensure_ascii=False) if len(fields)>8 else None, *padded[:len(FIELDS)]))
        total += 1
        if len(batch) >= 5000:
            conn.executemany(
                "INSERT INTO ods_retail (batch_id, row_no, field_count, extra_json, invoice_no, stock_code, description,"
                " quantity_raw, invoice_date_raw, unit_price_raw, customer_id_raw, country)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                batch,
            )
            batch.clear()
    if batch:
        conn.executemany(
            "INSERT INTO ods_retail (batch_id, row_no, field_count, extra_json, invoice_no, stock_code, description,"
            " quantity_raw, invoice_date_raw, unit_price_raw, customer_id_raw, country)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            batch,
        )
    conn.execute("UPDATE batches SET rows = ? WHERE batch_id = ?", (total, batch_id))
    return {"batch_id": batch_id, "rows": total, "loaded": total, "skipped": False}
