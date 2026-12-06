from collections import defaultdict
from decimal import Decimal
from html import escape
from pathlib import Path


STYLES = Path(__file__).with_name("report.css").read_text(encoding="utf-8")
REASONS = {
    "wrong_column_count": "字段数量不符", "missing_customer": "缺少客户编号",
    "invalid_customer": "客户编号无效", "missing_business_field": "缺少业务字段",
    "invalid_quantity": "数量与票据类型不符", "invalid_price": "单价无效",
    "amount_overflow": "单行金额超限", "invalid_date": "日期无效",
}


def render_report(report):
    source = report["source"]
    rows = report["rows"]
    orders = report["orders"]
    amounts = {key: f"£{Decimal(value):,.4f}" for key, value in report["amount_gbp"].items()}
    countries = defaultdict(Decimal)
    for row in report["daily_country"]:
        countries[row["country"]] += Decimal(row["net_gbp"])
    ranked = sorted(countries.items(), key=lambda item: (-abs(item[1]), item[0]))[:10]
    scale = max((abs(amount) for _, amount in ranked), default=0) or 1
    bars = "\n".join(
        f'<li><span>{escape(country)}</span><div class="track" aria-hidden="true">'
        f'<i class="{"negative" if amount < 0 else "positive"}" style="width:{abs(amount) / scale * 100:.2f}%"></i>'
        f'</div><span>{"−" if amount < 0 else ""}£{abs(amount):,.4f}</span></li>'
        for country, amount in ranked
    ) or "<li>这一批没有可计算的有效交易。</li>"
    reasons = "\n".join(
        f'<li><span>{escape(REASONS.get(reason, reason))}</span><strong>{count:,}</strong></li>'
        for reason, count in sorted(report["quarantine"].items(), key=lambda item: (-item[1], item[0]))
    ) or "<li>无隔离记录</li>"
    batch = escape(report["batch"])
    started = escape(source["loaded_utc"])
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>零售批次对账</title>
<style>{STYLES}</style>
</head>
<body>
<main>
  <header>
    <div><h1>零售批次对账</h1><p>{escape(source["source_name"])} · {source["source_bytes"]:,} 字节</p></div>
    <time datetime="{started}">{started[:10]} UTC</time>
  </header>
  <section class="ledger" aria-label="金额对账">
    <div><h2>净销售额</h2><strong>{amounts["net"]}</strong></div>
    <dl><div><dt>销售总额</dt><dd>{amounts["gross"]}</dd></div>
        <div><dt>扣减的退货金额</dt><dd>{amounts["returns"]}</dd></div></dl>
  </section>
  <dl class="metrics">
    <div><dt>输入记录</dt><dd>{rows["input"]:,}</dd></div>
    <div><dt>有效记录</dt><dd>{rows["accepted"]:,}</dd></div>
    <div><dt>隔离记录</dt><dd>{rows["quarantined"]:,}</dd></div>
    <div><dt>有效记录覆盖的客户</dt><dd>{orders["customers"]:,}</dd></div>
  </dl>
  <div class="details">
    <section>
      <h2>按国家汇总净销售额</h2>
      <p>按净额绝对值排列，最多显示十个国家或地区。</p>
      <ol class="chart">{bars}</ol>
    </section>
    <div>
      <section aria-label="隔离原因"><h2>隔离原因</h2><ul class="reasons">{reasons}</ul></section>
      <section class="invoice" aria-label="票据和交易行">
        <h2>票据与交易行</h2>
        <dl>
          <div><dt>销售发票</dt><dd>{orders["sale_invoices"]:,}</dd></div>
          <div><dt>退货凭证</dt><dd>{orders["return_invoices"]:,}</dd></div>
          <div><dt>销售行</dt><dd>{orders["sale_lines"]:,}</dd></div>
          <div><dt>退货行</dt><dd>{orders["return_lines"]:,}</dd></div>
        </dl>
      </section>
    </div>
  </div>
  <footer><span>源文件 SHA-256</span><code>{batch}</code></footer>
</main>
</body>
</html>"""
