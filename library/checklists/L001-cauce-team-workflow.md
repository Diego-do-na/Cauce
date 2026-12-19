---
id: L001
kind: checklist
stack:
  - cauce
  - git
  - zsh
tags:
  - workflow
  - worktree
  - scope
  - handoff
source_project: Cauce
approved_by: Diego
created: "2026-12-18"
---
# Checklist de operación de equipo con Cauce

Reglas operativas extraídas de `EQUIPO.md` y `HOW_CAUCE_WORKS.md` para evitar choques entre agentes y merges rotos:

1. **Nunca edites el tablero ni `main` a mano.** Toda creación o cierre pasa por `cauce` (`claim`, `finish`, `add`, `release`).
2. **Respeta tu `scope`.** Antes de cerrar con `f` o `finish`, revisa el resumen y confirma que no aparezcan `OUTSIDE SCOPE` ni `UNCOMMITTED`. Si necesitas otro archivo, pídelo en el handoff o crea una tarea dependiente.
3. **Commits pequeños en la rama de tarea (`task/<id>`).** Nunca hagas `git push` ni merge directo a `main` desde un worktree; Cauce corre pruebas e integra.
4. **Deja `.cauce-handoff.md` en la raíz del worktree.** Está en `.gitignore` (nunca se commitea) e incluye firmas públicas, pruebas corridas y una sección `## Lessons` de una línea por hallazgo reusable.
5. **Revisa el entorno antes de arrancar.** Ejecuta `cauce doctor` y `cauce caps`. Si el comando no se encuentra, agrega `~/.local/bin` al `PATH`; si no ves tareas del equipo, verifica `CAUCE_SHARED_BOARD=1` en `orchestration/.env`.
6. **Cuidado en `zsh`.** No pegues comandos con comentarios `#` al final de la línea porque `zsh` los interpreta como argumentos del comando.
7. **Recuperación rápida.** Si un agente se atora o se sale del scope, suelta la tarea con `l` o `cauce release <id>`; si el reparto de tareas se ve extraño, usa `CAUCE_ROUTER=fifo cauce fleet`.
