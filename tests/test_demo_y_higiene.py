"""La demo corre sin cuenta real y el repo no contiene datos que parezcan reales."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
IGNORAR = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "aws_restore_tester.egg-info"}
EXTENSIONES = {".py", ".md", ".yaml", ".yml", ".toml", ".json", ".txt", ".cfg", ".ini"}
LOCAL_FORBIDDEN = Path(__file__).with_name("forbidden.local.txt")
CUENTAS_FICTICIAS = {"111111111111", "123456789012", "222222222222", "000000000000"}
RFC5737 = ("192.0.2.", "198.51.100.", "203.0.113.")


def _archivos():
    for p in RAIZ.rglob("*"):
        if p.is_file() and not (set(p.relative_to(RAIZ).parts) & IGNORAR) and p.suffix in EXTENSIONES:
            yield p


def _publicos():
    """Todo lo que se versiona; la lista local de terminos prohibidos nunca se escanea ni se publica."""
    return [p for p in _archivos() if p != LOCAL_FORBIDDEN]


def test_la_demo_genera_la_evidencia_aunque_haya_un_perfil_real_configurado(tmp_path):
    env = dict(os.environ, AWS_PROFILE="perfil-que-no-existe", AWS_DEFAULT_PROFILE="perfil-que-no-existe")
    codigo = ("import sys; from pathlib import Path; sys.path.insert(0, 'examples'); import demo_moto; "
              "sys.exit(demo_moto.main(out=Path(sys.argv[1]), verbose=False))")
    r = subprocess.run([sys.executable, "-c", codigo, str(tmp_path / "ev")], cwd=RAIZ, env=env,
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr
    run_dir = tmp_path / "ev" / "rt-demo-0001"
    resumen = (run_dir / "resumen.md").read_text(encoding="utf-8")
    assert "✅ 2" in resumen and "⚠️ 1" in resumen and "❌ 1" in resumen
    assert "perfil-que-no-existe" not in resumen
    assert (run_dir / "manifest.json").is_file() and list((tmp_path / "ev").glob("acta-*.md"))


def test_el_ejemplo_versionado_esta_integro():
    from aws_restore_tester.evidence import verify_manifest
    assert verify_manifest(RAIZ / "examples" / "evidencias-ejemplo" / "rt-demo-0001") == []


def test_no_hay_cuentas_ni_claves_ni_ips_reales():
    malos = []
    for p in _publicos():
        if p.name == "test_demo_y_higiene.py":
            continue
        texto = p.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r"(?<![0-9a-zA-Z])\d{12}(?![0-9a-zA-Z])", texto):
            if m.group(0) not in CUENTAS_FICTICIAS:
                malos.append((p.name, "numero de 12 digitos", m.group(0)))
        for m in re.finditer(r"AK" r"IA[0-9A-Z]{16}", texto):
            malos.append((p.name, "clave de acceso", m.group(0)))
        for m in re.finditer(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", texto):
            ip = m.group(0)
            if not ip.startswith(RFC5737) and ip not in ("0.0.0.0", "127.0.0.1"):
                malos.append((p.name, "IP no documentada", ip))
        for m in re.finditer(r"arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:(\d{12}):", texto):
            if m.group(1) not in CUENTAS_FICTICIAS:
                malos.append((p.name, "ARN con cuenta real", m.group(0)))
        for m in re.finditer(r"(?i)(?:[A-Z]:\\+Users\\+[^\\\s\"']+|/home/[a-z0-9._-]+/|One" r"Drive|Share" r"Point|\.share" r"point\.com)", texto):
            malos.append((p.name, "ruta personal", m.group(0)))
    assert malos == []


def test_dominios_y_correos_son_de_ejemplo():
    malos = []
    for p in _publicos():
        texto = p.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)", texto):
            if not m.group(1).endswith(("example.com", "example.org", "noreply.github.com")):
                malos.append((p.name, m.group(0)))
    assert malos == []


def test_terminos_prohibidos_locales():
    """Terminos propios (empresa, personas, cuentas...) viven SOLO en tests/forbidden.local.txt, ignorado por git."""
    if not LOCAL_FORBIDDEN.is_file():
        pytest.skip("no hay tests/forbidden.local.txt")
    terminos = [t.strip().lower() for t in LOCAL_FORBIDDEN.read_text(encoding="utf-8").splitlines()
                if t.strip() and not t.lstrip().startswith("#")]
    hallazgos = []
    for p in _publicos():
        bajo = p.read_text(encoding="utf-8", errors="ignore").lower()
        hallazgos += [(p.name, t) for t in terminos if t in bajo]
    assert hallazgos == []


def test_la_lista_local_esta_ignorada_por_git():
    r = subprocess.run(["git", "check-ignore", "-q", "tests/forbidden.local.txt"], cwd=RAIZ)
    assert r.returncode == 0
    r = subprocess.run(["git", "ls-files", "--error-unmatch", "tests/forbidden.local.txt"], cwd=RAIZ,
                       capture_output=True)
    assert r.returncode != 0   # nunca versionada


def test_no_se_versiona_config_real():
    gi = (RAIZ / ".gitignore").read_text(encoding="utf-8")
    assert "config.yaml" in gi and "evidencias/" in gi
    assert not (RAIZ / "LICENSE").exists()   # decision del autor: sin licencia
