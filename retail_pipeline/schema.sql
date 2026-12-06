BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS batches (
    batch_id TEXT PRIMARY KEY NOT NULL CHECK (length(batch_id) = 64),
    source_name TEXT NOT NULL,
    source_bytes INTEGER NOT NULL CHECK (source_bytes >= 0),
    encoding TEXT NOT NULL,
    rules_version INTEGER NOT NULL,
    loaded_utc TEXT NOT NULL,
    input_rows INTEGER NOT NULL CHECK (input_rows >= 0)
);
CREATE TABLE IF NOT EXISTS transactions (
    batch_id TEXT NOT NULL REFERENCES batches(batch_id),
    source_record INTEGER NOT NULL CHECK (source_record > 0),
    line_start INTEGER NOT NULL CHECK (line_start >= 2),
    line_end INTEGER NOT NULL CHECK (line_end >= line_start),
    invoice_no TEXT NOT NULL,
    stock_code TEXT NOT NULL,
    description TEXT,
    sold_at TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    country TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('sale', 'return')),
    quantity INTEGER NOT NULL,
    unit_price_units INTEGER NOT NULL CHECK (unit_price_units >= 0),
    amount_units INTEGER NOT NULL CHECK (amount_units = quantity * unit_price_units),
    CHECK ((kind = 'sale' AND quantity > 0) OR (kind = 'return' AND quantity < 0)),
    PRIMARY KEY (batch_id, source_record)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS quarantine (
    batch_id TEXT NOT NULL REFERENCES batches(batch_id),
    source_record INTEGER NOT NULL CHECK (source_record > 0),
    line_start INTEGER NOT NULL CHECK (line_start >= 2),
    line_end INTEGER NOT NULL CHECK (line_end >= line_start),
    reason TEXT NOT NULL,
    raw_fields TEXT NOT NULL,
    PRIMARY KEY (batch_id, source_record)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS daily_country (
    batch_id TEXT NOT NULL REFERENCES batches(batch_id),
    day TEXT NOT NULL,
    country TEXT NOT NULL,
    sale_lines INTEGER NOT NULL,
    return_lines INTEGER NOT NULL,
    gross_units INTEGER NOT NULL,
    return_units INTEGER NOT NULL,
    net_units INTEGER NOT NULL,
    PRIMARY KEY (batch_id, day, country)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS batch_summary (
    batch_id TEXT PRIMARY KEY NOT NULL REFERENCES batches(batch_id),
    accepted_rows INTEGER NOT NULL,
    quarantine_rows INTEGER NOT NULL,
    sale_lines INTEGER NOT NULL,
    return_lines INTEGER NOT NULL,
    sale_invoices INTEGER NOT NULL,
    return_invoices INTEGER NOT NULL,
    customers INTEGER NOT NULL,
    gross_units INTEGER NOT NULL,
    return_units INTEGER NOT NULL,
    net_units INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ledger (
    business_key TEXT PRIMARY KEY NOT NULL CHECK (length(business_key) = 64),
    batch_id TEXT NOT NULL REFERENCES batches(batch_id),
    invoice_no TEXT NOT NULL,
    stock_code TEXT NOT NULL,
    sold_at TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    country TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('sale', 'return')),
    quantity INTEGER NOT NULL,
    unit_price_units INTEGER NOT NULL CHECK (unit_price_units >= 0),
    amount_units INTEGER NOT NULL CHECK (amount_units = quantity * unit_price_units)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ledger_day_country ON ledger (sold_at, country);
CREATE TABLE IF NOT EXISTS daily_totals (
    day TEXT NOT NULL,
    country TEXT NOT NULL,
    sale_lines INTEGER NOT NULL,
    return_lines INTEGER NOT NULL,
    gross_units INTEGER NOT NULL,
    return_units INTEGER NOT NULL,
    net_units INTEGER NOT NULL,
    PRIMARY KEY (day, country)
) WITHOUT ROWID;
CREATE VIEW IF NOT EXISTS expected_daily_country AS
SELECT batch_id, substr(sold_at, 1, 10) AS day, country,
       SUM(kind = 'sale') AS sale_lines,
       SUM(kind = 'return') AS return_lines,
       SUM(CASE WHEN kind = 'sale' THEN amount_units ELSE 0 END) AS gross_units,
       SUM(CASE WHEN kind = 'return' THEN -amount_units ELSE 0 END) AS return_units,
       SUM(amount_units) AS net_units
FROM transactions
GROUP BY batch_id, day, country;
COMMIT;
