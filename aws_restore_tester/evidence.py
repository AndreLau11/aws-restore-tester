"""Evidencia: reporte MD + JSON por prueba, resumen, manifiesto SHA-256 y acta trimestral."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

from .models import EMOJI, FAIL, OK, PLAN, WARN, ResourceResult, fmt_duration

CONTROLS = "ISO/IEC 27001:2022 A.8.13 (copias de seguridad) y A.5.30 (preparacion de las TIC para la continuidad)"


def slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", s).strip("-")[:80]


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _vs(measured: float | None, target: float | None) -> str:
    if measured is None:
        return "n/d"
    if not target:
        return fmt_duration(measured)
    mark = "✅" if measured <= target else "⚠️"
    return f"{fmt_duration(measured)} vs objetivo {fmt_duration(target)} {mark}"


def render_markdown(r: ResourceResult, audit_summary: str = "") -> str:
    e = EMOJI[r.verdict]
    L = [f"# Prueba de restauracion {e} - {r.resource_type} `{r.resource_id}`", "",
         f"- **Cuenta:** {r.account}", f"- **Corrida:** `{r.run_id}` ({r.started_at})",
         f"- **Modo:** {'SIMULACRO (no se creo nada)' if r.mode == 'plan' else 'APLICADO'}",
         f"- **Veredicto:** {e} **{r.verdict}**", f"- **Controles:** {CONTROLS}", ""]
    if r.point:
        L += ["## Punto de recuperacion", "", f"- Origen: {r.point['source']} (candidatos: {r.point['candidatos']})",
              f"- Identificador: `{r.point['id']}`", f"- Creado: {r.point['created_at']}",
              f"- Tamano: {r.point['size_gb'] if r.point['size_gb'] is not None else 'n/d'} GB", ""]
    L += ["## Objetivos medidos", "", "| Medida | Resultado |", "|---|---|",
          f"| RPO (antiguedad del punto) | {_vs(r.rpo_seconds, r.rpo_target_seconds)} |",
          f"| RTO (restaurar y quedar validado) | {_vs(r.rto_seconds, r.rto_target_seconds)} |"]
    if r.est_cost_usd is not None:
        L.append(f"| Costo estimado de la prueba | ~{r.est_cost_usd:.4f} USD (estimacion de tarifas de lista) |")
    L.append("")
    if r.checks:
        L += ["## Validaciones", "", "| Validacion | Resultado | Detalle |", "|---|---|---|"]
        L += [f"| {c.name} | {'✅' if c.ok else '❌'} | {c.detail} |" for c in r.checks]
        L.append("")
    if r.mode == "apply":
        L += ["## Limpieza", ""]
        if r.cleanup_confirmed is None:
            L.append("- No se creo ningun recurso, nada que limpiar.")
        else:
            L.append(f"- {'✅' if r.cleanup_confirmed else '❌'} {r.cleanup_detail}")
        if r.restored_id:
            L.append(f"- Recurso de prueba: `{r.restored_id}`")
        L.append("")
    if r.error:
        L += ["## Error", "", f"`{r.error}`", ""]
    if r.notes:
        L += ["## Notas", ""] + [f"- {n}" for n in r.notes] + [""]
    if audit_summary:
        L += [f"> {audit_summary}", ""]
    return "\n".join(L)


def render_summary(run_id: str, results: list[ResourceResult], audit_summary: str = "") -> str:
    n = {v: sum(1 for r in results if r.verdict == v) for v in (OK, WARN, FAIL, PLAN)}
    mode = "SIMULACRO" if results and results[0].mode == "plan" else "APLICADO"
    L = [f"# Resumen de pruebas de restauracion - `{run_id}`", "", f"**Modo:** {mode}", "",
         f"✅ {n[OK]} · ⚠️ {n[WARN]} · ❌ {n[FAIL]} · 🔵 {n[PLAN]} (plan)", "",
         "| Cuenta | Tipo | Recurso | Punto (RPO) | RTO | Limpieza | Veredicto |", "|---|---|---|---|---|---|---|"]
    for r in results:
        clean = {True: "✅", False: "❌", None: "-"}[r.cleanup_confirmed]
        L.append(f"| {r.account} | {r.resource_type} | `{r.resource_id}` | {fmt_duration(r.rpo_seconds)} | "
                 f"{fmt_duration(r.rto_seconds)} | {clean} | {EMOJI[r.verdict]} |")
    est = sum(r.est_cost_usd or 0 for r in results)
    L += ["", f"Costo estimado total: ~{est:.4f} USD.", ""]
    if audit_summary:
        L += [f"> {audit_summary}", ""]
    return "\n".join(L)


def write_evidence(out_dir: Path, run_id: str, results: list[ResourceResult], audit_summary: str = "") -> Path:
    """Escribe MD+JSON por prueba, resumen y manifiesto. Devuelve la carpeta de la corrida."""
    run_dir = out_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    for r in results:
        base = f"{slug(r.account)}_{r.resource_type}_{slug(r.resource_id)}"
        (run_dir / f"{base}.md").write_text(render_markdown(r, audit_summary), encoding="utf-8", newline="\n")
        (run_dir / f"{base}.json").write_text(json.dumps(r.to_dict(), indent=2, ensure_ascii=False, default=str),
                                              encoding="utf-8", newline="\n")
    (run_dir / "resumen.md").write_text(render_summary(run_id, results, audit_summary), encoding="utf-8", newline="\n")
    write_manifest(run_dir)
    return run_dir


def write_manifest(run_dir: Path) -> Path:
    files = sorted(p for p in run_dir.iterdir() if p.is_file() and p.name != "manifest.json")
    manifest = {"run_dir": run_dir.name, "algorithm": "SHA-256",
                "files": {p.name: sha256_file(p) for p in files}}
    path = run_dir / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8", newline="\n")
    return path


def verify_manifest(run_dir: Path) -> list[str]:
    """Devuelve la lista de problemas (vacia = integridad correcta)."""
    mp = run_dir / "manifest.json"
    if not mp.is_file():
        return ["falta manifest.json"]
    m = json.loads(mp.read_text(encoding="utf-8"))
    problems = []
    for name, digest in m["files"].items():
        p = run_dir / name
        if not p.is_file():
            problems.append(f"falta {name}")
        elif sha256_file(p) != digest:
            problems.append(f"{name}: el hash no coincide (modificado)")
    for p in run_dir.iterdir():
        if p.is_file() and p.name != "manifest.json" and p.name not in m["files"]:
            problems.append(f"{p.name}: archivo no listado en el manifiesto")
    return problems


def quarter_of(d: datetime) -> str:
    return f"{d.year}-Q{(d.month - 1) // 3 + 1}"


def _motivo(d: dict) -> str:
    fallidas = [f"{c['name']}: {c['detail']}" for c in d.get("checks", []) if not c["ok"]]
    return "; ".join([d["error"]] * bool(d["error"]) + fallidas + d["notes"]) or "revisar el reporte de la prueba"


def build_acta(out_dir: Path, quarter: str) -> str:
    """Acta trimestral: junta los JSON de las corridas APLICADAS del trimestre (YYYY-Qn)."""
    m = re.fullmatch(r"(\d{4})-Q([1-4])", quarter)
    if not m:
        raise ValueError("el trimestre debe tener la forma AAAA-Qn, por ejemplo 2026-Q4")
    year, q = int(m.group(1)), int(m.group(2))
    rows: list[dict] = []
    runs: list[str] = []
    for jp in sorted(out_dir.glob("*/*.json")):
        if jp.name == "manifest.json":
            continue
        d = json.loads(jp.read_text(encoding="utf-8"))
        started = datetime.strptime(d["started_at"], "%Y-%m-%dT%H:%M:%SZ")
        if d.get("mode") == "apply" and started.year == year and (started.month - 1) // 3 + 1 == q:
            rows.append(d)
            if d["run_id"] not in runs:
                runs.append(d["run_id"])
    n = {v: sum(1 for d in rows if d["verdict"] == v) for v in (OK, WARN, FAIL)}
    pct = f"{100 * n[OK] / len(rows):.0f}%" if rows else "n/d"
    L = [f"# Acta trimestral de pruebas de restauracion - {quarter}", "", f"**Controles:** {CONTROLS}", "",
         f"- Corridas incluidas: {len(runs)} ({', '.join(f'`{r}`' for r in runs) or 'ninguna'})",
         f"- Pruebas: {len(rows)} · ✅ {n[OK]} · ⚠️ {n[WARN]} · ❌ {n[FAIL]} · exito pleno {pct}", "",
         "| Fecha | Cuenta | Tipo | Recurso | RPO | RTO | Limpieza | Veredicto | Corrida |",
         "|---|---|---|---|---|---|---|---|---|"]
    for d in rows:
        clean = {True: "✅", False: "❌", None: "-"}[d["cleanup_confirmed"]]
        L.append(f"| {d['started_at'][:10]} | {d['account']} | {d['resource_type']} | `{d['resource_id']}` | "
                 f"{fmt_duration(d['rpo_seconds'])} | {fmt_duration(d['rto_seconds'])} | {clean} | "
                 f"{EMOJI[d['verdict']]} | `{d['run_id']}` |")
    pend = [d for d in rows if d["verdict"] != OK]
    L += ["", "## Acciones a seguir", ""]
    L += [f"- {EMOJI[d['verdict']]} `{d['resource_id']}`: {_motivo(d)}" for d in pend] or          ["- Ninguna: todas las pruebas del trimestre cumplieron."]
    L += ["", "## Integridad", "",
          "Cada corrida incluye `manifest.json` con el SHA-256 de sus archivos; verificalo con "
          "`aws-restore-tester verify-manifest <carpeta>`.", ""]
    return "\n".join(L)
