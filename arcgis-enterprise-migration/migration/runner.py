"""Orchestrator: runs the requested steps in order and writes the report.

    propy run_migration.py --config config.yaml                 # all steps
    propy run_migration.py --config config.yaml --steps repath --dry-run
    propy run_migration.py --config config.yaml --steps publish,verify --only "Pipeline/*"

Every step is resumable: items finished in an earlier run are skipped
unless ``--force`` is given. A failed item never stops the batch; a step
that crashes outright stops the chain (unless ``--continue-on-error``).
"""
from __future__ import annotations

import argparse
import importlib
import sys
from datetime import datetime
from typing import Dict, List, Optional

from . import STEPS, __version__
from .config import ConfigError, load_config, validate_config
from .context import StepContext
from .log import setup_logging
from .report import write_reports
from .state import RunState


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="run_migration.py",
        description="ArcGIS Enterprise migration: inventory, convert, repath, validate, publish, verify.",
    )
    parser.add_argument("--config", "-c", required=True, help="Path to the YAML or JSON config file.")
    parser.add_argument("--steps", "-s", default=",".join(STEPS),
                        help=f"Comma-separated steps to run, in order. Default: {','.join(STEPS)}")
    parser.add_argument("--dry-run", action="store_true",
                        help="Plan and analyze only: convert lists outputs, repath works in memory, "
                             "publish stages without uploading. Nothing is saved or published.")
    parser.add_argument("--force", action="store_true", help="Redo items that finished in an earlier run.")
    parser.add_argument("--only", action="append", default=[],
                        help="Glob on item ids (relative paths or service names). Repeatable.")
    parser.add_argument("--continue-on-error", action="store_true",
                        help="Keep running later steps when a step crashes.")
    parser.add_argument("--report-only", action="store_true", help="Just rewrite the status report.")
    parser.add_argument("--verbose", "-v", action="store_true", help="Debug output on the console.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    steps = [s.strip().lower() for s in args.steps.split(",") if s.strip()]
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    logger = setup_logging(cfg.folder_logs, run_id, args.verbose)
    state = RunState(cfg.folder_state / "run_state.json")
    title = str(cfg.get("project.name"))
    html_on = bool(cfg.get("report.html"))

    if args.report_only:
        paths = write_reports(state, cfg.folder_reports, title, html_on)
        logger.info("Report written: %s", paths["html"] or paths["json"])
        return 0

    errors = validate_config(cfg, steps)
    if errors:
        for err in errors:
            logger.error("Config: %s", err)
        return 2

    logger.info("Run %s | steps: %s | dry run: %s | force: %s | work folder: %s",
                run_id, ", ".join(steps), args.dry_run, args.force, cfg.work_folder)
    ctx = StepContext(cfg=cfg, state=state, logger=logger, run_id=run_id,
                      dry_run=args.dry_run, force=args.force, only=args.only)
    state.begin_run(run_id, steps, args.dry_run)
    results: Dict[str, object] = {}
    exit_code = 0
    # Run in the canonical order even if the user listed steps differently.
    for step in [s for s in STEPS if s in steps]:
        logger.info("=== %s ===", step.upper())
        try:
            module = importlib.import_module(f"migration.{step}")
            results[step] = module.run(ctx)
        except Exception as exc:
            logger.exception("Step %s stopped: %s", step, exc)
            results[step] = {"error": str(exc)}
            exit_code = 1
            if not args.continue_on_error:
                break
        finally:
            write_reports(state, cfg.folder_reports, title, html_on, in_progress=True)

    state.end_run(run_id, results)
    paths = write_reports(state, cfg.folder_reports, title, html_on, in_progress=False)
    if any(state.counts(s).get("failed") for s in steps):
        exit_code = exit_code or 1
    logger.info("Done. Status report: %s", paths["html"] or paths["json"])
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
