# AWS Backup restore testing (nativo) vs. aws-restore-tester

AWS Backup ofrece **restore testing**: planes que restauran puntos de recuperacion de forma programada, validan (con una
Lambda tuya, opcional) y limpian solos. Es la opcion nativa y, cuando cubre tu caso, la mejor: sin codigo que mantener.
Esta herramienta no la reemplaza: cubre los huecos. Elige asi.

| Necesidad | AWS Backup restore testing | aws-restore-tester |
|---|---|---|
| Solo recursos protegidos por AWS Backup | Si | Si, y ademas snapshots/AMIs/backups nativos que **no** estan en AWS Backup |
| Programacion sin infraestructura propia | Si (planes y ventanas nativos) | No: lo corres tu (cron, GitHub Actions, EventBridge + CodeBuild) |
| Validacion propia (consulta SQL, conteo de items) | Via Lambda de validacion que escribes tu | Incluida: conteo DynamoDB con tolerancia, `callback` para RDS |
| Objetivos RTO/RPO **por recurso** con veredicto | Mide tiempos de job; el veredicto lo armas tu | Veredicto OK / advertencia / fallo contra objetivos configurables |
| Evidencia para auditoria (A.8.13 / A.5.30) | Reportes de AWS Backup Audit Manager | Reporte MD+JSON por prueba, manifiesto SHA-256 y acta trimestral |
| Simulacro (ver el plan y el costo antes de crear nada) | No | Por defecto (`--apply` para ejecutar) |
| Varias cuentas con un solo informe | Con Organizations | Assume-role por cuenta, un resumen unico |
| Servicios cubiertos | Los que soporta restore testing en tu region | EC2, RDS (instancia), DynamoDB y ElastiCache (Redis) |

## Recomendacion

1. **Si todo lo critico ya esta en AWS Backup y tu region soporta restore testing**: usa el nativo como motor y deja que
   esta herramienta solo genere el acta (`aws-restore-tester acta`) a partir de tus propios JSON, o no la uses.
2. **Si tienes snapshots/AMIs fuera de AWS Backup**, o necesitas un veredicto contra RTO/RPO por recurso, o evidencia
   sellada sin depender de la consola: usa esta herramienta.
3. **Lo mas habitual: ambas.** Restore testing nativo para el dia a dia de lo que esta en AWS Backup; esta herramienta
   para el barrido trimestral con evidencia y para lo que queda fuera del plan.

## Detalles a tener en cuenta (verificalos en tu cuenta)

- Los metadatos de restauracion de AWS Backup varian por tipo de recurso. Esta herramienta parte de los que devuelve
  `GetRecoveryPointRestoreMetadata` y solo sobreescribe red y nombre (por claves conocidas, sin distinguir mayusculas).
  Si un tipo exige otras claves, la restauracion fallara con un mensaje claro y el camino `native` seguira disponible.
- Un restore job de AWS Backup que termina **despues** del tiempo de espera deja un recurso sin etiquetar. La herramienta
  lo avisa en el reporte y **no** lo borra (sin etiqueta no se toca): revisalo a mano.
- Restore testing nativo etiqueta lo que crea (`awsbackup-restore-test`); si lo combinas con esta herramienta, no mezcles
  sus etiquetas con `restore-test`.
