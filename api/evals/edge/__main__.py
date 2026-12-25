"""CLI for the edge suites: python -m evals.edge --suite {server,sweep,agent,probes,all}."""

import argparse
import asyncio
import os
import sys
import time
import traceback

from evals.edge import agent, chatkit, common, probes, server, sweep
from evals.edge.common import log
from evals.pacing import pacer

SUITES = {"server": server, "sweep": sweep, "agent": agent, "probes": probes}
LLM_SUITES = ("agent", "probes")  # these call the paid, rate-limited model


def build_parser() -> argparse.ArgumentParser:
    names = "\n".join(f"  {suite:<7} {', '.join(module.NAMES)}" for suite, module in SUITES.items())
    parser = argparse.ArgumentParser(
        prog="python -m evals.edge",
        description="Edge-case suites against a running Twiggy Genie API. "
        "The agent and probes suites call the paid, rate-limited model; server and sweep do not.",
        epilog=f"names accepted by --only, per suite:\n{names}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("EVAL_BASE_URL", "http://localhost:8000"),
        help="API root (default: $EVAL_BASE_URL, else http://localhost:8000)",
    )
    parser.add_argument(
        "--suite",
        required=True,
        choices=[*SUITES, "all"],
        help="suite to run; 'all' runs server, sweep, agent, probes in that order",
    )
    parser.add_argument("--only", default="", help="comma-separated group or scenario names (see below)")
    parser.add_argument(
        "--rpm",
        type=int,
        default=0,
        help="model requests per minute to stay under in the agent and probes suites; 0 disables pacing "
        "(the hosted free-tier key needs 15)",
    )
    parser.add_argument(
        "--skip-slow", action="store_true", help="skip the 303 s ttl group of the server suite"
    )
    parser.add_argument(
        "--out-dir",
        default=str(common.DEFAULT_OUT_DIR),
        help="directory for the .json, .log and transcripts files (default: %(default)s)",
    )
    return parser


async def run_suite(name: str, only: set[str], args: argparse.Namespace) -> common.Report:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    common.configure(
        base_url=args.base_url,
        out_dir=args.out_dir,
        log_file=common.out_path(f"edge-{name}-{stamp}.log"),
    )
    log(f"suite={name} base_url={common.settings['base_url']} rpm={pacer.rpm}")
    module = SUITES[name]
    if name == "server":
        report = await module.run(only or None, skip_slow=args.skip_slow)
    else:
        report = await module.run(only or None)
    report.dump(common.out_path(f"edge-{name}-{stamp}.json"))
    if name in LLM_SUITES:
        chatkit.dump_transcripts(common.out_path(f"edge-{name}-{stamp}-transcripts.json"))
    return report


async def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.rpm < 0:
        parser.error("--rpm must be 0 or greater")
    only = {n.strip() for n in args.only.split(",") if n.strip()}
    suites = list(SUITES) if args.suite == "all" else [args.suite]
    known = {n for s in suites for n in SUITES[s].NAMES}
    if only - known:
        parser.error(f"unknown --only name(s): {', '.join(sorted(only - known))}")
    pacer.rpm = args.rpm

    passed = True
    for name in suites:
        suite_only = only & set(SUITES[name].NAMES)
        if only and not suite_only:
            print(f"skipping suite {name}: none of the --only names belong to it", flush=True)
            continue
        try:
            report = await run_suite(name, suite_only, args)
        except Exception:
            log(traceback.format_exc())
            passed = False
            continue
        passed = passed and all(row["ok"] for row in report.rows)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
