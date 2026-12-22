"""Ciclo restaurar -> validar -> medir -> limpiar (siempre), y barrido de huerfanos por TTL."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Callable

from . import cost
from .config import AccountConfig, Config, ResourceConfig
from .context import AwsContext
from .models import FAIL, OK, PLAN, TAG_MARK, TAG_RUN, TAG_TTL, WARN, Check, ResourceResult, Restored
from .restorers import RESTORERS
from .restorers.base import RunInfo, owned_by_run

ContextFactory = Callable[[AccountConfig, bool], AwsContext]


def new_run_id(now: datetime) -> str:
    return f"rt-{now.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2)}"


def _targets(acct: AccountConfig, res: ResourceConfig) -> tuple[float, float]:
    rto = res.rto_minutes if res.rto_minutes is not None else acct.objectives.rto_minutes
    rpo = res.rpo_hours if res.rpo_hours is not None else acct.objectives.rpo_hours
    return rto * 60, rpo * 3600


def safe_cleanup(ctx: AwsContext, restorer, restored: Restored, run: RunInfo, timeout_s: float, poll_s: float
                 ) -> tuple[bool, str]:
    """Borra SOLO si el recurso lleva restore-test=true y el run-id de esta ejecucion; confirma que desaparecio."""
    try:
        tags = restorer.get_tags(ctx, restored)
    except Exception as e:
        return False, f"no se pudieron leer las etiquetas de {restored.ident} ({type(e).__name__}); no se borro nada"
    if not owned_by_run(tags, run.run_id):
        return False, (f"{restored.ident} NO lleva {TAG_MARK}=true con {TAG_RUN}={run.run_id}; "
                       f"no se borro (revisalo a mano)")
    try:
        restorer.delete(ctx, restored)
    except Exception as e:
        return False, f"fallo el borrado de {restored.ident}: {type(e).__name__}: {e}"
    if restorer.wait_gone(ctx, restored, timeout_s, poll_s):
        return True, f"{restored.ident} eliminado y confirmado (etiqueta {TAG_RUN}={run.run_id})"
    return False, f"{restored.ident} sigue existiendo tras {int(timeout_s)} s; el barrido por TTL lo recogera"


def probar_recurso(ctx: AwsContext, cfg: Config, acct: AccountConfig, res: ResourceConfig, run: RunInfo
                  ) -> ResourceResult:
    restorer = RESTORERS[res.type]
    rto_t, rpo_t = _targets(acct, res)
    out = ResourceResult(account=acct.name, resource_type=res.type, resource_id=res.id, run_id=run.run_id,
                         mode="apply" if ctx.apply else "plan", rto_target_seconds=rto_t, rpo_target_seconds=rpo_t,
                         started_at=ctx.now().strftime("%Y-%m-%dT%H:%M:%SZ"))
    timeout_s, poll_s = cfg.wait_timeout_minutes * 60, cfg.poll_seconds
    try:
        points = restorer.find_points(ctx, acct, res)
    except Exception as e:
        out.error = f"no se pudieron descubrir puntos de recuperacion: {type(e).__name__}: {e}"
        return out
    if not points:
        out.error = "sin puntos de recuperacion (sin respaldo = no hay nada que restaurar)"
        return out
    point = points[0]
    out.point = {"source": point.source, "id": point.point_id, "created_at": point.created_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "size_gb": point.size_gb, "candidatos": len(points)}
    out.rpo_seconds = point.age_seconds(ctx.now())
    out.est_cost_usd = cost.estimate(res.type, point.size_gb, rto_t / 3600, cfg.pricing)
    if not ctx.apply:
        out.verdict = PLAN
        out.notes.append(f"se restauraria '{point.point_id}' como {run.name(res.id)} en la red de pruebas y se borraria")
        return out

    restored: Restored | None = None
    start = ctx.monotonic()
    try:
        if point.source == "backup":
            restored = restorer.restore_backup(ctx, acct, res, point, run, timeout_s, poll_s)
        else:
            restored = restorer.restore_native(ctx, acct, res, point, run)
        out.restored_id = restored.ident
        restorer.wait_ready(ctx, restored, timeout_s, poll_s)
        out.rto_seconds = ctx.monotonic() - start
        out.checks = restorer.validate(ctx, acct, res, restored)
    except Exception as e:  # cualquier fallo se reporta y se limpia en finally
        out.error = f"{type(e).__name__}: {e}"
    finally:
        if restored is not None:
            ok, detail = safe_cleanup(ctx, restorer, restored, run, 600, 5)
            out.cleanup_confirmed, out.cleanup_detail = ok, detail
    out.verdict = verdict(out)
    return out


def verdict(r: ResourceResult) -> str:
    if r.error or not r.checks or any(not c.ok for c in r.checks):
        return FAIL
    problems = []
    if r.rto_seconds is not None and r.rto_target_seconds and r.rto_seconds > r.rto_target_seconds:
        problems.append("RTO por encima del objetivo")
    if r.rpo_seconds is not None and r.rpo_target_seconds and r.rpo_seconds > r.rpo_target_seconds:
        problems.append("RPO por encima del objetivo")
    if r.cleanup_confirmed is False:
        problems.append("limpieza no confirmada")
    r.notes.extend(problems)
    return WARN if problems else OK


def run_all(cfg: Config, factory: ContextFactory, apply: bool, run_id: str | None = None,
            only_accounts: list[str] | None = None) -> tuple[str, list[ResourceResult], list[AwsContext]]:
    """Corre todas las cuentas/recursos. Un fallo en uno no detiene a los demas."""
    results: list[ResourceResult] = []
    ctxs: list[AwsContext] = []
    rid: str | None = run_id
    for acct in cfg.accounts:
        if only_accounts and acct.name not in only_accounts:
            continue
        try:
            ctx = factory(acct, apply)
        except Exception as e:
            for res in acct.resources:
                results.append(ResourceResult(account=acct.name, resource_type=res.type, resource_id=res.id,
                                              run_id=rid or "n/d", mode="apply" if apply else "plan",
                                              error=f"no se pudo abrir la cuenta: {type(e).__name__}: {e}"))
            continue
        ctxs.append(ctx)
        rid = rid or new_run_id(ctx.now())
        run = RunInfo(rid, cfg.ttl_hours, ctx.now())
        for res in acct.resources:
            results.append(probar_recurso(ctx, cfg, acct, res, run))
    return rid or run_id or "n/d", results, ctxs


def _parse_ttl(v: str) -> datetime | None:
    try:
        return datetime.strptime(v, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def sweep_orphans(ctx: AwsContext, types: list[str] | None = None) -> list[dict]:
    """Recursos de prueba cuyo TTL ya vencio (de cualquier corrida). Borra solo con --apply.

    Exige: prefijo `rtest-` + restore-test=true + restore-test-run + restore-test-ttl vencido.
    Sin TTL legible o aun vigente, no se toca.
    """
    report: list[dict] = []
    for rtype in types or list(RESTORERS):
        restorer = RESTORERS[rtype]
        try:
            found = restorer.list_test_resources(ctx)
        except Exception as e:
            report.append({"type": rtype, "id": "-", "action": "error", "detail": f"{type(e).__name__}: {e}"})
            continue
        for restored, tags in found:
            ttl = _parse_ttl(tags.get(TAG_TTL, ""))
            if not tags.get(TAG_RUN) or ttl is None:
                report.append({"type": rtype, "id": restored.ident, "action": "omitido", "detail": "sin run-id o TTL valido"})
            elif ttl > ctx.now():
                report.append({"type": rtype, "id": restored.ident, "action": "vigente", "detail": f"TTL {tags[TAG_TTL]}"})
            elif not ctx.apply:
                report.append({"type": rtype, "id": restored.ident, "action": "se_borraria", "detail": f"TTL vencido {tags[TAG_TTL]}"})
            else:
                run = RunInfo(tags[TAG_RUN], 0, ctx.now())
                ok, detail = safe_cleanup(ctx, restorer, restored, run, 600, 5)
                report.append({"type": rtype, "id": restored.ident, "action": "borrado" if ok else "fallo", "detail": detail})
    return report


__all__ = ["run_all", "sweep_orphans", "probar_recurso", "safe_cleanup", "verdict", "new_run_id", "Check", "PLAN"]
