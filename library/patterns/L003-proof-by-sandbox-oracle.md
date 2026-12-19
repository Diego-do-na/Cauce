---
id: L003
kind: pattern
stack:
  - python
  - docker
  - ast
tags:
  - security
  - sandbox
  - oracle
  - code-graph
source_project: Exhibit-A
approved_by: Diego
created: "2026-12-18"
---
# Verificación por prueba en sandbox y grafo AST sin ejecución

Patrón tomado de Exhibit-A y reutilizado en `libs/cauce_graph/` y `core/graph_index/`:

## Problema
Analizar repositorios o parches generados por modelos ejecutando código en el host abre vectores de ejecución arbitraria, y las heurísticas sin prueba producen falsos positivos.

## Solución
- **Grafo estático sin ejecutar código.** Construye el grafo de llamadas usando `ast` (Python) y parsers estáticos (JS) con topes de archivos y tamaño. Nunca importes ni ejecutes el código objetivo al indexar.
- **Namespace por lenguaje en IDs de nodos.** Un identificador `module:qualname` puede colisionar entre Python y JS; prefija siempre con el lenguaje (`py:module:qualname`, `js:module:qualname`) y re-vincula el root (`CodeGraph.model_validate_json(data).bind(root)`) antes de pedir slices.
- **Presupuesto exacto en slices.** Cuenta caracteres totales incluyendo cabeceras y numeración de líneas para respetar el presupuesto de contexto.
- **Prueba reproducible en contenedor efímero.** Ejecuta exploits y regresiones solo en un sandbox aislado con límites de recursos, sin red y sin secretos. Una sospecha es hallazgo únicamente si el exploit falla en el código vulnerable por la razón observada por el oráculo y pasa tras el parche.
- **Nunca silencies pruebas de sandbox.** Si `docker info` falla, detente y reporta el bloqueo; jamás marques como pasadas pruebas saltadas con `--ignore` o `skip`.
