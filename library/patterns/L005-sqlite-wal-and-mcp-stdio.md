---
id: L005
kind: pattern
stack:
  - python
  - sqlite
  - mcp
  - git
tags:
  - architecture
  - persistence
  - mcp
  - plugins
source_project: Cauce
approved_by: Diego
created: "2026-12-18"
---
# Estado local SQLite WAL, servidor MCP por stdio y registro por archivo

Patrones consolidados en la memoria del tablero de Cauce v3 (`C03`, `C04`, `C05`, `C06`, `G03`, `G04`, `M01`):

## Persistencia local vs fuente de verdad en Git
- Usa SQLite en modo WAL como espejo local rápido en el checkout principal (`orchestration/state/<repo>.db`, sobreescribible con `CAUCE_STATE_DB`) y reconstruye desde `tasks.yaml` al arrancar.
- Toda mutación del tablero compartido pasa por el lock de Git (o subprocesos desde el checkout principal); escribe directo solo en tablas locales.
- Los cambios de esquema van siempre como migraciones nuevas al final de `migrations.py`; nunca edites una migración ya publicada.
- Llama `ensure_fresh()` antes de leer cambios externos en el store y usa `Store.open(tmp_db, tasks_file=...)` en tests.

## Servidor MCP sobre stdio
- **Nada puede escribir en `stdout`:** el protocolo MCP usa `stdout` para tramas JSON-RPC; captura la salida de subprocesos y envía cualquier diagnóstico a `stderr`.
- Registra herramientas y secciones de payload mediante módulos autodescubiertos (`@tool(...)`, `@register(...)`), de modo que agentes en paralelo agreguen funcionalidades sin editar el servidor ni `builder.py`.
- Incluye cualquier estado externo en `cache_key` (por ejemplo `graph.version`/`graph.revision` o hash de `graph_files`) para invalidar payloads o resúmenes en caché al reindexar.
- En pruebas, inyecta un `Backend(store=..., runner=fake)` y apunta directorios de eventos a `tmp_path` para probar herramientas sin Git ni cliente MCP real.
