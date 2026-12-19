---
id: L009
kind: postmortem
stack:
  - python
  - pytest
  - git
tags:
  - postmortem
  - worktree
  - sys-path
  - venv
source_project: Bond
approved_by: Diego
created: "2026-12-18"
---
# Postmortem: trampas de sys.path, .venv ausente y git en worktrees vinculados

Incidente recurrente en Bond (`M116`, `M120`, `M121`) y Cauce v3 (`HOW_CAUCE_WORKS.md` §5, `M001`, `M005`, `M028`).

## Síntomas observados
1. `ModuleNotFoundError` en tests de `test_paths` aunque el módulo exista, porque `pytest` no agrega la raíz ni `src/` ni `orchestration/` a `sys.path` por defecto sin configuración explícita.
2. Scripts ejecutados directamente (`python scripts/foo.py`) fallan por imports rotos aun cuando `pytest` pasa vía `pyproject.toml` `pythonpath`.
3. En worktrees nuevos faltan `.venv/` y fixtures generados no versionados (como `data/synthetic/pdf/`), haciendo fallar pruebas en frío.
4. En worktrees vinculados, `.git` es un archivo que apunta a `<checkout-principal>/.git/worktrees/<nombre>`, por lo que entornos con sandbox estricto sobre el worktree fallan en comandos `git` si no tienen acceso al `gitdir` principal.

## Reglas preventivas
- **Configura resolución de imports en la primera tarea de scaffolding:** declara `pythonpath` en `pyproject.toml` o ajusta `sys.path` en `conftest.py` (y en scripts independientes con `Path(__file__).resolve().parents[1] / "src"`).
- **Genera fixtures de prueba en `tmp_path`:** nunca asumas que artefactos gitignored existen en un worktree limpio.
- **Reutiliza o inicializa el `.venv` una sola vez:** documenta el comando exacto de pytest (por ejemplo `orchestration/.venv/bin/pytest` tras `./orchestration/scripts/setup.sh`).
- **Aísla `git` en tests:** usa repos temporales en `tmp_path` o runners falsos en vez de depender del `.git` del worktree activo.
