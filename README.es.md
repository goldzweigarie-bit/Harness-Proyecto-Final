# NERV — un harness de agentes desde cero

[English](README.md) | **Español**

[![CI](https://github.com/goldzweigarie-bit/Harness-Proyecto-Final/actions/workflows/ci.yml/badge.svg)](https://github.com/goldzweigarie-bit/Harness-Proyecto-Final/actions/workflows/ci.yml)

**Página interactiva del proyecto:** https://goldzweigarie-bit.github.io/Harness-Proyecto-Final/

*Proyecto Final Fuentes de Datos* (ITAM, otoño 2026). Un harness para agentes de programación escrito desde
cero en Python (solo la biblioteca estándar): un loop con un LLM, un sandbox de Docker y —
en milestones posteriores — tool calling nativo, sesiones, compactación del contexto,
llamadas a herramientas concurrentes / subagentes en paralelo y un benchmark automático.

**Especialización: datos y operaciones empresariales** — acceso SQL validado,
recuperación de documentos con control de acceso, triage de logs y pipelines multiagente.

Documentación completa de todo lo construido hasta ahora, decisiones de diseño y estado:
[`docs/DOCUMENTACION.md`](docs/DOCUMENTACION.md).

## Estructura

```
harness/        el harness
  agent.py      los loops: tool calling nativo (por defecto) y el protocolo de texto del Milestone 1
  models.py     proveedores Anthropic + compatibles con OpenAI (urllib), conversión de tool calls, ScriptedModel
  tools.py      herramientas tipadas read / write / edit / bash, validación de entradas, confinamiento de rutas
  enterprise.py sql_query (authorizer de SQLite, columnas por identidad) y search_docs (listas de acceso)
  checks.py     checks tipados de las tareas, incluida la prueba de fugas transcript_excludes
  datagen.py    genera la base de datos sintética de la empresa
  sessions.py   log de sesión (session.jsonl), snapshots del workspace, reanudar; `list` / `show`
  audit.py      log de auditoría encadenado con hashes de cada tool call; `verify` / `query`
  instructions.py  carga el AGENTS.md de la empresa y del proyecto en el system prompt
  context.py    seguimiento del tamaño del prompt y compactación de conversaciones largas
  concurrency.py  ejecuta al mismo tiempo las tool calls de un turno (asyncio.gather + Semaphore)
  subagents.py  la herramienta `delegate`: subagentes en paralelo bajo un semáforo, respuestas combinadas
  bench_concurrency.py  mide el speedup (latencia simulada, sin API key ni Docker)
  bench.py      benchmark del Milestone 7: tasa de éxito, costo, tiempo, speedup sobre la suite de tareas
  pricing.py    costo en USD a partir del uso de tokens (precios en data/pricing.json)
  sandbox.py    DockerSandbox (docker run + docker exec, con límites), LocalSandbox (solo para tests)
  selftest.py   comprueba contra un contenedor real que se aplique cada límite
  tasks.py      cargador de tareas
  run.py        CLI: ejecuta una tarea, evalúa sus checks, guarda la trayectoria
data/           policy.json (identidades), docs/ (documentos con listas de acceso), AGENTS.md (reglas de la empresa),
                company.db (generada)
sandbox/        Dockerfile de la imagen donde se ejecutan los comandos
Dockerfile      imagen del propio harness (para docker compose)
compose.yaml    ejecuta el harness en un contenedor; este inicia sandboxes a través del socket de Docker
.github/workflows/ci.yml  CI: tests, self-test del sandbox, benchmark con oracle, compose
tasks/          un directorio por tarea: task.json (+ files/ opcional)
tests/          pytest, no necesita red ni Docker
runs/           sesiones y audit.jsonl (ignorados por git)
```

## Inicio rápido

### Demo

`./demo.sh` (o `make demo`) muestra el harness en 5 pasos en más o menos un minuto:
self-test del sandbox, un agente respondiendo una pregunta de SQL, a RH negándole datos de ventas (con el
log de auditoría), el speedup por concurrencia y el benchmark de 19 tareas. Hace una pausa antes de cada paso;
`--no-pause` lo corre todo de corrido. Con `NVIDIA_API_KEY` o `ANTHROPIC_API_KEY` configuradas, los pasos 2–3
usan ese modelo; sin key reproducen la solución de referencia, así que la demo también funciona sin conexión.

### Solo con Docker (docker compose)

No hay que instalar nada más. Pon tu API key en `.env` (copia `.env.example`) para usar modelos reales.

```bash
docker compose run --rm nerv                                          # self-test de aislamiento del sandbox
docker compose run --rm nerv harness.bench --model-kind oracle        # las 19 tareas, sin API key
docker compose run --rm nerv harness.run tasks/003-sql-revenue        # una tarea, modelo real
docker compose run --rm nerv harness.bench --provider nvidia          # benchmark con Nemotron
```

El contenedor del harness recibe el socket de Docker del host para poder iniciar un sandbox por tarea
junto a él. Solo el harness (nuestro código) tiene ese acceso; los sandboxes, donde se ejecutan los comandos
del modelo, no. Los resultados se escriben en `./runs`.

### Con Python 3.10+

```bash
docker build -t nerv-sandbox:latest sandbox/
export ANTHROPIC_API_KEY=sk-ant-...        # o OPENAI_API_KEY + --provider openai
python3 -m harness.run tasks/001-fizzbuzz
python3 -m harness.run tasks/003-sql-revenue
```

Tareas: `001-fizzbuzz`, `002-edit-bugfix` (herramientas generales); `003-sql-revenue`, `004-sql-denied`,
`006-sql-hr` (SQL gobernado como `analyst` o `hr`); `005-docs-acl` (documentos con control de acceso).
`007-agents-md` pasa solo si el agente sigue el `AGENTS.md` del proyecto.
`008-log-triage` pide la causa de un pico de errores en un log sintético de 2.8 MB.
`009-multi-log-triage` necesita un coordinador que delegue un subagente por cada archivo de log.
`010`–`019` (Milestone 7) agregan preguntas de SQL, pruebas de acceso, documentos, un reporte CSV y un parser.
Cada tarea tiene una solución de referencia (`solution.json`) y una `category`.
`--protocol text` ejecuta el protocolo de texto del Milestone 1 en lugar del tool calling nativo.

Sesiones, identidad y auditoría:

```bash
python3 -m harness.run tasks/006-sql-hr --identity analyst --user maria
python3 -m harness.run --resume <session> --message "Now also ..."
python3 -m harness.sessions list
python3 -m harness.audit query --outcome denied
python3 -m harness.audit verify
```

Contexto: cada ejecución reporta su prompt más grande y los tokens en caché. Las salidas largas de `bash`/`read`
se guardan en `/workspace/.nerv/out/`; por encima del 75% de `--context-window` la conversación se
compacta (`--compaction model|mechanical|off`, `--keep-turns`). `--no-cache` desactiva
el prompt caching de Anthropic.

La salida se ve así:

```
001-fizzbuzz: submitted in 4 steps, 21.3s, 9120 in / 610 out tokens, check PASSED
trajectory: runs/20261115T160102Z_001-fizzbuzz/trajectory.json
```

Otros proveedores: `--provider openai --model gpt-4.1-mini`; cualquier servidor compatible con OpenAI
(OpenRouter, Gemini, vLLM) funciona configurando `OPENAI_BASE_URL`.

Gratis y sin conexión: `--provider ollama` usa un modelo local a través de
[Ollama](https://ollama.com) (primero `ollama pull qwen2.5-coder:7b`). Sin key, sin
créditos. Cambia el modelo con `--model` o `OLLAMA_MODEL`.

NVIDIA: `--provider nvidia` ejecuta `nvidia/nemotron-3.5-lightning-30b-a3b` a través del catálogo de API
de NVIDIA (configura `NVIDIA_API_KEY`). La respuesta llega en streaming; `--show-stream` imprime en vivo el
razonamiento y el texto del modelo, `--no-thinking` desactiva el razonamiento.

Corre los tests: `python3 -m pytest -q` (no necesita Docker)

Comprueba el aislamiento del sandbox contra Docker real (no necesita API key):

```bash
python3 -m harness.selftest
```

## Concurrencia (Milestone 6)

Las tool calls de un turno se ejecutan al mismo tiempo: las herramientas de lectura (`read`, `sql_query`,
`search_docs`) juntas, las de escritura (`write`, `edit`, `bash`) solas, siempre en el orden del modelo.
Una tarea con la herramienta `delegate` le permite al agente iniciar subagentes que trabajan en paralelo, como máximo
`--max-subagents` (por defecto 3) a la vez; sus respuestas regresan combinadas. Los reintentos por rate limit usan
backoff aleatorio para que los agentes en paralelo no reintenten al mismo tiempo.

```bash
python3 -m harness.run tasks/009-multi-log-triage                    # coordinador + 3 subagentes
python3 -m harness.run tasks/009-multi-log-triage --max-subagents 1   # uno a la vez, para comparar
python3 -m harness.run tasks/008-log-triage --parallel off            # tool calls una tras otra
python3 -m harness.bench_concurrency                                 # tabla de speedup, sin API key
```

## Benchmark (Milestone 7)

```bash
python3 -m harness.bench                                    # las 19 tareas, modelo real, Docker
python3 -m harness.bench --tasks 003,01 --repeat 3 --jobs 4 # algunas tareas, 3 ejecuciones cada una, 4 a la vez
python3 -m harness.bench --model-kind oracle --local        # soluciones de referencia: debe dar 19/19
python3 -m harness.bench --model-kind null --local          # agente que no hace nada: debe dar 0/19
python3 -m harness.bench --compare-jobs 1,4 --model-kind oracle --local --oracle-latency 0.3
```

Reporta la tasa de éxito (con un intervalo de confianza del 95%) por tarea y categoría, el costo en USD
(`data/pricing.json`), el tiempo (media, mediana, p95) y el speedup, en `runs/bench/<stamp>/report.md`.

### Resultados (2026-12-13)

Las mismas 19 tareas, sandbox de Docker, una ejecución por tarea, `--jobs 1`.

| | Claude Sonnet 5.5 | Nemotron 3.5 Lightning (NVIDIA) |
|---|---|---|
| Éxito | **18/19 (94.7%)**, IC 95% 75.4%–99.1% | 13/19 (68.4%), IC 95% 46.0%–84.6% |
| Tiempo de la suite | 137 s | 317 s |
| Costo | $0.27 | n/d (sin precio en `data/pricing.json`) |

Medido antes de la corrección al check de la tarea 014, que ambos modelos fallaron solo en el check de redacción (`answer_contains`); los checks de fugas pasaron.
Fallas y detalles: [`docs/DOCUMENTACION.md`](docs/DOCUMENTACION.md), sección 9.9.

El CI ejecuta el benchmark con el oracle en cada push (debe dar 19/19), así que una tarea rota o un
cambio en el harness que rompa algo aparece como un build en rojo.

## Aislamiento del sandbox (Milestone 2)

Cada episodio obtiene un contenedor iniciado con:

| Ajuste | Flag | Por defecto |
|---|---|---|
| Sin red | `--network none` | activado (`--network bridge` para permitirla) |
| Cuota de CPU | `--cpus` | 1.0 |
| Memoria, sin swap | `--memory` = `--memory-swap` | 512m |
| Límite de procesos | `--pids-limit` | 256 |
| Usuario no root | `--user agent` (uid 1000) | activado |
| Sin capabilities de Linux | `--cap-drop ALL`, `no-new-privileges` | activado |
| Sistema de archivos raíz de solo lectura | `--read-only` + tmpfs `/tmp`, `$HOME`; volumen `/workspace` | activado |
| Timeout por comando | `timeout -k 5 N` dentro del contenedor | 60 s (`--timeout`) |

Cámbialos por ejecución: `python3 -m harness.run tasks/001-fizzbuzz --memory 1g --cpus 2 --network bridge`.
Los límites usados se guardan en cada trayectoria bajo `"limits"`.

Cuando se mata un comando, al agente se le dice por qué: un timeout regresa como código de salida
124 con `[harness] command timed out after Ns`; una terminación por falta de memoria regresa como
137 con `[harness] process killed: out of memory`, detectada con el contador
`memory.events` del cgroup del contenedor.

## Cómo funciona el loop (Milestone 1)

1. La instrucción de la tarea es el primer mensaje del usuario; el system prompt pide
   razonamiento más exactamente un bloque ```bash por respuesta.
2. El harness extrae el bloque con una regex. Cero o varios bloques → un
   mensaje de error de formato regresa al modelo y el paso cuenta.
3. El comando se ejecuta vía `docker exec … timeout N bash -lc "<cmd>"` en un contenedor
   que vive durante todo el episodio (el sistema de archivos persiste, el estado del shell no).
4. `<returncode>` y `<output>` regresan como el siguiente mensaje del usuario.
5. El episodio termina con `submit`, al llegar al límite de pasos o con un error de la API.
6. El comando `check` de la tarea se ejecuta en el mismo contenedor; exit 0 = pasa.
7. Todo — mensajes, tiempos por paso, tokens, resultado del check — se escribe en
   `runs/<timestamp>_<task>/trajectory.json`.

## Formato de las tareas

```json
{
  "id": "001-fizzbuzz",
  "instruction": "what the agent should do",
  "check": "shell command; exit 0 means the task was solved",
  "max_steps": 15
}
```

## Milestones

- [x] 1. Loop mínimo + API, parseo de acciones con regex, trayectoria en JSON
- [x] 2. Endurecimiento de Docker (`--network none`, límites de CPU/memoria, timeouts)
- [x] 3. Tool calling nativo con read/write/edit/bash tipadas, `sql_query`, `search_docs`
- [x] 4. Sesiones (JSONL), reanudar, AGENTS.md, identidad, log de auditoría encadenado con hashes
- [x] 5. Contexto: conteo de tokens, volcado de salidas a archivo, compactación, prompt caching
- [x] 6. Concurrencia: tool calls con `asyncio.gather`, subagentes + Semaphore, reintentos por 429
- [x] 7. Evaluación: 15–20 tareas con checks automáticos; tasa de éxito, costo, tiempo, speedup
- [x] 8. GitHub: docker compose, CI con Actions que ejecuta el benchmark, demo

## Licencia

[MIT](LICENSE) · [Traducción al español](LICENSE.es.md) (el texto legal válido es el original en inglés)
