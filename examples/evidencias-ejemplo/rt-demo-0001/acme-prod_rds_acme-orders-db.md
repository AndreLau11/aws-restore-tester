# Prueba de restauracion ⚠️ - rds `acme-orders-db`

- **Cuenta:** acme-prod
- **Corrida:** `rt-demo-0001` (2026-12-23T04:49:03Z)
- **Modo:** APLICADO
- **Veredicto:** ⚠️ **WARN**
- **Controles:** ISO/IEC 27001:2022 A.8.13 (copias de seguridad) y A.5.30 (preparacion de las TIC para la continuidad)

## Punto de recuperacion

- Origen: native (candidatos: 2)
- Identificador: `acme-orders-db-diario`
- Creado: 2026-12-22T21:42:02Z
- Tamano: 50.0 GB

## Objetivos medidos

| Medida | Resultado |
|---|---|
| RPO (antiguedad del punto) | 7 h 7 min vs objetivo 24 h 0 min ✅ |
| RTO (restaurar y quedar validado) | 21 min 0 s vs objetivo 20 min 0 s ⚠️ |
| Costo estimado de la prueba | ~0.0083 USD (estimacion de tarifas de lista) |

## Validaciones

| Validacion | Resultado | Detalle |
|---|---|---|
| instancia available | ✅ | available |
| sin acceso publico | ✅ | false |

## Limpieza

- ✅ rtest-acme-orders-db-0001 eliminado y confirmado (etiqueta restore-test-run=rt-demo-0001)
- Recurso de prueba: `rtest-acme-orders-db-0001`

## Notas

- RTO por encima del objetivo

> Auditoria de escrituras: 10 write, 0 blocked.
