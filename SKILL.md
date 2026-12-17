---
name: codex-agent-orchestration
description: >-
  Orquestrar agentes Codex via WebSocket app-server (TCP ws://127.0.0.1:1455/
  ou unix socket ~/.codex/app-server-control/app-server-control.sock, com
  fallback automatico).
  Use para delegar tarefas de codigo para o Codex agent (com sandbox e cwd),
  executar comandos, gerenciar conversas (threads), listar modelos, e fazer
  streaming de eventos. O helper script codex-client.py abstrai a API JSON-RPC.
---

# Codex Agent Orchestration

## When To Use
- Delegar tarefa de codigo/engineering para o Codex agent (ele escreve codigo,
  roda comandos, muda arquivos dentro de um sandbox)
- Executar comandos no sandbox do Codex sem iniciar um thread
- Gerenciar conversas Codex: listar, resumir, arquivar, deletar, forkar
- Listar modelos disponiveis no Codex
- Setar goals em threads, fazer rollback de turns
- Enviar steer (input adicional) durante um turn ativo
- Interromper um turn em andamento

## Prerequisites
- Codex app-server acessível em um dos dois transportes:
  - TCP `ws://127.0.0.1:1455/` (verificar com `curl -s
    http://127.0.0.1:1455/readyz` — não presuma que está no ar)
  - Unix socket `~/.codex/app-server-control/app-server-control.sock`
    (padrão do daemon `codex app-server --listen unix://` nesta máquina)
  O helper tenta o TCP primeiro e cai pro unix socket automaticamente se o
  TCP recusar (nota em stderr). `CODEX_APP_SERVER_URL=ws+unix://<path>`
  força o unix (path vazio = socket canônico).
- Python 3.10+ com biblioteca `websockets` instalada
  (`pip3 install --break-system-packages websockets`)
- Script helper: `~/.agents/skills/codex-agent-orchestration/codex-client.py`

## Architecture

O Codex app-server e um servidor JSON-RPC 2.0 acessivel via WebSocket. Toda
comunicacao segue o padrao:

1. **Conectar** ao app-server: TCP `ws://127.0.0.1:1455/` ou unix socket
   `~/.codex/app-server-control/app-server-control.sock` (fallback automático)
2. **Initialize**: enviar `initialize` com clientInfo, depois `initialized`
3. **Thread**: `thread/start` (nova conversa) ou `thread/resume` (continuar)
4. **Turn**: `turn/start` com input do usuario — o agente processa e streama
5. **Events**: notificacoes chegam automaticamente (`item/*`, `turn/*`)
6. **Completion**: `turn/completed` sinaliza o fim do turn

Primitivas core:
- **Thread**: conversa entre usuario e agente Codex. Contem turns.
- **Turn**: uma requisicao do usuario + o trabalho do agente. Contem items.
- **Item**: unidade de input/output (mensagem, comando, file change, tool call).

O script `codex-client.py` abstrai toda essa comunicacao. Use-o via bash.

## Script Location
```
~/.agents/skills/codex-agent-orchestration/codex-client.py
```

Para conveniencia, crie um alias ou use o caminho completo. Exemplos abaixo
assumem que o script e chamavel como `codex-client.py`.

## Quick Start

### Verificar se o servidor esta rodando
```bash
curl -s http://127.0.0.1:1455/readyz
# Deve retornar 200 OK. Se recusar, o daemon pode estar no unix socket:
ls -la ~/.codex/app-server-control/app-server-control.sock
```

### Listar modelos disponiveis
```bash
python3 ~/.agents/skills/codex-agent-orchestration/codex-client.py models
```

### Rodar uma tarefa de codigo
```bash
python3 ~/.agents/skills/codex-agent-orchestration/codex-client.py run \
  "Refactor the auth module to use async/await" \
  --cwd /path/to/your/project \
  --sandbox workspace-write \
  --timeout 600
```

## Common Operations

### 1. Run — Nova thread + turn (uso mais comum)

Inicia uma nova conversa, envia um prompt, e faz streaming da resposta.

```bash
python3 codex-client.py run "<prompt>" \
  --cwd <project_path> \
  --model <model_id> \
  --effort <low|medium|high> \
  --approval <never|onRequest|unlessTrusted|onFailed> \
  --sandbox <workspace-write|read-only|danger-full-access> \
  --timeout <seconds> \
  -v
```

**Output:**
- Agent messages → stdout (texto da resposta do agente, streaming)
- Command executions, file changes, status → stderr
- `[thread_id=xxx]` → stderr (no final, para captura)

**Sandbox modes:**
- `workspace-write` (default): agente pode escrever no cwd, sem rede (ou com rede se passado `--sandbox` customizado)
- `read-only`: agente so pode ler
- `danger-full-access`: acesso total (usar com cautela)

**Approval policies:**
- `never` (default): sem aprovacao humana, agente roda tudo automaticamente
- `onRequest`: pede aprovacao quando necessario
- `unlessTrusted`: pede aprovacao para comandos nao confiaveis

Escolha approval e sandbox pelo menor privilégio compatível com a tarefa.
`--approval never` só é apropriado quando o caller já autorizou todas as ações
necessárias e o sandbox contém o impacto; nunca o use para contornar review de
ações destrutivas, externas ou privilegiadas.

**Exemplo pratico:**
```bash
# Pedir para o Codex implementar uma feature
python3 codex-client.py run \
  "Add input validation to the /api/users endpoint. Reject empty names and invalid emails." \
  --cwd /path/to/your/project \
  --timeout 600

# Capturar o thread_id para continuacao
THREAD_ID=$(python3 codex-client.py run "Fix the failing tests" \
  --cwd /path/to/your/project 2>&1 | \
  grep 'thread_id=' | sed 's/.*thread_id=//;s/\]//')
```

### 2. Resume — Continuar uma conversa existente

Retoma um thread pelo ID e envia um novo prompt.

```bash
python3 codex-client.py resume <thread_id> "<prompt>" \
  --model <model_id> \
  --effort <low|medium|high> \
  --timeout <seconds>
```

**Exemplo:**
```bash
python3 codex-client.py resume thr_abc123 \
  "Now add unit tests for the validation you just implemented" \
  --timeout 600
```

### 3. Threads — Listar conversas

```bash
python3 codex-client.py threads [--limit N] [--archived]
```

Lista threads com ID, data, status e nome/preview.

### 4. Models — Listar modelos disponiveis

```bash
python3 codex-client.py models
```

Mostra model ID, display name, esforcos de reasoning suportados, e modalidades.

### 5. Exec — Executar comando no sandbox

Executa um comando unico sem iniciar um thread/turn. Util para verificacoes
rapidas (ls, git status, testes).

```bash
python3 codex-client.py exec <cmd...> [--cwd PATH] [--timeout SECONDS]
```

**Exemplo:**
```bash
python3 codex-client.py exec ls -la --cwd /path/to/your/project
python3 codex-client.py exec npm test --cwd /path/to/your/project --timeout 120
```

### 6. Steer — Enviar input durante turn ativo

Adiciona input do usuario ao turn em andamento sem criar um novo turn. Util
para redirecionar o agente enquanto ele trabalha.

```bash
python3 codex-client.py steer <thread_id> <turn_id> "<prompt>"
```

**Exemplo:**
```bash
python3 codex-client.py steer thr_abc123 turn_456 \
  "Actually, focus on the authentication tests first."
```

### 7. Interrupt — Interromper turn

Cancela um turn em andamento.

```bash
python3 codex-client.py interrupt <thread_id> <turn_id>
```

### 8. Read — Ler thread sem resumir

Le dados de uma thread armazenada sem carrega-la em memoria ou subscrever a
eventos.

```bash
python3 codex-client.py read <thread_id> [--turns]
```

`--turns` inclui o historico completo de turns na resposta.

### 9. Goal — Setar objetivo da thread

```bash
python3 codex-client.py goal <thread_id> "<objective>"
```

### 10. Fork — Branchear uma thread

Cria uma nova thread ID copiando o historico de uma thread existente.

```bash
python3 codex-client.py fork <thread_id>
```

### 11. Rollback — Reverter turns

Remove os ultimos N turns do contexto em memoria.

```bash
python3 codex-client.py rollback <thread_id> --num-turns 2
```

### 12. Archive / Delete — Gerenciar lifecycle

```bash
python3 codex-client.py archive <thread_id>
python3 codex-client.py delete <thread_id>
```

### 13. Shell — Comando shell fora do sandbox

Executa um comando shell associado a uma thread, fora do sandbox, com acesso
total. Usar com cautela.

```bash
python3 codex-client.py shell <thread_id> "<command>" --timeout 60
```

## Event Types

Durante um `run` ou `resume`, o script processa estes eventos automaticamente:

| Evento | O que faz |
|---|---|
| `item/agentMessage/delta` | Stream do texto da resposta do agente → stdout |
| `item/started` | Inicio de item (comando, file change, busca) → stderr |
| `item/completed` | Conclusao de item com resultado → stderr |
| `item/commandExecution/outputDelta` | Stream de stdout/stderr de comando → stderr |
| `turn/started` | Turn iniciou |
| `turn/completed` | Turn terminou (completed, interrupted, ou failed) |
| `turn/plan/updated` | Agente compartilhou/atualizou plano → stderr |
| `turn/diff/updated` | Diff agregado das mudancas (-v para ver) |
| `thread/status/changed` | Status da thread mudou |
| `thread/tokenUsage/updated` | Uso de tokens (-v para ver) |

### Approvals

Quando `--approval` nao e `never`, o servidor envia requests de aprovacao para:
- `item/commandExecution/requestApproval` — execucao de comando
- `item/fileChange/requestApproval` — mudanca de arquivo

Não presuma que autoaprovação é segura. Antes de usar policy interativa, confirme
o comportamento da versão atual do helper. Para ações destrutivas, externas ou
privilegiadas, exija autorização humana fora do turno automatizado.

## Workflow

### Orchestrator Delegating to Codex

### Cenario tipico: implementar feature

1. **Understand the requirement**: the operator asks for a feature
2. **Write the spec**: the orchestrator defines what to build
3. **Delegar para Codex**: usar `codex-client.py run` com prompt detalhado
4. **Monitorar**: o script faz streaming dos eventos
5. **Continuar se necessario**: usar `resume` com o thread_id capturado
6. **Verificar**: usar `exec` para rodar testes ou checar resultados

### Exemplo: implementar endpoint

```bash
# 1. Delegar implementacao
python3 codex-client.py run \
  "Implement POST /api/users/create with: name (required, non-empty), email (required, valid format), password (required, min 8 chars). Return 201 on success, 400 on validation error. Add Zod schema validation." \
  --cwd /path/to/your/project \
  --timeout 600

# 2. Verificar testes
python3 codex-client.py exec npm test --cwd /path/to/your/project --timeout 120

# 3. Se preciso ajustar, resumir a thread
python3 codex-client.py resume thr_xxx \
  "The email validation is too strict. Allow plus addressing (user+tag@domain.com)." \
  --timeout 300
```

### Exemplo: review de codigo

```bash
# Fork da thread atual para review
python3 codex-client.py fork thr_xxx

# No novo thread, pedir review
python3 codex-client.py resume thr_yyy \
  "Review all uncommitted changes. Focus on security, error handling, and test coverage." \
  --timeout 300
```

## Key Parameters Reference

### thread/start
| Param | Tipo | Default | Descricao |
|---|---|---|---|
| `model` | string | server default | Model ID (ver `models`) |
| `cwd` | string | null | Working directory |
| `approvalPolicy` | string | null | never, onRequest, unlessTrusted, onFailed |
| `sandbox` | string | null | workspace-write, read-only, danger-full-access |
| `personality` | string | null | Personality preset |

### turn/start
| Param | Tipo | Default | Descricao |
|---|---|---|---|
| `threadId` | string | required | Thread ID |
| `input` | array | required | Lista de items: text, image, localImage, skill |
| `cwd` | string | null | Override working directory |
| `model` | string | null | Override model |
| `effort` | string | null | low, medium, high |
| `sandboxPolicy` | object | null | Override sandbox (tipo detalhado) |
| `outputSchema` | object | null | JSON schema para resposta estruturada |

### Input item types
```json
{"type": "text", "text": "Explain this code"}
{"type": "image", "url": "https://.../image.png"}
{"type": "localImage", "path": "/tmp/screenshot.png"}
{"type": "skill", "name": "skill-creator", "path": "/path/to/SKILL.md"}
```

### Sandbox policy (detailed, for turn/start)
```json
{
  "type": "workspace-write",
  "writableRoots": ["/path/to/project"],
  "networkAccess": true,
  "readOnlyAccess": {"type": "fullAccess"}
}
```

## Error Handling

- **Connection refused no TCP 1455**: o daemon pode estar escutando só no unix
  socket `~/.codex/app-server-control/app-server-control.sock`. O helper faz
  fallback automático (nota em stderr); via API crua, conecte com
  `websockets.connect("ws://localhost", unix=True, path=<sock>, max_size=None)`.
  Verificar `ps aux | grep app-server` e `ss -tlnp | grep codex`.
- **Not initialized error**: enviar `initialize` antes de qualquer outro metodo
- **Turn failed**: verificar `codexErrorInfo` no evento de erro
  - `ContextWindowExceeded`: contexto cheio, usar `thread/compact/start`
  - `UsageLimitExceeded`: limite de uso, aguardar reset
  - `HttpConnectionFailed`: erro de rede upstream
  - `SandboxError`: problema de sandbox, verificar `cwd` e permissoes
- **Timeout**: aumentar `--timeout` para tarefas longas

## Advanced: Raw API Access

Para operacoes nao cobertas pelo script, a API JSON-RPC 2.0 pode ser usada
diretamente via WebSocket. Cada mensagem e um JSON object:

Conexao via unix socket (websockets 17.1 — o parser rejeita o esquema
`ws+unix://`; use `unix=True` + `path`):

```python
ws = await websockets.connect(
    "ws://localhost",
    unix=True,
    path="~/.codex/app-server-control/app-server-control.sock",
    max_size=None,
)
```

**Request** (tem `id`):
```json
{"method": "thread/start", "id": 1, "params": {"model": "gpt-5.4"}}
```

**Response** (mesmo `id`):
```json
{"id": 1, "result": {"thread": {"id": "thr_123"}}}
```

**Notification** (sem `id`):
```json
{"method": "turn/started", "params": {"turn": {"id": "turn_456"}}}
```

Para metodos experimentais, incluir `capabilities.experimentalApi: true` no
`initialize`.

### Metodos disponiveis (resumo)

**Threads:** `thread/start`, `thread/resume`, `thread/fork`, `thread/read`,
`thread/list`, `thread/turns/list`, `thread/loaded/list`, `thread/name/set`,
`thread/goal/set`, `thread/goal/get`, `thread/goal/clear`, `thread/archive`,
`thread/unarchive`, `thread/delete`, `thread/unsubscribe`, `thread/rollback`,
`thread/compact/start`, `thread/shellCommand`, `thread/inject_items`,
`thread/metadata/update`

**Turns:** `turn/start`, `turn/steer`, `turn/interrupt`

**Review:** `review/start`

**Commands:** `command/exec`, `command/exec/write`, `command/exec/resize`,
`command/exec/terminate`

**Models:** `model/list`

**Skills:** `skills/list`, `skills/config/write`

**Config:** `config/read`, `config/value/write`, `config/batchWrite`

**Filesystem:** `fs/readFile`, `fs/writeFile`, `fs/createDirectory`,
`fs/readDirectory`, `fs/remove`, `fs/copy`, `fs/watch`, `fs/unwatch`

**MCP:** `mcpServerStatus/list`, `mcpServer/resource/read`, `mcpServer/tool/call`

**Auth:** `account/read`, `account/login/start`, `account/logout`,
`account/rateLimits/read`, `account/usage/read`

Para metodos não cobertos aqui, verificar o comportamento real do servidor com
chamadas read-only antes de usar (a referência completa que existia em
`~/codex-app-server.md` não está mais disponível nesta máquina).

## Conventions
- Sempre passar `--cwd` ao rodar tarefas de codigo (define o sandbox workspace)
- Escolher approval/sandbox por menor privilégio e pelo contrato do caller
- Capturar o `thread_id` do stderr para possivel continuacao
- Usar `--timeout` generoso para taremas complexas (600s+)
- Usar `-v` para debug (printa todos os eventos raw em stderr)
- Output do agente vai para stdout; metadados para stderr

## Responsibility Boundary

**Do:** operar o app-server Codex por WebSocket, criar/retomar threads,
configurar sandbox/cwd/modelo, enviar turnos, acompanhar eventos, executar
comandos autorizados e retornar estado verificável.

**Do not:** substituir `@execute-plan`, decidir produto, expor tokens, assumir
que evento parcial é conclusão ou contornar autorização/sandbox.

## Stop Conditions

- App-server indisponível após diagnóstico bounded.
- Operação exige credencial, autorização ou sandbox não concedido.
- Protocolo observado diverge da referência em ação state-mutating.
- Thread não alcança evento terminal; preservar IDs e último estado.

## Common Mistakes
- **Esquecer `--cwd`**: sem cwd, o agente nao sabe onde trabalhar e o sandbox
  pode nao ter acesso aos arquivos do projeto
- **Timeout muito curto**: tarefas de codigo complexas podem levar 5-10 min.
  Default e 300s (5 min). Use 600+ para tarefas grandes
- **Nao capturar thread_id**: sem o thread_id, nao da pra resumir a conversa
  depois. O script printa `[thread_id=xxx]` no stderr no final
- **Usar `danger-full-access` sem necessidade**: preferir `workspace-write` que
  isola o agente no diretorio do projeto
- **Usar `approval never` como bypass**: automação não amplia autorização.
  Ações destrutivas/externas continuam exigindo confirmação explícita.
- **Confiar cegamente na referência de API**: verificar `--help`, versão do
  servidor/helper e endpoint read-only antes de ação mutante.
- **Misturar stdout e stderr**: o agente usa stdout para texto, stderr para
  metadados. Para capturar so a resposta: `2>/dev/null`
- **Nao verificar se servidor esta rodando**: sempre fazer `curl -s
  http://127.0.0.1:1455/readyz` antes se houver duvida
- **Assumir que o app-server esta sempre no TCP 1455**: nesta maquina o daemon
  roda com `--listen unix://` e o socket canônico é
  `~/.codex/app-server-control/app-server-control.sock`. Se o readyz recusar,
  deixe o fallback do helper agir ou aponte `CODEX_APP_SERVER_URL=ws+unix://`.
  O parser do `websockets` rejeita `ws+unix://` em `connect()` direto — use
  `unix=True, path=...` na API crua
- **Achar que `read-only` permite testes**: `read-only` bloqueia escrita, entao
  testes que criam arquivos vao falhar. Usar `workspace-write` para testes

## Verification
- Antes de delegar: servidor rodando? (`curl -s http://127.0.0.1:1455/readyz`)
- Apos delegar: thread_id capturado? Turn completou sem erro?
- Para continuacao: thread_id valido para `resume`?
- Para comandos: exit code verificado?
