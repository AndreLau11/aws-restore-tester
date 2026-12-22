"""CLI: aws-restore-tester run|sweep|acta|verify-manifest. Simulacro por defecto: sin --apply no se crea ni borra nada."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable, Sequence

from botocore.exceptions import BotoCoreError, ClientError

from . import __version__
from .config import AccountConfig, ConfigError, load_config
from .context import AwsContext, build_context
from .evidence import build_acta, quarter_of, render_summary, verify_manifest, write_evidence
from .guard import AuditLog
from .models import FAIL, WARN, utcnow
from .runner import run_all, sweep_orphans

EXIT_CONFIG = 3
ContextFactory = Callable[[AccountConfig, bool], AwsContext]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="aws-restore-tester",
        description="Prueba que tus backups de AWS se pueden restaurar. SIMULACRO por defecto: sin --apply no se crea ni borra nada.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="restaurar -> validar -> medir -> limpiar (plan sin --apply)")
    run.add_argument("--config", required=True)
    run.add_argument("--account", action="append", help="cuenta a probar (repetible); por omision, todas")
    run.add_argument("--apply", action="store_true", help="crear y borrar recursos de prueba de verdad")
    run.add_argument("--out", help="carpeta de evidencias (por omision, output_dir de la config)")
    run.add_argument("--no-files", action="store_true", help="no escribir archivos de evidencia")

    sw = sub.add_parser("sweep", help="barrido de huerfanos: recursos de prueba con TTL vencido")
    sw.add_argument("--config", required=True)
    sw.add_argument("--account", action="append")
    sw.add_argument("--apply", action="store_true", help="borrar de verdad (sin esto solo lista)")

    ac = sub.add_parser("acta", help="acta trimestral a partir de las evidencias")
    ac.add_argument("--config")
    ac.add_argument("--dir", help="carpeta de evidencias (por omision, output_dir de la config)")
    ac.add_argument("--quarter", help="AAAA-Qn (por omision, el trimestre actual)")
    ac.add_argument("--write", action="store_true", help="guardar acta-AAAA-Qn.md en la carpeta de evidencias")

    vm = sub.add_parser("verify-manifest", help="verificar el SHA-256 de una corrida")
    vm.add_argument("run_dir")
    return p


def _audit_line(ctxs: list[AwsContext]) -> str:
    a = AuditLog()
    for c in ctxs:
        a.entries.extend(c.audit.entries)
    return (f"Auditoria de escrituras: {a.count('write')} ejecutada(s), {a.count('blocked')} bloqueada(s); "
            f"lecturas: {a.count('read')}.")


def _utf8_stdout() -> None:
    """Los reportes llevan emojis: evita UnicodeEncodeError en consolas cp1252 (Windows)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def main(argv: Sequence[str] | None = None, context_factory: ContextFactory | None = None) -> int:
    _utf8_stdout()
    args = build_parser().parse_args(argv)
    if args.command == "verify-manifest":
        problems = verify_manifest(Path(args.run_dir))
        print("Integridad OK" if not problems else "\n".join(problems))
        return 0 if not problems else 1
    if args.command == "acta":
        return _acta(args)

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"error de configuracion: {e}", file=sys.stderr)
        return EXIT_CONFIG
    factory = context_factory or (lambda acct, apply: build_context(acct, apply))
    try:
        if args.command == "sweep":
            return _sweep(args, cfg, factory)
        run_id, results, ctxs = run_all(cfg, factory, args.apply, only_accounts=args.account)
    except (ClientError, BotoCoreError) as e:
        print(f"error de AWS: {e}", file=sys.stderr)
        return 1
    audit = _audit_line(ctxs)
    print(render_summary(run_id, results, audit))
    if not args.no_files and results:
        out = Path(args.out or cfg.output_dir)
        print(f"Evidencia: {write_evidence(out, run_id, results, audit)}")
    if any(r.verdict == FAIL for r in results):
        return 1
    return 2 if any(r.verdict == WARN for r in results) else 0


def _sweep(args, cfg, factory) -> int:
    rows = []
    ctxs = []
    for acct in cfg.accounts:
        if args.account and acct.name not in args.account:
            continue
        ctx = factory(acct, args.apply)
        ctxs.append(ctx)
        rows += [{"account": acct.name, **r} for r in sweep_orphans(ctx, sorted({r.type for r in acct.resources}))]
    print(json.dumps(rows, indent=2, ensure_ascii=False))
    print(_audit_line(ctxs))
    return 1 if any(r["action"] in ("fallo", "error") for r in rows) else 0


def _acta(args) -> int:
    d = args.dir
    if not d:
        if not args.config:
            print("error: indica --dir o --config", file=sys.stderr)
            return EXIT_CONFIG
        try:
            d = load_config(args.config).output_dir
        except ConfigError as e:
            print(f"error de configuracion: {e}", file=sys.stderr)
            return EXIT_CONFIG
    quarter = args.quarter or quarter_of(utcnow())
    try:
        text = build_acta(Path(d), quarter)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_CONFIG
    print(text)
    if args.write:
        target = Path(d) / f"acta-{quarter}.md"
        target.write_text(text, encoding="utf-8", newline="\n")
        print(f"Acta guardada en {target}")
    return 0
