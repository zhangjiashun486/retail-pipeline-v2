"""Standalone aggregate report. No customer, invoice or filesystem identifiers."""
from contextlib import closing
from decimal import Decimal
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
import sqlite3

from .pipeline import checks, DwhError


def money(value):
    return '—' if value is None else f'£{Decimal(value)/10000:,.2f}'


def render(db, destination):
    destination = Path(destination)
    if destination.suffix.lower() != '.html' or (destination.exists() and destination.samefile(db)):
        raise ValueError('请指定单独的 HTML 文件')
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True)) as con:
        con.execute('BEGIN')
        audit = checks(con)
        if any(a!=b for a,b in audit.values()):
            raise DwhError('对账失败，保留上一次报表')
        months = con.execute('SELECT * FROM ads_monthly ORDER BY month').fetchall()
        countries = con.execute('SELECT country, net_amount_x4 FROM dws_country ORDER BY 2 DESC,1 LIMIT 10').fetchall()
        products = con.execute('SELECT stock_code,net_x4 FROM ads_top_products WHERE month=? ORDER BY position',
                               (months[-1][0],)).fetchall()
        first,last,n,total = con.execute('SELECT min(sale_date),max(sale_date),count(*),sum(amount_x4) FROM dwd_sales').fetchone()
        rejected = con.execute('SELECT count(*) FROM dwd_rejected').fetchone()[0]
        duplicates = con.execute('SELECT count(*) FROM dwd_duplicates').fetchone()[0]
    peak = max(1,max(abs(m[3]) for m in months))
    def ranking(title,rows):
        return '<article><h2>'+title+'</h2>'+''.join(
            f'<p><span>{i:02}　{escape(k)}</span><b>{money(v)}</b></p>' for i,(k,v) in enumerate(rows,1))+'</article>'
    cards = [('净销售额',money(total)),('有效明细',f'{n:,}'),('隔离行',f'{rejected:,}'),('跨批次重复',f'{duplicates:,}')]
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>零售月报 · 销售与退货</title>
<style>
*{{box-sizing:border-box}}body{{background:#f3f5f6;color:#183243;font:15px/1.6 'Microsoft YaHei',sans-serif;margin:auto;max-width:1140px;padding:4%}}
header{{border-top:4px solid #16776c;padding:18px 0}}h1{{font-size:30px;margin:6px 0}}small{{color:#486875;font-size:14px}}
section{{display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));gap:14px}}
article,main{{background:white;border:1px solid #e0e6eb;padding:17px 20px;border-radius:10px;overflow:auto}}
main{{margin:18px 0}}strong{{font-size:clamp(17px,2vw,24px);display:block;color:#086f62}}
h2{{font-size:18px;margin:0 0 10px}}table{{width:100%;border-collapse:collapse;white-space:nowrap}}
td,th{{padding:8px;text-align:right;font-variant-numeric:tabular-nums;border-bottom:1px solid #edf0f1}}
th{{color:#56717c;font-size:13px}}td:first-child,th:first-child{{text-align:left}}
i{{display:block;height:9px;border-radius:3px;background:#198577}}tr:hover{{background:#edf6f4}}
article p{{display:flex;justify-content:space-between;gap:15px;margin:7px 0}}footer{{margin-top:20px}}
@media print{{body{{padding:1%;font-size:11px}}td,th{{padding:4px}}article,main{{padding:8px}}}}
</style><header><small>ONLINE RETAIL　 /　{first} — {last}　 ·　{len(audit)} 项对账通过</small>
<h1>销售与退货月报</h1>仅统计有客户编号且通过清洗的交易。首尾月份按实际覆盖日期展示。</header><section>"""
    html += ''.join(f'<article><small>{k}</small><strong>{v}</strong></article>' for k,v in cards)
    html += '</section><main><h2>月度净额与变化</h2><table><tr><th>月份</th><th>销售额</th><th>退货额</th><th>净额</th><th style="width:16%">净额规模</th><th>较上月增减</th><th>累计净额</th></tr>'
    for m,g,r,net,prev,delta,cumulative in months:
        color = '#198577' if net>=0 else '#b6412e'
        html += f'<tr><td>{m}</td><td>{money(g)}</td><td>{money(r)}</td><td>{money(net)}</td><td><i style="width:{abs(net)/peak*100:.2f}%;background:{color}"></i></td><td>{money(delta)}</td><td>{money(cumulative)}</td></tr>'
    html += '</table></main><section>'+ranking('净销售额前十地区',countries)+ranking(months[-1][0]+' 商品净额前十',products)
    html += '</section><footer><small>单位为英镑，按四位小数计算，显示到分。净额等于销售额减退货额。无相邻上月时不计算增减。条形长度表示净额绝对值，负值用红色标记。</small></footer></html>'
    destination.parent.mkdir(parents=True,exist_ok=True)
    with NamedTemporaryFile('w',encoding='utf8',dir=destination.parent,delete=False) as out:
        out.write(html)
    Path(out.name).replace(destination)
