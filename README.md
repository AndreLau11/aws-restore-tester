<div align="center">

# 🧪 aws-restore-tester

**¿Tus backups se pueden restaurar de verdad? Compruébalo cada trimestre, sin sustos: restaura en aislado, valida, mide RTO/RPO, deja evidencia sellada y limpia. Y por defecto solo te muestra lo que haría.**

Busca el punto de recuperación más reciente de cada recurso (AWS Backup o snapshots nativos), lo restaura en una red de pruebas sin acceso público, comprueba que funciona, mide cuánto tardó y qué tan viejo era el backup, y **borra siempre** lo que creó. Responde a ISO/IEC 27001:2022 **A.8.13** (copias de seguridad) y **A.5.30** (preparación de las TIC para la continuidad).

![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)
![boto3](https://img.shields.io/badge/boto3-AWS%20SDK-FF9900?logo=amazonaws&logoColor=white)
[![tests](https://github.com/AndreLau11/aws-restore-tester/actions/workflows/tests.yml/badge.svg)](https://github.com/AndreLau11/aws-restore-tester/actions/workflows/tests.yml)
![dry-run por defecto](https://img.shields.io/badge/dry--run-por%20defecto-2ea44f)
![Tests](https://img.shields.io/badge/tests-offline%20(moto)-success)

[Qué hace](#-qué-hace-en-30-segundos) · [Ciclo](#-el-ciclo) · [6 pilares](#-los-6-pilares-well-architected) · [Ejemplo](#-así-se-ve-la-evidencia) · [Inicio rápido](#-inicio-rápido) · [Configuración](#%EF%B8%8F-configuración) · [Permisos](#-permisos-iam-mínimos) · [Costos](#-costos) · [FAQ](#-faq) · [Decisiones](#-decisiones-de-diseño)

</div>

---

> 🇬🇧 **TL;DR (English):** An automated, safe **backup restore tester** for AWS (EC2, RDS, DynamoDB, ElastiCache Redis). For each configured resource it picks the newest recovery point (AWS Backup *or* native AMI/snapshot/backup), restores it into an **isolated test network** (no public IP, your test subnet/SG), validates it (EC2: running + status checks; RDS: available + optional query callback; DynamoDB: ACTIVE + item count vs. source within a tolerance; ElastiCache: available), measures the **real RTO** and the **RPO** (age of the point) against configurable objectives, and **always cleans up** (`try/finally`) — deleting only resources tagged `restore-test=true` **with this run's id**. An orphan sweep removes expired leftovers by TTL. **Dry-run by default**: without `--apply` it prints the plan and estimated cost; a guarded client blocks every write and only a closed list of 14 operations is ever allowed. Output: Markdown + JSON per test, a SHA-256 manifest, and a quarterly minutes document (ISO 27001:2022 A.8.13 / A.5.30). Multi-account via assume-role; least-privilege IAM policy and CloudFormation template included. Python 3.10+, boto3; every test runs offline with `moto` and botocore stubs (`--disable-socket`). No license file (author's decision). Docs are in Spanish.

## 🧭 Qué hace, en 30 segundos

Un backup que nunca se restauró es una esperanza, no un control. Este programa hace la prueba por ti, en orden y sin saltarse pasos:

1. **Descubre** los puntos de recuperación de cada recurso (AWS Backup y copias nativas) y **elige el más reciente**.
2. **Restaura en aislado**: subred y security group de prueba que tú defines, sin IP pública, con nombre `rtest-…` y etiquetas `restore-test=true`, `restore-test-run=<id de corrida>` y `restore-test-ttl=<vencimiento>`.
3. **Valida** según el tipo de recurso (¿arrancó? ¿responde? ¿tiene los datos?).
4. **Mide** el **RTO real** (restaurar + quedar validado) y el **RPO** (qué tan viejo era el punto) contra tus objetivos.
5. **Limpia siempre**, pase lo que pase, y **confirma** que el recurso desapareció. Solo borra lo que lleva la etiqueta *de esta corrida*.
6. **Deja evidencia**: reporte MD + JSON por prueba (veredicto ✅/⚠️/❌), resumen, manifiesto SHA-256 y un acta trimestral.

Sin `--apply` es un **simulacro**: lee lo necesario y te dice qué restauraría y cuánto costaría, pero no crea ni borra nada.

## 🔁 El ciclo

```mermaid
flowchart LR
    A[Descubrir puntos<br/>AWS Backup + nativos] --> B[Elegir el más reciente<br/>RPO = antigüedad]
    B --> C{--apply?}
    C -- no --> P[Plan + costo estimado<br/>no se crea nada]
    C -- sí --> D[Restaurar en red aislada<br/>etiquetas + TTL]
    D --> E[Validar<br/>running / available / ACTIVE / conteo]
    E --> F[Medir RTO y comparar<br/>con objetivos]
    F --> G[Limpiar SIEMPRE<br/>solo restore-test=true + run-id]
    G --> H[Confirmar que no existe]
    H --> I[Evidencia MD + JSON<br/>manifiesto SHA-256 + acta]
    D -. falla .-> G
    E -. falla .-> G
    S[Barrido de huérfanos<br/>TTL vencido] -.-> G
```

## 🏛️ Los 6 pilares Well-Architected

| Pilar | Cómo lo aplica la herramienta |
|---|---|
| 🛠️ **Excelencia operativa** | Todo es código y se repite igual cada trimestre. Reporte + JSON por prueba, acta trimestral, códigos de salida para automatizar (`0` ok, `1` fallos, `2` advertencias, `3` configuración inválida) y barrido de huérfanos por TTL. Demo y pruebas offline: cambias el código sin tocar una cuenta real. |
| 🔒 **Seguridad** | Dry-run por defecto; cliente protegido con lista cerrada de 14 escrituras; borra **solo** `restore-test=true` + run-id propio y exige además nombre `rtest-` en el barrido; sin IP pública, IMDSv2 obligatorio, SG sin entrada; policy IAM por etiqueta con `Deny` para lo que no es de prueba; assume-role con `ExternalId`; evidencia con SHA-256. Sin credenciales en el código. |
| 🛡️ **Fiabilidad** | Es la prueba de que el backup sirve (A.8.13). Mide RTO/RPO reales contra objetivos, limpia con `try/finally` aunque algo falle o se agote el tiempo, reintentos estándar de boto3, y **un fallo en un recurso o cuenta no detiene a los demás**. |
| ⚡ **Eficiencia del rendimiento** | Las esperas son sondeos con tiempo máximo configurable; las cuentas se recorren por separado; el conteo de DynamoDB puede ser aproximado (`describe`, gratis e instantáneo) o exacto (`scan`). Copias de prueba con el tamaño mínimo (`instance_type`). |
| 💰 **Optimización de costos** | Estimación de costo en el simulacro **antes** de crear nada; copias pequeñas y de vida corta (TTL); limpieza confirmada; el barrido evita que un olvido cueste meses. Ver [costos](#-costos). |
| 🌱 **Sostenibilidad** | Recursos efímeros: existen minutos u horas, no días. Sin infraestructura permanente propia (corre desde CI o un cron); la red de pruebas de la plantilla no lleva NAT ni gateways. Restaura el punto más reciente, no todos. |

## 📸 Así se ve la evidencia

<details open>
<summary><b>Resumen de una corrida</b> (datos inventados: Acme Corp, cuenta 123456789012)</summary>

```markdown
# Resumen de pruebas de restauracion - `rt-demo-0001`

**Modo:** APLICADO

✅ 2 · ⚠️ 1 · ❌ 1 · 🔵 0 (plan)

| Cuenta | Tipo | Recurso | Punto (RPO) | RTO | Limpieza | Veredicto |
|---|---|---|---|---|---|---|
| acme-prod | ec2 | `i-0acme000000000001` | 7 h 0 min | 7 min 0 s | ✅ | ✅ |
| acme-prod | rds | `acme-orders-db` | 7 h 7 min | 21 min 0 s | ✅ | ⚠️ |
| acme-prod | dynamodb | `acme-orders` | 7 h 28 min | 1 min 35 s | ✅ | ✅ |
| acme-prod | dynamodb | `acme-sessions` | 7 h 29 min | 1 min 35 s | ✅ | ❌ |

> Auditoria de escrituras: 10 write, 0 blocked.
```

</details>

- ✅ **OK**: restauró, validó y cumplió RTO y RPO, y la limpieza quedó confirmada.
- ⚠️ **Advertencia**: funciona, pero el RTO o el RPO superan el objetivo, o la limpieza no se pudo confirmar.
- ❌ **Fallo**: no restauró, falló una validación (por ejemplo, el conteo de items quedó fuera de tolerancia) o no hay puntos de recuperación.

Cada prueba genera su propio reporte (punto usado, RPO/RTO medidos vs. objetivo, validaciones, limpieza), un JSON equivalente, y la corrida lleva un `manifest.json` con el SHA-256 de todo. Ejemplos completos y generados por la demo en [`examples/evidencias-ejemplo/`](examples/evidencias-ejemplo/) (incluye el [acta trimestral](examples/evidencias-ejemplo/)).

## 🚀 Inicio rápido

```bash
git clone https://github.com/AndreLau11/aws-restore-tester.git && cd aws-restore-tester
python -m venv .venv && source .venv/bin/activate        # en Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# 1) Prueba todo SIN tocar AWS (moto): corre el ciclo completo y genera evidencia de ejemplo
python examples/demo_moto.py

# 2) Con tu cuenta: copia y ajusta la configuración (config.yaml está ignorado por git)
cp config.example.yaml config.yaml
aws-restore-tester run --config config.yaml              # SIMULACRO: plan + costo estimado, no crea nada
aws-restore-tester run --config config.yaml --apply      # restaura, valida, mide y limpia de verdad

# 3) Mantenimiento y auditoría
aws-restore-tester sweep --config config.yaml            # lista huérfanos con TTL vencido (--apply para borrarlos)
aws-restore-tester verify-manifest evidencias/<corrida>  # comprueba la integridad de la evidencia
aws-restore-tester acta --config config.yaml --quarter 2026-Q4 --write   # acta trimestral
```

Recomendación: empieza con **una** tabla DynamoDB chica en un entorno de pruebas, revisa el reporte y luego suma recursos.

## ⚙️ Configuración

[`config.example.yaml`](config.example.yaml) (todo ficticio). Lo esencial:

| Clave | Qué es |
|---|---|
| `accounts[].account_id`, `region`, `profile` | Cuenta a probar; `profile` opcional. |
| `accounts[].role_arn` + `external_id` | **Multi-cuenta**: rol a asumir en la cuenta destino (solo lectura + restauración acotada por etiqueta, ver `deploy/`). |
| `accounts[].network` | Subred, security group, `db_subnet_group` y `cache_subnet_group` **de pruebas**. Sin esto, EC2/RDS/ElastiCache no se restauran (nunca cae en la VPC por defecto). |
| `accounts[].backup_restore_role_arn` | Rol que usa AWS Backup para restaurar (solo si usas esa fuente). |
| `objectives.rto_minutes` / `rpo_hours` | Objetivos por cuenta; cada recurso puede traer los suyos. |
| `resources[]` | Lista explícita: `type` (`ec2`, `rds`, `dynamodb`, `elasticache`), `id`, `source` (`auto`/`backup`/`native`). **Nunca prueba "todo" por omisión.** |
| `count_tolerance_pct`, `count_method` | DynamoDB: diferencia tolerada de items vs. origen; `describe` (aprox.) o `scan` (exacto). |
| `validation_callback` | RDS: `modulo:funcion` → `f(endpoint, port)` devuelve `True` o el motivo del fallo (tu consulta de prueba). |
| `ttl_hours` | Vida máxima de una copia de prueba; el barrido (`sweep`) borra las vencidas. |

Códigos de salida de `run`: `0` todo bien (o solo plan) · `1` algún fallo · `2` solo advertencias · `3` configuración inválida.

## 🛡️ Salvaguardas

| # | Salvaguarda | Cómo se garantiza |
|---|---|---|
| 1 | **Simulacro por defecto** | Sin `--apply`, `GuardedClient` lanza `WriteBlocked` ante cualquier escritura. Un test lo comprueba para cada operación permitida. |
| 2 | **Lista cerrada de escrituras** | Solo 14 operaciones (restaurar, etiquetar y borrar recursos de prueba, más `backup:StartRestoreJob`). Todo lo demás se rechaza, incluso con `--apply`. |
| 3 | **Solo borra lo propio** | Antes de borrar lee las etiquetas: exige `restore-test=true` **y** `restore-test-run=<run-id de esta ejecución>`. Si no coincide, no borra y lo reporta. |
| 4 | **Limpieza siempre** | `try/finally`: se limpia aunque falle la restauración, la espera o la validación; luego se **confirma** que el recurso ya no existe. |
| 5 | **Barrido acotado** | Solo `rtest-` + `restore-test=true` + run-id + TTL **vencido y legible**. Sin TTL o vigente, no se toca. |
| 6 | **Aislamiento** | Sin IP pública, IMDSv2 obligatorio, red de pruebas obligatoria en la configuración. |
| 7 | **Sin "todo"** | Una cuenta sin `resources` es inválida (código 3). |
| 8 | **Evidencia íntegra** | `manifest.json` con SHA-256; `verify-manifest` detecta cambios, faltantes y archivos extra. |
| 9 | **Pruebas sin red** | `pytest --disable-socket`, credenciales falsas y perfiles reales eliminados del entorno. |

## 🔑 Permisos IAM mínimos

[`deploy/iam-policy.json`](deploy/iam-policy.json) y [`deploy/cloudformation.yaml`](deploy/cloudformation.yaml) (rol del probador, rol de AWS Backup y red aislada opcional). Resumen de la idea:

```json
{
  "Sid": "Ec2BorrarSoloLoEtiquetadoComoPrueba",
  "Effect": "Allow",
  "Action": ["ec2:TerminateInstances", "ec2:DeleteVolume"],
  "Resource": ["arn:aws:ec2:*:123456789012:instance/*", "arn:aws:ec2:*:123456789012:volume/*"],
  "Condition": { "StringEquals": { "aws:ResourceTag/restore-test": "true" } }
},
{
  "Sid": "NegarBorrarOTerminarLoQueNoEsDePrueba",
  "Effect": "Deny",
  "Action": ["ec2:TerminateInstances", "ec2:DeleteVolume", "rds:DeleteDBInstance", "dynamodb:DeleteTable", "elasticache:DeleteReplicationGroup"],
  "Resource": "*",
  "Condition": { "StringNotEquals": { "aws:ResourceTag/restore-test": "true" } }
}
```

- Lecturas (`Describe*`, `List*`) en `*`; crear con `aws:RequestTag/restore-test=true`; RDS, DynamoDB y ElastiCache además limitados a nombres `rtest-*`.
- `iam:PassRole` solo hacia `backup.amazonaws.com` y solo el rol de restauración.
- Un `Deny` explícito impide borrar cualquier recurso sin la etiqueta, **aunque otra policy lo permita**.
- Multi-cuenta: el rol de cada cuenta confía en tu cuenta central con `ExternalId`.
- Si tus backups están cifrados con una CMK, el rol de restauración y el probador necesitan acceso a esa clave (no se concede aquí).

## 💲 Costos

La herramienta imprime una **estimación antes de crear nada** (tarifas de lista aproximadas, ajustables en `pricing`). Referencia con copias mínimas y 1 h de vida:

| Recurso | Qué se paga | Orden de magnitud |
|---|---|---|
| EC2 | instancia pequeña + volúmenes de la AMI | centavos por prueba |
| RDS | instancia `db.t3.micro` por hora + almacenamiento | decenas de centavos por prueba |
| DynamoDB | restauración por GB + almacenamiento de la tabla de prueba | depende del tamaño de la tabla (≈ 0,15 USD/GB) |
| ElastiCache | nodo pequeño por hora | centavos por prueba |

Lo que **más** suele costar es olvidar la limpieza: por eso es obligatoria, confirmada y con barrido por TTL. Las cifras son orientativas; verifica los precios de tu región.

## ❓ FAQ

<details><summary><b>¿Toca mis recursos de producción?</b></summary>
No los modifica ni los borra: solo los lee (para descubrir puntos y, en DynamoDB, contar items). Lo único que se borra son copias de prueba con la etiqueta de la corrida. Además la policy IAM tiene un `Deny` para borrar lo que no lleva la etiqueta.
</details>

<details><summary><b>¿Qué pasa si la prueba falla a la mitad (o se corta el proceso)?</b></summary>
Si el proceso sigue vivo, el `finally` limpia. Si lo matan, queda una copia con TTL: <code>sweep --apply</code> la borra cuando vence. Programa el barrido (por ejemplo, cada noche).
</details>

<details><summary><b>¿Por qué un recurso salió ⚠️ aunque restauró bien?</b></summary>
Porque el RTO o el RPO superaron tu objetivo, o la limpieza no se confirmó. La nota del reporte dice cuál. Un backup que restaura pero no cumple tu objetivo es un hallazgo, no un éxito.
</details>

<details><summary><b>¿Aurora, S3, EFS, volúmenes EBS sueltos…?</b></summary>
Hoy: EC2 (desde AMI o AWS Backup), RDS instancia, DynamoDB y ElastiCache Redis (grupo de replicación). Los demás son extensiones naturales: un archivo nuevo en <code>aws_restore_tester/restorers/</code> que implemente <code>Restorer</code>.
</details>

<details><summary><b>¿Cuándo uso AWS Backup restore testing en vez de esto?</b></summary>
Mira la comparación en <a href="docs/restore-testing-nativo.md">docs/restore-testing-nativo.md</a>. Resumen: lo nativo para programar sin infraestructura; esta herramienta para veredicto contra RTO/RPO por recurso, copias fuera de AWS Backup y evidencia sellada.
</details>

<details><summary><b>¿Cómo lo programo?</b></summary>
Un workflow programado de CI (GitHub Actions con OIDC), un cron o EventBridge + CodeBuild que ejecuten <code>run --apply</code> cada trimestre y <code>sweep --apply</code> a diario. La herramienta no necesita infraestructura propia.
</details>

<details><summary><b>¿Y el estado EC2 "status checks ok"? ¿Prueba que la aplicación funciona?</b></summary>
No: prueba que el sistema arrancó desde ese punto. La validación a nivel de aplicación en EC2 (un puerto, una página) requiere acceso a la red de pruebas; hoy está en RDS vía <code>validation_callback</code>. Está documentado como límite.
</details>

<details><summary><b>¿Dónde guardo la evidencia?</b></summary>
En <code>output_dir</code> (por omisión <code>evidencias/</code>, ignorada por git). Súbela a tu repositorio documental o a un bucket con retención; el manifiesto SHA-256 permite demostrar que no cambió.
</details>

## 🧩 Decisiones de diseño

- **Simulacro por defecto y lista cerrada de escrituras.** Una herramienta que crea y borra recursos debe ser incapaz de hacer otra cosa; el cliente envuelto lo impone a nivel de código, no por convención.
- **Etiqueta + run-id, no solo etiqueta.** Un barrido por etiqueta puede borrar la prueba de un colega que corre en paralelo. La limpieza de la corrida exige también el `run-id`; el barrido (que por naturaleza cruza corridas) exige TTL vencido y nombre `rtest-`.
- **Limpieza en `finally` y confirmada.** "Pedí el borrado" no es "ya no existe": se espera a que desaparezca y, si no, se reporta ⚠️.
- **Un fallo no detiene el resto.** Una cuenta con el rol mal configurado no debe esconder el resultado de las demás.
- **Dos fuentes de puntos.** AWS Backup (lo que tu plan ya protege) y copias nativas (lo que quedó fuera). `auto` elige la más reciente entre ambas.
- **Veredicto contra objetivos, no solo "restauró".** El RTO y el RPO son los números que un auditor (y un incidente) preguntan.
- **Sin etiquetar, no se borra.** Si una restauración de AWS Backup termina tarde y queda sin etiqueta, se avisa en vez de adivinar.
- **Validación extensible.** RDS acepta un callback tuyo (importado por ruta `modulo:funcion`); el código de la herramienta no conoce tu esquema.
- **Pruebas 100 % offline.** `moto` para EC2/RDS/DynamoDB y `botocore.stub.Stubber` para AWS Backup y ElastiCache, con `--disable-socket` para que nada pueda salir a la red.
- **Sin licencia.** Decisión del autor: el código es visible pero no se concede licencia de uso.

## 🗂️ Estructura

```
aws_restore_tester/   código (cli, runner, restorers/, guard, evidence, config, context, cost)
deploy/               policy IAM mínima + plantilla CloudFormation (roles y red aislada)
docs/                 restore testing nativo vs. esta herramienta
examples/             demo con moto + evidencia generada (datos ficticios)
tests/                pruebas offline (incluye higiene: sin cuentas/IPs/claves reales)
config.example.yaml   configuración de ejemplo
```
