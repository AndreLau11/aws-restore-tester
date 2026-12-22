# Prueba de restauracion ✅ - ec2 `i-f92b838775eb1ca74`

- **Cuenta:** acme-prod
- **Corrida:** `rt-demo-0001` (2026-12-23T04:42:03Z)
- **Modo:** APLICADO
- **Veredicto:** ✅ **OK**
- **Controles:** ISO/IEC 27001:2022 A.8.13 (copias de seguridad) y A.5.30 (preparacion de las TIC para la continuidad)

## Punto de recuperacion

- Origen: native (candidatos: 1)
- Identificador: `ami-6a1cf203154b05662`
- Creado: 2026-12-22T21:42:02Z
- Tamano: 15.0 GB

## Objetivos medidos

| Medida | Resultado |
|---|---|
| RPO (antiguedad del punto) | 7 h 0 min vs objetivo 24 h 0 min ✅ |
| RTO (restaurar y quedar validado) | 7 min 0 s vs objetivo 15 min 0 s ✅ |
| Costo estimado de la prueba | ~0.0030 USD (estimacion de tarifas de lista) |

## Validaciones

| Validacion | Resultado | Detalle |
|---|---|---|
| estado running | ✅ | running |
| status check de instancia | ✅ | ok |
| status check de sistema | ✅ | ok |
| sin IP publica | ✅ | ninguna |

## Limpieza

- ✅ i-d1e51654cda3b99c5 eliminado y confirmado (etiqueta restore-test-run=rt-demo-0001)
- Recurso de prueba: `i-d1e51654cda3b99c5`

> Auditoria de escrituras: 10 write, 0 blocked.
