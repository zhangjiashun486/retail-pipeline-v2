-- 每次接收新文件后从去重明细全量重建，晚到记录也会更新后续累计额。
DELETE FROM dws_daily;
INSERT INTO dws_daily
SELECT sale_date, count(DISTINCT invoice_no), count(*),
       sum(CASE WHEN kind='sale' THEN amount_x4 ELSE 0 END),
       sum(CASE WHEN kind='return' THEN -amount_x4 ELSE 0 END),
       sum(amount_x4), sum(quantity), count(DISTINCT customer_id)
FROM dwd_sales GROUP BY sale_date;
DELETE FROM dws_country;
INSERT INTO dws_country
SELECT country, count(DISTINCT invoice_no), count(*), sum(amount_x4)
FROM dwd_sales GROUP BY country;
DELETE FROM dws_product;
INSERT INTO dws_product
SELECT stock_code, max(description), sum(quantity), sum(amount_x4)
FROM dwd_sales GROUP BY stock_code;
DELETE FROM ads_monthly;
INSERT INTO ads_monthly
WITH months AS (
 SELECT substr(sale_date,1,7) AS m, sum(sale_amount_x4) AS g,
        sum(return_amount_x4) AS r, sum(net_amount_x4) AS n
 FROM dws_daily GROUP BY 1
), prior AS (
 SELECT *, lag(n) OVER (ORDER BY m) AS prev, lag(m) OVER (ORDER BY m) AS pm FROM months
)
SELECT m,g,r,n,
 CASE WHEN date(pm||'-01','+1 month')=m||'-01' THEN prev END,
 CASE WHEN date(pm||'-01','+1 month')=m||'-01' THEN n-prev END,
 sum(n) OVER (ORDER BY m ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
FROM prior;
DELETE FROM ads_top_products;
INSERT INTO ads_top_products
WITH products AS (
 SELECT substr(sale_date,1,7) AS m, stock_code, sum(amount_x4) AS net
 FROM dwd_sales GROUP BY 1,2
), ranked AS (
 SELECT m, row_number() OVER (PARTITION BY m ORDER BY net DESC,stock_code) AS pos,
        stock_code, net FROM products
)
SELECT * FROM ranked WHERE pos<=10;
