# codex-agent-orchestration

A skill + CLI helper to orchestrate Codex agents through the Codex app-server
JSON-RPC 2.0 API over WebSocket.

It lets you delegate coding tasks to a Codex agent (with sandbox and cwd),
execute commands, manage conversations (threads), list models, and stream
events from the command line.

## Contents

- `SKILL.md` — agent skill instructions (when to use, operations, API reference).
- `codex-client.py` — Python CLI/helper that abstracts the JSON-RPC API.

## Requirements

- Codex app-server reachable via one of:
  - TCP `ws://127.0.0.1:1455/` (check with `curl -s http://127.0.0.1:1455/readyz`)
  - Unix socket `~/.codex/app-server-control/app-server-control.sock`
    (default of `codex app-server --listen unix://`)
- Python 3.10+ with `websockets`:

```bash
pip3 install --break-system-packages websockets
```

The helper tries TCP first and falls back to the unix socket automatically.
Set `CODEX_APP_SERVER_URL=ws+unix://<path>` to force the unix socket
(empty path = canonical socket).

## Quick start

```bash
# List available models
python3 codex-client.py models

# Run a coding task in a new thread
python3 codex-client.py run \
  "Refactor the auth module to use async/await" \
  --cwd /path/to/your/project \
  --sandbox workspace-write \
  --timeout 600

# Continue a conversation (capture the thread_id from stderr)
python3 codex-client.py resume thr_abc123 \
  "Now add unit tests for the validation you just implemented" \
  --timeout 600

# Execute a command under sandbox without starting a thread
python3 codex-client.py exec npm test --cwd /path/to/your/project --timeout 120
```

## Commands

| Command | Description |
|---|---|
| `run <prompt>` | Start a new thread and run a turn |
| `resume <thread_id> <prompt>` | Resume a thread and run a new turn |
| `threads [--limit N] [--archived]` | List threads |
| `models` | List available models |
| `exec <cmd...>` | Execute a command under sandbox |
| `steer <thread_id> <turn_id> <prompt>` | Steer an active turn |
| `interrupt <thread_id> <turn_id>` | Interrupt an active turn |
| `read <thread_id> [--turns]` | Read a stored thread without resuming |
| `goal <thread_id> <objective>` | Set a goal for a thread |
| `name <thread_id> <name>` | Set a thread's display name |
| `fork <thread_id>` | Fork a thread into a new thread ID |
| `archive <thread_id>` | Archive a thread |
| `delete <thread_id>` | Permanently delete a thread |
| `rollback <thread_id> [--num-turns N]` | Roll back recent turns |
| `shell <thread_id> <command>` | Run a shell command on a thread (outside sandbox) |

Run `python3 codex-client.py <command> --help` for options.

## Security notes

- Choose `--sandbox` and `--approval` by least privilege compatible with the task.
- `--approval never` is only appropriate when the caller already authorized all
  required actions and the sandbox contains the impact. Never use it to bypass
  review of destructive, external, or privileged actions.
- `danger-full-access` and `shell` grant full host access; use with caution.

## License

MIT
