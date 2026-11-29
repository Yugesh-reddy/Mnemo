"""The `mnemo` command: connect your agents, open the review UI, keep the store.

    mnemo install     # connect Claude Code, Codex and OpenCode; shows every change, asks first
    mnemo uninstall   # undo `mnemo install`; memories are kept
    mnemo ui          # web review UI on http://127.0.0.1:8000
    mnemo migrate     # apply pending schema migrations to the store file
    mnemo reindex     # rebuild vectors and the word index (after a model change)
    mnemo verify      # check the history was not changed outside Mnemo since last time
    mnemo ls          # this project's and global memories, newest first (--all: every scope)
    mnemo search Q    # what an agent's memory_search finds for Q here
    mnemo show ID     # one memory in full, with its history (ID or its first characters)
    mnemo log         # recent changes: who wrote, updated, retracted or restored what
    mnemo brief       # what an agent starting a session here is shown (Claude Code's hook)
    mnemo remind      # Claude Code's end-of-task reminder to save what lasts (a Stop hook)
    mnemo capture     # optional: Haiku notes from finished conversations (your Claude quota)
    mnemo export      # write this scope's memories, with their history, as JSON
    mnemo import FILE # restore an export (or a Postgres-era export) into an empty store

Memory lives in one file, ``~/.mnemo/mnemo.db`` by default (MNEMO_DB). Installed as a
tool (``uv tool install mnemohive``), this is all a
user needs, and the agents run the tool's own server rather than a checkout.
`mnemo install --help` lists the installer's options.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mnemo.install import main as install_main

GONE = {
    "up": "Mnemo no longer needs Docker or Postgres: memory is the file in MNEMO_DB "
    "(default ~/.mnemo/mnemo.db). Run `mnemo install` to create it.",
    "down": "Mnemo no longer runs Postgres, so there is nothing to stop. A Postgres "
    "container from an earlier version keeps running until you stop it with Docker.",
}


def serve_ui(port: int) -> int:
    import uvicorn

    uvicorn.run("mnemo.web.app:app", host="127.0.0.1", port=port)
    return 0


async def _verify(witness: Path | None) -> int:
    from mnemo.chain import Witness, verify, witness_path
    from mnemo.db import check_schema, connect
    from mnemo.services import dir_permission_warning, where

    conn = await connect(create=False)
    store = where(conn.path)
    witness = witness or witness_path(conn.path)
    try:
        since = Witness.read(witness)
    except ValueError as exc:
        await conn.close()
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    try:
        await check_schema(conn)
        result = await verify(conn, since)
    finally:
        await conn.close()
    if not result.ok:
        print(f"FAIL {store}: {len(result.problems)} problem(s)", file=sys.stderr)
        for problem in result.problems:
            print(f"     {problem}", file=sys.stderr)
        print(f"     {where(witness)} was left unchanged.", file=sys.stderr)
        if any("last verified" in problem for problem in result.problems):
            print(
                "     If you restored a backup or recreated the store yourself, delete "
                f"{where(witness)} and run mnemo verify again to record the new head.",
                file=sys.stderr,
            )
        return 1
    print(
        f"ok   {store}: {result.events} events, history intact, HEADs consistent, "
        f"{result.facts} memory identities sealed"
    )
    if since is not None:
        print(f"     still builds on the head verified at seq {since.seq}")
    print(f"     chain head {result.head or '(empty)'}")
    if result.witness is not None:
        result.witness.write(witness)
        print(f"     recorded in {where(witness)}; keep a copy elsewhere to catch a rewrite")
    if warning := dir_permission_warning(conn.path):
        print(f"warn {warning}")
    return 0


async def _reindex() -> dict[str, int]:
    from mnemo.config import get_settings
    from mnemo.core import reindex
    from mnemo.db import check_schema, connect
    from mnemo.embedder import build_embedder

    settings = get_settings()
    embedder = build_embedder(settings)
    conn = await connect(create=False)
    try:
        await check_schema(conn)
        return await reindex(conn, embedder)
    finally:
        await conn.close()
        close = getattr(embedder, "close", None)
        if close:
            close()


def _limit(text: str) -> int:
    value = int(text) if text.isdigit() else 0
    if not 1 <= value <= 1000:
        raise argparse.ArgumentTypeError("must be a whole number from 1 to 1000")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mnemo", description="Shared, versioned memory for your coding agents."
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    commands.add_parser("install", help="connect Claude Code, Codex and OpenCode", add_help=False)
    commands.add_parser("uninstall", help="undo `mnemo install`", add_help=False)
    ui = commands.add_parser("ui", help="web review UI on 127.0.0.1")
    ui.add_argument("--port", type=int, default=8000)
    commands.add_parser("migrate", help="apply pending schema migrations")
    commands.add_parser("reindex", help="rebuild vectors and the word index")
    verify = commands.add_parser("verify", help="check the history was not changed outside Mnemo")
    verify.add_argument(
        "--witness",
        type=Path,
        metavar="FILE",
        help="the head verified last time (default: beside the store, MNEMO_DB.verified)",
    )
    ls = commands.add_parser("ls", help="list memories in this project and global")
    ls.add_argument("--all", action="store_true", help="every scope in the store")
    ls.add_argument("--retracted", action="store_true", help="retracted memories instead")
    search = commands.add_parser("search", help="search memory as the agents do")
    search.add_argument("query", nargs="+")
    show = commands.add_parser("show", help="one memory in full, with its history")
    show.add_argument("id", help="a memory ID, or its first characters as `mnemo ls` shows")
    log = commands.add_parser("log", help="recent changes, newest first")
    log.add_argument("--all", action="store_true", help="every scope in the store")
    for sub, default in ((ls, 50), (search, 5), (log, 20)):
        sub.add_argument("--limit", type=_limit, default=default, metavar="N")
    for sub in (ls, search, show, log):
        sub.add_argument("--json", action="store_true", help="print JSON")
    brief = commands.add_parser("brief", help="the memories an agent starting here is shown")
    brief.add_argument(
        "--hook",
        action="store_true",
        help="run as Claude Code's SessionStart hook: folder from stdin, never fails",
    )
    brief.add_argument("--db", type=Path, help="store file (default: MNEMO_DB)")
    brief.add_argument("--namespace", help="global namespace (default: MNEMO_NAMESPACE)")
    brief.add_argument("--user-id", help="user (default: MNEMO_USER_ID)")
    remind = commands.add_parser(
        "remind", help="Claude Code's end-of-task reminder to save what lasts (its Stop hook)"
    )
    remind.add_argument("--hook", action="store_true", help="read Claude Code's Stop payload")
    remind.add_argument("--db", type=Path, help="store file; the reminder state sits beside it")
    capture = commands.add_parser(
        "capture", help="optional: Haiku notes from finished conversations (your Claude quota)"
    )
    capture.add_argument(
        "--dry-run", action="store_true", help="list the notes; save nothing, record nothing"
    )
    capture.add_argument("--out", type=Path, help="with --dry-run: write the notes as JSON")
    capture.add_argument("--from", dest="source", type=Path, help="save notes a --out wrote")
    capture.add_argument("--model", help="Claude model (default haiku)")
    capture.add_argument(
        "--agent",
        action="append",
        choices=("claude-code", "codex"),
        help="whose conversations (default claude-code; codex sends them to Anthropic)",
    )
    capture.add_argument(
        "--since", type=float, default=2.0, metavar="DAYS", help="conversations this recent"
    )
    capture.add_argument("--idle", type=float, default=30.0, metavar="MIN", help=argparse.SUPPRESS)
    # The hourly launchd job (mnemo install --auto-capture): one dated line per run.
    capture.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    capture.add_argument("--limit", type=_limit, metavar="N", help="read at most N conversations")
    capture.add_argument(
        "--transcript", action="append", type=Path, default=[], help="read only this file"
    )
    commands.add_parser("export", help="write memories and history as JSON", add_help=False)
    commands.add_parser("import", help="restore an export into an empty store", add_help=False)
    for name in GONE:
        commands.add_parser(name)  # no help: argparse leaves it out of the listing
    args, rest = parser.parse_known_args(argv)
    if args.command in ("install", "uninstall"):
        return install_main((["--uninstall"] if args.command == "uninstall" else []) + rest)
    if args.command in ("export", "import"):
        from mnemo.transfer import main as transfer_main

        transfer_main([args.command, *rest])
        return 0
    if rest:
        parser.error(f"unrecognized arguments: {' '.join(rest)}")
    if args.command in GONE:
        print(f"mnemo {args.command}: {GONE[args.command]}", file=sys.stderr)
        return 0
    if args.command == "migrate":
        from mnemo.db import main as migrate

        migrate()
        return 0
    if args.command == "verify":
        return asyncio.run(_verify(args.witness))
    if args.command in ("ls", "search", "show", "log"):
        from mnemo.browse import run

        return run(args.command, args)
    if args.command == "brief":
        from mnemo.brief import run as brief_run

        return brief_run(args)
    if args.command == "remind":
        from mnemo.remind import REMINDER
        from mnemo.remind import run as remind_run

        if not args.hook:
            print(REMINDER)
            return 0
        return remind_run(args)
    if args.command == "capture":
        return _capture(args)
    if args.command == "reindex":
        counts = asyncio.run(_reindex())
        print(f"Embedded {counts['embedded']} of {counts['events']} events; word index rebuilt.")
        return 0
    return serve_ui(args.port)


def _capture(args: argparse.Namespace) -> int:
    import time

    from mnemo.capture import exclusive, lock_path
    from mnemo.config import get_settings

    settings = get_settings()
    stamp = time.strftime("%Y-%m-%d %H:%M")
    with exclusive(lock_path(settings)) as alone:
        if not alone:
            print(f"{stamp} another mnemo capture is running; nothing done.")
            return 0
        return _capture_locked(args, settings, stamp)


def _capture_locked(args: argparse.Namespace, settings: Any, stamp: str) -> int:
    from mnemo.capture import DEFAULT_AGENTS, Options, build_worker, run, save_file, write_result

    if args.source is not None:
        asyncio.run(save_file(settings, args.source))
        return 0
    options = Options(
        agents=tuple(args.agent or DEFAULT_AGENTS),
        since_days=args.since,
        idle_minutes=args.idle,
        limit=args.limit,
        only=args.transcript,
        dry_run=args.dry_run,
    )
    result = asyncio.run(run(settings, build_worker(args.model), options))
    if args.out is not None:
        write_result(result, args.out)
    verb = "proposed" if args.dry_run else "saved"
    saved = sum(p.outcome in ("proposed", "saved") for p in result.proposals)
    failed = f"; {len(result.failed)} failed, left for the next run" if result.failed else ""
    prefix = f"{stamp} " if args.scheduled else ""
    print(f"{prefix}{saved} notes {verb} from {len(result.read)} conversations{failed}.")
    return 1 if result.failed and len(result.failed) == len(result.read) else 0


if __name__ == "__main__":
    raise SystemExit(main())
