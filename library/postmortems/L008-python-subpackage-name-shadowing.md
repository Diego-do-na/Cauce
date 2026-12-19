---
id: L008
kind: postmortem
stack:
  - python
  - pytest
tags:
  - postmortem
  - imports
  - packaging
  - pytest
source_project: Cauce
approved_by: Diego
created: "2026-12-18"
---
# Postmortem: shadowing de subpaquete por función exportada con el mismo nombre

Incidente real ocurrido en Cauce v3 entre las tareas `C04`, `C06`, `C07` y `G03` (lecciones `M027`, `M029`, `M038`).

## Qué pasó
`core/payload/__init__.py` reexportó una función llamada `sections` mientras existía un subpaquete `core/payload/sections/` con proveedores registrados. Cuando otro módulo o archivo de test importó `core.payload.sections.graph` a nivel de módulo durante la recolección de `pytest`, Python ligó el atributo `core.payload.sections` al objeto módulo del subpaquete, sobrescribiendo la función `sections` y rompiendo `from core.payload import sections` en `test_payload.py`.

## Causa raíz
En Python, importar `pkg.subpkg.mod` asigna automáticamente `setattr(pkg, "subpkg", sys.modules["pkg.subpkg"])`. Si `pkg.__init__` exporta una función o variable con el mismo nombre `subpkg`, el orden de importación decide silenciosamente si `from pkg import subpkg` devuelve la función o el paquete.

## Mitigación aplicada
- Nunca importar `core.payload.sections.<x>` a nivel de módulo en herramientas ni tests; cargarlo de forma diferida con `importlib.import_module`.
- En procesos nuevos de CLI, importar el subpaquete antes de inicializar el constructor cuando el registro dependa del orden de carga.

## Regla preventiva
**Nunca exportes una función, clase o constante en `__init__.py` con el mismo nombre que un submódulo o subpaquete hijo.** Usa nombres distintos (por ejemplo `list_sections()` junto al subpaquete `sections/`) y verifica importando los módulos de test en distinto orden.
