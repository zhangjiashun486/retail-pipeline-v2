-- 零售数仓最小演示：ODS → DWD → DWS → ADS，外加数据质量与任务日志。
-- 金额统一用「万分之一英镑」的整数存储，避免浮点误差（见 README 的口径说明）。

PRAGMA journal_mode = WAL;

-- 批次：同一份文件用 SHA-256 识别，重复导入可跳过。
CREATE TABLE IF NOT EXISTS batches (
    batch_id      TEXT PRIMARY KEY,
    source_name   TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    rows          INTEGER NOT NULL CHECK (rows >= 0),
    loaded_at     TEXT NOT NULL
);

-- ODS：原样落地，只加行号和批次，不做任何清洗。
CREATE TABLE IF NOT EXISTS ods_retail (
    batch_id        TEXT NOT NULL,
    row_no          INTEGER NOT NULL,
    field_count     INTEGER NOT NULL,
    extra_json      TEXT,
    invoice_no      TEXT,
    stock_code      TEXT,
    description     TEXT,
    quantity_raw    TEXT,
    invoice_date_raw TEXT,
    unit_price_raw  TEXT,
    customer_id_raw TEXT,
    country         TEXT,
    PRIMARY KEY (batch_id, row_no)
) WITHOUT ROWID;

-- DWD：清洗、类型化、去重后的明细。business_key 保证同一业务行只出现一次。
CREATE TABLE IF NOT EXISTS dwd_sales (
    sale_id         INTEGER PRIMARY KEY,
    batch_id        TEXT NOT NULL,
    row_no          INTEGER NOT NULL,
    invoice_no      TEXT NOT NULL,
    stock_code      TEXT NOT NULL,
    description     TEXT,
    quantity        INTEGER NOT NULL,
    unit_price_x4   INTEGER NOT NULL CHECK (unit_price_x4 >= 0),
    amount_x4       INTEGER NOT NULL,
    sold_at         TEXT NOT NULL,
    sale_date       TEXT NOT NULL,
    customer_id     TEXT,
    country         TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('sale', 'return')),
    cancelled       INTEGER NOT NULL DEFAULT 0 CHECK (cancelled IN (0, 1)),
    business_key    TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS dwd_sales_date ON dwd_sales (sale_date);
CREATE INDEX IF NOT EXISTS dwd_sales_country ON dwd_sales (country);

-- 被拒绝的 ODS 行：保留原因和原始字段，便于追查，不静默丢弃。
CREATE TABLE IF NOT EXISTS dwd_rejected (
    batch_id   TEXT NOT NULL,
    row_no     INTEGER NOT NULL,
    reason     TEXT NOT NULL,
    raw_values TEXT NOT NULL,
    PRIMARY KEY (batch_id, row_no)
) WITHOUT ROWID;

-- 重复行单独归档：同一业务键第二次出现时记这里，不混进「拒绝原因」。
CREATE TABLE IF NOT EXISTS dwd_duplicates (
    batch_id     TEXT NOT NULL,
    row_no       INTEGER NOT NULL,
    business_key TEXT NOT NULL,
    sale_date    TEXT,
    PRIMARY KEY (batch_id, row_no)
) WITHOUT ROWID;

-- DWS：面向查询的汇总层。
CREATE TABLE IF NOT EXISTS dws_daily (
    sale_date          TEXT PRIMARY KEY,
    orders             INTEGER NOT NULL,
    lines              INTEGER NOT NULL,
    sale_amount_x4     INTEGER NOT NULL,
    return_amount_x4   INTEGER NOT NULL,
    net_amount_x4      INTEGER NOT NULL,
    units              INTEGER NOT NULL,
    customers          INTEGER NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS dws_country (
    country        TEXT PRIMARY KEY,
    orders         INTEGER NOT NULL,
    lines          INTEGER NOT NULL,
    net_amount_x4  INTEGER NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS dws_product (
    stock_code     TEXT PRIMARY KEY,
    description    TEXT,
    units          INTEGER NOT NULL,
    net_amount_x4  INTEGER NOT NULL
) WITHOUT ROWID;

-- 数据质量：每次运行的一组断言，pass/fail 都要落库。
CREATE TABLE IF NOT EXISTS dq_result (
    run_id    TEXT NOT NULL,
    rule      TEXT NOT NULL,
    status    TEXT NOT NULL CHECK (status IN ('pass', 'fail')),
    expected  TEXT,
    actual    TEXT,
    detail    TEXT,
    PRIMARY KEY (run_id, rule)
) WITHOUT ROWID;

-- 任务日志：分层调度的每一步都记录，失败可重跑。
CREATE TABLE IF NOT EXISTS job_run (
    run_id      TEXT NOT NULL,
    step        TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed', 'skipped')),
    rows        INTEGER,
    error       TEXT,
    PRIMARY KEY (run_id, step)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS ads_monthly (
    month TEXT PRIMARY KEY, gross_x4 INTEGER NOT NULL, refunds_x4 INTEGER NOT NULL,
    net_x4 INTEGER NOT NULL, previous_net_x4 INTEGER, delta_x4 INTEGER,
    cumulative_x4 INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ads_top_products (
    month TEXT NOT NULL, position INTEGER NOT NULL,
    stock_code TEXT NOT NULL, net_x4 INTEGER NOT NULL,
    PRIMARY KEY (month, position)
) WITHOUT ROWID;
