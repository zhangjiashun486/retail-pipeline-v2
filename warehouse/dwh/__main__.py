"""python -m dwh run examples/retail.csv"""
import argparse
import json
from pathlib import Path
from .pipeline import run
from .report import render

def main():
    ap = argparse.ArgumentParser(description='导入零售 CSV，或重新核验并生成月报')
    ap.add_argument('mode',choices=['run','report'])
    ap.add_argument('source',type=Path,nargs='?')
    ap.add_argument('--db',type=Path,default=Path('output/demo.sqlite3'))
    ap.add_argument('--html',type=Path,default=Path('output/demo.html'))
    args = ap.parse_args()
    if args.mode=='run' and (not args.source or not args.source.is_file()):
        ap.error('run 需要指定 CSV')
    if args.html.suffix.lower()!='.html' or args.html.resolve() in (args.db.resolve(),args.source and args.source.resolve()):
        ap.error('报表必须单独存为 .html')
    if args.mode=='run':
        print(json.dumps(run(args.db,args.source),ensure_ascii=False))
    render(args.db,args.html)
    print(args.html)

if __name__=='__main__':
    main()
