from argparse import ArgumentParser
from pathlib import Path
import json
import sys

from .comparison import compare
from .documents import PLAN_SCENARIOS, SCENARIOS, read_file, read_scenario, read_stream
from .receipt import verify
from .workflow import STAGES, WorkflowError, prepare, probe, run


def decision(args):
    values = (
        read_stream(sys.stdin)
        if args.input == "-"
        else read_file(Path(args.input))
        if args.input
        else read_scenario(args.case)
    )
    return run(values, stop_at=args.stop_at, summary=args.summary)


def preparation(args):
    values = (
        read_stream(sys.stdin)
        if args.input == "-"
        else read_file(Path(args.input))
        if args.input
        else read_scenario(args.case, PLAN_SCENARIOS)
    )
    receipt = prepare(values)
    return (
        {key: receipt[key] for key in ("result", "receipt_sha256", "completed")}
        if args.summary
        else receipt
    )


def parser():
    cli = ArgumentParser(prog="alloy_query", description="铝材询料约束解析")
    sub = cli.add_subparsers(dest="command", required=True)
    action = sub.add_parser(
        "qualify-inquiry", help="运行含牌号和调质的铝型材询价短句裁决"
    )
    case = action.add_mutually_exclusive_group()
    case.add_argument("--case", choices=SCENARIOS, default="regular")
    case.add_argument("--input")
    action.add_argument("--stop-at", choices=STAGES)
    action.add_argument("--summary", action="store_true")
    prepare = sub.add_parser(
        "plan-cuts", help="按整单多段需求生成车间备料清单（含锯缝与下锯对账）"
    )
    source = prepare.add_mutually_exclusive_group()
    source.add_argument("--case", choices=PLAN_SCENARIOS, default="regular")
    source.add_argument("--input")
    prepare.add_argument("--summary", action="store_true")
    review = sub.add_parser("inspect")
    review.add_argument("stage", choices=STAGES)
    review.add_argument("--input", type=Path)
    check = sub.add_parser("verify")
    check.add_argument("receipt", type=Path)
    check.add_argument("--input", type=Path)
    amend = sub.add_parser("compare")
    amend.add_argument("original", type=Path)
    amend.add_argument("amendment", type=Path)
    return cli


def main(argv=None):
    task = parser().parse_args(argv)
    try:
        match task.command:
            case "qualify-inquiry":
                result = decision(task)
            case "plan-cuts":
                result = preparation(task)
            case "inspect":
                result = probe(
                    task.stage, read_file(task.input) if task.input else None
                )
            case "compare":
                result = compare(read_file(task.original), read_file(task.amendment))
            case "verify":
                result = verify(
                    read_file(task.receipt),
                    read_file(task.input) if task.input else None,
                )
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (ValueError, TypeError, KeyError) as exc:
        problem = exc.payload if isinstance(exc, WorkflowError) else str(exc)
        print(json.dumps({"error": problem}, ensure_ascii=False), file=sys.stderr)
        return 2
    return int(task.command == "verify" and not result["valid"])


if __name__ == "__main__":
    raise SystemExit(main())
