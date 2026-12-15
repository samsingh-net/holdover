"""The ``holdover`` command: read and change the asks ledger.

Agents call it from their shell to close asks with proof; people call it (or
``/holdover``) to see what's open.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__, checklist, clock, config, evidence, ops, registry, report
from .ledger import ACTIVE, DONE, OPEN, WAITING, LedgerError

EPILOG = """examples:
  holdover                              one-screen status: stale, open, waiting, recently closed
  holdover list                         open and waiting asks
  holdover expect A-3 --cmd "pytest -q" A-3 can't close until that command passes
  holdover stale                        asks with no activity for a while
  holdover digest --since 7d            what got asked, done and dropped this week (Markdown)
  holdover projects                     open asks across every project on this computer
  holdover close A-3 --cmd "pytest -q"  run the tests; close A-3 only if they pass
  holdover close A-4 --file dist/report.pdf
  holdover close A-5 --url https://github.com/o/r/pull/9 --fetch
  holdover wait A-6 --reason "needs the person's API key"
  holdover stats                        how often 'done' came with proof
"""


def _order(ask) -> tuple:
    """Sort A-1, A-2 ... A-10 numerically; anything odd sorts last instead of crashing."""
    tail = ask.id.split("-", 1)[-1]
    return (0, int(tail), "") if tail.isdigit() else (1, 0, ask.id)


def _session(args) -> str | None:
    return getattr(args, "session", None) or os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("HOLDOVER_SESSION")


def _print_ask(ask, verbose: bool = False) -> None:
    print(report.ask_line(ask, 100))
    if verbose:
        v = report._visible
        print(f"  opened {v(ask.opened_at)} ({ask.source}{', session ' + ask.session[:8] if ask.session else ''})")
        if ask.parent:
            print(f"  part of {ask.parent}")
        if ask.closed_at:
            print(f"  closed {v(ask.closed_at)}")
        if ask.reason:
            print(f"  reason: {v(ask.reason)}")
        print(f"  text: {v(ask.text)}")
        if ask.expects:
            print("  done when:")
            for line in checklist.lines(ask, indent="    "):
                print(line)
        for event in ask.history:
            if event.get("event") == "expect" and event.get("replace"):
                print(f"  checklist replaced {event.get('ts', '?')}: {report.short(str(event.get('reason') or '?'), 90)}")
        for proof in ask.evidence:
            print(report.proof_line(proof))
            if proof.get("type") == "cmd" and proof.get("output_tail") and not proof.get("ok"):
                for line in str(proof["output_tail"]).splitlines()[-8:]:
                    print(f"      | {report._visible(line)}")


def cmd_init(settings, args) -> int:
    settings.holdover_dir.mkdir(parents=True, exist_ok=True)
    cfg = settings.holdover_dir / config.CONFIG_NAME
    if not cfg.exists():
        cfg.write_text(json.dumps(config.DEFAULTS, indent=2) + "\n", encoding="utf-8")
    print(f"Ledger: {settings.ledger_path}")
    print(f"Config: {cfg}")
    return 0


def cmd_path(settings, args) -> int:
    print(settings.ledger_path)
    return 0


def cmd_add(settings, args) -> int:
    ask = ops.open_ask(settings, args.text, kind=args.kind, session=_session(args), source="agent" if
                       os.environ.get("CLAUDECODE") else "cli", parent=args.parent)
    print(f"Opened {ask.id}: {report.short(ask.text)}")
    return 0


def cmd_list(settings, args) -> int:
    state = ops.ledger_for(settings).state()
    asks = sorted(state.values(), key=_order)
    if not args.all:
        asks = [a for a in asks if a.status in ACTIVE]
    if args.only_session:
        asks = [a for a in asks if a.belongs_to(args.only_session)]
    if args.json:
        print(json.dumps([a.to_dict() for a in asks], indent=2, ensure_ascii=False))
        return 0
    if not asks:
        print("No open asks." if not args.all else "The ledger is empty.")
        return 0
    for ask in asks:
        print(report.ask_line(ask, 100))
    return 0


def cmd_show(settings, args) -> int:
    state = ops.ledger_for(settings).state()
    from .ledger import normalize_id

    ask = state.get(normalize_id(args.id))
    if ask is None:
        raise LedgerError(f"no ask called {args.id}")
    if args.json:
        print(json.dumps(ask.to_dict(), indent=2, ensure_ascii=False))
    else:
        _print_ask(ask, verbose=True)
    return 0


def _proofs(settings, args) -> list:
    return ops.build_proofs(settings, cmds=args.cmd or [], files=args.file or [], urls=args.url or [],
                            notes=args.note or [], fetch=args.fetch)


def _require_active(settings, ask_id: str) -> None:
    """Refuse early, before running any --cmd, when the ask can't take proof."""
    from .ledger import normalize_id

    ask = ops.ledger_for(settings).state().get(normalize_id(ask_id))
    if ask is None:
        raise LedgerError(f"no ask called {ask_id}")
    if ask.status not in ACTIVE:
        raise LedgerError(f"{ask.id} is already {report.status_label(ask)}; reopen it first")


def cmd_close(settings, args) -> int:
    _require_active(settings, args.id)
    proofs = _proofs(settings, args)
    try:
        ask = ops.close_ask(settings, args.id, proofs, session=_session(args),
                            allow_unverified=args.unverified, reason=args.reason)
    except LedgerError:
        for proof in proofs:
            print(report.proof_line(proof), file=sys.stderr)
            if proof.get("type") == "cmd" and not proof.get("ok"):
                for line in (proof.get("output_tail") or "").splitlines()[-12:]:
                    print(f"      | {report._visible(line)}", file=sys.stderr)
        raise
    label = "with proof" if ask.verified else "UNVERIFIED (cited proof only)"
    print(f"Closed {ask.id} {label}: {report.short(ask.text)}")
    for proof in proofs:
        print(report.proof_line(proof))
    return 0


def cmd_evidence(settings, args) -> int:
    _require_active(settings, args.id)
    proofs = _proofs(settings, args)
    if not proofs:
        raise LedgerError("give at least one --cmd, --file, --url or --note")
    ask = ops.add_proofs(settings, args.id, proofs, session=_session(args))
    print(f"Added {len(proofs)} proof(s) to {ask.id} (still {ask.status}).")
    for proof in proofs:
        print(report.proof_line(proof))
    return 0 if all(p.get("ok") for p in proofs) else 1


def cmd_wait(settings, args) -> int:
    ask = ops.wait_ask(settings, args.id, args.reason, session=_session(args))
    print(f"{ask.id} is waiting: {report._visible(ask.reason)}")
    return 0


def cmd_drop(settings, args) -> int:
    ask = ops.drop_ask(settings, args.id, args.reason, session=_session(args))
    print(f"Dropped {ask.id}: {report._visible(ask.reason)}")
    return 0


def cmd_reopen(settings, args) -> int:
    ask = ops.reopen_ask(settings, args.id, args.reason, session=_session(args))
    print(f"Reopened {ask.id}: {report._visible(ask.reason)}")
    return 0


def cmd_claim(settings, args) -> int:
    ask = ops.claim_ask(settings, args.id, _session(args))
    print(f"This session now owns {ask.id}; it must be closed, waiting or dropped before the session ends.")
    return 0


def cmd_retype(settings, args) -> int:
    ask = ops.retype_ask(settings, args.id, args.kind, session=_session(args), reason=args.reason)
    print(f"{ask.id} is now a {ask.kind}.")
    return 0


def cmd_stats(settings, args) -> int:
    ledger = ops.ledger_for(settings)
    events = ledger.events()
    numbers = report.stats(ops.ledger_for(settings).state(), events)
    if args.json:
        print(json.dumps(numbers, indent=2))
    else:
        print(report.stats_text(numbers))
    return 0


def _rerun_list(state) -> list:
    return [(a.id, p.get("command", "")) for a in sorted(state.values(), key=_order) if a.status == DONE
            for p in a.fresh if p.get("type") == "cmd" and p.get("ok")]


def _rerun_code(commands: list) -> str:
    """A short code for this exact list, so --yes only approves the commands you just read."""
    return evidence.text_digest(json.dumps(commands, ensure_ascii=True))[:8]


def cmd_verify(settings, args) -> int:
    ledger = ops.ledger_for(settings)
    problems = ledger.verify_chain()
    state = ledger.state()
    if args.rerun:
        # The ledger is a plain file: a cloned repo could plant commands in it.
        # Nothing runs from a damaged ledger, and only the exact list you were shown runs.
        if problems:
            print(f"{len(problems)} problem(s) with the ledger itself, so nothing was re-run:")
            for problem in problems:
                print(f"- {problem}")
            return 1
        commands = _rerun_list(state)
        if not commands:
            print("No passing --cmd proofs to re-run.")
            return 0
        code = _rerun_code(commands)
        if args.yes != code:
            if args.yes:
                print("That code doesn't match the commands in the ledger now, so nothing was re-run.")
            print("--rerun would run these commands from the ledger, in the project folder:")
            for ask_id, command in commands:
                # Quoted, so a planted carriage return or escape code can't hide the real command.
                print(f"  {ask_id}: {json.dumps(command, ensure_ascii=True)}")
            print(f"Read them first. If they're all yours, run: holdover verify --rerun --yes {code}")
            return 2
    checked = 0
    for ask in sorted(state.values(), key=_order):
        if ask.status != DONE:
            continue
        # Only proof since the last reopen backs the current "done".
        for proof in ask.fresh:
            if not proof.get("ok") or proof.get("type") in {"note", "reply"}:
                continue
            checked += 1
            good, why = evidence.recheck(proof, settings.project_dir, args.rerun, int(settings["cmd_timeout"]),
                                         guard_check=lambda c: ops.refuse_guarded(settings, c))
            if not good:
                label = proof.get("display") or proof.get("command") or proof.get("url")
                problems.append(f"{ask.id}: {why} ({report.short(str(label), 80)})")
    if problems:
        print(f"{len(problems)} problem(s):")
        for problem in problems:
            print(f"- {report._visible(problem)}")
        return 1
    print(f"Ledger intact ({len(ledger.events())} events). {checked} proof(s) still hold.")
    return 0


def cmd_export(settings, args) -> int:
    ledger = ops.ledger_for(settings)
    state = ledger.state()
    asks = sorted(state.values(), key=_order)
    numbers = report.stats(state, ledger.events())
    print("# Asks ledger\n")
    print("| Ask | Status | Request | Proof |")
    print("|---|---|---|---|")
    for ask in asks:
        proof = "; ".join(report.proof_line(p).strip() for p in ask.fresh if p.get("ok")) or (ask.reason or "")
        cells = [ask.id, report.status_label(ask), report.short(ask.text, 80), report.short(proof, 90)]
        print("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
    print()
    print("```")
    print(report.stats_text(numbers))
    print("```")
    return 0


def _stale_days(settings, args) -> float:
    days = getattr(args, "days", None)
    if days is not None and days < 0:
        raise LedgerError("--days can't be negative")
    return float(days if days is not None else settings["stale_days"])


def cmd_status(settings, args) -> int:
    ledger = ops.ledger_for(settings)
    events = ledger.events()
    state = ledger.state()
    if args.json:
        current = clock.now()
        stale = report.stale_asks(state, _stale_days(settings, args), current)
        tasks = sorted((a for a in state.values() if a.kind == "task"), key=_order)
        print(json.dumps({"project": str(settings.project_dir), "stats": report.stats(state, events),
                          "stale": [a.id for a in stale],
                          "open": [a.to_dict() for a in tasks if a.status == OPEN],
                          "waiting": [a.to_dict() for a in tasks if a.status == WAITING]},
                         indent=2, ensure_ascii=False))
        return 0
    print(report.status_text(state, events, settings.project_dir.name or str(settings.project_dir),
                             _stale_days(settings, args)))
    return 0


def cmd_stale(settings, args) -> int:
    state = ops.ledger_for(settings).state()
    days = _stale_days(settings, args)
    if days <= 0:
        if args.json:
            print("[]")
        elif getattr(args, "days", None) is not None:
            print("--days 0 turns staleness off, so nothing is stale.")
        else:
            print("Staleness is off (stale_days is 0). Pass --days N to check anyway.")
        return 0
    current = clock.now()
    stale = report.stale_asks(state, days, current)
    if args.json:
        print(json.dumps([a.to_dict() for a in stale], indent=2, ensure_ascii=False))
        return 0
    if not stale:
        print(f"No asks have gone {days:g}+ days without activity.")
        return 0
    print(f"{len(stale)} ask(s) with no activity for {days:g}+ days. Finish, wait on or drop each one:")
    for ask in stale:
        print(f"{report.ask_line(ask, 80)}  (quiet {clock.age_text(ask.last_activity, current)})")
    return 0


def cmd_expect(settings, args) -> int:
    checks = checklist.make_checks(settings.project_dir, args.cmd or [], args.file or [], args.url or [])
    ask = ops.expect_ask(settings, args.id, checks, session=_session(args), replace=args.replace,
                         reason=args.reason)
    if not ask.expects:
        print(f"{ask.id} has no checklist now; any proof Holdover can check will close it.")
        return 0
    print(f"{ask.id} is done when:")
    for line in checklist.lines(ask):
        print(line)
    return 0


def cmd_digest(settings, args) -> int:
    ledger = ops.ledger_for(settings)
    current = clock.now()
    try:
        start = clock.since(args.since, current)
    except ValueError as exc:
        raise LedgerError(str(exc))
    state = ledger.state()
    data = report.digest(state, ledger.events(), start, current)
    if args.json:
        print(json.dumps(report.digest_json(data), indent=2, ensure_ascii=False))
        return 0
    stale_ids = {a.id for a in report.stale_asks(state, float(settings["stale_days"]), current)}
    print(report.digest_markdown(data, settings.project_dir.name or str(settings.project_dir), stale_ids, current))
    return 0


def cmd_projects(settings, args) -> int:
    try:
        if args.prune:
            removed = registry.prune()
            print(f"Forgot {len(removed)} project(s) whose ledger is gone." if removed else "Nothing to prune.")
            return 0
        if args.add:
            if not settings.ledger_path.is_file():
                raise LedgerError("this project has no ledger yet")
            result = registry.add(settings.ledger_path, settings.project_dir)
            if result == registry.FAILED:
                raise LedgerError(f"couldn't write {registry.registry_path()}")
            print(f"{'Added' if result == registry.ADDED else 'Already listed'}: {settings.project_dir}")
            return 0
        if args.scan:
            if not os.path.isdir(args.scan):
                raise LedgerError(f"{args.scan} isn't a folder")
            found = registry.scan(args.scan)
            results = [registry.add(ledger_path, project) for ledger_path, project in found]
            failed = results.count(registry.FAILED)
            # With --json, keep stdout pure JSON.
            print(f"Found {len(found)} ledger(s) under {args.scan}; {results.count(registry.ADDED)} new."
                  + (f" {failed} couldn't be saved to {registry.registry_path()}." if failed else ""),
                  file=sys.stderr if args.json else sys.stdout)
        registry.read()  # say so if the list itself is damaged, rather than showing nothing
    except registry.RegistryError as exc:
        raise LedgerError(str(exc))
    current = clock.now()
    rows = [registry.summarize(entry, current) for entry in registry.load()]
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print(f"No projects listed yet in {registry.registry_path()}. They appear as Holdover logs their first ask, "
              f"or run `holdover projects --scan <folder>`.")
        return 0
    rows.sort(key=lambda r: (-(r.get("stale") or 0), -(r.get("open") or 0), r["name"].lower()))
    print(f"{'Project':<24} {'Open':>4} {'Wait':>4} {'Stale':>5} {'Oldest':>6} {'Proof':>6}")
    for row in rows:
        if row.get("error"):
            print(f"{report.short(row['name'], 24):<24} {row['error']}  ({row['project']})")
            continue
        rate = f"{row['proof_rate']:.0%}" if row.get("proof_rate") is not None else "-"
        print(f"{report.short(row['name'], 24):<24} {row['open']:>4} {row['waiting']:>4} {row['stale']:>5} "
              f"{row.get('oldest_open') or '-':>6} {rate:>6}")
    total_open = sum(r.get("open") or 0 for r in rows)
    total_stale = sum(r.get("stale") or 0 for r in rows)
    print(f"\n{len(rows)} project(s), {total_open} open, {total_stale} stale. "
          f"`holdover projects --json` has the paths.")
    return 0


def _proof_args(parser) -> None:
    parser.add_argument("--cmd", action="append", help="command Holdover runs itself; must exit 0 (repeatable)")
    parser.add_argument("--file", action="append", help="file or folder that must exist (repeatable)")
    parser.add_argument("--url", action="append", help="link to the result (repeatable)")
    parser.add_argument("--fetch", action="store_true", help="fetch each --url and require a 2xx/3xx answer")
    parser.add_argument("--note", action="append", help="free-text proof; cited, never verified")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="holdover", description="Asks ledger with proof-gated 'done'.",
                                     epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"holdover {__version__}")
    parser.add_argument("--session", help="session id (defaults to $CLAUDE_CODE_SESSION_ID)")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("init", help="create .holdover/ with a default config")
    sub.add_parser("path", help="print the ledger's path")

    p = sub.add_parser("add", help="log an ask by hand")
    p.add_argument("text")
    p.add_argument("--kind", choices=["task", "question"], default="task")
    p.add_argument("--parent", help="the ask this one was split from")

    p = sub.add_parser("list", help="open and waiting asks")
    p.add_argument("--all", action="store_true", help="include done and dropped")
    p.add_argument("--json", action="store_true")
    p.add_argument("--owner", dest="only_session", metavar="SESSION", help="only asks owned by this session")

    p = sub.add_parser("show", help="one ask with its proof")
    p.add_argument("id")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("close", help="close an ask with proof")
    p.add_argument("id")
    _proof_args(p)
    p.add_argument("--unverified", action="store_true", help="accept cited proof only (counted separately)")
    p.add_argument("--reason", help="optional closing note")

    p = sub.add_parser("evidence", help="attach proof without closing")
    p.add_argument("id")
    _proof_args(p)

    for name, text in (("wait", "mark an ask as waiting on someone"), ("drop", "drop an ask, with a reason"),
                       ("reopen", "reopen a closed, dropped or waiting ask")):
        p = sub.add_parser(name, help=text)
        p.add_argument("id")
        p.add_argument("--reason", required=True)

    p = sub.add_parser("claim", help="make an older ask this session's responsibility")
    p.add_argument("id")

    p = sub.add_parser("retype", help="switch an ask between task and question")
    p.add_argument("id")
    p.add_argument("kind", choices=["task", "question"])
    p.add_argument("--reason", help="required to turn a task into a question")

    p = sub.add_parser("stats", help="how often 'done' came with proof")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("verify", help="check the hash chain and that cited proof still holds")
    p.add_argument("--rerun", action="store_true", help="list every passing --cmd proof that would be re-run")
    p.add_argument("--yes", metavar="CODE", default="",
                   help="with --rerun: run them; CODE is printed by --rerun and matches only that list")

    sub.add_parser("export", help="Markdown table of every ask")

    p = sub.add_parser("status", help="one screen: stale, open, waiting, recently closed (the default)")
    p.add_argument("--days", type=float, help="stale after this many quiet days (default: config stale_days)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("stale", help="asks with no activity for a while")
    p.add_argument("--days", type=float, help="quiet days that count as stale (default: config stale_days)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("expect", help="set what 'done' means for an ask; close is held to it")
    p.add_argument("id")
    p.add_argument("--cmd", action="append", help="command that must pass before closing (repeatable)")
    p.add_argument("--file", action="append", help="file that must exist before closing (repeatable)")
    p.add_argument("--url", action="append", help="link that must answer when fetched (repeatable)")
    p.add_argument("--replace", action="store_true", help="replace the checklist instead of adding to it")
    p.add_argument("--reason", help="required with --replace")

    p = sub.add_parser("digest", help="what got asked, done and dropped in a window (Markdown)")
    p.add_argument("--since", default="7d", help="7d, 24h, 90m, 2w or YYYY-MM-DD (default 7d)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("projects", help="open asks across every project on this computer")
    p.add_argument("--scan", metavar="FOLDER", help="find ledgers under FOLDER and list them")
    p.add_argument("--add", action="store_true", help="list this project")
    p.add_argument("--prune", action="store_true", help="forget projects whose ledger is gone")
    p.add_argument("--json", action="store_true")
    return parser


COMMANDS = {
    "init": cmd_init, "path": cmd_path, "add": cmd_add, "list": cmd_list, "show": cmd_show,
    "close": cmd_close, "evidence": cmd_evidence, "wait": cmd_wait, "drop": cmd_drop,
    "reopen": cmd_reopen, "claim": cmd_claim, "retype": cmd_retype, "stats": cmd_stats,
    "verify": cmd_verify, "export": cmd_export, "status": cmd_status, "stale": cmd_stale,
    "expect": cmd_expect, "digest": cmd_digest, "projects": cmd_projects,
}


def main(argv: list | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "status"
    if args.command is None:
        args.json = False
        args.days = None
    settings = config.load()
    try:
        return COMMANDS[command](settings, args)
    except LedgerError as exc:
        print(f"holdover: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
