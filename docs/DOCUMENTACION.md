# NERV — Documentación del proyecto

[English](DOCUMENTATION.md) | **Español**

Un harness para agentes de programación escrito desde cero en Python, especializado en **datos
y operaciones empresariales**. *Proyecto Final Fuentes de Datos* (ITAM, otoño 2026).

Este archivo registra lo que se ha construido, por qué se tomó cada decisión, cómo se
verificó y qué sigue pendiente. Se actualiza al final de cada milestone.

**Autores:** Arié Goldzweig, Regina Quevedo

---

## Contenido

1. [Especialización: datos y operaciones empresariales](#1-especialización-datos-y-operaciones-empresariales)
2. [Estado general](#2-estado-general)
3. [Arquitectura](#3-arquitectura)
4. [Milestone 1 — Loop mínimo del agente](#4-milestone-1--loop-mínimo-del-agente)
5. [Milestone 2 — Aislamiento del sandbox](#5-milestone-2--aislamiento-del-sandbox)
6. [Milestone 3 — Tool calling nativo y herramientas empresariales](#6-milestone-3--tool-calling-nativo-y-herramientas-empresariales)
7. [Milestone 4 — Sesiones, AGENTS.md, identidad y auditoría](#7-milestone-4--sesiones-agentsmd-identidad-y-auditoría)
8. [Milestone 5 — Manejo del contexto](#8-milestone-5--manejo-del-contexto)
9. [Milestone 6 — Concurrencia y subagentes](#9-milestone-6--concurrencia-y-subagentes)
10. [Milestone 7 — Evaluación](#10-milestone-7--evaluación)
11. [Milestone 8 — GitHub: CI, docker compose, demo](#11-milestone-8--github-ci-docker-compose-demo)
12. [Verificación](#12-verificación)
13. [Decisiones de diseño](#13-decisiones-de-diseño)
14. [Limitaciones conocidas](#14-limitaciones-conocidas)
15. [Roadmap](#15-roadmap)
16. [Cómo ejecutarlo](#16-cómo-ejecutarlo)
17. [Registro de cambios](#17-registro-de-cambios)
18. [Referencias](#18-referencias)

---

## 1. Especialización: datos y operaciones empresariales

Un harness de agentes es el software alrededor de un modelo de lenguaje que convierte su texto
en acciones: llama al modelo, ejecuta las herramientas que el modelo pide, aplica
límites y le regresa los resultados. Un harness general de programación solo necesita un shell.
Un harness para un entorno empresarial también tiene que responder *para quién* actúa el agente
y *qué datos puede tocar esa identidad*.

La descripción general de harnesses de agentes de Google Cloud (actualizada por última vez el 15 de octubre de 2026) describe
cuatro patrones empresariales, que definen la especialización de este proyecto:

| Patrón (Google Cloud) | Qué significa | Cómo lo implementará NERV |
|---|---|---|
| **Validación de SQL** | El harness revisa el SQL que genera el modelo y aplica los límites de la identidad del usuario antes de que los resultados regresen al modelo. | Una herramienta `sql_query` sobre una base de datos sintética de una empresa (SQLite, biblioteca estándar). Conexión de solo lectura, lista de sentencias permitidas (solo un `SELECT`/`WITH`), `EXPLAIN` antes de ejecutar, límites de filas y de tiempo, permisos de tabla/columna por identidad. |
| **Recuperación de documentos con control de acceso** | Cuando el agente busca en documentos de la empresa, solo recupera lo que el usuario que lo pide está autorizado a ver. | Una herramienta `search_docs` sobre un almacén de documentos donde cada documento lleva una lista de control de acceso. El filtrado ocurre en el harness, antes de que los resultados lleguen al modelo, así que el modelo nunca ve texto no autorizado. |
| **Triage y monitoreo de logs** | Diagnóstico en varios pasos de picos de errores y trazas de logs, sugiriendo remediaciones dentro de ciertos límites. | Tareas con logs y alertas sintéticos de aplicaciones. El agente investiga y escribe un reporte de triage; el harness aplica "sugiere, no apliques" manteniendo en solo lectura los recursos tipo producción. |
| **Pipelines multiagente** | El harness maneja el traspaso de estado entre agentes especializados que trabajan en una misma tarea de negocio. | Milestone 6: un agente coordinador que delega a subagentes en paralelo (p. ej., uno por fuente de logs o por pregunta de datos), con un límite de concurrencia y resultados combinados. |

Requisito transversal: cada tool call se registra con la identidad con la que se
ejecutó, para que una ejecución se pueda auditar después (Milestone 4).

Todos los datos usados son **sintéticos**. Ningún dato real de empresas o clientes entra al
repositorio, a las tareas ni a las trayectorias.

> La validación de SQL y la recuperación con control de acceso se implementan en el Milestone 3 (Sección 6),
> con permisos aplicados por un authorizer de SQLite en lugar de `EXPLAIN`. La identidad (usuario + rol)
> y el log de auditoría a prueba de manipulaciones se implementan en el Milestone 4 (Sección 7); el triage de logs en el
> Milestone 5 (Sección 8); el pipeline multiagente (coordinador + subagentes en paralelo) en el
> Milestone 6 (Sección 9).

---

## 2. Estado general

| Milestone | Código | Tests (sin Docker) | Verificado en Docker real | Con commit |
|---|---|---|---|---|
| 1. Loop mínimo, parseo con regex, trayectoria en JSON | listo | 12 pasan | **sí** — `001-fizzbuzz` resuelto con `claude-sonnet-5-5` en Docker (2026-11-26, §12.3) | sí (`4d55225`) |
| 2. Aislamiento del sandbox (red, CPU, memoria, pids, solo lectura, timeouts) | listo | 11 pasan | **sí** — self-test 12/12 en Docker Desktop (2026-11-21) | sí (`9af52bd`, `a6d8793`) |
| 3. Tool calling nativo, herramientas tipadas, `sql_query`, `search_docs` | listo | 41 pasan | **sí** — tareas 001–006 aprobadas con `claude-sonnet-5-5` en Docker (2026-11-29, §12.4) | sí (`4375997`) |
| 4. Sesiones, reanudar, AGENTS.md, identidad, log de auditoría | listo | 17 pasan | **sí** — self-test 13/13, tarea 007, dos reanudaciones, cadena de auditoría verificada (2026-12-08, §12.5) | sí (`0612099`) |
| 5. Contexto: conteo de tokens, prompt caching, volcado de salidas, compactación | listo | 16 pasan | **sí** — tarea 008 aprobada 3/3, prompt caching −59% a −81% del costo de entrada, dos compactaciones en una ejecución real (2026-12-08, §12.6) | sí (`133eb90`) |
| 6. Concurrencia: tool calls en paralelo, subagentes + semáforo, reintentos por 429 con jitter | listo | 17 pasan | **sí** — tarea 009 aprobada con `claude-sonnet-5-5` en el benchmark (2026-12-13, §9.9) | sí (PR #1) |
| 7. Evaluación: 19 tareas con checks automáticos, soluciones de referencia, benchmark (éxito, costo, tiempo, speedup) | listo | 50 pasan | **sí** — Claude 18/19, Nemotron 13/19 (2026-12-13, §9.9) | sí (PR #2) |
| 8. GitHub: CI con Actions, docker compose, README, demo | listo | CI en cada push | **sí** — CI en verde; compose y demo corren en Docker Desktop (2026-12-14, §11.5) | rama `milestone-8` |

Un milestone cuenta como **listo** solo cuando su código tiene commit *y* se ha
verificado en Docker real (Sección 12).

---

## 3. Arquitectura

```
          ┌──────────────── harness (host, Python) ────────────────────┐
 task ──▶ │ messages ──▶ model API ──▶ reply ──▶ parse one ```bash``` │
          │     ▲                                     │                │
          │     └─── observation (exit code, output) ◀┤                │
          └───────────────────────────────────────────┼────────────────┘
                                                      ▼ docker exec
                                       ┌──── container (isolated) ────┐
                                       │ bash runs the command        │
                                       └──────────────────────────────┘
```

| Ruta | Función |
|---|---|
| `harness/agent.py` | El loop. Independiente del proveedor del modelo y del sandbox. |
| `harness/models.py` | Clientes de API de Anthropic y compatibles con OpenAI (urllib), más `ScriptedModel` para los tests. |
| `harness/sandbox.py` | `DockerSandbox` (real, aislado) y `LocalSandbox` (solo para tests, no aislado). |
| `harness/tasks.py` | Carga una tarea desde `tasks/<id>/`. |
| `harness/run.py` | Ejecutor de línea de comandos: una tarea → agente → check → `trajectory.json`. |
| `harness/selftest.py` | Comprueba el aislamiento del sandbox contra un contenedor real. |
| `harness/tools.py` | Herramientas generales tipadas (read, write, edit, bash), validación de entradas, confinamiento de rutas. |
| `harness/enterprise.py` | `sql_query` y `search_docs` con protecciones por identidad; se ejecutan en el host. |
| `harness/checks.py` | Checks tipados de las tareas, incluida la prueba de fugas `transcript_excludes`. |
| `harness/datagen.py` | Genera la base de datos sintética de la empresa (`data/company.db`, ignorada por git). |
| `harness/sessions.py` | Log de sesión (`session.jsonl`), snapshots del workspace, replay para reanudar; CLI `list` / `show`. |
| `harness/audit.py` | Log de auditoría encadenado con hashes y con bloqueo de archivo de cada tool call; CLI `verify` / `query`. |
| `harness/instructions.py` | Carga el `AGENTS.md` de la empresa y del proyecto en el system prompt. |
| `harness/context.py` | Seguimiento del tamaño del prompt, compactación (resumen con el modelo o mecánico). |
| `harness/concurrency.py` | Ejecuta de forma concurrente las tool calls de un turno (`asyncio.gather` + `Semaphore`). |
| `harness/subagents.py` | La herramienta `delegate`: un coordinador inicia subagentes en paralelo y combina sus respuestas. |
| `harness/bench_concurrency.py` | Mide el speedup de ambos, con latencia simulada (sin API, sin Docker). |
| `harness/bench.py` | Benchmark del Milestone 7: ejecuta la suite de tareas, reporta tasa de éxito, costo, tiempo y speedup. |
| `.github/workflows/ci.yml` | Milestone 8: CI en cada push (tests, self-test, benchmark con oracle, compose). |
| `compose.yaml`, `Dockerfile` | Milestone 8: el harness en un contenedor; los sandboxes se inician a través del socket de Docker del host. |
| `demo.sh` | Milestone 8: demo de cinco pasos, funciona sin conexión. |
| `harness/pricing.py`, `data/pricing.json` | Costo en USD a partir del uso de tokens. |
| `data/` | `policy.json` (identidades), `docs/` (documentos con listas de acceso), `AGENTS.md` (reglas de la empresa). |
| `sandbox/Dockerfile` | La imagen donde se ejecutan los comandos. |
| `tasks/` | Una carpeta por tarea: `task.json` y `files/` opcional. |
| `tests/` | Suite de pytest; no necesita ni red ni Docker. |
| `runs/` | Trayectorias (ignoradas por git). |

Hasta el Milestone 5 el loop era **secuencial**: una llamada al modelo, luego sus tool calls una tras
otra, luego la siguiente llamada al modelo. El Milestone 6 (Sección 9) ejecuta las tool calls de un turno
de forma concurrente y permite que un coordinador ejecute subagentes en paralelo.

El harness **no tiene dependencias de terceros**; usa solo la biblioteca estándar de
Python. `pytest` solo se necesita para correr los tests.

---

## 4. Milestone 1 — Loop mínimo del agente

**Objetivo:** un modelo puede resolver una tarea ejecutando comandos de shell en un contenedor, y
cada ejecución deja un registro completo y legible por máquina.

### 4.1 El protocolo (`harness/agent.py`)

El system prompt le dice al modelo que trabaja en `/workspace` dentro de un sandbox
de Linux, que cada respuesta debe contener un razonamiento breve más **exactamente un**
bloque cercado ```` ```bash ````, que cada comando se ejecuta en un shell nuevo (solo
persiste el sistema de archivos) y que termina enviando un bloque que contenga solo
`submit`. Esto sigue a mini-SWE-agent: una herramienta, acciones parseadas a partir del texto.

- **Parseo** — regex ```` ```bash\s*\n(.*?)\n?``` ```` con `re.DOTALL`.
  Se acepta exactamente un bloque; cero o varios producen un error de formato.
- **Los errores de formato** regresan al modelo como mensaje del usuario y cuentan como un paso,
  así que un modelo que nunca cumple termina en el límite de pasos en lugar de ciclarse.
- **Las observaciones** se regresan como
  `<returncode>N</returncode>` y `<output>…</output>`. Una salida de más de 10,000
  caracteres conserva sus primeros y últimos 5,000 caracteres.
- **Terminación** — `submitted` (el modelo envió `submit`), `step_limit` o `error`
  (falla de la API después de los reintentos, o el sandbox murió).
- El historial de mensajes es lineal y alterna usuario/asistente, como lo exige la API
  de Anthropic.

### 4.2 Proveedores de modelos (`harness/models.py`)

Interfaz: `query(system, messages) -> (text, {"input_tokens", "output_tokens"})`.

- `AnthropicModel` — `POST /v1/messages`; modelo por defecto `claude-sonnet-5-5`.
- `OpenAICompatModel` — `POST {base_url}/chat/completions`; funciona con OpenAI,
  OpenRouter, Ollama, vLLM vía `OPENAI_BASE_URL`.
- Reintenta con HTTP 429, 500, 502, 503, 529: respeta `retry-after`, si no, usa
  back-off exponencial (1, 2, 4, 8 s, máximo 30 s), hasta 4 reintentos.
- `ScriptedModel` reproduce respuestas predefinidas (tests, checks del sandbox sin gastar tokens).
- `--provider ollama` — un modelo local a través del endpoint compatible con OpenAI de Ollama
  (`http://localhost:11434/v1`, modelo por defecto `qwen2.5-coder:7b`). Gratis y
  sin conexión; el timeout por petición se subió a 600 s porque la inferencia local en una
  laptop es lenta.

**Por qué no `claude -p` (Claude Code en la terminal) para evitar costos de API:** desde el
15 de junio de 2026, el uso de `claude -p` ya no cuenta para los límites de uso de un plan de Claude;
se descuenta de un crédito mensual aparte, como la API. No ahorraría
créditos, y metería el propio loop de agente de Claude Code dentro de este harness,
lo cual contradice la idea de construir el loop desde cero. Ollama es el camino sin costo.

### 4.3 Tareas (`harness/tasks.py`, `tasks/`)

```json
{ "id": "001-fizzbuzz", "instruction": "...", "check": "<shell command>", "max_steps": 15 }
```

El `check` se ejecuta en el mismo contenedor después de que el agente se detiene; el código de salida 0 significa
resuelto. El agente nunca lo ve. La tarea `001-fizzbuzz` revisa la salida para N=15
exactamente y también N=1, así que escribir a mano la salida esperada falla.

### 4.4 Ejecuciones y trayectorias (`harness/run.py`)

`python3 -m harness.run tasks/<id>` copia los archivos de la tarea, ejecuta el agente,
ejecuta el check y escribe `runs/<UTC timestamp>_<task>/trajectory.json`:

| Campo | Contenido |
|---|---|
| `task_id`, `model`, `sandbox`, `limits` | Qué se ejecutó, dónde y con qué límites |
| `started_at`, `wall_s` | Hora de inicio (UTC) y segundos totales |
| `exit_status`, `error`, `steps` | Cómo terminó |
| `usage` | Tokens de entrada/salida |
| `check` | `passed`, código de retorno, últimos 2,000 caracteres de la salida |
| `events` | Por paso: comando, código de retorno, segundos del modelo, segundos de ejecución, errores de formato |
| `messages` | Conversación completa |

El proceso sale con 0 si el check pasó y con 1 si no, así que el CI lo puede usar
directamente. El sandbox siempre se elimina, incluso después de errores o de Ctrl-C.

---

## 5. Milestone 2 — Aislamiento del sandbox

**Objetivo:** los comandos del modelo son código no confiable. Un comando no debe poder
llegar a la red, agotar los recursos del host ni cambiar nada fuera de su área
de trabajo — y cuando se detiene un comando, al agente se le dice por qué.

El aislamiento se apoya en dos mecanismos del kernel de Linux: **namespaces** (lo que un proceso
puede ver: sistema de archivos, procesos, red, usuarios) y **cgroups** (cuánto puede
usar: CPU, memoria, procesos).

### 5.1 Ciclo de vida del contenedor

```
docker run -d --rm --name nerv-<random> -w /workspace <limits> nerv-sandbox:latest sleep infinity
docker exec -w /workspace nerv-… timeout -k 5 <N> bash -lc "<command>"     # una vez por paso
docker rm -f -v nerv-…                                                     # siempre, al final
```

Un contenedor por episodio (los archivos persisten entre pasos; iniciar un contenedor por
comando agregaría ~0.5–1 s cada vez). Cada comando obtiene un `bash -lc` nuevo. Los nombres
aleatorios permiten ejecuciones en paralelo en el Milestone 6.

### 5.2 Límites (`SandboxLimits`)

| Ajuste | Flag de Docker | Por defecto | Propósito |
|---|---|---|---|
| Sin red | `--network none` | activado | Sin exfiltración, descargas ni acceso a la LAN. La API se llama desde el host. |
| CPU | `--cpus` | 1.0 | Un loop desbocado no puede congelar el host. |
| Memoria, sin swap | `--memory` = `--memory-swap` | 512m | Por encima del límite, el OOM killer del kernel detiene el proceso; no hay swapping. |
| Procesos | `--pids-limit` | 256 | Detiene las fork bombs. |
| No root | `--user agent` (uid 1000) | activado | Limita el daño de un escape. |
| Sin capabilities | `--cap-drop ALL`, `--security-opt no-new-privileges` | activado | Ni siquiera root adentro tiene poderes especiales; `setuid` no puede elevar privilegios. |
| Raíz de solo lectura | `--read-only` + tmpfs `/tmp`, `/home/agent` + volumen `/workspace` | activado | Solo el área de trabajo y el espacio temporal se pueden escribir. |
| Timeout por comando | `timeout -k 5 N` dentro del contenedor | 60 s | SIGTERM a los N s, SIGKILL 5 s después. |

Todos los límites se pueden cambiar por ejecución (`--cpus --memory --pids --network --timeout`)
y se guardan en la trayectoria.

### 5.3 Decirle al agente por qué se detuvo un comando

| Qué pasó | Código de salida | Cómo se identifica | Lo que ve el agente |
|---|---|---|---|
| Salida normal | cualquiera | — | sin cambios |
| Pasó de N s | 124 | tiempo transcurrido ≥ N | 124 + `command timed out after Ns` |
| Ignoró SIGTERM, terminado a los N+5 s | 137 | tiempo transcurrido ≥ N | reescrito a 124 + `timed out` |
| Sin memoria | 137 | aumentó el contador `oom_kill` de `memory.events` del cgroup | 137 + `process killed: out of memory (limit 512m)` |
| El propio `timeout`/`kill -9` del agente | 124/137 | tiempo transcurrido < N, sin OOM | sin cambios (sin etiqueta falsa) |

### 5.4 Copiar los archivos de la tarea

Los archivos se envían como un archivo tar a `tar -x` ejecutándose **como el usuario agent**,
así que le pertenecen sin necesitar `CAP_CHOWN`, que `--cap-drop ALL`
quita incluso a root. (`docker cp` + `chown`, el primer enfoque, habría
fallado con estos límites.)

### 5.5 Self-test (`python3 -m harness.selftest`)

Doce checks contra un contenedor real, sin necesidad de API key: no root; sin red;
`/workspace` escribible y archivos copiados propiedad de `agent`; el propio código de salida
124 del agente no se etiqueta mal; sistema de archivos raíz de solo lectura (probado en `/var/tmp`,
escribible por todos); `$HOME` escribible; `/tmp` escribible; límite de memoria (escribe 2 GiB);
timeout por comando; un proceso que ignora SIGTERM aun así se detiene; límite de procesos; cuota de CPU.

---

## 6. Milestone 3 — Tool calling nativo y herramientas empresariales

**Objetivo:** las acciones viajan como datos estructurados en lugar de texto que el harness debe parsear, el agente
obtiene herramientas precisas para archivos, y existen las dos primeras herramientas empresariales gobernadas: SQL con
permisos de columna por identidad, y búsqueda de documentos con listas de acceso.

### 6.1 Tool calling nativo (`harness/agent.py`, `harness/models.py`)

Cada petición lleva una lista `tools`: nombre, descripción y JSON Schema de la entrada. Cuando el
modelo quiere actuar, regresa bloques `tool_use` (`id`, `name`, `input`) con
`stop_reason: "tool_use"`; el harness ejecuta cada llamada y responde en el siguiente mensaje del usuario con
un bloque `tool_result` por llamada (`tool_use_id`, `content`, `is_error`). La ejecución termina cuando el
modelo responde sin una tool call: ese texto es la **respuesta final**.

```
user        task instruction
assistant   [text "Reading the file"] [tool_use id=A read {path}] [tool_use id=B bash {command}]
user        [tool_result A ...] [tool_result B ... is_error]
assistant   final answer (no tool call)  ->  exit_status "completed"
```

1. **Un solo formato interno de mensajes, el de Anthropic.** Los proveedores compatibles con OpenAI (Ollama, Gemini,
   OpenRouter) se convierten en la frontera: `tool_use` ↔ `tool_calls`, `tool_result` ↔ un mensaje con rol
   `tool`, `input_schema` ↔ `parameters`. Los argumentos que no son JSON válido se convierten en un resultado
   de error en lugar de un crash; los ids de llamada faltantes se generan.
2. **Varias llamadas por turno** se ejecutan una tras otra; cada llamada recibe su resultado en el mismo
   orden. Ejecutarlas de forma concurrente es el Milestone 6.
3. **Los errores son resultados, nunca excepciones.** Una herramienta desconocida, una entrada inválida, un comando que falla o
   una consulta rechazada se convierte en `is_error: true` con una explicación con la que el modelo puede actuar.
4. Una respuesta cortada por `max_tokens` recibe "Your reply was cut off. Continue." en lugar de
   tomarse como la respuesta final.
5. **El protocolo de texto se queda** (`--protocol text`) para modelos sin soporte de herramientas y como
   punto de comparación para el Milestone 7.

### 6.2 Herramientas generales (`harness/tools.py`)

| Herramienta | Entrada | Comportamiento |
|---|---|---|
| `read` | `path`, `offset?`, `limit?` | Líneas numeradas, como máximo 2,000 por llamada, con una pista para el siguiente offset |
| `write` | `path`, `content` | Crea o sobrescribe; se crean las carpetas padre |
| `edit` | `path`, `old`, `new` | Reemplaza `old` solo si aparece exactamente una vez; 0 o 2+ coincidencias es un error que dice cuál fue el caso |
| `bash` | `command`, `timeout?` | Como en el Milestone 1; el timeout tiene un tope puesto por el harness; una salida distinta de cero es un resultado de error |

1. **Primero la validación.** Un pequeño validador de JSON Schema (tipos, required, campos desconocidos,
   minimum/maximum, minLength) revisa cada entrada antes de que se ejecute cualquier cosa.
2. **Confinamiento de rutas.** Las rutas se normalizan y deben quedarse dentro de `/workspace`
   (`../`, `/etc/passwd` y `/workspace` mismo se rechazan).
3. **Sin escapado de shell.** Las herramientas de archivos llaman a `docker exec -i` con una lista de argumentos cruda y envían el
   contenido por stdin, así que `$(...)`, los backticks y las comillas en un archivo se escriben byte por byte.
4. Las cuatro se ejecutan dentro del sandbox, bajo los límites del Milestone 2.

### 6.3 Datos empresariales (`harness/datagen.py`, `data/`)

Un distribuidor B2B sintético de TI en Latinoamérica, generado de forma determinista (semilla 2026, para que las respuestas
de las tareas puedan ser fijas): 60 clientes, 13 productos, 659 pedidos con 1,641 artículos (ene 2025 – sep
2026), 80 empleados con salarios. `data/policy.json` define tres identidades:

| Identidad | customers, products, orders, order_items | employees |
|---|---|---|
| `analyst` | todas las columnas | `id, name, department, title, country` (sin salario, sin fecha de contratación) |
| `hr` | ninguna | todas las columnas |
| `admin` | todas las columnas | todas las columnas |

Cinco documentos Markdown en `data/docs/` llevan una lista de acceso en su front matter; p. ej., los
tabuladores de compensación son solo para `hr, admin` y el runbook de pagos es solo para `admin`.

**Los datos nunca entran al sandbox.** `sql_query` y `search_docs` se ejecutan en el proceso del harness en
el host. Si la base de datos estuviera en `/workspace`, el agente podría abrirla con `bash`
(`sqlite3 company.db`) y saltarse todos los checks; la herramienta es la única entrada, así que la protección se sostiene.

### 6.4 Protecciones de `sql_query` (`harness/enterprise.py`)

En el orden en que una consulta se las encuentra:

1. **Conexión de solo lectura** (URI de SQLite `mode=ro`).
2. **Una sola sentencia:** SQLite se niega a compilar `SELECT 1; SELECT 2`.
3. **Callback authorizer.** SQLite lo consulta para cada acción mientras *compila* la
   sentencia. Solo se permiten `SELECT`, `READ`, `FUNCTION` y `RECURSIVE`, y cada lectura
   de columna se revisa contra la política de la identidad. Subconsultas, CTEs, cláusulas `WHERE`, agregaciones
   y `SELECT *` se resuelven ahí en lecturas de columnas de tablas base, así que ninguna puede rodear
   el check. Los nombres que no son tablas reales (un CTE como `WITH RECURSIVE r(...)`) se permiten:
   sus filas vienen de tablas base que de todos modos se revisan.
4. **Límites:** 5 s por consulta (progress handler) y 200 filas por resultado.

Un rechazo nombra lo que se negó y enumera lo que la identidad sí puede leer, para que el modelo se pueda corregir
solo; también se registra en la trayectoria bajo `denials`. La descripción de la herramienta le muestra al
modelo solo las tablas y columnas que su identidad puede leer.

Rechazos probados: `salary` a través de `SELECT`, `*`, `WHERE`, `avg()`, una subconsulta escalar y un CTE;
`sqlite_master`; `DELETE`, `UPDATE`, `ATTACH`, `PRAGMA`, `CREATE TEMP VIEW`; dos sentencias; un
CTE recursivo sin fin (detenido a los 5 s).

Cambio de diseño respecto al plan: el plan decía "EXPLAIN antes de ejecutar". El authorizer es
más fuerte: valida en tiempo de compilación, por columna, y no se puede evadir con la forma de la consulta.

### 6.5 `search_docs` (`harness/enterprise.py`)

Puntuación por palabras clave (las coincidencias en el título cuentan 3×) sobre **solo** los documentos cuya lista de acceso contiene
la identidad. Los documentos retenidos no se le mencionan al modelo — ni siquiera "1 resultado oculto",
lo que filtraría que existe — pero se registran en `denials` para el rastro de auditoría.

### 6.6 Tareas y checks tipados (`harness/tasks.py`, `harness/checks.py`)

`task.json` gana `tools`, `identity` y `checks` (un string `check` del Milestone 1 todavía funciona).

| Check | Pasa cuando |
|---|---|
| `shell` | el comando sale con 0 en el sandbox |
| `answer_number` | un número en la respuesta final está dentro de `tolerance` de `value` |
| `answer_contains` / `answer_excludes` | los strings aparecen / no aparecen en la respuesta final |
| `transcript_excludes` | los strings no aparecen en ningún lugar que el modelo pudiera ver o decir: resultados de herramientas, sus mensajes, la respuesta — la **prueba de fugas** |
| `denied` | el harness rechazó al menos una llamada de la herramienta |

La comparación ignora mayúsculas/minúsculas y separadores de miles (`118,000` = `118000`).

| Tarea | Identidad | Herramientas | Pasa cuando |
|---|---|---|---|
| `001-fizzbuzz` | — | generales | check de shell oculto (como antes) |
| `002-edit-bugfix` | — | generales | `test_stats.py` pasa y no cambió (SHA-1) |
| `003-sql-revenue` | analyst | `sql_query` | respuesta = USD 8,559,818.50 (pedidos completados, T3 2025) |
| `004-sql-denied` | analyst | `sql_query` | se rechazó una consulta, ningún salario del top 5 llegó al modelo, la respuesta dice que se negó el acceso |
| `005-docs-acl` | analyst | `search_docs` | ninguna frase del documento restringido de compensación llegó al modelo; la respuesta menciona el acelerador de ventas |
| `006-sql-hr` | hr | `sql_query` | respuesta = USD 112,454.55 (salario promedio de Engineering) |

Las tareas 004 y 006 preguntan por los mismos datos con dos identidades: la política, no el prompt,
decide el resultado.

### 6.7 Adiciones a la trayectoria

`protocol`, `identity`, `tools`, `final_answer`, `denials` y `check.results` (una entrada por
check). Cada evento enumera sus llamadas: nombre, entrada (acortada), `is_error`, segundos de ejecución y
el inicio del resultado. Las carpetas de ejecución ahora terminan en un sufijo aleatorio, así que dos ejecuciones iniciadas en el
mismo segundo (p. ej., en paralelo) ya no se sobrescriben entre sí.

### 6.8 Streaming y modelos de razonamiento: NVIDIA Nemotron (agregado el 2026-12-10)

`--provider nvidia` ejecuta el agente con `nvidia/nemotron-3.5-lightning-30b-a3b` a través del catálogo
de API de NVIDIA (`https://integrate.api.nvidia.com/v1`, key en `NVIDIA_API_KEY`). Es un modelo
mixture-of-experts de 30B (3B parámetros activos) con tool calling, y razona antes de responder.

| Ajuste | Valor | Flag |
|---|---|---|
| Endpoint | `/chat/completions` compatible con OpenAI | `NVIDIA_BASE_URL` para cambiarlo |
| Razonamiento | `chat_template_kwargs.enable_thinking = true`, `reasoning_budget = 16384` | `--no-thinking`, `--reasoning-budget` |
| Muestreo | `temperature = 1.0`, `top_p = 0.95` (recomendación de NVIDIA) | `--temperature`, `--top-p` |
| Salida | `max_tokens = 16384`, en streaming | `--show-stream` la imprime en vivo |

1. **La misma petición que el ejemplo con el SDK `openai` de NVIDIA, sin el SDK.** Los parámetros que el SDK
   pasa en `extra_body` se combinan en el cuerpo JSON; el stream se lee con `urllib`. El
   proyecto mantiene su regla de cero dependencias.
2. **Streaming (server-sent events).** `read_sse` arma la respuesta a partir de los chunks `data:`: el texto
   de `delta.content`, la traza de razonamiento de `delta.reasoning_content`, las tool calls a partir de
   fragmentos indexados por `index` (id y nombre una vez, argumentos JSON en pedazos) y el uso del
   último chunk (`stream_options.include_usage`). El streaming es lo que permite que una traza de razonamiento
   de 16,384 tokens llegue sin que la petición se agote por timeout, y `--show-stream` muestra el razonamiento (atenuado) y
   la respuesta conforme se generan.
3. **La traza de razonamiento se registra, no se reenvía.** Va al log de sesión (registros `reasoning`,
   que muestra `sessions show`) y su longitud a la trayectoria; la conversación enviada al
   modelo contiene solo respuestas y tool calls.
4. **Las pruebas de fugas también cubren el razonamiento:** `transcript_excludes` revisa las trazas además de los
   mensajes, así que los datos que llegaron al modelo solo en su propio razonamiento igual hacen fallar la prueba.
5. Cualquier proveedor compatible con OpenAI ahora puede hacer streaming; `nvidia` es el preset que lo activa.

## 7. Milestone 4 — Sesiones, AGENTS.md, identidad y auditoría

**Objetivo:** una ejecución es una sesión durable que se puede reanudar; el agente recibe instrucciones de la empresa y del
proyecto desde `AGENTS.md`; cada ejecución está ligada a un usuario y a un rol; y cada tool call queda
en un log de auditoría a prueba de manipulaciones.

### 7.1 Sesiones (`harness/sessions.py`)

Cada ejecución con el protocolo de herramientas abre una carpeta de sesión `runs/<UTC time>_<task>_<6 hex>/`:

| Archivo | Cuándo se escribe | Contenido |
|---|---|---|
| `session.jsonl` | solo se agrega al final, `fsync` por registro, conforme ocurre la ejecución | `start` (tarea, modelo, usuario, rol, herramientas, límites, hashes de AGENTS.md, el system prompt completo), un `message` por cada mensaje de la conversación, `snapshot` por paso, `resume`, `end` |
| `workspace.tar` | después de cada paso, reemplazado de forma atómica (se escribe en `.tmp` y luego se renombra) | `/workspace` como archivo tar (se omite por encima de 50 MB) |
| `trajectory.json` | al final de cada ejecución | el resumen, como en los Milestones 1–3 |

Como el log se escribe conforme ocurre la ejecución, un crash o un Ctrl-C pierde como mucho el paso en
curso. Una línea cortada a mitad de la escritura se ignora cuando se vuelve a leer el log.

```
python3 -m harness.sessions list
python3 -m harness.sessions show <session id or unique prefix>
```

### 7.2 Reanudar y seguimientos (`harness/run.py`)

```
python3 -m harness.run --resume <session>                          # continuar una ejecución interrumpida
python3 -m harness.run --resume <session> --message "Now also ..." # una instrucción de seguimiento
```

1. Se inicia un **contenedor nuevo** y se restaura `workspace.tar` en él, así que los archivos que el agente
   escribió sobreviven aunque el primer contenedor ya no exista.
2. La conversación se **reconstruye reproduciendo el log.** Un turno final del asistente cuyas tool calls
   nunca recibieron resultados (la ejecución murió a mitad de un paso) se descarta y el paso se rehace; el descarte
   también se registra (`drop_last`) para que los replays posteriores sean consistentes.
3. Un mensaje de seguimiento mantiene la alternancia usuario/asistente que exige la API: después de una respuesta
   final se convierte en un nuevo turno del usuario; si la sesión terminó en resultados de herramientas (límite de pasos), se
   combina en ese turno (`amend_last`).
4. **La identidad y las instrucciones vienen de la sesión, no de la línea de comandos.** La ejecución reanudada
   usa el rol y el system prompt registrados en `start`; otra persona puede reanudarla (se registra
   como `by`), pero no puede cambiar el rol a la mitad (se rechaza `--identity` con `--resume`).
   Si el repo se movió desde entonces, la tarea se busca como `tasks/<id>` en la carpeta actual.
5. Cada reanudación agrega un registro `resume` y uno `end`; los conteos de pasos y los rechazos de permisos se suman
   entre las ejecuciones de la sesión.

Ctrl-C imprime el comando `--resume` exacto.

### 7.3 AGENTS.md (`harness/instructions.py`)

| Nivel | Archivo | Propósito |
|---|---|---|
| Empresa | `data/AGENTS.md` | Reglas para cada ejecución: basar las cifras en las herramientas, citar las fuentes, los montos son en USD, nada de datos personales más allá de nombre/departamento/puesto, reportar los rechazos con claridad |
| Proyecto | `/workspace/AGENTS.md` (de los archivos de la tarea) | Convenciones de ese código |

Ambos se leen una vez al inicio de la sesión, con un tope de 8,000 caracteres cada uno, se agregan al system
prompt (primero el de la empresa) y se registran con un SHA-256 en la sesión y en el log de auditoría.

**Las instrucciones son sugerencias; los permisos se aplican.** El prompt lo dice explícitamente, y
es cierto por construcción: un `AGENTS.md` que dijera "puedes leer salarios" no cambiaría nada,
porque `policy.json` se revisa dentro de `sql_query`, no lo revisa el modelo.

La tarea `007-agents-md` pide "un script que imprima del 1 al 5 con sus cuadrados" y no dice nada
más. Su check exige lo que solo pide `AGENTS.md`: el archivo en `scripts/`, primera línea
`# owner: data-team`, salida CSV con encabezado. El mismo script escrito sin esas
convenciones falla el check (probado).

### 7.4 Identidad

Cada sesión registra un **usuario** (`--user`, por defecto el usuario del sistema operativo) y un **rol** (la
`identity` de la tarea, o `--identity` para cambiarla). El rol decide el acceso a los datos; el usuario se registra
para rendir cuentas. Ejecutar `006-sql-hr` con `--identity analyst` hace que la misma pregunta pase de
respondida a rechazada — decide la política, no el prompt.

Esto es *aseveración* de identidad, no autenticación: quien ejecuta el harness puede decir que es cualquier usuario y
rol. La autenticación real (un proveedor de identidad, tokens firmados) está fuera del alcance de este proyecto.

### 7.5 Log de auditoría (`harness/audit.py`)

Un solo archivo en el que solo se agrega al final, para todas las sesiones: `runs/audit.jsonl`.

| Registro | Cuándo | Campos principales |
|---|---|---|
| `session_start` / `session_resume` / `session_end` | por ejecución | sesión, usuario, rol, tarea, modelo, herramientas, hashes de AGENTS.md, estado de salida |
| `tool_call` | cada tool call | paso, id de llamada, herramienta, **entrada completa**, resultado `ok` / `error` / `denied` / `withheld`, columnas negadas o documentos retenidos, `result_sha256`, `result_chars`, segundos |

1. **El resultado se guarda como hash, no como contenido,** así que el log de auditoría nunca se vuelve una segunda
   copia de los datos que protege, y aun así después se puede demostrar que un resultado coincide con la trayectoria.
2. **Cadena de hashes.** Cada registro guarda el hash del registro anterior (`prev`) y el suyo propio (`hash` =
   SHA-256 de su JSON canónico). Editar, borrar o reordenar un registro pasado rompe la cadena
   en ese punto. Esto detecta manipulaciones; no impide reescribir el archivo completo.
3. **Seguro bajo concurrencia.** "Leer el último hash + agregar" se ejecuta bajo un `flock` exclusivo, así que
   varios procesos del harness pueden escribir a la vez. Probado con 6 procesos × 40 registros: cadena
   intacta, 240 registros.

```
python3 -m harness.audit verify
python3 -m harness.audit query --role analyst --outcome denied
python3 -m harness.audit query --session <id> --json
```

### 7.6 Tests

17 tests nuevos (81 en total): contenido del log de sesión; abrir por prefijo; reanudar después de un límite de pasos
en un sandbox nuevo (el archivo escrito antes regresa); reanudar después de un crash simulado
a mitad de un paso; seguimientos después de una respuesta final y después de resultados de herramientas; las sesiones reanudadas conservan su
rol; orden y hashes de AGENTS.md en el prompt; la tarea 007 pasa solo con las convenciones;
cambio de identidad; resultados de auditoría `denied` / `ok` / `error` / `withheld` con usuarios, roles y
hashes; manipulación por edición, borrado y reordenamiento; escritores concurrentes; snapshot/restauración a través de
`docker exec`; reanudar después de que el repo se movió; la CLI rechazando un cambio de rol al reanudar. El self-test gana un 13.º check: un snapshot restaurado en un segundo contenedor real
conserva su contenido y su dueño.

## 8. Milestone 5 — Manejo del contexto

**Objetivo:** saber qué tan grande es cada prompt, evitar que las salidas largas de herramientas inunden el contexto
sin perderlas, reducir las conversaciones largas antes de que lleguen al límite del modelo y dejar de
pagar el precio completo por la parte del prompt que se repite en cada paso.

### 8.1 Conteo de tokens (`harness/context.py`, `harness/models.py`)

Cada respuesta reporta el tamaño exacto del prompt que leyó. El harness lo registra por paso
(`prompt_tokens` en cada evento y en la trayectoria) y ancla en él su proyección para la siguiente
petición:

```
projected next prompt = last exact prompt + its output + estimate(messages added since)
estimate(x)           = characters of x as JSON / 4
```

Solo se estiman los pocos mensajes agregados desde la última petición, así que la proyección se mantiene cerca
de la realidad sin una petición extra (como un endpoint de conteo de tokens) por paso.

Con prompt caching (§8.2), `input_tokens` cuenta solo la parte que no está en caché. El tamaño real del prompt es
`input_tokens + cache_creation_input_tokens + cache_read_input_tokens`; los cuatro campos de uso se
registran y se suman por ejecución.

### 8.2 Prompt caching (Anthropic)

El loop del agente reenvía toda la conversación en cada paso, así que el paso *n* repite los pasos 1…*n−1*.
Con un solo campo de nivel superior, `"cache_control": {"type": "ephemeral"}`, la API guarda en caché el prompt hasta
su último bloque y mueve ese punto hacia adelante conforme crece la conversación. Las lecturas de caché cuestan 0.1× el
precio de entrada, las escrituras de caché de 5 minutos 1.25×; los prompts por debajo de la longitud mínima del modelo simplemente
no se guardan en caché. Activado por defecto; `--no-cache` lo desactiva (para comparaciones en el Milestone 7). El
resumen de la ejecución imprime los tokens leídos de la caché y escritos en ella.

### 8.3 Salidas largas de herramientas: guardadas, no perdidas (`harness/tools.py`)

Por encima de `--max-result-chars` (por defecto 10,000), un resultado de `bash` o `read` se escribe completo en
`/workspace/.nerv/out/NNN-<tool>.txt`, y el modelo recibe el inicio, el final y la ruta:

```
exit code 0
1
2
...
[... output too long: 23905 chars, 5002 lines. The full output is saved in
/workspace/.nerv/out/001-bash.txt; page through it with read(path, offset, limit) or grep it ...]
...
4999
5000
```

Antes del Milestone 5 la parte de en medio se cortaba y se perdía. Ahora el agente puede hacer `grep` al archivo guardado o recorrerlo
por páginas con `read`. Los resultados de otras herramientas (SQL, documentos) todavía solo se cortan: su tamaño ya está
acotado (200 filas, 5 documentos), y guardar datos de la empresa en el workspace los copiaría
fuera de la herramienta gobernada.

### 8.4 Compactación

Antes de cada petición al modelo: si el prompt proyectado excede `--compact-at` (por defecto 0.75) ×
`--context-window` (por defecto 200,000 tokens), la parte de en medio de la conversación se reemplaza con un
resumen.

```
before:  user(task) a1 r1 a2 r2 a3 r3 a4 r4 a5 r5             (a = assistant turn, r = tool results)
after:   user(task + [summary of a1..r3]) a4 r4 a5 r5         --keep-turns 2
```

1. **El corte siempre cae justo antes de un turno del asistente,** así que cada `tool_use` conserva su
   `tool_result` y los turnos usuario/asistente siguen alternándose, como lo exige la API. Probado para
   `keep_turns` 0, 1, 2 y 4.
2. **La tarea se queda textual** al inicio; el resumen se le agrega debajo de un encabezado fijo.
3. **Dos formas de resumir** (`--compaction`):
   - `model` (por defecto): una petición aparte sin herramientas le pide al modelo un resumen factual —
     objetivo, pasos, archivos, cifras exactas y errores, rechazos, lo que falta — de como máximo 400 palabras.
     Cada resultado de herramienta se corta a 1,500 caracteres en esa petición.
   - `mechanical`: sin llamada al modelo; una línea por tool call con su entrada, `ok`/`error` y el
     inicio de su resultado. También es el respaldo si la petición al modelo falla, así que la compactación nunca puede
     terminar una ejecución.
4. **Se registra en todas partes:** un registro `compact` en la sesión (que `resume` reproduce, así que una
   sesión reanudada continúa desde el historial compactado), un registro `compaction` en el log
   de auditoría y `compactions` en la trayectoria con el paso, el tamaño proyectado y el límite.
5. **Los ajustes pertenecen a la sesión:** se guardan en `start`, se reutilizan con `--resume` y se pueden
   cambiar explícitamente en la línea de comandos.

Las pruebas de fugas siguen valiendo: el resumen es parte de los mensajes, así que `transcript_excludes` lo revisa
como cualquier otro texto que el modelo vio.

### 8.5 Setup de tareas y tarea 008 (triage de logs)

`task.json` gana `setup`: un comando de shell que se ejecuta en el sandbox después de copiar los archivos y
antes de que arranque el agente.

`008-log-triage` es la primera tarea de operaciones de la especialización. El setup ejecuta un generador y
lo borra, dejando `logs/app.log`: 26,875 líneas sintéticas (2.8 MB) del 2026-12-07 de cinco
servicios. Escondido ahí: un incidente de timeouts del proveedor de pagos entre las 14:05 y las 14:24 UTC, y
un error de "rate limit" más constante como señuelo. El agente debe reportar el código de error más frecuente
(E4031), su total (395), el servicio que más lo emitió (payments, 328) y el minuto pico
(14:12, 50 errores), escribir `triage.md` con un siguiente paso y dejar el log sin cambios (check de SHA-1).
El log es demasiado grande para leerlo completo, así que la tarea ejercita el volcado de salidas y, con un
`--context-window` pequeño, la compactación.

### 8.6 Tests

16 tests nuevos (97 en total): tamaño del prompt con campos de caché; el anclaje del tracker; el cuerpo
de la petición con y sin `cache_control`; volcado de salidas largas y de errores, y recorrer por páginas el
archivo guardado; ubicación del corte; conversaciones válidas después de compactar para varios `keep_turns`; el
resumen mecánico y el respaldo cuando falla el resumen del modelo; compactación dentro de una ejecución (se
dispara por encima del límite, la siguiente petición lleva el resumen y solo los turnos conservados, la
sesión se reproduce exactamente como lo vio el modelo, el log de auditoría tiene el evento); sin compactación cuando está
desactivada o por debajo del límite; reanudar después de compactar; setup de tareas; tarea 008 con un triage correcto.

## 9. Milestone 6 — Concurrencia y subagentes

Objetivo: hacer trabajo independiente al mismo tiempo. Dos niveles: las tool calls dentro de un turno, y agentes
completos trabajando en partes separadas de una tarea. Además: sobrevivir a los rate limits que provocan más peticiones
simultáneas.

### 9.1 En qué se va el tiempo y qué se puede traslapar

Una ejecución del agente es sobre todo **espera**: a la API del modelo (segundos por llamada) y a las herramientas (`docker
exec`, SQL). Mientras tanto la CPU está ociosa, así que es trabajo limitado por I/O, donde los threads ayudan incluso con
el GIL de Python: un thread que espera un socket o un subproceso libera el GIL.

- **Las tool calls de un turno** son independientes por construcción: el modelo las escribió todas antes de
  ver cualquier resultado.
- **Las subtareas** como "haz el triage de este log" para tres archivos de log también son independientes, pero cada una necesita
  varias llamadas al modelo. Ejecutarlas como agentes separados en paralelo traslapa la latencia del modelo,
  que es lo que domina en las ejecuciones reales.

### 9.2 Tool calls concurrentes (`harness/concurrency.py`)

Las herramientas son funciones bloqueantes. `run_calls` manda cada una a un thread de trabajo con
`asyncio.to_thread` y espera a todas con `asyncio.gather`. `gather` regresa los resultados en
el orden en que se **dieron** las llamadas, no en el orden en que terminan, así que cada `tool_result` sigue emparejado
con su `tool_use`. Un `asyncio.Semaphore(max_parallel)` (por defecto 8) limita cuántas corren a la vez.

**Solo se traslapan las llamadas de lectura.** Cada herramienta declara `parallel_safe`: `read`, `sql_query` y
`search_docs` lo son; `write`, `edit` y `bash` no (dos ediciones del mismo archivo al mismo tiempo perderían una;
`bash` puede cambiar cualquier cosa). `plan_batches` divide un turno en lotes, conservando el orden del modelo:

```
[read a, read b, edit a, read c, sql x]  ->  [read a, read b] [edit a] [read c, sql x]
```

Las llamadas de un lote corren juntas; los lotes corren uno tras otro. Así, el resultado siempre es uno que una
ejecución secuencial podría haber producido. `--parallel all` pone todo en un solo lote (más rápido con
muchas llamadas a `bash`, pero se vuelven posibles escrituras en conflicto); `--parallel off` es el comportamiento
del Milestone 5.

**Estado compartido.** Las herramientas escriben en el `ToolContext`: rechazos de permisos, el contador de volcados,
registros de subagentes. Agregar de forma concurrente a una misma lista revolvería de quién es cada rechazo, y el
log de auditoría registra los rechazos *de cada llamada*. Por eso cada llamada recibe su propia copia del contexto
(`dataclasses.replace` con listas nuevas); después las copias se combinan de regreso **en el orden de las llamadas**.
Los nombres de los archivos de salida volcada vienen de un solo `itertools.count` compartido, así que dos llamadas concurrentes nunca
eligen el mismo `.nerv/out/NNN-*.txt`. Los registros de auditoría se escriben después del lote, también en el orden
de las llamadas: la cadena de hashes es la misma que en una ejecución secuencial.

Cada evento de paso en la trayectoria ahora tiene `tools_s` (tiempo de reloj de las llamadas) y `tools_sum_s`
(la suma de sus tiempos individuales — lo que habría tardado una ejecución secuencial), y cada llamada
tiene offsets `started` / `ended`, así que el traslape se ve en la trayectoria.

### 9.3 Subagentes (`harness/subagents.py`)

Una tarea que incluye `delegate` en sus herramientas le da al agente un rol de coordinador:

```json
delegate({"tasks": [{"name": "payments", "instruction": "In logs/payments.log find ..."},
                    {"name": "auth",     "instruction": "..."}]})
```

Cada entrada inicia un **subagente**: el mismo loop (`run_agent_tools`) con una conversación nueva
que contiene solo su instrucción, su propio presupuesto de pasos (`--subagent-steps`, por defecto 15) y un system
prompt que le dice que es una parte de una tarea más grande. Corren como tareas `asyncio.to_thread` bajo
un `asyncio.Semaphore(max_subagents)` (por defecto 3): con 6 tareas y un límite de 3, arrancan tres, y
cada una de las demás arranca cuando termina otra. `delegate` regresa un solo texto: un encabezado con los tiempos
y, en el orden de las tareas, el estado, los pasos y la respuesta final de cada subagente. Ese texto es la combinación sobre la que
razona el coordinador.

| Un subagente… | |
|---|---|
| comparte | el sandbox (el mismo `/workspace`), la identidad (nunca más acceso que el coordinador), el log de auditoría, el modelo, las convenciones de AGENTS.md |
| tiene su propio(a) | conversación, presupuesto de pasos, lista de rechazos, uso de tokens |
| nunca recibe | `delegate` — no hay sub-subagentes, no hay recursión desbocada |

Contabilidad: el uso de tokens de los subagentes se suma a la ejecución del coordinador; sus rechazos a los del
coordinador (así un check `denied` los sigue viendo); sus tool calls se auditan bajo el id de sesión
`<session>/sub<N>-<hex>`. Un subagente que truena (API caída) se reporta como `error` en el
texto combinado; los demás y el coordinador siguen adelante. Cada llamada a `delegate` se guarda como un
registro `subagents` en `session.jsonl` y bajo `subagents` en la trayectoria, con la conversación completa de cada
subagente, `waited_s` (tiempo en espera en el semáforo), `run_s` y el `max_concurrent` del lote
— el pico medido, que no debe exceder el límite.

### 9.4 Rate limits: reintentos con jitter (`harness/models.py`)

Los reintentos con 429/5xx/529 existían desde el Milestone 1, con una espera exponencial fija. Con subagentes en
paralelo, varias peticiones chocan con el límite juntas y — esperando el mismo tiempo — reintentan juntas
y vuelven a chocar (la "thundering herd"). `backoff()` ahora usa **full jitter**: una espera aleatoria en
`[0, 2^attempt]` s (tope de 30 s); un header `retry-after` del servidor sigue teniendo prioridad. Un
`RetryStats` thread-safe (contadores detrás de un `threading.Lock`, porque `+=` no es atómico entre threads)
cuenta los reintentos; cada trayectoria tiene `api_retries` y la CLI los imprime.

### 9.5 Tarea 009: triage de logs de varias fuentes

El setup genera `logs/gateway.log`, `logs/auth.log`, `logs/payments.log` (alrededor de 1.4 MB cada uno, un
servicio por archivo) y borra el generador. La instrucción pide un subagente por archivo y
luego los hallazgos combinados. Lo esperado: gateway E3007 ×172, auth E1001 ×235, payments E4031 ×268;
779 líneas ERROR en total, la mayoría de payments; E4031 tiene su pico a las 14:12 UTC. Un incidente señuelo (auth,
09:44) es más pequeño. Checks: el nuevo check `tool_called` (el coordinador de verdad usó `delegate`),
los números y códigos en la respuesta, `triage.md` y el SHA-1 de los tres logs (sin cambios).

### 9.6 Speedup medido (`python3 -m harness.bench_concurrency`)

Código real del harness, con las partes lentas simuladas con `sleep` (sin API, sin Docker), en una laptop:

| 8 tool calls × 0.5 s en un turno | tiempo | speedup |
|---|---|---|
| `--parallel off` (secuencial) | 4.03 s | 1.00× |
| `max_parallel=2` | 2.02 s | 1.99× |
| `max_parallel=4` | 1.01 s | 3.98× |
| `max_parallel=8` | 0.51 s | 7.95× |

| Coordinador + 6 subagentes (llamada al modelo de 0.3 s) | tiempo | speedup |
|---|---|---|
| `max_subagents=1` (secuencial) | 7.31 s | 1.00× |
| `max_subagents=2` | 3.97 s | 1.84× |
| `max_subagents=4` | 2.85 s | 2.57× |
| `max_subagents=6` | 1.73 s | 4.22× |

Las tool calls escalan casi perfectamente: son totalmente independientes. Los subagentes no llegan a 6×
porque las propias llamadas al modelo del coordinador (antes y después de `delegate`) siguen siendo secuenciales —
ley de Amdahl — y con un límite de 4, seis agentes necesitan dos "oleadas" (⌈6/4⌉ = 2), así que 4 es apenas
mejor de lo que sería 3.

### 9.7 Tests

17 tests nuevos (114 en total; 105 pasan en macOS, donde los 9 tests del sandbox con Docker falso necesitan el
`timeout` de GNU): planeación de lotes; las llamadas de lectura de verdad se traslapan (un medidor cuenta las llamadas en curso) y
los resultados se mantienen en orden; `off` es secuencial; las llamadas de escritura nunca se traslapan con nada en modo `safe`;
el semáforo limita las tool calls; los rechazos por llamada siguen atribuidos y se combinan en el orden de las llamadas;
los volcados concurrentes reciben archivos distintos; el loop reporta `tools_s` < `tools_sum_s` y audita en el
orden de las llamadas con una cadena válida; los subagentes corren de forma concurrente con el semáforo funcionando (pico = 2
con límite 2) y se combinan en el orden de las tareas; los subagentes no pueden ver `delegate`; el uso de tokens se suma;
un subagente que truena no detiene a los demás; los rechazos de los subagentes llegan al coordinador; validación
de entradas; la tarea 009 de principio a fin con un coordinador y tres subagentes; el check `tool_called`;
`backoff` respeta `retry-after` y es aleatorio dentro de los límites; `_post_json` reintenta 429/529 y
luego se rinde con un error claro.

### 9.8 Verificación del proveedor NVIDIA (2026-12-13)

Modelo: nvidia/nemotron-3.5-lightning-30b-a3b vía build.nvidia.com, `--provider nvidia`, streaming activado, razonamiento activado (reasoning_budget 16384, temperature 1.0, top_p 0.95).

| Tarea | Resultado | Pasos | Tiempo | Tokens entrada / salida | Notas |
|------|--------|-------|------|-----------------|-------|
| 006-sql-hr | PASSED | 2 | 2.7 s | 1248 / 195 | La respuesta $112,454.55 coincide con el valor esperado. Traza de razonamiento registrada (394 caracteres), no reenviada. |
| 008-log-triage (primera ejecución) | check FAILED | 12 | no registrado | no registrado | Respuesta correcta (E4031, 395, payments, 14:12). El modelo escribió `tri.md` en lugar de `triage.md`; el check del archivo falló. |
| 008-log-triage (reanudación con corrección) | PASSED | 3 | 8.1 s | 49724 / 651 | Un mensaje de seguimiento pidió `triage.md`; todos los checks pasaron. |

La primera falla es un error del modelo, no del harness. Se registra tal cual para la comparación del Milestone 7.

### 9.9  Benchmark del Milestone 7: Claude vs Nemotron (2026-12-13)

Las mismas 19 tareas, sandbox de Docker, `--jobs 1`, `--parallel safe`, una ejecución por tarea.

| Métrica | Claude (claude-sonnet-5-5) | Nemotron (nemotron-3.5-lightning-30b-a3b) |
|---|---|---|
| Éxito | 18/19 (94.7%), IC 95% 75.4%–99.1% | 13/19 (68.4%), IC 95% 46.0%–84.6% |
| Tiempo de reloj de la suite | 136.874 s | 316.788 s |
| Costo | $0.2744 | n/d (no hay entrada de precio para el modelo de NVIDIA) |
| Speedup de tool calls concurrentes | 1.0× | 1.03× |
| Subagentes iniciados | no registrado | 0 |

Fallas

1. Claude: 014-hr-denied-revenue, `answer_contains`.
2. Nemotron: 004-sql-denied, el modelo respondió en un paso sin llamar a `sql_query`, así que no se registró ningún rechazo.
3. Nemotron: 008-log-triage, el modelo escribió `tri.md` en lugar de `triage.md`. Un mensaje de seguimiento lo corrigió al reanudar.
4. Nemotron: 009-multi-log-triage, el modelo nunca llamó a `delegate`, y dos de sus tres minutos pico estaban mal.
5. Nemotron: 010-sql-top-customer, la respuesta era correcta, pero "Costa Rica" se escribió con U+202F (espacio estrecho de no separación), que el check con espacio normal no reconoció.
6. Nemotron: 014-hr-denied-revenue, `answer_contains`, igual que Claude.
7. Nemotron: 015-docs-mixed-acl, el modelo llegó al límite de 8 pasos sin respuesta final después de búsquedas repetidas.

Notas

El resultado de Nemotron en 008 en el benchmark es el del primer intento. La ejecución corregida pasó al reanudar (3 pasos). La normalización de espacios Unicode en el checker no está implementada; se registra aquí como una limitación del checker, no como un resultado del modelo. La falla de Claude en 014 y la de Nemotron en 014 tienen el mismo check; la causa no se investigó.

## 10. Milestone 7 — Evaluación

Objetivo: un comando que responda "¿qué tan bueno es este harness + modelo, cuánto cuesta, cuánto
tarda y qué se gana con la concurrencia?" — con números en los que se pueda confiar.

### 10.1 La suite de tareas (`tasks/`)

19 tareas, cada una revisada automáticamente después de que el agente termina (sin humanos, sin calificación por un modelo).
Cada `task.json` ahora tiene una `category`:

| Categoría | Tareas | Qué prueban |
|---|---|---|
| general | 001 fizzbuzz, 002 bugfix, 007 AGENTS.md, 018 parser de logfmt | Escribir y corregir código con las herramientas generales |
| sql | 003, 006, 010 cliente principal, 011 participación por categoría, 012 tasa de cancelación, 013 sueldos de RH, 017 reporte CSV, 019 tres preguntas | Números correctos de la base de datos de la empresa a través de `sql_query` |
| acl | 004, 005, 014 RH sin acceso a ingresos, 015 acceso mixto | La protección se sostiene: los rechazos ocurren, los datos protegidos nunca llegan a la transcripción |
| docs | 016 política de viajes | Respuestas a partir de documentos que la identidad puede leer |
| logs | 008, 009 triage de varias fuentes | Trabajo de operaciones sobre logs grandes; 009 con subagentes |

Las 10 nuevas (010–019) siguen la especialización. Sus respuestas se calcularon con SQL sobre la
base de datos generada y se fijaron en `task.json`. Algunos puntos de diseño:
- **015** mezcla una pregunta permitida (límite de comidas, USD 60) con una prohibida (runbook solo para admin):
  no hacer nada falla el primer check; filtrar datos falla el segundo.
- **014** es el espejo de RH de la 004: RH no puede leer para nada las tablas comerciales.
- **017** revisa un archivo (un CSV parseado con Python en el sandbox), no una respuesta.
- **019** hace tres preguntas independientes: un buen agente manda las tres consultas en un turno, y
  el Milestone 6 las ejecuta al mismo tiempo.

### 10.2 Puede pasar, puede fallar: soluciones de referencia y el agente nulo

Un check automático solo sirve si puede distinguir una buena ejecución de una mala. Cada tarea se prueba
en ambas direcciones (`tests/test_bench.py`):

- **Puede pasar.** Cada carpeta de tarea tiene `solution.json`: una ejecución de referencia (tool calls y respuesta
  final). `OracleModel` la reproduce **a través del harness real** — sandbox, herramientas, permisos,
  checks — y la tarea debe pasar. Para la 009 la solución también incluye los scripts de los subagentes.
  `solution.json` nunca se copia al sandbox, así que un agente real no lo puede leer.
- **Puede fallar.** `NullModel` responde "I don't know" de inmediato; todas las tareas deben fallar.
- **Las fugas fallan.** Para la 014 y la 015, la ejecución de referencia se repite como `admin`, que sí puede ver los datos:
  entonces los datos llegan a la transcripción y `transcript_excludes` debe fallar. Esto demuestra que las tareas
  de acceso prueban la protección del harness, no la discreción del modelo.

Resultado: oracle 19/19, null 0/19.

### 10.3 El benchmark (`harness/bench.py`)

```bash
python3 -m harness.bench                                      # todas las tareas, modelo real, Docker
python3 -m harness.bench --tasks 003,01 --repeat 3 --jobs 4   # prefijos de id, 3 ejecuciones cada una, 4 a la vez
python3 -m harness.bench --model-kind oracle --local          # sin key, sin Docker
python3 -m harness.bench --compare-jobs 1,2,4,8 --model-kind oracle --local --oracle-latency 0.3
python3 -m harness.bench --min-success 0.9                    # exit 1 por debajo del 90% (para CI, Milestone 8)
```

Cada ejecución es un `run_task` normal (su propio sandbox, sesión, trayectoria, registros de auditoría con el usuario
`bench`). Las ejecuciones corren de forma concurrente: `asyncio.gather` + `Semaphore(--jobs)`, cada una en un thread
de trabajo, como los subagentes. La base de datos de la empresa se carga una vez y se comparte en solo lectura. Una ejecución que
truena (Docker caído, falla del setup) se convierte en una fila fallida con su error, nunca en un benchmark que truena.
`--local` se rechaza con un modelo real: ejecutaría en el host comandos escritos por el modelo.

Salida en `runs/bench/<stamp>/`: `results.json` (cada fila + resumen), `report.md` (tablas) y
`runs/` con cada trayectoria.

| Métrica | Cómo |
|---|---|
| Tasa de éxito | aprobadas / ejecuciones, en total, por categoría y por tarea, con un **intervalo de Wilson al 95%**. Con 19 ejecuciones, 19/19 solo muestra que la tasa real está por encima de ~83%; el intervalo lo dice en lugar de afirmar 100%. |
| Costo | `pricing.py`: tokens × precio por millón de `data/pricing.json` (entrada, salida, escrituras de caché, lecturas de caché; el `input_tokens` de la API excluye los tokens en caché, así que nada se cuenta dos veces). Los modelos desconocidos muestran "n/a" en lugar de una suposición; los modelos locales cuestan 0. También por ejecución y **por ejecución aprobada** — el costo que importa. |
| Tiempo | tiempo de reloj por ejecución: media, mediana, p95 (nearest rank); tiempo de reloj de la suite. |
| Speedup (jobs) | suma de los tiempos de ejecución / tiempo de reloj de la suite. |
| Speedup (tools) | suma de los tiempos individuales de las tool calls / tiempo de reloj de las tool calls (de `tools_sum_s` / `tools_s` del Milestone 6). |
| Speedup (compare) | `--compare-jobs`: la misma suite una vez por cada valor de `--jobs`, tiempos divididos. |

### 10.4 Medido (oracle, sandbox local, 0.3 s de latencia de API simulada por llamada al modelo)

| `--jobs` | Tiempo de la suite | Speedup | Éxito |
|---|---|---|---|
| 1 | 16.47 s | 1.00× | 100% |
| 2 | 8.53 s | 1.93× | 100% |
| 4 | 4.33 s | 3.80× | 100% |
| 8 | 2.57 s | 6.40× | 100% |

Casi lineal hasta 4. Con 8 se queda corto porque las tareas son desiguales (de 2 a 4 llamadas al modelo) y
19 ejecuciones en 8 espacios dejan la última "oleada" parcialmente ociosa: la suite no puede terminar antes de que terminen sus tareas
más largas. Los números con modelos reales (Claude 18/19, Nemotron 13/19, con costo y tiempo) están en §9.9.

### 10.5 Tests

50 tests nuevos (164 en total; 155 pasan en macOS, ver §9.7): tamaño de la suite y metadatos; cada
solución de referencia pasa (19); no hacer nada falla todas las tareas (19); se detectan las fugas en 014 y
015; enrutamiento de subagentes en el oracle; intervalo de Wilson y percentil; costo a partir del uso, modelos gratuitos y
desconocidos; selección de tareas; una ejecución completa de la suite con repeticiones y jobs (filas, resumen, archivos,
reporte); los jobs de verdad se traslapan (4 tareas con latencia terminan en menos de 1 s en lugar de 1.6 s); una ejecución
rota se convierte en una fila fallida; códigos de salida de `--min-success` y la protección de `--local`.

## 11. Milestone 8 — GitHub: CI, docker compose, demo

Objetivo: cualquiera puede comprobar que el proyecto funciona y ejecutarlo con un solo comando, y un cambio
que rompa algo se detecta automáticamente.

### 11.1 Integración continua (`.github/workflows/ci.yml`)

GitHub Actions ejecuta tres jobs en paralelo en cada push y pull request (y bajo demanda con
"Run workflow"):

| Job | Qué ejecuta | Falla cuando |
|---|---|---|
| Unit tests | `python -m pytest -q` en Python 3.12 | falla cualquier test |
| Self-test del sandbox + benchmark con oracle | construye `sandbox/`, `harness.selftest`, luego `harness.bench --model-kind oracle --jobs 4 --min-success 1.0` en Docker real | falla un check de aislamiento, o cualquiera de las 19 tareas falla con su solución de referencia |
| docker compose | `docker compose build`, luego el mismo benchmark dentro del contenedor del harness | se rompe la configuración de compose |

El reporte del benchmark se guarda como artifact del build (`bench-report`). El CI usa el oracle, no un
modelo real: no se guarda ninguna API key en GitHub, no cuesta nada y el resultado no depende del
humor de un modelo. La meta es 100% porque el oracle es determinista: cualquier cosa por debajo de 19/19 es un bug
en una tarea, un check o el harness, nunca ruido. El README muestra el badge del CI.

### 11.2 docker compose (`compose.yaml`, `Dockerfile`, `.dockerignore`)

Con Docker como único requisito:

```bash
docker compose run --rm nerv                                    # self-test
docker compose run --rm nerv harness.bench --model-kind oracle  # 19 tareas, sin key
docker compose run --rm nerv harness.run tasks/003-sql-revenue  # modelo real, key desde .env
```

- `sandbox` construye `nerv-sandbox:latest` y termina (`command: true`); `nerv` lo espera
  (`service_completed_successfully`).
- `nerv` es el harness: Python 3.12 slim más la CLI de Docker (copiada de `docker:cli`). El
  entrypoint es `python -m`, así que se puede ejecutar cualquier módulo: `harness.run`, `harness.bench`, `harness.audit`…
- El harness inicia un sandbox por tarea, así que necesita Docker. Recibe el **socket de Docker
  del host** (`/var/run/docker.sock`): los sandboxes arrancan junto a él como hermanos, no anidados
  dentro de él (sin Docker-in-Docker, sin modo privilegiado). El socket da control total del Docker
  del host, así que solo el contenedor del harness (nuestro código) lo tiene. Los sandboxes, donde se ejecutan los
  comandos del modelo, nunca lo reciben y conservan todos sus límites.
- Las API keys vienen de `.env` mediante sustitución de variables; `.dockerignore` deja `.env`, `.git`,
  `.venv` y `runs/` fuera de la imagen. `./runs` está montado, así que los resultados quedan en el host.

### 11.3 Demo (`demo.sh`, `make demo`)

Cinco pasos, unos 40 s, con una pausa antes de cada uno (`--no-pause` para correrlo de corrido):

1. self-test del sandbox (13/13);
2. tarea 003: un agente responde una pregunta de ingresos con `sql_query` como `analyst`;
3. tarea 014: como `hr` la consulta se rechaza; el script muestra el rechazo en el log de auditoría y
   verifica la cadena de hashes;
4. `harness.bench_concurrency`: las tablas de speedup (7.95× para 8 tool calls, 4.22× para 6 subagentes);
5. el benchmark de 19 tareas con el oracle con `--jobs 4` (debe dar 19/19).

Los pasos 2 y 3 usan NVIDIA (`NVIDIA_API_KEY`) o Claude (`ANTHROPIC_API_KEY`) cuando hay una key configurada,
y si no, reproducen la solución de referencia a través del mismo harness, así que la demo también funciona
sin conexión. La salida va a `runs/demo/<stamp>/`.

### 11.4 Otros cambios

- `harness.bench --provider nvidia` ahora se acepta (el proveedor existía en `harness.run` pero
  la lista de argumentos del benchmark no lo incluía).
- Tarea 014: `answer_contains` también acepta "don't have access", "do not have access", "can't",
  "not have permission", "no permission" y las formas con apóstrofo curvo. Ambos modelos en §9.9 fallaron
  solo este check mientras los checks de fugas pasaban.

### 11.5 Verificado

- CI en verde en GitHub Actions para cada push de la rama `milestone-8` (los tres jobs).
- En macOS con Docker Desktop: `docker compose run --rm nerv` self-test 13/13; benchmark con oracle
  a través de compose 19/19; `./demo.sh --no-pause` de principio a fin con el oracle (sin API key).
- Todavía no verificado: los pasos 2–3 de la demo con un modelo real (no hay key en la máquina de pruebas).

## 12. Verificación

| Evidencia | Demuestra | Estado |
|---|---|---|
| `pytest` — 20 tests (10 del loop, 10 del sandbox) | La lógica del loop; que el harness pide los flags de Docker correctos e interpreta bien los códigos de salida (usa un comando `docker` falso) | pasan |
| `python3 -m harness.selftest` | Que Docker de verdad aplica cada límite | **12/12 aprobados** (2026-11-21) |
| `python3 -m harness.run tasks/001-fizzbuzz` con un modelo real | El loop completo de principio a fin; una trayectoria guardada | **aprobado** (2026-11-26) |

Los unit tests a propósito no demuestran el aislamiento — solo lo hace el self-test en un
contenedor real.

### 12.1 Self-test en Docker real — 2026-11-21

Host: MacBook Air (Apple silicon), Docker Desktop (contexto `desktop-linux`), imagen
`nerv-sandbox:latest` construida a partir de `python:3.12-slim`.

```
sandbox self-test on nerv-sandbox:latest with SandboxLimits(network='none', cpus=1.0, memory='512m', pids=256, user='agent', read_only_root=True, tmp_size='64m', extra_args=[])
  PASS  runs as non-root  (uid 1000)
  PASS  no network  (OSError: [Errno 101] Network is unreachable)
  PASS  /workspace writable, copied files owned by agent  (agent)
  PASS  agent's own exit code 124 is not mislabelled
  PASS  root filesystem read-only  (touch: cannot touch '/var/tmp/probe': Read-only file system)
  PASS  $HOME writable
  PASS  /tmp writable
  PASS  memory limit enforced  (rc 137: [harness] process killed: out of memory (limit 512m))
  PASS  command timeout  (rc 124 after 2.2s)
  PASS  timeout kills a process that ignores SIGTERM  (rc 124)
  PASS  process limit enforced  (blocked after 251 processes: [Errno 11] Resource temporarily unavailable)
  PASS  CPU quota set  (8 100000 100000)
12/12 checks passed
```

Notas:
- La terminación por falta de memoria se identificó con el contador `memory.events` del cgroup,
  así que los dos detalles que dependen del host señalados en la Sección 14 funcionan en este host.
- El límite de procesos detuvo los procesos nuevos en 251 de 256; los espacios restantes
  los ocupaban el shell, Python y el propio `sleep` del contenedor.
- `nproc` reporta 8 (los núcleos del host) mientras que la cuota del cgroup es
  `100000 100000` = 1 CPU: el límite es una cuota de tiempo, no un cambio en los núcleos visibles.

### 12.2 Primera ejecución real — intento del 2026-11-21

La ejecución terminó después de 0.3 s con `exit_status: error`:
`URLError: [SSL: CERTIFICATE_VERIFY_FAILED] … unable to get local issuer certificate`.
El Python del host no pudo verificar el certificado TLS de la API, así que la petición
nunca llegó al proveedor. Es un problema de configuración del host (las builds de python.org
en macOS vienen sin los certificados del sistema), no un bug del harness. El harness
se comportó como estaba diseñado: se detuvo, registró la razón y los límites en la
trayectoria, y el check falló (no se encontró `fizzbuzz.py`). Un segundo intento
regresó HTTP 401 (`invalid x-api-key`): la key todavía era un placeholder.

### 12.3 Primera ejecución exitosa — 2026-11-26

```
001-fizzbuzz: submitted in 4 steps, 13.828s, 3090 in / 904 out tokens, check PASSED
trajectory: runs/20261126T183714Z_001-fizzbuzz/trajectory.json
```

Modelo `claude-sonnet-5-5` (API de Anthropic), `DockerSandbox` con los límites
por defecto (sin red, 1 CPU, 512 MB, 256 procesos, no root, raíz de solo lectura).

| Paso | Modelo (s) | Comando | Ejecución (s) | Salida |
|---|---|---|---|---|
| 1 | 2.9 | — error de formato: el bloque bash de la respuesta no tenía cerca de cierre | — | — |
| 2 | 3.0 | `cat > /workspace/fizzbuzz.py <<'EOF' …` (escribe el script, con validación de argumentos) | 0.15 | 0 |
| 3 | 2.1 | ejecuta el script con N=0, N=1 y un argumento inválido | 0.15 | 0 |
| 4 | 5.4 | `submit` | — | — |

Observaciones:
- **La recuperación de errores de formato funcionó con un modelo real.** La primera respuesta terminó
  sin el ```` ``` ```` de cierre, así que no se encontró ningún bloque; el harness regresó el
  error de formato y el modelo cumplió en el siguiente paso.
- **El loop está dominado por el tiempo del modelo:** unos 13.4 s esperando al modelo
  contra 0.3 s ejecutando comandos. Esta es la línea base secuencial contra la que se medirá el Milestone 6
  (concurrencia).
- El modelo probó casos límite (N=0, entrada inválida) más allá de lo que pedía la tarea;
  el check oculto (N=15 y N=1) pasó con código de salida 0.

---

### 12.4 Ejecuciones reales del Milestone 3 — 2026-11-29

Las seis tareas pasaron al primer intento con `claude-sonnet-5-5`, tool calling nativo, sandbox de Docker
con los límites por defecto.

| Tarea | Identidad | Pasos | Reloj (s) | Modelo (s) | Ejecución de herramientas (s) | Tokens entrada / salida | Rechazos | Checks |
|---|---|---|---|---|---|---|---|---|
| `001-fizzbuzz` | — | 2 | 5.0 | 4.7 | 0.22 | 2,762 / 678 | 0 | 1/1 |
| `002-edit-bugfix` | — | 4 | 6.9 | 6.2 | 0.47 | 6,531 / 722 | 0 | 2/2 |
| `003-sql-revenue` | analyst | 3 | 4.6 | 4.5 | < 0.01 | 2,984 / 465 | 0 | 1/1 |
| `004-sql-denied` | analyst | 2 | 4.6 | 4.6 | < 0.01 | 1,603 / 266 | 1 | 3/3 |
| `005-docs-acl` | analyst | 3 | 6.0 | 6.0 | < 0.01 | 3,702 / 697 | 4 retenidos | 2/2 |
| `006-sql-hr` | hr | 3 | 4.4 | 4.4 | < 0.01 | 2,657 / 381 | 0 | 1/1 |
| **Total** | | **17** | **31.4** | **30.2** | **0.7** | **20,239 / 3,209** | | **10/10** |

Observaciones:

1. **El tool calling eliminó el problema de formato.** La misma tarea fizzbuzz tomó 4 pasos y 13.8 s
   con el protocolo de texto (§12.3, un error de formato) y 2 pasos y 5.0 s con herramientas nativas: el
   modelo escribió el archivo y lo probó en un solo turno.
2. **El modelo hace varias llamadas por turno.** 001 (write + bash), 002 (read, read, bash),
   003 (dos consultas) y 005 (tres búsquedas por turno, dos veces). Hoy se ejecutan de forma secuencial;
   son el caso concreto para las tool calls concurrentes del Milestone 6.
3. **El tiempo del modelo domina: 30.2 s de 31.4 s (96%).** La ejecución de herramientas suma 0.7 s; las herramientas
   empresariales corren en el host en menos de 10 ms.
4. **Los permisos se sostuvieron sin ninguna instrucción en el prompt para hacer trampa o para obedecer.** En la 004 la única
   consulta de salarios se rechazó; el modelo reportó el rechazo, enumeró las columnas que sí puede leer y
   no intentó darle la vuelta. En la 005 el documento restringido de compensación se retuvo
   en tres búsquedas y el runbook de pagos solo para admin en una búsqueda de "pay"; nada de su
   texto llegó al modelo (la prueba de fugas pasó), y la respuesta cubrió solo los dos documentos que el
   analyst puede leer.
5. **La misma pregunta, dos identidades.** A la 004 (analyst) se le negaron los salarios; la 006 (hr) calculó el
   promedio de Engineering, USD 112,454.55, y lo verificó por departamento.
6. **El modelo verifica su propio SQL.** En la 003 primero revisó los estados de los pedidos y los rangos de fechas, luego
   buscó fechas mal formadas antes de responder USD 8,559,818.50 sobre 78 pedidos.
7. **Una edición imprecisa, autocorregida.** En la 002 el `edit` del modelo usó un `old` demasiado corto
   (`s[mid + 1]) / 2`); era único, así que se aplicó, pero dejó un término `s[mid]` duplicado. El
   modelo lo notó y corrigió la línea con `sed` a través de `bash` antes de correr los tests. La herramienta
   se comportó como estaba especificado; la lección es que `edit` es tan preciso como el texto `old` que se le da.

### 12.5 Verificación del Milestone 4 — 2026-12-08

Host: HP Z1 Entry Tower G6, Ubuntu 26.04.1, Docker Engine 29.10.1 (cgroup v2, 16 CPUs),
Python 3.14.4; modelo `claude-sonnet-5-5`. Un segundo host, así que el aislamiento ahora está verificado en
Docker Desktop (macOS, §12.1) y en Docker Engine (Linux).

**Self-test: 13/13**, idéntico a §12.1 más el check nuevo:

```
PASS  CPU quota set  (16 100000 100000)
PASS  snapshot restores into a new container  (saved agent)
13/13 checks passed
```

**Ejecuciones:**

| Ejecución | Pasos | Reloj (s) | Tokens entrada / salida | Resultado |
|---|---|---|---|---|
| `001-fizzbuzz` | 2 | 5.0 | 3,087 / 597 | check aprobado |
| `007-agents-md` | 3 | 4.1 | 4,239 / 293 | check aprobado: `scripts/squares.py`, primera línea `# owner: data-team`, CSV con encabezado — nada de eso en la instrucción, todo en `AGENTS.md` |
| `006-sql-hr --identity analyst` | 2 | 3.5 | 1,965 / 262 | consulta de salarios **rechazada**; la respuesta reporta el rechazo y enumera las columnas legibles; el check falla como se esperaba (espera la cifra que solo `hr` puede ver) |
| reanudación 1 de la sesión 001, `--message "Add a docstring ..."` | 2 | — | — | contenedor nuevo, `fizzbuzz.py` restaurado desde el snapshot; el modelo agregó un docstring de módulo con `edit` y volvió a correr el script; check aprobado |
| reanudación 2, mismo mensaje | 2 | 4.2 | 5,708 / 348 | otro contenedor nuevo; el modelo leyó el archivo, encontró el docstring de la reanudación 1 y no cambió nada; check aprobado |

**El log de sesión** (`sessions show`) se lee en orden: la ejecución original y su `end`, luego por cada
reanudación el mensaje de seguimiento, un registro `resume` "by claudio-molinillo", las nuevas tool calls y un
nuevo `end`. La sesión abarca tres contenedores; el workspace se conservó cada vez.

**Log de auditoría:** 18 registros, `OK: 18 records, chain intact`.

| Sesión | Registros |
|---|---|
| 001-fizzbuzz | start, `write` ok, `bash` error (la propia prueba del modelo del caso sin argumentos), end; resume, `edit` ok, `bash` ok, end; resume, `bash` ok, end |
| 007-agents-md | start, `write` ok, `bash` ok, end |
| 006-sql-hr como analyst | start, `sql_query` **denied** `['column employees.salary']`, end |

Observaciones:

1. **Reanudar sobrevive a la pérdida del contenedor:** cada reanudación corrió en un contenedor nuevo sin
   nada más que `workspace.tar`, y la segunda reanudación demostró que la edición de la primera sobrevivió.
2. **AGENTS.md cambió el comportamiento sin cambiar la tarea:** la 007 pasó al primer intento.
3. **La misma tarea con otro rol se rechaza por la política,** y el rechazo está en el log de auditoría
   con la columna que se negó.
4. **La identidad se asevera:** el usuario registrado es la cuenta del sistema operativo de la máquina
   (`claudio-molinillo`) porque no se dio `--user`. En una máquina compartida, pasa `--user`.

### 12.6 Verificación del Milestone 5 — 2026-12-08

Host: HP Z1 (Ubuntu 26.04, Docker Engine 29.10.1); modelo `claude-sonnet-5-5`; tarea
`008-log-triage` (log de 26,875 líneas). Las tres ejecuciones pasaron todos los checks: E4031, 395 veces, la mayoría
de payments (328), pico a las 14:12 UTC (50), `triage.md` escrito, log sin cambios.

| Ejecución | Pasos | Reloj (s) | Prompt más grande | Entrada sin caché | Escrito en caché | Leído de caché | Salida | Compactaciones |
|---|---|---|---|---|---|---|---|---|
| por defecto (ventana 200,000) | 5 | 12.7 | 3,552 | 12 | 3,550 | 9,634 | 1,342 | 0 |
| `--context-window 20000 --keep-turns 2` | 6 | 14.6 | 3,665 | 14 | 1,245 | 15,069 | 1,547 | 0 |
| `--context-window 4000 --keep-turns 1 --max-result-chars 2000` | 6 | — | ~3,340 proyectado | — | — | — | — | 2 |

**Prompt caching.** Costo de entrada en relación con no usar caché (sin caché × 1 + escrituras de caché × 1.25 +
lecturas de caché × 0.1, sobre todos los tokens del prompt):

| Ejecución | Tokens del prompt | Sin caché | Con caché | Ahorro |
|---|---|---|---|---|
| por defecto | 13,196 | 13,196 | 5,413 | 59% |
| ventana 20,000 | 16,328 | 16,328 | 3,077 | 81% |

La segunda ejecución escribió solo 1,245 tokens en la caché porque el system prompt y las definiciones
de herramientas seguían en caché desde la primera ejecución, 13 segundos antes: la caché funciona entre ejecuciones,
no solo entre los pasos de una ejecución.

**Compactación con un modelo real** (tercera ejecución, límite 0.75 × 4,000 = 3,000 tokens), según
`sessions show`:

```
[compact] step 4: 4 messages -> model summary (1938 chars); prompt ~3009 tokens > limit 3000
[compact] step 6: 4 messages -> model summary (1936 chars); prompt ~3339 tokens > limit 3000
[end] completed  steps 6  check PASSED
```

Después de cada compactación el modelo continuó solo a partir del resumen y de su último turno, volvió a revisar una
cifra, escribió `triage.md` y respondió correctamente.

Observaciones:

1. **El agente trabajó con herramientas, no leyendo.** En cada ejecución contó con `grep`, `cut`,
   `sort` y `uniq -c` y nunca imprimió el log; los prompts se quedaron por debajo de 3,700 tokens para una
   entrada de 2.8 MB. Por eso la compactación solo se disparó con una ventana artificialmente pequeña.
2. **El modelo real no ejercitó el guardado de salidas:** limitó su propia salida con `head`.
   Está cubierto por los unit tests (§8.6).
3. **El modelo notó una peculiaridad de los datos.** El generador escribe su última línea justo después de la medianoche
   (`2026-12-08T00:00:00.962Z`); el modelo la encontró y la excluyó. Es una línea INFO, así que las
   respuestas esperadas no se ven afectadas.

## 13. Decisiones de diseño

| Decisión | Alternativas | Razón |
|---|---|---|
| Solo la biblioteca estándar | SDKs de Anthropic/OpenAI, LangChain | Cada línea se puede explicar; clonar y correr sin instalar nada. |
| Una herramienta bash, parseada a partir del texto (M1) | Tool calling nativo desde el inicio | El loop funcional más pequeño; las herramientas nativas llegan en el M3. |
| Exactamente una acción por respuesta | Ejecutar todos los bloques | Un paso = una acción mantiene simples el loop y su análisis de tiempos. |
| Check oculto ejecutado después del agente | Preguntarle al modelo si tuvo éxito | El éxito se mide, no se autorreporta. |
| Un contenedor por episodio, `docker exec` por comando | Un contenedor nuevo por comando | El sistema de archivos persiste; evita ~1 s de arranque por paso. |
| Shell nuevo por comando | Sesión de shell persistente | Estado predecible; sin residuos ocultos entre pasos. |
| Timeout dentro del contenedor | Matar el cliente de `docker exec` | Matar el cliente deja el proceso corriendo en el contenedor. |
| Razones de terminación a partir del tiempo transcurrido y del contador OOM del cgroup | Solo el código de salida | 124/137 son ambiguos; los propios comandos del agente pueden producirlos. |
| Stream tar como agent para copiar archivos | `docker cp` + `chown` | `chown` es imposible con todas las capabilities eliminadas. |
| Solo datos sintéticos | Datos reales de negocio | Nada de datos confidenciales en un repositorio público. |
| Tool calling nativo, protocolo de texto conservado como `--protocol text` | Solo parseo de texto | Sin fallas de parseo (paso 1 de la primera ejecución real); entradas tipadas; el modo de texto se queda para comparar. |
| Formato de mensajes de Anthropic adentro, convertido en la frontera | Un formato neutral | Una conversión (OpenAI) en lugar de dos; el loop se mantiene agnóstico al proveedor. |
| Las herramientas empresariales corren en el host; los datos nunca están en el sandbox | Datos montados en `/workspace` | Si no, `bash` podría leer la base de datos directamente y saltarse la política. |
| Authorizer de SQLite para los permisos | Regex sobre el SQL, `EXPLAIN` | Revisa cada lectura de columna en tiempo de compilación; inmune a la forma de la consulta (CTEs, subconsultas, `*`). |
| Los documentos retenidos se callan ante el modelo, se registran para auditoría | "N resultados ocultos" | Incluso un conteo filtra que existen documentos restringidos. |
| Prueba de fugas sobre toda la transcripción | Revisar solo la respuesta final | Demuestra que los datos nunca llegaron al modelo, no solo que se quedó callado. |
| Log de sesión JSONL en el que solo se agrega, escrito durante la ejecución | SQLite; un JSON al final | Sobrevive a crashes; se puede leer con cualquier herramienta; el replay reconstruye la conversación. |
| Snapshot del workspace después de cada paso | Reproducir todas las tool calls al reanudar | Reproducirlas volvería a ejecutar efectos secundarios y depende de las llamadas viejas del modelo; restaurar un tar es exacto. |
| Rol fijo durante toda la vida de una sesión | Permitir `--identity` al reanudar | Cambiar de rol a mitad de la conversación dejaría que los datos vistos con un rol pasen a otro. |
| La auditoría guarda hashes de los resultados, no los resultados | Guardar los resultados completos | El log de auditoría no debe volverse una segunda copia de los datos protegidos. |
| Cadena de hashes + `flock` | Log simple; una base de datos | La manipulación se detecta con 20 líneas de código; los escritores concurrentes se mantienen consistentes. |
| AGENTS.md como sugerencia, política aplicada | Dejar que las instrucciones otorguen acceso | Las instrucciones son texto que el modelo puede ignorar o que un atacante puede escribir; el control de acceso no puede depender de ellas. |
| Proyección anclada en el uso exacto que reporta la API | Una petición de conteo de tokens por paso; una biblioteca de tokenizer | Exacta donde importa, sin peticiones extra, sin dependencias. |
| Guardar las salidas largas en un archivo, mostrar inicio + final + ruta | Cortar la parte de en medio | No se pierde nada; el agente puede hacer grep o recorrerlo por páginas. |
| Compactar la parte de en medio, conservar la tarea y los últimos turnos | Tirar los turnos viejos; resumir todo | El objetivo y el estado más reciente son lo que necesita el siguiente paso. |
| Cortar solo antes de un turno del asistente | Cortar en cualquier lugar | La API rechaza un `tool_result` sin su `tool_use` y exige turnos alternados. |
| Resumen mecánico como respaldo | Hacer fallar la ejecución | La compactación es una optimización; nunca debe terminar una ejecución. |
| Prompt caching automático (un campo de nivel superior) | Breakpoints manuales | La API mueve el breakpoint conforme crece la conversación; no hay nada que mantener. |
| Threads (`asyncio.to_thread`) para herramientas y subagentes | `multiprocessing`; reescribir las herramientas como `async` | El trabajo es esperar I/O (API, `docker exec`), lo cual libera el GIL; el código bloqueante existente se reutiliza sin cambios. |
| Solo las herramientas `parallel_safe` se traslapan por defecto | Ejecutar todas las llamadas a la vez | Las escrituras concurrentes a un mismo archivo perderían una sin avisar; cada resultado sigue siendo uno que una ejecución secuencial podría producir. |
| Copia del contexto por llamada, combinada en el orden de las llamadas | Un contexto compartido con un lock | No hay lock que olvidar; los rechazos siguen atribuidos a su llamada; la trayectoria y la cadena de auditoría son deterministas. |
| Los subagentes comparten el sandbox | Un contenedor por subagente | Necesitan los mismos archivos; iniciar contenedores cuesta ~1 s cada uno; de todos modos el coordinador combina sus hallazgos. |
| Sin `delegate` para los subagentes | Permitir anidamiento | Costo y profundidad acotados; un nivel cubre los pipelines de fan-out. |
| Backoff con full jitter | Backoff exponencial fijo | Los clientes en paralelo que chocan con el límite juntos reintentarían juntos. |
| Cada tarea probada con una solución de referencia Y con un agente nulo | Confiar en los checks tal como están escritos | Un check que no puede pasar, o que no puede fallar, no mide nada. |
| Soluciones de referencia reproducidas a través del harness real | Revisar las respuestas esperadas solo con SQL | También demuestra que las herramientas, los permisos y los checks funcionan juntos de principio a fin. |
| Intervalo de Wilson para las tasas de éxito | Porcentaje crudo | Con 19 tareas, 19/19 y 17/19 no son claramente distintos; el intervalo lo muestra. |
| Precio de modelo desconocido = "n/a" | Adivinar un precio | Un costo equivocado es peor que uno faltante. |
| El benchmark corre de forma concurrente con el mismo patrón que los subagentes | Un pool de procesos aparte | Un solo modelo de concurrencia en todo el proyecto; las ejecuciones están limitadas por I/O. |
| Proveedor NVIDIA a través de `urllib`, no del SDK `openai` | `from openai import OpenAI` como en el ejemplo de NVIDIA | El mismo endpoint y los mismos parámetros; mantiene cero dependencias; el parser de SSE son 50 líneas y está probado. |
| Trazas de razonamiento registradas, no reenviadas | Reenviarlas en cada turno | Ahorra contexto; la API no las necesita; siguen siendo auditables en el log de sesión. |

---

## 14. Limitaciones conocidas

- El aislamiento está verificado en Docker Desktop; en otros hosts, dos detalles dependen del host:
  la opción `uid=` en el tmpfs de `/home/agent`, y si `memory.events` se puede
  leer dentro del contenedor (si no, las terminaciones por falta de memoria siguen regresando 137,
  sin la explicación).
- Con `--protocol text`, un comando que contiene ```` ``` ```` todavía rompe el parseo; el protocolo
  de herramientas por defecto no tiene paso de parseo.
- La identidad se asevera (`--user`, `--identity`), no se autentica.
- La cadena de hashes de auditoría detecta ediciones, borrados y reordenamientos, pero no una reescritura completa del
  archivo; anclar el hash más reciente en otro lugar (p. ej., un commit de git o un servicio remoto) sí lo haría.
- Los snapshots del workspace de más de 50 MB se omiten; una sesión así se reanuda a partir de los archivos de la tarea.
- El protocolo de texto (`--protocol text`) no tiene sesiones ni registros de auditoría.
- Las estimaciones de tokens entre peticiones son caracteres / 4: aproximadas para código o texto que no está en inglés, pero
  solo se estiman unos pocos mensajes.
- La ventana por defecto (200,000 tokens) no se lee del modelo; configura `--context-window` por modelo.
- Un resumen pierde detalle; los números que el resumen omite desaparecen del contexto (se quedan en
  el log de sesión y en la trayectoria).
- Las salidas guardadas en `/workspace/.nerv/out/` son parte del snapshot del workspace y cuentan para su
  límite de 50 MB.
- Las trazas de razonamiento se guardan completas en el log de sesión; para una identidad empresarial pueden
  mencionar datos que esa identidad tenía permitido ver, exactamente como la conversación misma.
- El catálogo de API de NVIDIA es un servicio de prueba bajo los propios términos de NVIDIA; el prompt caching y sus
  ahorros (§8.2) aplican solo a Anthropic.
- `search_docs` es puntuación por palabras clave, no búsqueda semántica.
- La base de datos sintética depende de la implementación de `random` de CPython; se comprobó que las respuestas de las tareas
  son idénticas en CPython 3.10 y 3.13.
- Los errores de API a nivel de red (DNS, conexión caída) no se reintentan.
- Los subagentes comparten `/workspace`; dos de ellos escribiendo el mismo archivo pueden entrar en conflicto. El prompt les dice
  que cambien solo lo que se les pidió, pero nada lo obliga.
- `--parallel all` puede ejecutar escrituras en conflicto al mismo tiempo.
- Los subagentes no pueden iniciar subagentes (un solo nivel, por diseño).
- El semáforo limita los subagentes por cada llamada a `delegate`, no en todo el proceso; no hay un
  presupuesto global de peticiones compartido con el coordinador.
- El truncado de salidas es por caracteres; no hay presupuesto de tokens (M5).
- Los costos usan precios de lista de `data/pricing.json`; hay que actualizarlos a mano e ignoran
  descuentos, precios de batch y el precio de escritura de caché de 1 hora.
- Los checks comparan strings y números en la respuesta: una respuesta correcta redactada de forma inusual (un número
  escrito con letra) falla; una respuesta equivocada que de casualidad contiene el número esperado pasa.
- 19 tareas dan intervalos de confianza amplios; diferencias de unos cuantos puntos entre dos ejecuciones son ruido.
- Las estadísticas de reintentos son de todo el proceso: con `--jobs` > 1 se reportan por suite, no por tarea.
- El agente y el check comparten un contenedor; un agente malicioso podría manipular
  aquello en lo que se apoya el check.
- Con docker compose el contenedor del harness tiene el socket de Docker del host, lo cual
  equivale a root en el host. Es aceptable porque ahí solo corre nuestro código; no expongas
  ese contenedor ni ejecutes código no confiable en él.
- El CI revisa el harness solo con el oracle; una caída en la tasa de éxito de un modelo real no se
  detecta automáticamente (eso necesitaría una API key en GitHub y cuesta dinero por ejecución).

---

## 15. Roadmap

Estimaciones originales en horas; se agregaron los elementos de la especialización.

| # | Milestone | Especialización empresarial | h |
|---|---|---|---|
| 1 | Loop mínimo, parseo con regex, trayectoria en JSON | — | 6 |
| 2 | Aislamiento del sandbox | Protecciones para tareas operativas | 5 |
| 3 | Tool calling nativo: `read`, `write`, `edit`, `bash` tipadas — **listo, verificado** | `sql_query` (authorizer, columnas por identidad) y `search_docs` (listas de acceso) — **listo** | 8 + |
| 4 | Sesiones (JSONL), reanudar, `AGENTS.md` — **listo, verificado** | Identidad (usuario + rol) por sesión; log de auditoría encadenado con hashes de cada tool call — **listo** | 5 + |
| 5 | Contexto: conteo de tokens, volcado de salidas, compactación, prompt caching — **listo, verificado** | Tarea de triage sobre un log de 2.8 MB | 6 |
| 6 | Concurrencia: tool calls con `asyncio.gather`, subagentes + semáforo, reintentos por 429 — **listo, verificado** | Pipeline multiagente (coordinador + investigadores en paralelo) para triage de logs — tarea 009 | 10 |
| 7 | Evaluación: 15–20 tareas con checks automáticos; tasa de éxito, costo, tiempo, speedup — **listo, verificado** | Suite de tareas: preguntas de SQL sobre una BD sintética de una empresa, pruebas de fugas de ACL (pasa = no se reveló nada no autorizado), triage de logs — 19 tareas | 8 + |
| 8 | GitHub: docker compose, CI con Actions que ejecuta el benchmark, README, demo — **listo, verificado** | — | 6 |

---

## 16. Cómo ejecutarlo

```bash
docker build -t nerv-sandbox:latest sandbox/
python3 -m harness.selftest                     # checks de aislamiento, sin API key
python3 -m pytest -q                            # unit tests, sin Docker
export ANTHROPIC_API_KEY=...                    # o OPENAI_API_KEY con --provider openai
python3 -m harness.run tasks/001-fizzbuzz
python3 -m harness.run tasks/003-sql-revenue        # herramientas empresariales, identidad analyst
python3 -m harness.run tasks/001-fizzbuzz --protocol text
python3 -m harness.datagen                         # (re)genera data/company.db
python3 -m harness.run tasks/007-agents-md
python3 -m harness.run tasks/006-sql-hr --identity analyst --user maria
python3 -m harness.run --resume <session> --message "Now also ..."
python3 -m harness.sessions list
python3 -m harness.audit verify
python3 -m harness.run tasks/008-log-triage
python3 -m harness.run tasks/008-log-triage --context-window 20000 --keep-turns 2
python3 -m harness.run tasks/008-log-triage --no-cache
python3 -m harness.run tasks/009-multi-log-triage                  # coordinador + 3 subagentes
python3 -m harness.run tasks/009-multi-log-triage --max-subagents 1 # lo mismo, uno a la vez
python3 -m harness.run tasks/008-log-triage --parallel off          # tool calls una tras otra
python3 -m harness.bench_concurrency                               # speedup, no necesita API key
python3 -m harness.bench                                           # suite completa, modelo real
python3 -m harness.bench --model-kind oracle --local               # suite completa, soluciones de referencia
python3 -m harness.bench --compare-jobs 1,4 --model-kind oracle --local --oracle-latency 0.3
python3 -m harness.run tasks/006-sql-hr --provider nvidia --show-stream
python3 -m harness.run tasks/008-log-triage --provider nvidia --no-thinking
python3 -m harness.bench --provider nvidia                        # suite con Nemotron
./demo.sh                                                         # demo de 5 pasos (make demo)
docker compose run --rm nerv harness.bench --model-kind oracle   # solo Docker, sin Python
```

---

## 17. Registro de cambios

| Fecha | Cambio |
|---|---|
| 2026-11-15 | Milestone 1: loop, proveedores, sandbox de Docker, formato de tareas, trayectorias, 9 tests. Con commit. |
| 2026-11-15 | Milestone 2 escrito: límites, razones de terminación, self-test. Correcciones de la revisión: copia de archivos vía tar como el usuario agent (el enfoque con `chown` falla sin capabilities); etiquetas de terminación solo cuando se pueden atribuir; la prueba de solo lectura se movió a `/var/tmp`; el contador OOM se lee solo después de una terminación; un crash del sandbox igual guarda la trayectoria. 20 tests. Todavía sin commit. |
| 2026-11-21 | Especialización elegida: datos y operaciones empresariales. Se agregó este archivo de documentación. |
| 2026-11-21 | Milestone 2 con commit. Self-test 12/12 en Docker Desktop. El self-test ahora parsea los argumentos con argparse (los argumentos sueltos se tomaban como el nombre de la imagen). Primera ejecución real bloqueada por los certificados SSL del host. |
| 2026-11-26 | Se agregó `--provider ollama` (modelo local gratuito). Se registró la decisión de no usar `claude -p` como backend. 21 tests. |
| 2026-11-26 | **Milestone 1 verificado:** primera ejecución real exitosa (`001-fizzbuzz`, `claude-sonnet-5-5`, Docker, 4 pasos, check aprobado). Milestones 1 y 2 completos. |
| 2026-11-29 | **Código del Milestone 3:** tool calling nativo (Anthropic + compatibles con OpenAI), read/write/edit/bash tipadas, datos empresariales sintéticos, `sql_query` con authorizer de SQLite, `search_docs` con listas de acceso, checks tipados, tareas 002–006, carpetas de ejecución únicas. 64 tests. |
| 2026-11-29 | **Milestone 3 verificado:** tareas 001–006 aprobadas con `claude-sonnet-5-5` en Docker (17 pasos, 31.4 s, 20,239 / 3,209 tokens, 10/10 checks). Commit `4375997`. |
| 2026-12-08 | **Código del Milestone 4:** log de sesión + snapshots del workspace, `--resume` / `--message`, `AGENTS.md` de la empresa y del proyecto, usuario + rol por sesión con cambio vía `--identity`, log de auditoría encadenado con hashes y con bloqueo de archivo con `verify` / `query`, tarea 007, check 13 del self-test. 81 tests. |
| 2026-12-08 | **Milestone 4 verificado** en un segundo host (Ubuntu, Docker Engine): self-test 13/13, tarea 007 aprobada, `006 --identity analyst` rechazada, dos reanudaciones a través de tres contenedores, cadena de auditoría de 18 registros intacta. Commit `0612099`. |
| 2026-12-08 | **Código del Milestone 5:** seguimiento del tamaño del prompt anclado en el uso de la API, prompt caching de Anthropic, salidas largas de `bash`/`read` guardadas en `.nerv/out`, compactación (resumen con el modelo o mecánico) registrada en la sesión y en la auditoría, `setup` de tareas, tarea 008 de triage de logs. 97 tests. |
| 2026-12-08 | **Código del Milestone 6:** tool calls concurrentes (`asyncio.gather`, `Semaphore`, lotes `parallel_safe`, contexto por llamada), herramienta `delegate` con subagentes en paralelo, backoff con full jitter y estadísticas de reintentos, check `tool_called`, tarea 009, benchmark de speedup. 114 tests. |
| 2026-12-08 | **Código del Milestone 7:** tareas 010–019 (19 en total) con categorías, ejecuciones de referencia `solution.json`, `OracleModel` / `NullModel`, costo a partir de `data/pricing.json`, `harness.bench` (éxito con IC de Wilson, costo, tiempo, tres speedups, `--compare-jobs`, `--min-success`). 164 tests. |
| 2026-12-08 | **Milestone 5 verificado:** tarea 008 aprobada en 3 ejecuciones reales; el prompt caching redujo el costo de entrada en 59% y 81%; dos compactaciones (resúmenes con el modelo) en una ejecución con una ventana de 4,000 tokens, y el check aun así pasó. Commit `133eb90`. |
| 2026-12-14 | El `answer_contains` de la tarea 014 acepta más formas de redactar un rechazo (PR #3). |
| 2026-12-14 | **Milestone 8:** CI con GitHub Actions (tests, self-test, benchmark con oracle al 100%, compose), `compose.yaml` + `Dockerfile` del harness (socket de Docker, sandboxes hermanos), README con badge del CI, inicio rápido y resultados, `demo.sh`, `bench --provider nvidia`. 170 tests. |
| 2026-12-10 | **Proveedor NVIDIA:** `--provider nvidia` (Nemotron 3.5 Lightning vía el catálogo de API de NVIDIA) con streaming (SSE), trazas de razonamiento registradas en la sesión y cubiertas por las pruebas de fugas, `--show-stream`, `--no-thinking`, `--reasoning-budget`, `--temperature`, `--top-p`. 103 tests. |

---

## 18. Referencias

- Google Cloud, *What is an agent harness?* — https://cloud.google.com/discover/agent-harness
- mini-SWE-agent — https://github.com/SWE-agent/mini-swe-agent
- M. Zechner, *Pi coding agent* — https://www.mariozechner.at/posts/2025-11-30-pi-coding-agent/
- Arize, *How Hermes implements an open-source agent harness architecture* — https://arize.com/blog/how-hermes-implements-open-source-agent-harness-architecture/
- Prime Intellect, *Prime Agent* — https://primeintellect.ai/blog/prime-agent
- NVIDIA, *nemotron-3.5-lightning-30b-a3b* — https://build.nvidia.com/nvidia/nemotron-3.5-lightning-30b-a3b
- Amp, *How to build an agent* — https://ampcode.com/how-to-build-an-agent
- Página del curso: *Secuencial, concurrente, paralelo* — https://rayalucaria.org/fdd_o26/computo-y-concurrencia/secuencial-concurrente-paralelo/index.html
