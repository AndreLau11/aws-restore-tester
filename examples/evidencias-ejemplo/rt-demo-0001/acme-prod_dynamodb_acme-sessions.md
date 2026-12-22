# Prueba de restauracion ❌ - dynamodb `acme-sessions`

- **Cuenta:** acme-prod
- **Corrida:** `rt-demo-0001` (2026-12-23T05:11:38Z)
- **Modo:** APLICADO
- **Veredicto:** ❌ **FAIL**
- **Controles:** ISO/IEC 27001:2022 A.8.13 (copias de seguridad) y A.5.30 (preparacion de las TIC para la continuidad)

## Punto de recuperacion

- Origen: native (candidatos: 1)
- Identificador: `arn:aws:dynamodb:us-east-1:123456789012:table/acme-sessions/backup/01797975723216-f6fb83b8`
- Creado: 2026-12-22T21:42:03Z
- Tamano: n/d GB

## Objetivos medidos

| Medida | Resultado |
|---|---|
| RPO (antiguedad del punto) | 7 h 29 min vs objetivo 24 h 0 min ✅ |
| RTO (restaurar y quedar validado) | 1 min 35 s vs objetivo 30 min 0 s ✅ |
| Costo estimado de la prueba | ~1.2014 USD (estimacion de tarifas de lista) |

## Validaciones

| Validacion | Resultado | Detalle |
|---|---|---|
| tabla ACTIVE | ✅ | ACTIVE |
| conteo de items vs origen | ❌ | origen=90 restaurada=40 diferencia=55.56% (tolerancia 5.0%, metodo describe) |

## Limpieza

- ✅ rtest-acme-sessions-0001 eliminado y confirmado (etiqueta restore-test-run=rt-demo-0001)
- Recurso de prueba: `rtest-acme-sessions-0001`

> Auditoria de escrituras: 10 write, 0 blocked.
