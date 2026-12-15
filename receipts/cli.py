"""The ``receipts`` command: read and change the asks ledger.

Agents call it from their shell to close asks with proof; people call it (or
``/receipts``) to see what's open.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__, config, evidence, ops, report
from .ledger import ACTIVE, DONE, DROPPED, LedgerError

EPILOG = """examples:
  receipts list                         open and waiting asks
  receipts close R-3 --cmd "pytest -q"  run the tests; close R-3 only if they pass
  receipts close R-4 --file dist/report.pdf
  receipts close R-5 --url https://github.com/o/r/pull/9 --fetch
  receipts wait R-6 --reason "needs the person's API key"
  receipts stats                        how often 'done' came with proof
"""


def _order(ask) -> tuple:
    """Sort R-1, R-2 ... R-10 numerically; anything odd sorts last instead of crashing."""
    tail = ask.id.split("-", 1)[-1]
    return (0, int(tail), "") if tail.isdigit() else (1, 0, ask.id)


def _session(args) -> str | None:
    return getattr(args, "session", None) or os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("RECEIPTS_SESSION")


def _print_ask(ask, verbose: bool = False) -> None:
    print(report.ask_line(ask, 100))
    if verbose:
        print(f"  opened {ask.opened_at} ({ask.source}{', session ' + ask.session[:8] if ask.session else ''})")
        if ask.parent:
            print(f"  part of {ask.parent}")
        if ask.closed_at:
            print(f"  closed {ask.closed_at}")
        if ask.reason:
            print(f"  reason: {ask.reason}")
        print(f"  text: {ask.text}")
        for proof in ask.evidence:
            print(report.proof_line(proof))
            if proof.get("type") == "cmd" and proof.get("output_tail") and not proof.get("ok"):
                for line in proof["output_tail"].splitlines()[-8:]:
                    print(f"      | {line}")


def cmd_init(settings, args) -> int:
    settings.receipts_dir.mkdir(parents=True, exist_ok=True)
    cfg = settings.receipts_dir / config.CONFIG_NAME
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
                    print(f"      | {line}", file=sys.stderr)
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
    print(f"{ask.id} is waiting: {ask.reason}")
    return 0


def cmd_drop(settings, args) -> int:
    ask = ops.drop_ask(settings, args.id, args.reason, session=_session(args))
    print(f"Dropped {ask.id}: {ask.reason}")
    return 0


def cmd_reopen(settings, args) -> int:
    ask = ops.reopen_ask(settings, args.id, args.reason, session=_session(args))
    print(f"Reopened {ask.id}: {ask.reason}")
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


def cmd_verify(settings, args) -> int:
    ledger = ops.ledger_for(settings)
    problems = ledger.verify_chain()
    state = ledger.state()
    if args.rerun and not args.yes:
        # The ledger is a plain file: a cloned repo could plant commands in it.
        # Show what would run and make the person say yes.
        commands = [(a.id, p.get("command", "")) for a in sorted(state.values(), key=_order) if a.status == DONE
                    for p in a.evidence if p.get("type") == "cmd" and p.get("ok")]
        if not commands:
            print("No passing --cmd proofs to re-run.")
            return 0
        print("--rerun would run these commands from the ledger, in the project folder:")
        for ask_id, command in commands:
            print(f"  {ask_id}: {command}")
        print("Read them first. If they're all yours, run: receipts verify --rerun --yes")
        return 2
    checked = 0
    for ask in sorted(state.values(), key=_order):
        if ask.status != DONE:
            continue
        for proof in ask.evidence:
            if not proof.get("ok") or proof.get("type") in {"note", "reply"}:
                continue
            checked += 1
            good, why = evidence.recheck(proof, settings.project_dir, args.rerun, int(settings["cmd_timeout"]))
            if not good:
                problems.append(f"{ask.id}: {why} ({proof.get('display') or proof.get('command') or proof.get('url')})")
    if problems:
        print(f"{len(problems)} problem(s):")
        for problem in problems:
            print(f"- {problem}")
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
        proof = "; ".join(report.proof_line(p).strip() for p in ask.evidence if p.get("ok")) or (ask.reason or "")
        cells = [ask.id, report.status_label(ask), report.short(ask.text, 80), report.short(proof, 90)]
        print("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
    print()
    print("```")
    print(report.stats_text(numbers))
    print("```")
    return 0


def _proof_args(parser) -> None:
    parser.add_argument("--cmd", action="append", help="command Receipts runs itself; must exit 0 (repeatable)")
    parser.add_argument("--file", action="append", help="file or folder that must exist (repeatable)")
    parser.add_argument("--url", action="append", help="link to the result (repeatable)")
    parser.add_argument("--fetch", action="store_true", help="fetch each --url and require a 2xx/3xx answer")
    parser.add_argument("--note", action="append", help="free-text proof; cited, never verified")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="receipts", description="Asks ledger with proof-gated 'done'.",
                                     epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"receipts {__version__}")
    parser.add_argument("--session", help="session id (defaults to $CLAUDE_CODE_SESSION_ID)")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("init", help="create .receipts/ with a default config")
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
    p.add_argument("--yes", action="store_true", help="with --rerun: actually run them")

    sub.add_parser("export", help="Markdown table of every ask")
    return parser


COMMANDS = {
    "init": cmd_init, "path": cmd_path, "add": cmd_add, "list": cmd_list, "show": cmd_show,
    "close": cmd_close, "evidence": cmd_evidence, "wait": cmd_wait, "drop": cmd_drop,
    "reopen": cmd_reopen, "claim": cmd_claim, "retype": cmd_retype, "stats": cmd_stats,
    "verify": cmd_verify, "export": cmd_export,
}


def main(argv: list | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "list"
    if args.command is None:
        args.all = args.json = False
        args.only_session = None
    settings = config.load()
    try:
        return COMMANDS[command](settings, args)
    except LedgerError as exc:
        print(f"receipts: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
