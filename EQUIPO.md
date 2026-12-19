# Cauce para el equipo: instalación y uso

Cauce reparte las tareas del proyecto entre nuestros agentes de código (Claude Code, Antigravity, Copilot, Cursor) para que trabajen en paralelo sin pisarse. Cada tarea se hace en su propia carpeta y rama. Cuando termina, Cauce corre sus tests y la mergea a `main` del repo del hackathon. Todos vemos el mismo tablero.

## Cauce v3: MCP y estado persistente

Desde v3, los agentes pueden usar el servidor MCP de Cauce además de los
comandos tradicionales. El flujo obligatorio es `next_task` al tomar una tarea
y `finish` al cerrarla:

```bash
cd orchestration
python -m core.mcp --list
```

`next_task` entrega el contrato v1, el scope, la memoria relevante, los
handoffs, el slice del grafo y recursos de la biblioteca. `finish` recibe el
resultado, ejecuta los tests declarados y hace el merge. Las herramientas
opcionales son `report`, `events`, `board`, `remember`, `locate`, `impact`,
`slice` y `library`. Configura el cliente desde
`orchestration/core/mcp/README.md`.

El claim sigue sincronizado por Git y se protege con el lock de Cauce.
Lecturas rápidas, memoria, eventos, grafo y biblioteca quedan en estado local:
SQLite en `orchestration/state/<repo>.db`, con reinicio automático del espejo
desde `tasks.yaml`. Los eventos por tarea son JSONL con cursor en bytes. El
grafo persistente se actualiza con:

```bash
cd orchestration
python -m core.graph_index reindex
python -m core.graph_index reindex --changed
```

Usa `locate` para encontrar un símbolo o archivo, `impact` para calcular qué
puede romper un cambio y `slice` para obtener solo el código necesario. No
hace falta explorar el repositorio completo para empezar una tarea. La
biblioteca colectiva entrega checklists, patrones y plantillas aprobados por
recurso.

## Modo auto

El modo auto empieza varios agentes sin revisión humana entre ciclos:

```bash
./orchestration/scripts/auto.sh start             # claude codex agy opencode
./orchestration/scripts/auto.sh start claude codex
./orchestration/scripts/auto.sh status
./orchestration/scripts/auto.sh logs claude
./orchestration/scripts/auto.sh stop
```

Cada agente reclama, trabaja en su worktree y ejecuta el mismo finish que el
modo manual. Los cambios sueltos se commitean, los fallos se registran y se
relanzan hasta `CAUCE_AUTO_MAX_ATTEMPTS` intentos (3 por defecto). Una tarea
que pasa el límite queda reclamada para revisión humana. `stop` termina las
sesiones actuales y conserva las tareas; `start` las retoma.

## 1. Requisitos

1. macOS, Linux o WSL.
2. Python 3.10 o mayor, y git.
3. Al menos un agente instalado y con sesión iniciada: `claude`, `agy`, `copilot` o `cursor-agent`. No hace falta tenerlos todos.
4. Acceso de escritura (push) al repo del hackathon.

## 2. Instalación (una vez por compu, 5 minutos)

```bash
git clone https://github.com/Diego-do-na/Cauce.git ~/Cauce
git clone <URL del repo del hackathon> ~/Hackathon
cd ~/Cauce
./orchestration/cauce init
./orchestration/cauce install
```

`cauce init` crea el entorno de Python y te pregunta:

1. **Tu nombre.**
2. **Qué agentes usar en esta compu.** Solo te ofrece los que tienes instalados. Di que no a los que no tengas sesión o cuota.
3. **Agente ayudante:** el que hace revisiones y resúmenes. Si tienes `claude`, elige `claude`.
4. **Revisión automática, tarjetas de handoff y reanudar sesión:** responde que sí a las tres.
5. **Repo a trabajar:** la ruta del repo del hackathon, por ejemplo `/Users/tu_usuario/Hackathon`.
6. **Compartir el tablero con el equipo:** **sí**. Así todos vemos las mismas tareas.

`cauce install` deja el comando `cauce` disponible en cualquier carpeta. Si después de eso `cauce` no se encuentra, agrega esto a tu `~/.zshrc` y abre otra terminal:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

Verifica que todo esté en verde:

```bash
cauce doctor
cauce caps
```

> Ojo en zsh: no pegues comandos que tengan comentarios con `#` al final de la línea. zsh los toma como parte del comando.

## 3. Cómo funciona

1. **El tablero** es la lista de tareas. Vive en la rama `cauce/board` del repo del hackathon, así que todos lo ven igual. Nunca se edita a mano.
2. **Cada tarea** tiene un scope (los archivos que puede tocar), dependencias (qué tareas deben terminar antes) y, a veces, tests.
3. **El router** decide qué tarea toma cada agente. Primero van las que desbloquean más trabajo, y después las que mejor le quedan a ese agente. También escoge el modelo según la dificultad, y si una tarea falla, el siguiente intento usa uno más fuerte.
4. **Cada agente trabaja** en su propia carpeta (`Hackathon-task-T005`) y su propia rama (`task/T005`). Nunca toca `main` directo.
5. **Los agentes se pasan contexto.** Al terminar, cada agente deja un handoff (qué hizo, qué funciones expone, lecciones aprendidas). Las tareas que dependen de esa lo reciben en su prompt, junto con un mapa del código y la lista de qué archivos están ocupados por otros agentes.
6. **Al terminar una tarea,** Cauce revisa que no se haya salido de su scope, corre sus tests, la mergea a `main`, hace push y desbloquea las siguientes.

## 4. El día del hackathon

**Una sola persona arma el tablero** (normalmente Diego):

```bash
cauce plan SPEC.md            # borrador de tareas a partir del spec
cauce plan SPEC.md --apply    # lo agrega al tablero
```

**Todos los demás:**

```bash
cauce status    # cómo va el tablero y qué tomaría cada agente
cauce fleet     # abre una ventana por cada agente tuyo y se ponen a trabajar
cauce dash      # dashboard en http://localhost:8000
```

Cada ventana de `fleet` lanza su agente con la tarea ya cargada. Tú apruebas sus acciones como siempre. Cuando el agente termina, ves un resumen de la sesión y eliges:

| Tecla | Qué hace |
|---|---|
| `f` | Terminar: tests, merge a main y pasar a la siguiente tarea |
| `r` | Reabrir el mismo agente, con su misma sesión |
| `e` | Reabrir con un modelo más fuerte |
| `c` | Resumir la sesión y abrir una nueva limpia, para cuando el agente ya está lento o confundido |
| `l` | Soltar la tarea para que la tome otro agente; su trabajo se conserva |
| `q` | Salir; la tarea queda tuya |

Antes de presionar `f`, revisa en el resumen que no diga **OUTSIDE SCOPE** ni **UNCOMMITTED**.

## 5. Comandos útiles

```bash
cauce summary T005         # qué pasó en la sesión de esa tarea
cauce review T005          # revisión del diff por el agente ayudante
cauce release T005         # soltar una tarea atorada
cauce note T005 "usa la API de /health"
cauce remember "los tests corren con pytest -q"   # lección para todos los agentes
cauce tokens               # cuántos tokens lleva cada agente
cauce help                 # todo lo demás
```

## 6. Reglas del equipo

1. No edites el tablero a mano. Usa `cauce`.
2. No trabajes directo en `main` del repo del hackathon. Todo pasa por tareas.
3. Si necesitas cambiar algo fuera de una tarea, créala con `cauce add` o pídesela a quien arma el tablero.
4. Pídele a tu agente que deje su `.cauce-handoff.md` antes de terminar. Es lo que ayuda a los demás.
5. Antes de `f`, el trabajo tiene que estar commiteado dentro de la carpeta de la tarea.

## 7. Si algo falla

| Problema | Solución |
|---|---|
| `cauce: command not found` | Agrega `~/.local/bin` al PATH (ver sección 2) o usa `~/Cauce/orchestration/cauce` |
| Un agente no aparece | Revisa que esté instalado y con sesión; corre `cauce init` otra vez |
| "uncommitted changes" en finish | En tu clon del repo del hackathon, haz commit o `git stash` de tus cambios |
| El agente se atoró o se salió del scope | Usa `l` para soltar la tarea, o `cauce release T005` |
| El reparto se ve raro | `CAUCE_ROUTER=fifo cauce fleet` usa el orden simple del tablero |
| No ves las tareas del equipo | Revisa que respondiste "sí" a compartir tablero: `CAUCE_SHARED_BOARD=1` en `orchestration/.env` |
