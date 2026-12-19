# Biblioteca colectiva de Cauce (`library/`)

Recursos reutilizables entre proyectos — checklists, patrones, plantillas y postmortems — curados a partir de lecciones reales de proyectos anteriores (`Cauce`, `Exhibit-A`, `Concorde`, `Bond`, etc.) y entregados a los agentes vía `next_task` y la herramienta MCP `library`.

## Estructura

```text
library/
  README.md          # Este documento (formato y convenciones)
  index.yaml         # Índice generado automáticamente (NO editar a mano)
  validate.py        # Validador de formato y generador de index.yaml
  checklists/        # kind: checklist
  patterns/          # kind: pattern
  templates/         # kind: template
  postmortems/       # kind: postmortem
  _proposed/         # Borradores generados por `cauce retro` (ignorados por index.yaml)
```

Convenciones de descubrimiento:
- Todo archivo `.md` bajo `library/` se trata como recurso aprobado, **excepto** `README.md` y cualquier archivo o carpeta cuyo nombre comience con `_` o `.` (como `_proposed/`).
- Se recomienda agrupar por subcarpeta según `kind` (`checklists/`, `patterns/`, `templates/`, `postmortems/`) con nombre `<ID>-<slug>.md` (por ejemplo `L001-cauce-team-workflow.md`), aunque el validador acepta cualquier ruta `.md` aprobada bajo `library/`.

## Formato de un recurso

Cada recurso es un archivo Markdown UTF-8 que comienza en la línea 1 con front matter YAML delimitado por `---`:

```markdown
---
id: L010
kind: pattern
stack:
  - python
  - fastapi
tags:
  - api
  - testing
source_project: MiProyecto
approved_by: Diego
created: "2026-12-18"
---
# Título conciso del recurso

Cuerpo en Markdown: breve, accionable y listo para inyectarse en el payload
de `next_task` sin desperdiciar presupuesto de contexto.
```

### Campos del front matter

| Campo | Obligatorio | Tipo / Regla |
| --- | --- | --- |
| `id` | sí | String único con formato `^L[0-9]{3,}$` (ej. `L001`, `L012`). |
| `kind` | sí | Uno de: `checklist`, `pattern`, `template`, `postmortem`. |
| `stack` | sí | Lista no vacía de slugs en minúsculas sin duplicados (`^[a-z0-9][a-z0-9._+-]*$`, ej. `python`, `fastapi`, `rust`, `git`). |
| `tags` | sí | Lista no vacía de slugs en minúsculas sin duplicados (`^[a-z0-9][a-z0-9._-]*$`). |
| `source_project` | sí | String no vacío con el proyecto de origen (ej. `Cauce`, `Exhibit-A`, `Concorde`, `Bond`). |
| `approved_by` | sí | String no vacío con quien aprobó el recurso (ej. `Diego`). Solo entran recursos aprobados. |
| `created` | sí | Fecha ISO 8601 `YYYY-MM-DD` (ej. `"2026-12-18"`). |
| `title` | no | String no vacío. Si se omite, se toma del primer encabezado H1 (`# Título`) del cuerpo Markdown. |

Reglas adicionales:
- No se permiten campos desconocidos en el front matter.
- Todo recurso debe tener título (en front matter `title` o como `# H1` en el cuerpo) y contenido en Markdown más allá del título.
- Cada recurso se proyecta al objeto `library_item` del contrato v1.0 (`{id, kind, title, body, stack}`) mediante `to_contract_item()`.

## Índice generado (`index.yaml`)

`index.yaml` se genera de forma determinista (ordenado por `id`, sin marcas de tiempo de generación) para que las tareas de entrega (`B03`), el store (`core/store`) y los tests puedan leer metadatos y detectar cambios por hash SHA-256 sin parsear todos los Markdown.

```yaml
schema_version: "1.0"
count: 9
resources:
  - id: L001
    kind: checklist
    title: "Checklist de operación de equipo con Cauce"
    stack: [cauce, git, zsh]
    tags: [workflow, worktree, scope, handoff]
    source_project: Cauce
    approved_by: Diego
    created: "2026-12-18"
    path: checklists/L001-cauce-team-workflow.md
    hash: "<sha256-hex>"
```

## Validación y regeneración

Desde la raíz del repo (usando el Python con `PyYAML`, por ejemplo `orchestration/.venv/bin/python`):

```bash
# Validar todos los recursos y comprobar que index.yaml está actualizado
python library/validate.py

# Validar recursos y regenerar library/index.yaml
python library/validate.py --write-index

# Validar solo los archivos Markdown (sin comprobar index.yaml)
python library/validate.py --no-index-check
```

## Flujo de propuestas (`B02` / `cauce retro`)

1. `cauce retro` (`core/library/ingest/`) extrae lecciones y handoffs de tareas cerradas y escribe borradores en `library/_proposed/`.
2. Mientras están en `_proposed/`, el validador y el índice los ignoran para evitar ruido en la biblioteca.
3. Tras la revisión humana, `approve <id>` mueve el recurso aprobado fuera de `_proposed/` y regenera `library/index.yaml` con `write_index(library_dir)`.
