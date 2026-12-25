# 零售销售与退货数仓

用 Python、SQLite 和 SQL 把零售 CSV 转成可核验的月报。内含合成样例，不依赖云服务。使用 Python 3.11+ 和支持窗口函数的 SQLite，在本目录运行。

~~~powershell
python -B -X utf8 -m unittest discover -s tests
python -B -X utf8 -m dwh run examples/retail.csv
python -B -X utf8 -m dwh run examples/retail.csv
python -B -X utf8 -m dwh report
~~~

打开 `output/demo.html` 查看销售、退货、月度净额及商品排名。第二次运行应返回 `skipped: true` 并重新对账。切换数据集请指定独立文件，例如在样例命令末尾添加 `--db output/retail.sqlite3 --html output/monthly.html`。

## 从一行交易追到月报

1. [ODS](dwh/extract.py) 读取输入快照，按文件内容指纹识别重跑，保留批次、行号和额外字段。
2. [DWD](dwh/normalize.py) 验证列数、客户编号、单价、交易日期和退货符号，异常行按首个原因隔离。英镑金额转成万分之一英镑的整数。跨批次按发票、商品、时间、客户、国家、类型、数量、单价及批内出现序号合并。
3. [DWS 与 ADS](dwh/rollup.sql) 按日、国家和商品聚合。LAG 计算相邻自然月的净额差，缺月时留空。SUM 计算累计净额，ROW_NUMBER 以净额降序、商品编码升序选取各月前十。
4. [质量控制](dwh/pipeline.py) 在事务提交前执行 12 项检查，包括输入行数、去向、价量、日分布、各维度金额和累计额。失败时回滚本批，保留任务记录。可查 `job_run` 和 `dq_result` 追踪执行情况。[报表](dwh/report.py) 只读取汇总结果和对账信息。

~~~sql
SELECT month, net_x4 / 10000.0 AS net_gbp, delta_x4 / 10000.0 AS change_gbp
FROM ads_monthly ORDER BY month;
SELECT reason, count(*) FROM dwd_rejected GROUP BY reason;
SELECT rule, expected, actual FROM dq_result WHERE status = 'fail';
~~~

## 定时运行

Windows 上使用 PowerShell 7。第一条只预览，第二条运行一次，第三条才注册本机任务。正式使用前把样例改成长期可访问的 CSV 路径，并确认目标数据库未混入样例。

~~~powershell
./daily.ps1 -Source examples/retail.csv -Preview
./daily.ps1 -Source examples/retail.csv
./daily.ps1 -Source examples/retail.csv -Register -At 08:00
~~~

任务名为 RetailWarehouseDaily，输出为 `output/daily.sqlite3` 和 `output/daily.html`。可以在 Windows 任务计划程序中停用。注册时不会覆盖同名任务。

## 实测与边界

本地 Online Retail 文件覆盖 2010-12-01 至 2011-12-09。541,908 行中 406,828 行有效，135,080 行缺客户编号被隔离。305 个交易日、37 个国家、3,684 个商品编码，13 个月合计净额 £8,300,050.8140。首尾月份按实际可见日期统计，最后一个月只有 9 天，不能直接将月度降幅解释为经营下滑。样例结果与完整文件不同。

按批追加明细，每次有新增文件时全量重算汇总以处理晚到数据。无上游行唯一标识时，两个批次里业务字段完全相同的真实新交易可能被合并。源端改价也不会自动冲销旧行。需要更正历史时使用修正后的完整源文件另建库。
