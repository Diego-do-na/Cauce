---
id: L007
kind: template
stack:
  - cauce
  - markdown
  - git
tags:
  - handoff
  - lessons
  - coordination
  - template
source_project: Cauce
approved_by: Diego
created: "2026-12-18"
---
# Plantilla de handoff de tarea (.cauce-handoff.md)

Coloca este archivo en la raíz de tu worktree antes de terminar (está en `.gitignore`; **nunca lo commitees**). Cauce entrega el handoff a las tareas dependientes y extrae `## Lessons` a la memoria compartida del proyecto.

```markdown
# <TASK_ID>: <Título corto>

## Qué se construyó
- Resumen breve (2-4 viñetas) de archivos creados/modificados y decisiones clave.

## Interfaz pública (para tareas dependientes)
- `ruta/al/modulo.py`:
  - `funcion(arg: Tipo) -> Retorno` — qué hace y qué invariantes garantiza.
  - `CONSTANTE = ...` — contrato o valores permitidos.
- CLI / Endpoints (si aplica): comando exacto o método + ruta + formato de respuesta.

## Pruebas
- Ejecutadas: `<comando exacto>` (`N passed`).
- No ejecutadas: `<suite completa / docker / motivo>`.

## Pendiente / Fuera de alcance
- Lista vacía si no falta nada, o cambios concretos que otra tarea debe hacer (por ejemplo editar `.gitignore` o `requirements.txt` si no estaban en tu `scope`).

## Lessons
- Una línea por convención, trampa o comando verificado que TODO agente futuro en este proyecto deba conocer.
- Evita detalles efímeros de tu sesión; escribe reglas accionables y reutilizables.
```
