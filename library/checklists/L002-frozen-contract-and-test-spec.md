---
id: L002
kind: checklist
stack:
  - python
  - json-schema
  - pytest
tags:
  - contracts
  - schema
  - testing
  - validation
source_project: Bond
approved_by: Diego
created: "2026-12-18"
---
# Contratos congelados y tests como especificación

Prácticas validadas en Bond (`AGENTS.md`), Concorde (`fc-1`, `/detect`) y Cauce v3 (`C01`/`C02`):

1. **Congela los contratos al cierre de la ola 0.** Marca explícitamente la versión congelada (por ejemplo `FROZEN` o `schema_version: "1.0"`) y exige una tarea nueva aprobada por el dueño para cualquier cambio.
2. **Rechaza campos desconocidos.** Usa `additionalProperties: false` en todos los objetos de esquema para detectar errores tipográficos al instante en lugar de ignorarlos en silencio.
3. **Orden canónico para caché de prompts.** Serializa payloads de agentes con campos estables primero (`canonical_order`) para que el prefijo compartido entre tareas reutilice caché.
4. **Los tests del tablero son la especificación.** Haz que pasen arreglando la implementación; nunca debilites ni edites tests escritos como contrato para forzar verde.
5. **Verifica invariantes condicionales y entre campos.** Comprueba reglas que un esquema simple no cubre solo (por ejemplo: si `tests.ran` es `true`, `tests.passed` debe ser booleano; si es `false`, debe ser `null`; y `claim.branch` debe coincidir con `task/<task.id>`).
6. **Cero red y cero secretos en pruebas unitarias.** El modo `dry` y las pruebas de contrato corren 100 % offline con fixtures sintéticos y validadores ligeros sin dependencias pesadas innecesarias.
