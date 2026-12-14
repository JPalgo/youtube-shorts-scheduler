"""Command line entry point.

    shorts-scheduler                 start the desktop app
    shorts-scheduler gui --demo      start the desktop app with fictional channels (no credentials)
    shorts-scheduler demo            headless walk-through: split, plan, dry run, simulated upload
"""
from __future__ import annotations

import argparse
import os
import random
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

from . import config, planning, scheduler
from .db import Database
from .demo import seed
from .pipeline import PipelineListener, UploadPipeline
from .uploaders import FakeUploaderProvider


class _PrintListener(PipelineListener):
    def log(self, level: str, message: str) -> None:
        print(f"  [{level}] {message}")


def _print_plan(db: Database) -> None:
    names = {a.id: a.channel_title for a in db.list_accounts()}
    rows = sorted(db.pending_videos(), key=lambda v: (names.get(v.account_id, ""), v.publish_at or ""))
    print(f"  {'file':<14}{'channel':<16}publishes ({config.LOCAL_TZ})")
    for v in rows:
        print(f"  {v.filename:<14}{names.get(v.account_id, '-'):<16}{scheduler.format_local(v.publish_at)}")


def run_demo(videos: int = 14) -> int:
    with tempfile.TemporaryDirectory(prefix="shorts-scheduler-demo-") as tmp:
        home = Path(tmp)
        os.environ["SHORTS_SCHEDULER_HOME"] = str(home)
        config.paths().ensure()
        db = Database(config.paths().db_path)
        seed(db, home, videos=videos)
        start = date.today() + timedelta(days=1)

        print("1. Split videos randomly and evenly across the demo channels, then plan the times")
        print("  " + planning.distribute_and_schedule(db, start, rng=random.Random(1)))
        _print_plan(db)

        print("\n2. Dry run (FakeUploader, nothing is changed)")
        UploadPipeline(db, dry_run=True, listener=_PrintListener()).run()
        print(f"  still pending: {len(db.pending_videos())}")

        print("\n3. Simulated upload (FakeUploader, files are moved to the 'published' folder)")
        summary = UploadPipeline(db, FakeUploaderProvider(), listener=_PrintListener()).run()
        print(f"\nDone: {summary.done} of {summary.total} scheduled, {len(db.pending_videos())} pending.")
        db.close()
    return 0


def run_gui(demo: bool) -> int:
    if demo:
        home = Path(tempfile.mkdtemp(prefix="shorts-scheduler-demo-"))
        os.environ["SHORTS_SCHEDULER_HOME"] = str(home)
    from .gui.app import main as gui_main

    return gui_main(demo=demo)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="shorts-scheduler", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")
    gui = sub.add_parser("gui", help="start the desktop app (default)")
    gui.add_argument("--demo", action="store_true", help="use fictional channels and a fake uploader")
    demo = sub.add_parser("demo", help="headless walk-through with fictional channels")
    demo.add_argument("--videos", type=int, default=14)
    args = parser.parse_args(argv)

    if args.command == "demo":
        return run_demo(args.videos)
    return run_gui(demo=getattr(args, "demo", False))


if __name__ == "__main__":
    sys.exit(main())
