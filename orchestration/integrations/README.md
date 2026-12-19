# Eventos de agentes

Usa Python 3.10+ desde `orchestration/` del checkout que sirve el dashboard.
Cada checkout tiene su propio `state/events/`. Los lectores escriben con
`core.events.emit` al recibir cada línea. No modifican el tablero.

## Activar PostToolUse en Claude Code

En el proyecto donde ejecutarás Claude, integra esta entrada en
`.claude/settings.local.json`, conservando los demás hooks. Sustituye la ruta
por la ruta absoluta al directorio del **checkout que sirve el dashboard**.

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": ".*",
        "hooks": [
          {
            "type": "command",
            "command": "cd '/ruta/al/checkout/orchestration' && python3 -m integrations hook"
          }
        ]
      }
    ]
  }
}
```

Inicia una sesión por tarea desde su worktree con `CAUCE_TASK_ID=C09 claude`.
Comprueba el registro con `/hooks`, pide una lectura de archivo y busca un
evento `tool` en `state/events/C09.jsonl`. Sin ID el hook queda inactivo.
También acepta el ID como argumento. Solo guarda nombre e identificadores
de la herramienta y la sesión. Los errores de lectura o escritura del hook
se informan por stderr sin detener a Claude.

[Referencia de hooks de Claude Code](https://code.claude.com/docs/en/hooks#posttooluse)

## Leer sesiones

Desde `orchestration/`, elige una fuente por sesión para evitar duplicados.
Para Claude sin el hook, puedes enviar el stream desde otro directorio
usando una subshell en el lado derecho de la tubería.

```sh
claude -p --verbose --output-format stream-json 'Resume el proyecto' | python3 -m integrations claude C09
python3 -m integrations log C09-codex-1.log
python3 -m integrations log logs/auto/C09-opencode-2.log
tail -n +1 -f logs/auto/C09-codex-3.log | python3 -m integrations log C09-codex-3.log --stdin
```

Un nombre simple se busca en `logs/auto/`. Usa los archivos por intento
`<tarea>-<agente>-<n>.log` de auto_loop, nunca el log global del agente.
Con `--stdin` el nombre solo identifica la sesión. Detén tail con Ctrl-C.
Cada ejecución vuelve a emitir lo que recibe, con la hora de importación.

Los lectores admiten texto de terminal y JSON por línea de `codex exec --json`
y `opencode run --format json`. La clasificación del texto depende de los
marcadores de cada CLI. Puede incluir salida de comandos en los mensajes,
especialmente en opencode. Usa JSON para separar mejor los campos y evita
importar material sensible. Los textos se recortan a 1000 caracteres.
`finish` indica un cierre explícito del agente, sin garantizar integración
en Git. Un EOF por sí solo no indica éxito. El lector se detiene ante el
separador de finish_task.py.
