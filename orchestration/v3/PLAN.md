> Nota para agentes: el tablero real vive en el orquestador (tasks.seed.yaml). Donde este plan dice `cauce/...`, las rutas reales son `orchestration/core/...`; el `scope` de tu tarea manda. A01 (soporte de Codex y opencode) ya se hizo en el arranque. C02 lo hace Codex como revisión cruzada y C10, C12 y D01 los toma opencode.

# Cauce v3 · Plan compartido: MCP y estado local

Dec 18, 2026 · @Diego

## Objetivo y alcance

Cauce se convierte en un tablero que cualquier agente consulta por MCP: entra con una llamada (`next_task`) y sale con otra (`finish`). La villa de agentes queda como un cliente más de ese MCP, así que no necesita tocar `tasks.yaml` ni Git.

Se hace todo de una vez, para no reestructurar el versionado dos veces. Son siete frentes: contrato de tarea v1, estado local rápido, servidor MCP con su CLI, eventos en vivo, memoria mejorada, grafo persistente de ubicaciones del código (tomado de Exhibit-A) y biblioteca colectiva entre proyectos. Termina cuando Claude Code y Codex CLI completan una tarea real cada uno usando solo el MCP y sin escanear el repo.

Lo trabajan tres agentes en paralelo, Claude (Claude Code), Codex (Codex CLI) y Antigravity, coordinados por el Cauce actual. Diego aprueba el contrato y hace los merges.

## Estado actual del código

La lógica del tablero ya existe (unas 4,500 líneas de Python en `orchestration/scripts/`, con tests). Lo que falta es la interfaz para agentes y un estado que no pase por Git en cada cambio.

| Pieza | Qué hace hoy | Se reutiliza en |
| --- | --- | --- |
| `claim_task.py` | Reclama la siguiente tarea elegible con lock y reintentos | `next_task` |
| `context_pack.py` | Mapa del código sin llamar a un modelo, con presupuesto de 3,500 caracteres | `next_task` |
| `memory.py` | Memoria compartida filtrada por alcance de la tarea | `next_task`, `remember` |
| `router.py`, `agent_caps.py` | Asigna modelo y agente según capacidades | `next_task` |
| `finish_task.py` | Corre tests, hace merge, guarda lecciones | `finish` |
| `task_event.py` | Escala, libera o anota una tarea | `report` |
| `board_status.py` | Resumen del tablero | `board` |
| `boss-dashboard/` (FastAPI) | Supervisión, sin datos en vivo | Eventos por SSE |
| `headless.py`, `poller.py` | Lanzan agentes de forma autónoma | Se mudan a la villa después |

Huecos:

- No hay servidor MCP ni salida `--json`; los agentes aprenden el protocolo leyendo `AGENTS.md` y `HOW_CAUCE_WORKS.md`.
- Cada cambio de estado llama a `push_tasks_with_retry`, o sea un commit y un push.
- Los eventos solo se ven al terminar la tarea, no mientras corre.

## Arquitectura objetivo

Todos los agentes usan la misma puerta; Cauce no distingue si quien llama es una persona con Claude Code o un agente de la villa.

*Diagram: Cualquier agente entra por el MCP; Git queda fuera del camino rápido (arquitectura · 3 clientes, 2 interfaces, núcleo y estado)*

El claim es lo único que sigue pasando por Git, para que dos máquinas no tomen la misma tarea. Lecturas, avances y eventos se quedan en local y se sincronizan al cerrar.

## Reglas de trabajo entre agentes

No hace falta otro orquestador: el Cauce actual coordina la obra. El lock del claim evita que dos agentes tomen la misma tarea, cada uno trabaja en su propio worktree y el `scope` separa los archivos. La condición es que las tareas de una misma ola no compartan alcance.

- **Claude (Claude Code):** soporte de Codex y opencode, contrato, estado local, núcleo, MCP y las herramientas MCP del grafo y la biblioteca.
- **Codex (Codex CLI):** eventos, CLI `--json`, extracción y persistencia del grafo, mejoras de memoria y tests.
- **Antigravity:** línea base, biblioteca (formato, contenido inicial e ingesta), dashboard en vivo y medición.
- **opencode (modelos locales):** revisiones, documentación y retrabajo chico desde la ola 1; además es el motor de los resúmenes de G04, que corren en local sin gastar tokens.
- **Diego:** congela el contrato, aprueba cada merge y hace la prueba final.

Reglas:

1. **Usar Cauce para construir Cauce.** Cada tarea de este plan se da de alta con `add_task.py`, con su `scope`. Nadie edita fuera del alcance de su tarea.
2. **El contrato se congela al cerrar la ola 0.** Cambiarlo requiere una tarea nueva aprobada por Diego, nunca un ajuste de pasada.
3. **Archivos compartidos con dueño:** `requirements.txt`, `agents.yaml`, `AGENTS.md` y `scripts/common.py` los toca solo la tarea que los tiene en su `scope`. Los demás piden el cambio en su handoff.
4. **Revisión cruzada:** lo de Claude lo revisa Codex y lo de Codex o Antigravity lo revisa Claude, antes del merge de Diego.
5. **Compatibilidad:** `work.sh`, `finish.sh` y `autopilot.sh` siguen funcionando durante toda la migración.
6. **Cada tarea cierra con su handoff** (`.cauce-handoff.md`) y, si aplica, una sección `## Lessons` para la memoria.

## Fases y tareas

Son 24 tareas en seis olas. Dentro de una ola los tres agentes trabajan en paralelo con alcances separados; cada ola arranca cuando sus dependencias cerraron. Las rutas son relativas a `orchestration/`, salvo `libs/` y el repo de la biblioteca, y se ajustan al darlas de alta.

*Diagram: Tres agentes en paralelo; cada ola espera a la anterior (olas por agente · 6 olas, 24 tareas)*

Codex no puede tomar tareas hasta que cierre A01, por eso su primera ola es la 1.

| ID | Ola | Tarea | Agente | Scope | Depende de |
| --- | --- | --- | --- | --- | --- |
| A01 | 0 | Soporte de Codex y opencode (`opencode run -m` con modelos de Ollama): perfiles en `agents.yaml` y comando en `agent_cmd.py` y `work.sh` | Claude | `agents.yaml`, `scripts/agent_cmd.py`, `scripts/work.sh` | — |
| C00 | 0 | Medir la línea base: tokens, llamadas y latencia al tomar y cerrar una tarea hoy | Antigravity | `bench/` | — |
| C01 | 0 | JSON schema del contrato v1, con campos de grafo y biblioteca | Claude | `cauce/contract/` | — |
| C02 | 0 | Revisar y congelar el contrato v1 | Diego | — | C01 |
| C03 | 1 | Estado local en SQLite con sincronización a `tasks.yaml`; el claim sigue con lock en Git | Claude | `cauce/store/` | C02 |
| C05 | 1 | Bitácora de eventos JSONL por tarea: emitir y leer desde un cursor | Codex | `cauce/events/` | C02 |
| G01 | 1 | Extraer `graph/` de Exhibit-A como paquete: `build`, `js_graph`, `slicer` y la parte genérica de `reach` | Codex | `libs/cauce-graph/` | C02 |
| B01 | 1 | Formato de la biblioteca y repo `cauce-library` con los primeros recursos de proyectos pasados | Antigravity | repo `cauce-library` | C02 |
| C04 | 2 | `build_task_payload()` que une claim, memoria, router y `context_pack` | Claude | `cauce/core/` | C03 |
| G02 | 2 | Índice persistente del grafo en el store, incremental por hash de archivo | Codex | `cauce/graph_index/` | G01, C03 |
| C09 | 2 | Emisores de eventos: hook `PostToolUse` de Claude Code y lector de `stream-json` | Codex | `integrations/` | C05 |
| C08 | 2 | Eventos en vivo por SSE en el dashboard | Antigravity | `boss-dashboard/` | C05 |
| C06 | 3 | Servidor MCP con FastMCP: `next_task`, `report`, `finish`, `board`, `remember`, `events` | Claude | `cauce/mcp/` | C04, C05 |
| C07 | 3 | CLI `cauce next`, `finish` y `board` con `--json` | Codex | `cauce/cli/` | C04 |
| M01 | 3 | Memoria en el store: deduplicar, caducar si el archivo ya no existe, contar usos | Codex | `cauce/memory/` | C03 |
| B02 | 3 | `cauce retro`: proponer recursos a la biblioteca desde handoffs y lecciones, con aprobación de Diego | Antigravity | `cauce/library/ingest/` | B01, C03 |
| G03 | 4 | Herramientas MCP `locate`, `impact` y `slice`; el slice entra solo en `next_task` | Claude | `cauce/mcp/graph/`, `cauce/core/` | C06, G02 |
| B03 | 4 | Entrega de la biblioteca por stack en el payload y herramienta MCP `library` | Claude | `cauce/library/deliver/`, `cauce/mcp/library/` | C06, B01 |
| G04 | 4 | Resúmenes de una línea por módulo con un modelo local vía opencode, invalidados por hash | Codex | `cauce/graph_index/summaries/` | G02 |
| G05 | 4 | Conflictos por radio de impacto y selección de tests por grafo | Codex | `cauce/conflicts/`, `scripts/finish_task.py` | G02, C04 |
| C10 | 5 | Skill y sección de `AGENTS.md` con el protocolo en 25 líneas o menos | Claude | `AGENTS.md`, `skills/` | G03, B03 |
| C11 | 5 | Tests de contrato, MCP, grafo y biblioteca con un cliente MCP de prueba | Codex | `tests/` | G03, C07 |
| C12 | 5 | Repetir la medición de C00 y comparar | Antigravity | `bench/` | C11 |
| C13 | 5 | Prueba real: Claude Code y Codex CLI cierran una tarea cada uno solo por MCP | Diego | — | C10, C11 |

## Contrato de tarea v1 (borrador)

Es el punto de partida para C01. Los campos estables van primero y los específicos de la tarea al final, para que el inicio del prompt se repita entre tareas y aproveche el caché de Claude.

Lo que devuelve `next_task`:

```json
{
  "schema_version": "1.0",
  "rules": "protocolo corto y convenciones del proyecto",
  "project_memory": ["lecciones que aplican a todo el proyecto"],
  "library": [{"id": "L012", "kind": "checklist", "title": "...", "body": "..."}],
  "task": {
    "id": "T014",
    "title": "...",
    "description": "...",
    "scope": ["src/api/"],
    "depends_on": ["T009"],
    "test_paths": ["tests/test_api.py"],
    "suggested_model": "sonnet",
    "permissions": {"write": ["src/api/"], "network": false},
    "budget": {"max_tokens": 200000, "max_minutes": 45}
  },
  "context": {
    "task_memory": ["lecciones filtradas por scope"],
    "deps_handoffs": [{"task": "T009", "summary": "..."}],
    "graph": {
      "index_commit": "abc123",
      "slice": "código de las funciones en el camino de la tarea",
      "impact": ["src/api/routes.py:register", "tests/test_api.py"],
      "modules": [{"path": "src/api/", "summary": "una línea"}]
    }
  },
  "claim": {"owner": "diego", "agent": "claude", "branch": "task/T014", "worktree": "...", "claimed_at": "..."}
}
```

Lo que recibe `finish`:

```json
{
  "schema_version": "1.0",
  "task_id": "T014",
  "status": "done | failed | blocked | needs_split",
  "summary": "qué se hizo, en pocas líneas",
  "files_changed": ["src/api/health.py"],
  "tests": {"ran": true, "passed": true},
  "lessons": ["..."],
  "subtasks_proposed": [{"title": "...", "scope": ["..."]}],
  "usage": {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0, "duration_s": 0, "estimated": false}
}
```

`needs_split` cumple la regla de un solo orquestador: si una tarea debe partirse, el agente propone subtareas y Cauce decide. `usage.estimated` marca los agentes que no reportan tokens.

## Criterios de terminado y medición

Esta parte está terminada cuando se cumplen todos los puntos. Las metas numéricas son iniciales y se ajustan con la línea base de C00.

- [ ] Todo es persistente: estado, memoria, eventos, índice del grafo y resúmenes sobreviven a reiniciar la máquina; nada vive solo en memoria del proceso.
- [ ] Un agente coordina una tarea con 2 llamadas MCP (`next_task` y `finish`); `report`, `events`, `locate`, `impact` y `library` son opcionales.
- [ ] Un agente empieza a escribir código sin escanear el repo: todo lo que necesita viene en el slice o en una consulta al grafo.
- [ ] Tras cambiar un archivo, el índice del grafo se actualiza en menos de 1 segundo, reparseando solo ese archivo.
- [ ] `next_task` responde en menos de 300 ms sin red, salvo el lock del claim.
- [ ] La coordinación consume menos del 15% de los tokens de la tarea, y el payload cabe en unos 8,000 caracteres.
- [ ] Los eventos de un agente aparecen en el dashboard en menos de 2 segundos.
- [ ] Claude Code, Codex CLI y opencode cierran una tarea real cada uno usando solo el MCP (C13).
- [ ] Los tests nuevos y los existentes pasan, y los scripts actuales siguen funcionando.
- [ ] El informe de C12 compara tokens, llamadas y latencia contra C00.

## Fuera de alcance y riesgos

Fuera de alcance: ejecutar agentes (eso es de la villa; `headless.py` y `poller.py` se mudan después), selección dinámica de modelo, modo nocturno, Digger, pipx, lenguajes del grafo distintos de Python y JS, y migrar Exhibit-A para que use el paquete del grafo.

| Riesgo | Mitigación |
| --- | --- |
| Dos máquinas reclaman la misma tarea si el estado es solo local | El claim sigue pasando por el lock de Git; lo local sirve para lecturas, avances y eventos |
| SQLite y `tasks.yaml` se desincronizan | Git sigue siendo la fuente de verdad compartida; SQLite se reconstruye desde `tasks.yaml` al arrancar |
| El grafo queda desactualizado y manda al agente a un lugar viejo | Cada entrada guarda el hash del archivo; `finish` reindexa lo que cambió y el payload dice de qué commit es el índice |
| La biblioteca se llena de ruido | Solo entra lo que aprueba Diego tras una retro; cada recurso lleva stack y tipo, y se entrega con presupuesto |
| Tres agentes cerrando a la vez saturan los merges a `main` | Olas con alcances separados y `finish` en serie; un conflicto deja la tarea reclamada, no rompe `main` |
| Los modelos locales de opencode fallan en tareas complejas | opencode toma tareas ligeras y resúmenes; el router escala de nivel tras un intento fallido |
| Codex, Claude Code y opencode implementan MCP distinto | C11 prueba con un cliente MCP genérico; la CLI `--json` queda de respaldo |
| Algunos agentes no reportan tokens | `usage.estimated` y aproximaciones por tiempo y tamaño del prompt |
| Un agente cambia el contrato por su lado | Contrato congelado en C02; cualquier cambio es una tarea aprobada por Diego |
