# Spec: Agy Stream Runner & Replay Buffer — V2

Module ID: `agy-stream-runner`
Status: `approved`
Depends on: `core-auth-tailscale`

## Objective
Ejecutar turnos de `agy` en modo `stream-json` desacoplados del ciclo de vida del WebSocket para eliminar cortes a los 22.5s, soportar salidas mayores a 64 KB (`StreamReader` >= 10 MB), permitir reconexión móvil sin perder progreso mediante un *replay buffer*, y notificar vía `notify-telegram` cuando una tarea larga concluye con la pestaña cerrada.

## Tech Stack
- **Subprocess Async:** `asyncio.create_subprocess_exec` con `limit=16 * 1024 * 1024` (16 MB por línea NDJSON).
- **Streaming & Replay:** FastAPI `WebSocket` (`/ws/jobs/{job_id}`) + `JobManager` en memoria con persistencia de eventos en `~/.local/state/mewtwo/jobs/{job_id}.jsonl`.
- **CLI Agente:** `agy --output-format stream-json --dangerously-skip-permissions` (`--conversation <id>`, `--model <base> --effort <level>`, `--add-dir <workspace>`).

## Commands
```bash
# Tests unitarios e integración con mock de stream-json
.venv/bin/pytest tests/test_stream_runner.py -v
```

## Project Structure
```text
Control-Remoto-Agy/
├── app/
│   ├── runner/
│   │   ├── job_manager.py   # Cola de jobs, buffer de replay, suscripción pub/sub
│   │   ├── agy_process.py   # Lanzador stream-json, parser eventos, cancelación limpia
│   │   └── models.py        # Schemas Pydantic (JobCreate, StreamEvent, ModelOption)
└── tests/
    └── test_stream_runner.py
```

## Code Style
- Validar combinaciones `--model` + `--effort`: pasar nombre base de modelo (ej. `gemini-4-hydrogen`) + `--effort <low|medium|high>` (nunca mezclar sufijo de esfuerzo en `--model` con `--effort`).
- Separar lectura de `proc.stdout` en una `asyncio.Task` independiente del handler `ws.receive()`, evitando bloquear heartbeats o cancelaciones (`STOP`).
- Parsear eventos reales de `agy` (`init`, `step_update`, `result`) y emitir eventos normalizados con `seq` monotónico (`1, 2, 3...`) para que el cliente pueda pedir `last_seq` al reconectar.

## Testing Strategy
- **Unit + Mock CLI:** Script fake en Python que emite líneas NDJSON de `agy` (incluyendo un `tool_info.output` > 256 KB y pausas de 30s sin salida) verificando que:
  1. No ocurre `LimitOverrunError`.
  2. Cerrar y reabrir el WebSocket (`?last_seq=N`) entrega los eventos perdidos sin matar el proceso `agy`.
  3. Enviar acción `cancel` termina el grupo de procesos limpiamente y actualiza estado a `cancelled`.
  4. Al terminar un job sin clientes WebSocket conectados (o si `notify_on_finish=true`), se invoca `notify-telegram`.

## Boundaries
- **Always:** Desacoplar el proceso `agy` del socket del cliente; limpiar procesos hijos al cancelar explícitamente; validar `workspace` permitido (`/home/yg` o proyectos bajo `~/Documents/Desarrollo/`).
- **Ask first:** Cambiar flags de permisos por defecto (`--dangerously-skip-permissions` vs `--mode accept-edits`).
- **Never:** Matar `agy` dentro de un `finally:` por desconexión temporal del WebSocket móvil; leer `transcript.jsonl` buscando campos inexistentes (`toolAction`).

## Success Criteria
1. Un job de `agy` que dura > 2 minutos o genera outputs > 256 KB termina con éxito aunque el navegador móvil apague pantalla y reconecte después.
2. El cliente recibe `seq` continuos sin duplicados ni pérdidas tras reconexión.
3. Si el usuario tiene una conversación abierta en Ghostty (lock en `~/.gemini/antigravity-cli/presence/<conv_id>.lock`), el runner detecta el bloqueo antes de lanzar y advierte al usuario en lugar de corromper estado.
4. `notify-telegram` avisa al móvil cuando finaliza un job largo si el usuario activó notificación o no hay clientes WebSocket activos.

## Out of Scope (Deferred)
- Ejecución simultánea de múltiples turnos sobre el mismo `conversation_id` en paralelo (se encolan o rechazan con mensaje claro).
- Enrutador automático con `ollama` previo a `agy` (V3).

## Open Questions
- Resuelto: `notify_on_finish` activo por defecto si no hay ningún cliente WebSocket conectado al finalizar el job, más toggle manual en la interfaz de chat.
