# Contrato de tarea v1 (`schema_version: "1.0"`)

Lo que un agente recibe de `next_task` y lo que manda a `finish`. Fuente de
verdad: `next_task.schema.json` y `finish.schema.json` (JSON Schema draft
2020-12). Plan y motivación: `orchestration/v3/PLAN.md`, sección *Contrato*.

## Reglas

- **Estable primero.** El payload de `next_task` va en este orden:
  `schema_version, rules, project_memory, library, task, context, claim`.
  Lo que se repite entre tareas va arriba para aprovechar el caché del prompt.
  Serializa con `canonical_order(payload, "next_task")`.
- **Estricto.** `additionalProperties: false` en todos los objetos: un campo de
  más o mal escrito es error. El contrato está congelado en [FROZEN](FROZEN).
  Todo cambio requiere una tarea nueva aprobada por Diego. Agregar campos
  requiere una nueva versión.
- `schema_version` es el string `"1.0"`, no un número.

## `next_task`

| Campo | Obligatorio | Notas |
| --- | --- | --- |
| `rules` | sí | Protocolo corto + convenciones. |
| `project_memory` | sí | `[string]`, puede ir vacío. |
| `library` | sí | `[{id, kind, title, body, stack?}]`. |
| `task` | sí | `id, title, description, scope (≥1), depends_on, test_paths`; opcionales `suggested_model` (string o null), `permissions {write, network}`, `budget {max_tokens, max_minutes}`. |
| `context` | sí | `task_memory`, `deps_handoffs [{task, summary}]`; `graph` opcional o `null` hasta que exista el índice. Si viene: `{index_commit, slice, impact, modules [{path, summary}]}`. |
| `claim` | sí | `owner`, `agent` (o `null`), `branch` (`task/<id>`), `worktree`, `claimed_at` (RFC 3339). |

El productor debe usar el mismo identificador en `task.id` y `claim.branch`.
El esquema comprueba el formato de la rama. La comparación con la tarea y
la verificación de que las escrituras respetan el alcance corresponden a Cauce.
`test_paths` indica qué ejecutar y por sí solo no autoriza escribir en esas rutas.

Si se incluye `budget`, cada límite se puede omitir o enviar como `null` cuando
no se especifica. `max_tokens` es un entero positivo y `max_minutes` admite
fracciones y cero.

## `finish`

Todos los campos son obligatorios (listas vacías valen):
`schema_version, task_id, status, summary, files_changed, tests {ran, passed, command?}, lessons, subtasks_proposed [{title, scope, description?}], usage`.

- `status`: `done | failed | blocked | needs_split`.
- `needs_split` exige al menos una subtarea; Cauce decide si las crea.
- Si `tests.ran` es `true`, `tests.passed` debe ser `true` o `false`. Si es `false`,
  `tests.passed` debe ser `null`.
- `usage`: `input_tokens, output_tokens, estimated` obligatorios; `cost_usd`,
  `duration_s` opcionales. `estimated: true` cuando el agente no reporta tokens.

## Validar (Python puro, sin dependencias)

```python
from core.contract import validate_next_task, validate_finish, assert_valid
errors = validate_finish(result)     # [] si es válido; si no, "/ruta: problema"
assert_valid(payload, "next_task")   # lanza ContractError con todos los errores
```

(`core` se importa con `orchestration/` en `sys.path`.) El validador implementa
solo las palabras clave que usan estos esquemas y lanza `UnsupportedKeyword` si
un esquema usa otra, para que nunca se ignore una regla en silencio.

Ejemplos: `examples/<next_task|finish>/<valid|invalid>/*.json`; el nombre de
cada inválido dice por qué falla, y `tests/test_contract.py` lo comprueba.
