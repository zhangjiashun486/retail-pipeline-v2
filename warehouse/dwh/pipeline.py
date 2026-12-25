"""Load one immutable input snapshot; commit only after reconciliation."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4

from .extract import DwhError, load
from .normalize import normalize

HERE = Path(__file__).parent


def connect(path):
    con = sqlite3.connect(path, timeout=90)
    try:
        con.executescript((HERE/'schema.sql').read_text('utf8'))
        cols = {r[1] for r in con.execute("PRAGMA table_info(ods_retail)")}
        if 'field_count' not in cols:
            con.execute("ALTER TABLE ods_retail ADD COLUMN field_count INTEGER NOT NULL DEFAULT 8")
        if 'extra_json' not in cols:
            con.execute("ALTER TABLE ods_retail ADD COLUMN extra_json TEXT")
        return con
    except Exception:
        con.close()
        raise


def transform(con, batch):
    occurrences = Counter()
    raw = con.execute("""SELECT row_no,field_count,extra_json,invoice_no,stock_code,description,
                      quantity_raw,invoice_date_raw,unit_price_raw,customer_id_raw,country
                      FROM ods_retail WHERE batch_id=? ORDER BY row_no""", (batch,))
    for no, size, extra, *fields in raw:
        fields = fields[:size] + (json.loads(extra) if extra else [])
        reason, rec = normalize(fields)
        if reason:
            con.execute("INSERT INTO dwd_rejected VALUES (?,?,?,?)",
                        (batch,no,reason,json.dumps(fields,ensure_ascii=False)))
            continue
        invoice,sku,desc,stamp,cust,country,kind,qty,price,amount = rec
        identity = (invoice,sku,stamp,cust,country,kind,qty,price)
        occurrences[identity] += 1
        key = hashlib.sha256(json.dumps((*identity,occurrences[identity]),
                              ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        inserted = con.execute("""INSERT INTO dwd_sales VALUES
            (NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(business_key) DO NOTHING""",
            (batch,no,invoice,sku,desc,qty,price,amount,stamp,stamp[:10],cust,country,
             kind,int(kind=='return'),key))
        if not inserted.rowcount:
            con.execute("INSERT INTO dwd_duplicates VALUES (?,?,?,?)",(batch,no,key,stamp[:10]))


def rollup(con):
    # executescript would implicitly commit the batch.
    sql = ''
    for line in (HERE/'rollup.sql').read_text('utf8').splitlines(True):
        sql += line
        if sqlite3.complete_statement(sql):
            con.execute(sql)
            sql = ''
    if sql.strip():
        raise DwhError('不完整的聚合语句')


def checks(con):
    def val(sql):
        return con.execute(sql).fetchone()[0]
    source = val("SELECT coalesce(sum(rows),0) FROM batches")
    rows,net = con.execute("SELECT count(*), coalesce(sum(amount_x4),0) FROM dwd_sales").fetchone()
    rejected = val("SELECT count(*) FROM dwd_rejected")
    duplicates = val("SELECT count(*) FROM dwd_duplicates")
    results = {'source_rows':(source,val("SELECT count(*) FROM ods_retail")),
               'partition_rows':(source,rows+rejected+duplicates),
               'valid_rows':(1,int(rows>0)),
               'price_quantity':(0,val("SELECT count(*) FROM dwd_sales WHERE amount_x4<>unit_price_x4*quantity"))}
    for dim in ('daily','country','product'):
        results[dim+'_net']=(net,val(f"SELECT coalesce(sum(net_amount_x4),0) FROM dws_{dim}"))
    results['day_distribution']=(0,val("""SELECT count(*) FROM (
        SELECT sale_date,count(*),sum(amount_x4) FROM dwd_sales GROUP BY sale_date
        EXCEPT SELECT sale_date,lines,net_amount_x4 FROM dws_daily)"""))
    results['daily_balance']=(0,val("""SELECT count(*) FROM dws_daily
        WHERE sale_amount_x4-return_amount_x4<>net_amount_x4 OR lines<=0"""))
    results['monthly_net']=(net,val("SELECT coalesce(sum(net_x4),0) FROM ads_monthly"))
    results['last_cumulative']=(net,val("SELECT cumulative_x4 FROM ads_monthly ORDER BY month DESC LIMIT 1"))
    results['top_months']=(val("SELECT count(*) FROM ads_monthly"),
                           val("SELECT count(*) FROM ads_top_products WHERE position=1"))
    return results


def run(path, source):
    path,source = Path(path),Path(source)
    if path.exists() and source.samefile(path):
        raise DwhError('输入和数据库不能相同')
    path.parent.mkdir(parents=True,exist_ok=True)
    run_id = uuid4().hex
    now = lambda: datetime.now(timezone.utc).isoformat(timespec='seconds')
    results,steps = {},[]
    with TemporaryDirectory() as tmp, closing(connect(path)) as con:
        snapshot = Path(tmp)/'source.csv'
        shutil.copyfile(source,snapshot)
        def step(label, operation):
            start = now()
            try:
                result = operation()
            except Exception as error:
                steps.append((run_id,label,start,now(),'failed',None,str(error)[:300]))
                raise
            steps.append((run_id,label,start,now(),'ok',None,None))
            return result
        def log():
            con.executemany('INSERT INTO job_run VALUES (?,?,?,?,?,?,?)',steps)
            con.executemany('INSERT INTO dq_result VALUES (?,?,?,?,?,NULL)',
                ((run_id,k,'pass' if a==b else 'fail',str(a),str(b)) for k,(a,b) in results.items()))
        def verify():
            results.update(checks(con))
            bad = [k for k,(a,b) in results.items() if a!=b]
            if bad:
                raise DwhError('对账失败 '+', '.join(bad))
        con.execute('BEGIN IMMEDIATE')
        try:
            info = step('ODS',lambda:load(con,snapshot,source.name))
            if not info['rows']:
                raise DwhError('空批次')
            if info['skipped']:
                steps[-1] = (*steps[-1][:4],'skipped',0,None)
            else:
                step('DWD',lambda:transform(con,info['batch_id']))
                step('DWS_ADS',lambda:rollup(con))
            step('DQ',verify)
            log()
            con.commit()
        except Exception as error:
            con.rollback()
            if not steps or steps[-1][4]!='failed':
                steps.append((run_id,'batch',now(),now(),'failed',None,str(error)[:300]))
            with con:
                log()
            raise
        return dict(info,run_id=run_id,checks=len(results),
                    net_x4=results['monthly_net'][0],rows_total=results['partition_rows'][0])
