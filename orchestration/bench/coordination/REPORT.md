# C12 · Coste de coordinación de T001

V3 completó la tarea en dos llamadas. El prompt creció un **22,1 %** y el
ciclo tardó un **21,3 % menos** que en C00. Al repetir el flujo anterior
en el mismo entorno que v3, la ventaja observada se redujo al **11,4 %**.
Hay una muestra por columna. Los tiempos de Git varían entre ejecuciones.

| Métrica | [C00 original](baseline.json) | [Flujo anterior repetido](legacy-rerun.json) | [V3](v3.json) |
| --- | ---: | ---: | ---: |
| Caracteres de entrada | 1 698 | 1 698 | 2 073 |
| Tokens estimados (caracteres / 4) | 424,50 | 424,50 | 518,25 |
| Operaciones del cliente | 3 scripts | 3 scripts | 2 herramientas |
| Scripts Python ejecutados | 3 | 3 | 2 |
| Asignación y prompt (ms) | 687,911 | 710,419 | 539,556 |
| Cierre (ms) | 1 906,224 | 1 594,483 | 1 501,818 |
| **Total (ms)** | **2 594,135** | **2 304,902** | **2 041,374** |

## Qué se midió

Se usó la tarea de C00, añadir `health()` a `src/api.py`, en repositorios
temporales con un origen Git local. Cada ciclo verifica que la tarea queda
en `done` y que el cambio llega a `main`. Se excluyen la preparación del
repositorio, el trabajo y commit del agente y los envoltorios de shell.

El flujo anterior suma `claim_task.py` y `agent_cmd.py` para obtener el
prompt de Claude y ejecuta `finish_task.py` al cerrar. V3 llama a los
manejadores registrados de `next_task` y `finish` en el mismo proceso, con
SQLite recién abierto. Se mide el tamaño del contrato completo que construye
`core.payload.build_task_payload`, serializado con `payload_json`. La ruta
temporal puede cambiar su longitud. Se excluyen el arranque del servidor,
la serialización de salida y el transporte MCP.

En v3, `next_task` incluye 497,684 ms de `claim_task.py` y `finish` incluye
1 489,943 ms de `finish_task.py`. Estos tiempos ya están en el total.
Desaparece la ejecución separada de `agent_cmd.py`.

## Metas del plan

- El payload cabe en 8 000 caracteres. La prueba carece de historial y de
  dependencias. Sin consumo real del agente queda sin evaluar el límite del
  15 % de tokens de coordinación.
- `next_task` superó los 300 ms con Git local. Restar el script completo
  deja 41,872 ms, pero ese script incluye más trabajo que el bloqueo de Git.
  Para verificar la meta con la excepción exacta habría que aislar el bloqueo.

## Reproducción

Desde este directorio con Python 3.14.8 y las dependencias de Cauce,
usando salidas nuevas para conservar las muestras publicadas.

```sh
python -B baseline.py --output /tmp/c12-legacy.json
python -B baseline.py --v3 --output /tmp/c12-v3.json
python -B -m pytest -q test_baseline.py
```
