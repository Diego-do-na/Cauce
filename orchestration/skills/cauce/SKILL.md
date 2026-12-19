---
name: cauce
description: Usa el servidor MCP de Cauce v3 para tomar, reanudar y cerrar una tarea del tablero desde Claude Code.
---
## Protocolo MCP de Cauce v3

Si otro orquestador ya gestiona la asignación y el cierre, sigue sus instrucciones y omite ambas llamadas.
Con MCP bastan dos llamadas para coordinar una tarea. No ejecutes los scripts del tablero ni edites `tasks.yaml`.

1. Llama a `next_task(agent="claude")` con tu agente real para tomar o reanudar una tarea.
   Si `task` es `null`, comunica `reason` y detente.
2. Lee `rules`, `project_memory`, `library`, `task`, `context.task_memory` y `context.deps_handoffs`.
   Usa `context.graph.slice` y `context.graph.impact` si vienen. Evita escanear el repositorio.
   Si falta contexto, consulta solo lo necesario con estas herramientas opcionales.
   - `locate(query="nombre")` devuelve símbolos, rutas y líneas.
   - `impact(targets=["src/api.py"])` identifica qué funciones llaman al código indicado por ruta o ID de nodo.
   - `library(task_id=task.id)` busca recursos afines. Puedes filtrar por `stack`, `kind` y `tags`.
3. Trabaja en `claim.worktree` sobre `claim.branch`, solo dentro de `task.scope`. Respeta permisos y presupuesto.
   Ejecuta `task.test_paths`, haz commits locales y deja `.cauce-handoff.md` con `## Lessons` sin incluirlo en Git. No hagas push.
4. Llama a `finish(result=...)` con un objeto que incluya `schema_version` ("1.0"), `task_id` (task.id), `status`, `summary`,
   `files_changed`, `tests` ({ran, passed}, con passed=null si no corriste pruebas), `lessons`, `subtasks_proposed` y
   `usage` ({input_tokens, output_tokens, estimated}). Usa listas vacías cuando corresponda.
   Elige `done` para integrar, `failed` para escalar, `blocked` para liberar o `needs_split` para proponer al menos una subtarea con `title` y `scope`.
   Comprueba `ok`. Si es falso, revisa `errors` u `output` y corrige el problema antes de reintentar.
