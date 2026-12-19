# Servidor MCP de Cauce (`core/mcp`)

Servidor FastMCP por stdio. Un agente coordina una tarea con dos llamadas:
`next_task` al empezar y `finish` al terminar. Nunca toca `tasks.yaml` ni Git
para coordinarse.

```bash
pip install -r orchestration/requirements.txt     # incluye mcp
cd orchestration && python -m core.mcp            # lo lanza el cliente MCP, no tú
cd orchestration && python -m core.mcp --list     # comprobar las herramientas sin cliente
```

## Herramientas

| Herramienta | Obligatoria | Qué hace |
| --- | --- | --- |
| `next_task(agent?, owner?, task_id?)` | sí | Devuelve el payload del contrato v1. Si ya tienes una tarea reclamada, la devuelve otra vez. Si no, reclama una con `claim_task.py`. Si no hay ninguna elegible, devuelve `{"task": null, "reason": ...}`. |
| `finish(result)` | sí | Recibe un objeto `finish` del contrato v1. `done` escribe `.cauce-handoff.md` y corre `finish_task.py`, que prueba, hace merge a main y marca la tarea como hecha. `failed` usa `task_event escalate`. `blocked` agrega una nota y usa `release`. `needs_split` registra las subtareas propuestas y Cauce decide. Si Cauce rechaza el cierre, devuelve `ok: false` con la salida del error. |
| `report(task_id, message, type?, data?)` | no | Agrega un evento al log en vivo (`message`, `tool`, `test`, `commit` o `error`). |
| `events(task_id, since?, limit?)` | no | Lee el log desde un cursor. El cursor está en bytes y solo sirve para el mismo `task_id`. |
| `board(status?)` | no | Devuelve los conteos, las tareas elegibles y la lista de tareas. |
| `remember(text, paths?, kinds?)` | no | Guarda una lección en la memoria del proyecto con `memory.py`. |

Identidad: `owner` explícito > `$CAUCE_OWNER` > `git config user.name`. Si
pasas `agent`, se agrega `-<agent>` con la misma convención que `fleet.sh`. Así,
dos agentes de la misma persona no se confunden.

Para escribir en el tablero, el servidor usa los scripts existentes desde el
checkout principal. Corren como subprocesos (`claim_task.py`, `finish_task.py`,
`task_event.py`, `memory.py`), con el mismo lock de Git, las mismas pruebas
declaradas y el mismo merge. Para leer usa `core.store`.

### Agregar una herramienta

Crea `core/mcp/tools/<nombre>.py`. No edites `server.py`:

```python
from core.mcp.registry import tool
from core.mcp import backend

@tool("locate", order=20)
def locate(query: str, limit: int = 10) -> dict:
    """Primera línea: la descripción que ve el agente."""
    st = backend.get().store
    ...
```

FastMCP construye el esquema de entrada a partir de los type hints. Los tests
llaman la función directamente con `backend.use(Backend(store=..., runner=fake))`.

## Configuración por cliente

Usa rutas absolutas. `PYTHONPATH` debe apuntar a `orchestration/`. Usa el
Python del venv de Cauce (`orchestration/.venv/bin/python` después de
`setup.sh`). `finish` puede tardar varios minutos porque corre las pruebas
declaradas, así que sube el timeout de herramientas del cliente.

### Claude Code: `.mcp.json` en la raíz del repo

```json
{
  "mcpServers": {
    "cauce": {
      "command": "/ruta/al/repo/orchestration/.venv/bin/python",
      "args": ["-m", "core.mcp"],
      "env": {
        "PYTHONPATH": "/ruta/al/repo/orchestration",
        "CAUCE_OWNER": "diego"
      }
    }
  }
}
```

Equivalente por CLI: `claude mcp add cauce --scope project -e PYTHONPATH=/ruta/al/repo/orchestration -- /ruta/al/repo/orchestration/.venv/bin/python -m core.mcp`.
Para `finish` largos, exporta `MCP_TOOL_TIMEOUT=3600000` (ms) antes de lanzar `claude`.

### Codex CLI: `~/.codex/config.toml`

```toml
[mcp_servers.cauce]
command = "/ruta/al/repo/orchestration/.venv/bin/python"
args = ["-m", "core.mcp"]
env = { PYTHONPATH = "/ruta/al/repo/orchestration", CAUCE_OWNER = "diego" }
startup_timeout_sec = 20
tool_timeout_sec = 3600
```

### opencode: `opencode.json` en la raíz del repo

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "cauce": {
      "type": "local",
      "command": ["/ruta/al/repo/orchestration/.venv/bin/python", "-m", "core.mcp"],
      "environment": {
        "PYTHONPATH": "/ruta/al/repo/orchestration",
        "CAUCE_OWNER": "diego"
      },
      "enabled": true
    }
  }
}
```

## Variables de entorno

| Variable | Efecto |
| --- | --- |
| `CAUCE_OWNER` | Nombre base del dueño de los claims (sin ella: `git config user.name`). |
| `CAUCE_STATE_DB` | Ruta de la base SQLite (por defecto `orchestration/state/<repo>.db` del checkout principal). |
| `CAUCE_MCP_SCRIPT_TIMEOUT` | Segundos máximos por script (3600 por defecto). |
| `CAUCE_TEST_CMD`, `CAUCE_SCOPE_STRICT`, `CAUCE_TARGET_REPO` | Se pasan tal cual a los scripts de siempre. |
