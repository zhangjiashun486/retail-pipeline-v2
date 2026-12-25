from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from dwh.pipeline import run, DwhError, rollup
from dwh.report import render

DATA = (Path(__file__).resolve().parents[1]/'examples/retail.csv').read_text('utf8').splitlines()

class Warehouse(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.db, self.csv, self.html = root/'db',root/'in.csv',root/'report.html'

    def load(self, *lines):
        self.csv.write_text('\n'.join([DATA[0], *lines])+'\n','utf8')
        return run(self.db,self.csv)

    def query(self, sql):
        with closing(sqlite3.connect(self.db)) as con:
            return con.execute(sql).fetchall()

    def test_balance(self):
        self.assertEqual(self.load(*DATA[1:])['net_x4'],183750)
        self.assertEqual(self.query('SELECT reason FROM dwd_rejected'),[('missing_customer',)])
        self.assertEqual(self.query("SELECT month,delta_x4,cumulative_x4 FROM ads_monthly ORDER BY month"),
            [('2010-12',None,85000),('2011-01',13750,183750)])

    def test_exact_replay(self):
        self.load(DATA[1])
        self.assertTrue(self.load(DATA[1])['skipped'])
        self.assertEqual(self.query('SELECT count(*) FROM ods_retail'),[(1,)])

    def test_incremental_overlap(self):
        self.load(DATA[1])
        self.load(*DATA[1:4])
        self.assertEqual(self.query('SELECT count(*) FROM dwd_duplicates'),[(1,)])
        self.assertEqual(self.query('SELECT count(*) FROM dwd_sales'),[(3,)])

    def test_gaps_and_late_arrivals(self):
        self.load(DATA[1],DATA[3].replace('1/1/2011','2/1/2011'))
        self.assertEqual(self.query("SELECT delta_x4 FROM ads_monthly WHERE month='2011-02'"),[(None,)])
        self.load(DATA[4])
        self.assertEqual(self.query("SELECT delta_x4 FROM ads_monthly WHERE month='2011-02'"),[(141250,)])

    def test_malformed_and_date(self):
        self.load(DATA[1],DATA[1]+',extra',DATA[1].replace('12/1','13/1'))
        self.assertEqual(self.query('SELECT reason FROM dwd_rejected ORDER BY row_no'),
                         [('wrong_column_count',),('invalid_date',)])
        self.assertIn('extra', self.query("SELECT raw_values FROM dwd_rejected WHERE row_no=2")[0][0])

    def test_abort_on_corruption(self):
        self.load(DATA[1])
        def broken(con):
            rollup(con)
            con.execute('UPDATE ads_monthly SET net_x4=0')
        with patch('dwh.pipeline.rollup',broken), self.assertRaises(DwhError):
            self.load(DATA[3])
        self.assertEqual(self.query('SELECT net_x4 FROM ads_monthly'),[(42500,)])
        self.assertEqual(self.query("SELECT rule FROM dq_result WHERE status='fail'"),[('monthly_net',)])
        self.assertFalse(self.load(DATA[3])['skipped'])

    def test_tie_order(self):
        self.load(*(DATA[1].replace(',A,',f',S{i:02},') for i in reversed(range(12))))
        self.assertEqual(self.query('SELECT stock_code FROM ads_top_products ORDER BY position'),
                         [(f'S{i:02}',) for i in range(10)])

    def test_invalid_header_and_empty(self):
        with self.assertRaises(DwhError):
            self.load()
        self.csv.write_text('wrong,header\n1,2','utf8')
        with self.assertRaises(DwhError):
            run(self.db,self.csv)
        self.assertEqual(self.query("SELECT count(*) FROM batches"),[(0,)])

    def test_report_is_escaped_and_preserved(self):
        self.load(DATA[1].replace('UK','<b>'))
        render(self.db,self.html)
        content=self.html.read_text('utf8')
        self.assertIn('&lt;b&gt;',content)
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute('UPDATE dws_daily SET lines=100')
        with self.assertRaises(DwhError):
            render(self.db,self.html)
        self.assertEqual(self.html.read_text('utf8'),content)
