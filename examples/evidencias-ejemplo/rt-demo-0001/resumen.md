# Resumen de pruebas de restauracion - `rt-demo-0001`

**Modo:** APLICADO

✅ 2 · ⚠️ 1 · ❌ 1 · 🔵 0 (plan)

| Cuenta | Tipo | Recurso | Punto (RPO) | RTO | Limpieza | Veredicto |
|---|---|---|---|---|---|---|
| acme-prod | ec2 | `i-f92b838775eb1ca74` | 7 h 0 min | 7 min 0 s | ✅ | ✅ |
| acme-prod | rds | `acme-orders-db` | 7 h 7 min | 21 min 0 s | ✅ | ⚠️ |
| acme-prod | dynamodb | `acme-orders` | 7 h 28 min | 1 min 35 s | ✅ | ✅ |
| acme-prod | dynamodb | `acme-sessions` | 7 h 29 min | 1 min 35 s | ✅ | ❌ |

Costo estimado total: ~2.4141 USD.

> Auditoria de escrituras: 10 write, 0 blocked.
