#!/usr/bin/env python3
"""Sentinel x Adaption AI memory CLI.

Run from `projects/sentinel/backend` (the folder with `app/`):

    python scripts/adaption_memory.py seed --rows 120
    python scripts/adaption_memory.py sync
    python scripts/adaption_memory.py status
    python scripts/adaption_memory.py train
    python scripts/adaption_memory.py train-status <experiment_id>

`sync` is the one that matters: uploads the incident corpus, runs Adaptive
Data, indexes the adapted dataset, and prints the ADAPTION_DATASET_ID to put
in `.env` / Render.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import adaption_memory  # noqa: E402


def _print_json(payload: dict) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def cmd_seed(args: argparse.Namespace) -> int:
    result = adaption_memory.write_seed(n=args.rows, seed=args.seed)
    print(f"wrote {result['rows']} rows -> {result['path']}")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    sources = [Path(p) for p in args.source] if args.source else None
    if sources:
        for path in sources:
            if not path.exists():
                print(f"source not found: {path}", file=sys.stderr)
                return 1
    result = adaption_memory.sync(
        source_paths=sources,
        name=args.name,
        max_rows=args.rows,
        estimate_only=args.estimate_only,
    )
    _print_json(result)
    if not args.estimate_only:
        print()
        print("Put these in .env and on Render:")
        print(f"  ADAPTION_DATASET_ID={result['dataset_id']}")
        print(f"  ADAPTION_MODEL={adaption_memory.settings.adaption_model}")
        print(f"snippet written to {result['env_snippet']}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    local = adaption_memory.status()
    _print_json(local)
    if local.get("configured") and local.get("dataset_id"):
        try:
            _print_json(adaption_memory.remote_status())
        except Exception as e:
            print(f"remote status unavailable: {e}", file=sys.stderr)
    return 0


def cmd_train(args: argparse.Namespace) -> int:
    result = adaption_memory.train(dataset_id_value=args.dataset_id, model=args.model)
    _print_json(result)
    print()
    print("Poll with:")
    print(f"  python scripts/adaption_memory.py train-status {result['experiment_id']}")
    return 0


def cmd_train_status(args: argparse.Namespace) -> int:
    _print_json(adaption_memory.train_status(args.experiment_id))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sentinel-adaption-memory",
        description="Build and use Sentinel's Adaption AI incident memory.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    seed = sub.add_parser("seed", help="generate the synthetic incident corpus")
    seed.add_argument("--rows", type=int, default=120)
    seed.add_argument("--seed", type=int, default=42)
    seed.set_defaults(func=cmd_seed)

    sync = sub.add_parser("sync", help="upload -> adapt -> index the incident corpus")
    sync.add_argument(
        "--source",
        action="append",
        help="CSV to upload; repeatable. Default: seed + runtime memory merged.",
    )
    sync.add_argument("--name", help="dataset name shown in the Adaption app")
    sync.add_argument("--rows", type=int, default=500, help="max rows to adapt")
    sync.add_argument(
        "--estimate-only",
        action="store_true",
        help="quote credits without starting the adaptation run",
    )
    sync.set_defaults(func=cmd_sync)

    status = sub.add_parser("status", help="local config + remote dataset/index status")
    status.set_defaults(func=cmd_status)

    train = sub.add_parser("train", help="launch AutoScientist on the adapted dataset")
    train.add_argument("--dataset-id")
    train.add_argument("--model")
    train.set_defaults(func=cmd_train)

    train_status = sub.add_parser("train-status", help="poll an AutoScientist run")
    train_status.add_argument("experiment_id")
    train_status.set_defaults(func=cmd_train_status)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return args.func(args)
    except Exception as e:
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
