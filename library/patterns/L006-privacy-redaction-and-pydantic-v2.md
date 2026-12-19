---
id: L006
kind: pattern
stack:
  - python
  - pydantic
  - fastapi
tags:
  - privacy
  - finance
  - pydantic-v2
  - dedupe
source_project: Bond
approved_by: Diego
created: "2026-12-18"
---
# Privacidad antes del LLM, montos Decimal y modelos congelados en Pydantic v2

Patrones extraídos de `Bond/AGENTS.md` y de la memoria del tablero de Bond (`M004`, `M101`, `M102`, `M115`, `M125`):

## Privacidad y datos financieros
- **Frontera estricta de tachado:** nada sin redactar llega al módulo LLM. Pasa `already_redacted=True` únicamente con salida verificada del pipeline de privacidad y nunca imprimas descripciones de transacciones en logs.
- **Montos exactos:** representa dinero con `Decimal` a 2 decimales (nunca `float`) y fechas en formato ISO `YYYY-MM-DD`.
- **Deduplicación con índice de ocurrencia:** dos cargos idénticos el mismo día dentro del mismo estado de cuenta pueden ser un doble cobro real. Incluye el número de ocurrencia por archivo (`fecha|monto|descripcion|source|n`) en el ID para no eliminar duplicados legítimos al deduplicar entre archivos.

## Pydantic v2 y FastAPI
- **Marcas privadas en modelos congelados:** para anotar estado interno en un modelo Pydantic v2 con `frozen=True` sin contaminar `model_dump()`, usa `object.__setattr__(obj, "_redacted", True)` en vez de mutar `model_config` en tiempo de ejecución.
- **Si mutas `model_config` en modelos anidados:** debes ejecutar `model_rebuild(force=True)` tanto en el modelo hijo como en **cada modelo contenedor**.
- **Reenvío ASGI desde un `APIRouter`:** cuando necesites montar otra app FastAPI bajo una ruta distinta sin acceso a middleware, devuelve una subclase de `Response` que reenvíe `(scope, receive, send)` con el `path` reescrito y sin declarar parámetro de body en el endpoint.
