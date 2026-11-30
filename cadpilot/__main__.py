import argparse
import json
import os
from pathlib import Path
import sys

from .batch import fit, ingest
from .geometry import STEP_SUFFIXES


def main():
    parser = argparse.ArgumentParser(description="STEP単体部品の類似形状検索")
    parser.add_argument("--data-dir", type=Path,
                        default=Path(os.environ.get("CAD_PILOT_DATA", ".cad-pilot-data")))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="合成STEPを生成して登録")
    calibrate = commands.add_parser("calibrate", help="調整用STEPだけで特徴量の比較条件を固定")
    calibrate.add_argument("step_dir", type=Path)
    batch = commands.add_parser("ingest", help="CSVのSTEPを一括登録")
    batch.add_argument("manifest", type=Path)
    app = commands.add_parser("serve", help="ブラウザ用のローカルサーバーを起動")
    app.add_argument("--port", type=int, default=8000)
    app.add_argument("--groups", default="demo", help="表示を許可するグループをカンマ区切りで指定")
    evaluation = commands.add_parser("evaluate", help="判定CSVに対する検索品質を集計")
    evaluation.add_argument("judgments", type=Path)
    evaluation.add_argument("--groups", default="demo")
    args = parser.parse_args()
    try:
        if args.command == "demo":
            from .demo import create
            report = create(args.data_dir)
        elif args.command == "calibrate":
            paths = sorted(p for p in args.step_dir.iterdir() if p.is_file() and p.suffix.lower() in STEP_SUFFIXES)
            report = {"fingerprint_version": fit(args.data_dir, paths), "files": len(paths)}
        elif args.command == "ingest":
            report = ingest(args.data_dir, args.manifest)
        elif args.command == "serve":
            import uvicorn
            from .web import create_app
            uvicorn.run(create_app(args.data_dir, groups(args.groups)), host="127.0.0.1", port=args.port)
            return 0
        else:
            from .evaluation import evaluate
            report = evaluate(args.data_dir, args.judgments, groups(args.groups))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return int(bool(report.get("rejected")))
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def groups(spec):
    values = {group.strip() for group in spec.split(",") if group.strip()}
    if not values:
        raise ValueError("許可グループを1件以上指定してください。")
    return values


if __name__ == "__main__":
    raise SystemExit(main())
