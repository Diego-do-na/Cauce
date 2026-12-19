---
id: L004
kind: pattern
stack:
  - rust
  - python
  - onnx
  - http
tags:
  - api
  - ml-serving
  - parity
  - degradation
source_project: Concorde
approved_by: Diego
created: "2026-12-18"
---
# Endpoint defensivo, paridad de features y degradación explícita

Patrón de Concorde para servicios de inferencia con contrato estricto y evaluación automatizada:

## Separa el endpoint evaluado del diagnóstico
- Mantén el endpoint puntuado (`/detect`) con una respuesta mínima fija (`{"is_synthetic": bool, "confidence": float}`) sin llaves extra; lleva toda la explicabilidad y métricas a un endpoint separado (`/analyze`).
- En producción, el endpoint evaluado nunca responde `5xx`: valida y acepta múltiples formatos de entrada (JSON, base64, multipart, binario) y ante fallo devuelve un veredicto de respaldo seguro registrando el incidente. En desarrollo, activa un modo estricto (`STRICT=1`) que propague errores para no enmascarar bugs.

## Congela el vector de features y valida paridad
- El orden del vector de features (`fc-1`) es un contrato congelado compartido entre el extractor offline en Python y el runtime de producción en Rust/ONNX. Reordenar en silencio produce predicciones plausibles pero incorrectas sin lanzar excepción.
- Exige un test de paridad con vectores dorados entre Python y Rust antes de entrenar o exportar el modelo final.
- Si el preprocesamiento de inferencia (por ejemplo VAD) sustituye etiquetas del dataset de práctica, valida su F1 por frame contra las etiquetas reales para evitar *training/serving skew*.

## Disciplina de evaluación y señales opcionales
- Mantén `val` intocable para medición y calibración final; selecciona hiperparámetros con CV agrupado por hablante dentro de `train`.
- Nunca emitas una degradación sin marcar: si falla una señal opcional (semántica, acústica o almacenamiento), regístralo en el estado interno y en logs en vez de imputarlo como dato real.
