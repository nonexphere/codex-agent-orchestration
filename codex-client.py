#!/usr/bin/env python3
"""
Codex App Server Client

Orchestrate Codex agents via the WebSocket app-server API.
Reference: this script's docstrings + SKILL.md (the former
~/codex-app-server.md reference doc is no longer on this machine).

Usage:
  codex-client.py run <prompt> [options]
  codex-client.py resume <thread_id> <prompt> [options]
  codex-client.py threads [--limit N]
  codex-client.py models
  codex-client.py exec <cmd...> [--cwd PATH] [--timeout SECONDS]
  codex-client.py steer <thread_id> <turn_id> <prompt>
  codex-client.py interrupt <thread_id> <turn_id>
  codex-client.py read <thread_id> [--turns]
  codex-client.py goal <thread_id> <objective>

Options:
  --cwd PATH          Working directory for the thread
  --model MODEL       Model to use
  --effort EFFORT     Reasoning effort: low, medium, high
  --approval POLICY   Approval policy: never, onRequest, unlessTrusted, onFailed
  --sandbox MODE      Sandbox: workspace-write, read-only, danger-full-access
  --timeout SECONDS   Timeout for turn completion (default: 300)
  -v, --verbose       Print all raw events to stderr
"""

import asyncio
import json
import sys
import os
import argparse
from datetime import datetime

try:
    import websockets
except ImportError:
    print("Error: websockets not installed. Run: pip3 install --break-system-packages websockets", file=sys.stderr)
    sys.exit(1)

CODEX_URL = os.environ.get("CODEX_APP_SERVER_URL", "ws://127.0.0.1:1455/")
# Canonical unix control socket of the codex app-server daemon (--listen unix://).
CODEX_CONTROL_SOCK = os.path.expanduser("~/.codex/app-server-control/app-server-control.sock")
CLIENT_INFO = {
    "name": "codex_orchestrator",
    "title": "Codex Orchestrator",
    "version": "0.1.0",
}


class CodexClient:
    def __init__(self, url=CODEX_URL, auto_approve=True, verbose=False):
        self.url = url
        self.auto_approve = auto_approve
        self.verbose = verbose
        self.ws = None
        self._next_id = 0
        self._pending = {}
        self._agent_text = []
        self._items = []
        self._turn_completed = False
        self._turn_error = None
        self._current_thread_id = None
        self._current_turn_id = None

    def next_id(self):
        self._next_id += 1
        return self._next_id

    async def _dial(self, url):
        # "ws+unix://<path>" targets a unix socket; websockets' URI parser
        # rejects that scheme, so translate to unix=True + path here.
        if url.startswith("ws+unix://"):
            path = url[len("ws+unix://"):] or CODEX_CONTROL_SOCK
            return await websockets.connect("ws://localhost", unix=True, path=path, max_size=None)
        return await websockets.connect(url, max_size=None)

    async def connect(self):
        try:
            self.ws = await self._dial(self.url)
        except Exception as e:
            # TCP refused: fall back to the daemon's unix control socket.
            if self.url.startswith("ws+unix://") or not os.path.exists(CODEX_CONTROL_SOCK):
                print(f"Error: Cannot connect to {self.url}: {e}", file=sys.stderr)
                print("Is codex app-server running? Check: curl -s http://127.0.0.1:1455/readyz", file=sys.stderr)
                sys.exit(1)
            print(f"Note: {self.url} refused; retrying via unix socket {CODEX_CONTROL_SOCK}", file=sys.stderr)
            try:
                self.ws = await self._dial("ws+unix://")
            except Exception as e2:
                print(f"Error: Cannot connect to unix socket {CODEX_CONTROL_SOCK}: {e2}", file=sys.stderr)
                sys.exit(1)
        asyncio.create_task(self._reader())

    async def _reader(self):
        try:
            async for raw in self.ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    if self.verbose:
                        print(f"[raw] {raw}", file=sys.stderr)
                    continue
                await self._handle_message(msg)
        except websockets.exceptions.ConnectionClosed:
            pass
        except Exception as e:
            if self.verbose:
                print(f"[reader error] {e}", file=sys.stderr)

    async def _handle_message(self, msg):
        if "id" in msg and ("result" in msg or "error" in msg):
            future = self._pending.pop(msg["id"], None)
            if future and not future.done():
                future.set_result(msg)
            return

        if "id" in msg and "method" in msg:
            await self._handle_server_request(msg)
            return

        method = msg.get("method", "")
        params = msg.get("params", {})

        if self.verbose:
            print(f"[event] {method}: {json.dumps(params)[:500]}", file=sys.stderr)

        await self._handle_notification(method, params)

    async def _handle_server_request(self, msg):
        method = msg.get("method", "")
        req_id = msg["id"]
        params = msg.get("params", {})

        if "requestApproval" in method:
            if self.auto_approve:
                decision = "accept"
                if self.verbose:
                    print(f"[auto-approve] {method}", file=sys.stderr)
            else:
                print(f"\n[Approval needed] {method}", file=sys.stderr)
                print(json.dumps(params, indent=2), file=sys.stderr)
                decision = "accept"

            await self.ws.send(json.dumps({"id": req_id, "result": decision}))

        elif method == "tool/requestUserInput":
            print(f"\n[User input requested] {json.dumps(params)}", file=sys.stderr)
            await self.ws.send(json.dumps({"id": req_id, "result": {}}))

        elif method == "item/tool/call":
            print(f"\n[Dynamic tool call] {json.dumps(params)}", file=sys.stderr)
            await self.ws.send(json.dumps({"id": req_id, "result": {"contentItems": [], "success": False}}))

        else:
            if self.verbose:
                print(f"[unknown server request] {method}", file=sys.stderr)
            await self.ws.send(json.dumps({"id": req_id, "result": {}}))

    async def _handle_notification(self, method, params):
        if method == "item/agentMessage/delta":
            delta = params.get("delta", "")
            self._agent_text.append(delta)
            print(delta, end="", flush=True)

        elif method == "turn/started":
            turn = params.get("turn", {})
            self._current_turn_id = turn.get("id")

        elif method == "item/started":
            item = params.get("item", {})
            item_type = item.get("type", "unknown")
            if item_type == "commandExecution":
                cmd = " ".join(item.get("command", []))
                cwd = item.get("cwd", "")
                print(f"\n[cmd] {cmd}" + (f" (cwd: {cwd})" if cwd else ""), file=sys.stderr)
            elif item_type == "fileChange":
                changes = item.get("changes", [])
                for change in changes:
                    path = change.get("path", "?")
                    kind = change.get("kind", "?")
                    print(f"\n[file] {kind}: {path}", file=sys.stderr)
            elif item_type == "webSearch":
                query = item.get("query", "")
                print(f"\n[search] {query}", file=sys.stderr)
            elif item_type == "mcpToolCall":
                server = item.get("server", "?")
                tool = item.get("tool", "?")
                print(f"\n[mcp] {server}/{tool}", file=sys.stderr)

        elif method == "item/completed":
            item = params.get("item", {})
            self._items.append(item)
            item_type = item.get("type", "unknown")
            if item_type == "commandExecution":
                exit_code = item.get("exitCode")
                output = item.get("aggregatedOutput", "")
                status = item.get("status", "")
                duration = item.get("durationMs")
                dur_str = f" ({duration}ms)" if duration else ""
                print(f"[cmd {status} exit={exit_code}{dur_str}]", file=sys.stderr)
                if output:
                    print(output, file=sys.stderr)
            elif item_type == "fileChange":
                status = item.get("status", "")
                print(f"[file {status}]", file=sys.stderr)
            elif item_type == "agentMessage":
                pass
            elif item_type == "exitedReviewMode":
                review = item.get("review", "")
                print(f"\n[review]\n{review}", file=sys.stderr)

        elif method == "item/commandExecution/outputDelta":
            delta = params.get("delta", "")
            print(delta, end="", file=sys.stderr)

        elif method == "turn/completed":
            turn = params.get("turn", {})
            status = turn.get("status", "unknown")
            error = turn.get("error")
            self._turn_completed = True
            if status == "failed":
                self._turn_error = error
                if error:
                    print(f"\n[turn failed] {json.dumps(error)}", file=sys.stderr)
            elif status == "interrupted":
                print(f"\n[turn interrupted]", file=sys.stderr)
            elif status == "completed":
                pass

        elif method == "turn/plan/updated":
            plan = params.get("plan", [])
            explanation = params.get("explanation")
            if explanation:
                print(f"\n[plan] {explanation}", file=sys.stderr)
            for step in plan:
                s = step.get("step", "")
                st = step.get("status", "")
                marker = {"pending": "[ ]", "inProgress": "[~]", "completed": "[x]"}.get(st, "[?]")
                print(f"  {marker} {s}", file=sys.stderr)

        elif method == "turn/diff/updated":
            diff = params.get("diff", "")
            if diff and self.verbose:
                print(f"\n[diff]\n{diff[:2000]}", file=sys.stderr)

        elif method == "thread/tokenUsage/updated":
            if self.verbose:
                print(f"[tokens] {json.dumps(params)}", file=sys.stderr)

        elif method == "thread/status/changed":
            if self.verbose:
                print(f"[thread status] {json.dumps(params.get('status', {}))}", file=sys.stderr)

        elif method == "serverRequest/resolved":
            pass

        elif method == "thread/started":
            pass

    async def send_request(self, method, params=None):
        req_id = self.next_id()
        msg = {"method": method, "id": req_id}
        if params:
            msg["params"] = params
        future = asyncio.get_event_loop().create_future()
        self._pending[req_id] = future
        await self.ws.send(json.dumps(msg))
        try:
            result = await asyncio.wait_for(future, timeout=30)
        except asyncio.TimeoutError:
            raise TimeoutError(f"Request {method} (id={req_id}) timed out")
        if "error" in result:
            err = result["error"]
            raise Exception(f"API error on {method}: {json.dumps(err)}")
        return result.get("result", {})

    async def send_notification(self, method, params=None):
        msg = {"method": method}
        if params:
            msg["params"] = params
        await self.ws.send(json.dumps(msg))

    async def initialize(self):
        result = await self.send_request("initialize", {
            "clientInfo": CLIENT_INFO,
            "capabilities": {"experimentalApi": True},
        })
        await self.send_notification("initialized", {})
        return result

    async def start_thread(self, cwd=None, model=None, approval_policy="never", sandbox="workspace-write"):
        params = {}
        if cwd:
            params["cwd"] = os.path.abspath(cwd)
        if model:
            params["model"] = model
        if approval_policy:
            params["approvalPolicy"] = approval_policy
        if sandbox:
            params["sandbox"] = sandbox
        result = await self.send_request("thread/start", params)
        thread = result.get("thread", {})
        self._current_thread_id = thread.get("id")
        return self._current_thread_id

    async def resume_thread(self, thread_id, model=None):
        params = {"threadId": thread_id}
        if model:
            params["model"] = model
        result = await self.send_request("thread/resume", params)
        self._current_thread_id = thread_id
        return thread_id

    async def start_turn(self, thread_id, prompt, cwd=None, model=None, effort=None, sandbox_policy=None):
        params = {
            "threadId": thread_id,
            "input": [{"type": "text", "text": prompt}],
        }
        if cwd:
            params["cwd"] = os.path.abspath(cwd)
        if model:
            params["model"] = model
        if effort:
            params["effort"] = effort
        if sandbox_policy:
            params["sandboxPolicy"] = sandbox_policy
        result = await self.send_request("turn/start", params)
        turn = result.get("turn", {})
        self._current_turn_id = turn.get("id")
        return self._current_turn_id

    async def wait_for_turn(self, timeout=300):
        try:
            await asyncio.wait_for(self._wait_turn_loop(), timeout=timeout)
        except asyncio.TimeoutError:
            print(f"\n[timeout] Turn did not complete within {timeout}s", file=sys.stderr)

    async def _wait_turn_loop(self):
        while not self._turn_completed:
            await asyncio.sleep(0.05)

    async def steer(self, thread_id, turn_id, prompt):
        return await self.send_request("turn/steer", {
            "threadId": thread_id,
            "input": [{"type": "text", "text": prompt}],
            "expectedTurnId": turn_id,
        })

    async def interrupt(self, thread_id, turn_id):
        return await self.send_request("turn/interrupt", {
            "threadId": thread_id,
            "turnId": turn_id,
        })

    async def list_threads(self, limit=25, archived=False):
        params = {"limit": limit, "archived": archived}
        return await self.send_request("thread/list", params)

    async def list_models(self):
        return await self.send_request("model/list", {"includeHidden": False})

    async def exec_command(self, command, cwd=None, timeout_ms=30000):
        params = {"command": command}
        if cwd:
            params["cwd"] = os.path.abspath(cwd)
        params["timeoutMs"] = timeout_ms
        return await self.send_request("command/exec", params)

    async def read_thread(self, thread_id, include_turns=False):
        return await self.send_request("thread/read", {
            "threadId": thread_id,
            "includeTurns": include_turns,
        })

    async def set_goal(self, thread_id, objective):
        return await self.send_request("thread/goal/set", {
            "threadId": thread_id,
            "objective": objective,
            "status": "active",
        })

    async def set_name(self, thread_id, name):
        return await self.send_request("thread/name/set", {
            "threadId": thread_id,
            "name": name,
        })

    async def fork_thread(self, thread_id):
        result = await self.send_request("thread/fork", {"threadId": thread_id})
        return result.get("thread", {}).get("id")

    async def archive_thread(self, thread_id):
        return await self.send_request("thread/archive", {"threadId": thread_id})

    async def delete_thread(self, thread_id):
        return await self.send_request("thread/delete", {"threadId": thread_id})

    async def rollback_thread(self, thread_id, num_turns=1):
        return await self.send_request("thread/rollback", {
            "threadId": thread_id,
            "numTurns": num_turns,
        })

    async def shell_command(self, thread_id, command):
        return await self.send_request("thread/shellCommand", {
            "threadId": thread_id,
            "command": command,
        })

    async def close(self):
        if self.ws:
            await self.ws.close()


# --- CLI Commands ---

async def cmd_run(args):
    client = CodexClient(auto_approve=True, verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()

        sandbox = args.sandbox
        thread_id = await client.start_thread(
            cwd=args.cwd,
            model=args.model,
            approval_policy=args.approval,
            sandbox=sandbox,
        )
        print(f"[thread] {thread_id}", file=sys.stderr)

        client._turn_completed = False
        client._turn_error = None

        turn_id = await client.start_turn(
            thread_id, args.prompt,
            cwd=args.cwd, model=args.model, effort=args.effort,
        )
        print(f"[turn] {turn_id}", file=sys.stderr)

        await client.wait_for_turn(timeout=args.timeout)

        print(f"\n[thread_id={thread_id}]", file=sys.stderr)
        if client._turn_error:
            sys.exit(1)
    finally:
        await client.close()


async def cmd_resume(args):
    client = CodexClient(auto_approve=True, verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        await client.resume_thread(args.thread_id, model=args.model)
        print(f"[thread] {args.thread_id} (resumed)", file=sys.stderr)

        client._turn_completed = False
        client._turn_error = None

        turn_id = await client.start_turn(
            args.thread_id, args.prompt,
            model=args.model, effort=args.effort,
        )
        print(f"[turn] {turn_id}", file=sys.stderr)

        await client.wait_for_turn(timeout=args.timeout)

        print(f"\n[thread_id={args.thread_id}]", file=sys.stderr)
        if client._turn_error:
            sys.exit(1)
    finally:
        await client.close()


async def cmd_threads(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        result = await client.list_threads(limit=args.limit, archived=args.archived)
        threads = result.get("data", [])
        if not threads:
            print("No threads found.")
            return
        for t in threads:
            tid = t.get("id", "?")
            name = t.get("name") or t.get("preview", "")[:60] or "(no preview)"
            created = t.get("createdAt", 0)
            status = t.get("status", {}).get("type", "?")
            dt = datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M") if created else "?"
            print(f"{tid}  {dt}  [{status}]  {name}")
        next_cursor = result.get("nextCursor")
        if next_cursor:
            print(f"\n(more threads available, use --limit to increase)")
    finally:
        await client.close()


async def cmd_models(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        result = await client.list_models()
        models = result.get("data", [])
        if not models:
            print("No models found.")
            return
        for m in models:
            mid = m.get("id", "?")
            display = m.get("displayName", mid)
            default = " (default)" if m.get("isDefault") else ""
            hidden = " [hidden]" if m.get("hidden") else ""
            efforts = m.get("supportedReasoningEfforts", [])
            effort_str = ", ".join(e.get("reasoningEffort", "") for e in efforts) if efforts else ""
            modalities = m.get("inputModalities", [])
            mod_str = "/".join(modalities) if modalities else ""
            print(f"{mid}  {display}{default}{hidden}")
            if effort_str:
                print(f"  efforts: {effort_str}")
            if mod_str:
                print(f"  modalities: {mod_str}")
    finally:
        await client.close()


async def cmd_exec(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        result = await client.exec_command(
            args.command, cwd=args.cwd,
            timeout_ms=args.timeout * 1000,
        )
        exit_code = result.get("exitCode", "?")
        stdout = result.get("stdout", "")
        stderr = result.get("stderr", "")
        if stdout:
            print(stdout)
        if stderr:
            print(stderr, file=sys.stderr)
        print(f"[exit={exit_code}]", file=sys.stderr)
        if exit_code and exit_code != 0:
            sys.exit(exit_code)
    finally:
        await client.close()


async def cmd_steer(args):
    client = CodexClient(auto_approve=True, verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        result = await client.steer(args.thread_id, args.turn_id, args.prompt)
        print(f"Steered turn {result.get('turnId', '?')}")
    finally:
        await client.close()


async def cmd_interrupt(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        await client.interrupt(args.thread_id, args.turn_id)
        print(f"Interrupted turn {args.turn_id} on thread {args.thread_id}")
    finally:
        await client.close()


async def cmd_read(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        result = await client.read_thread(args.thread_id, include_turns=args.turns)
        thread = result.get("thread", {})
        print(json.dumps(thread, indent=2))
    finally:
        await client.close()


async def cmd_goal(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        result = await client.set_goal(args.thread_id, args.objective)
        print(json.dumps(result, indent=2))
    finally:
        await client.close()


async def cmd_name(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        await client.set_name(args.thread_id, args.name)
        print(f"Renamed thread {args.thread_id} -> \"{args.name}\"")
    finally:
        await client.close()


async def cmd_fork(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        new_id = await client.fork_thread(args.thread_id)
        print(f"Forked thread: {args.thread_id} -> {new_id}")
    finally:
        await client.close()


async def cmd_archive(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        await client.archive_thread(args.thread_id)
        print(f"Archived thread: {args.thread_id}")
    finally:
        await client.close()


async def cmd_delete(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        await client.delete_thread(args.thread_id)
        print(f"Deleted thread: {args.thread_id}")
    finally:
        await client.close()


async def cmd_rollback(args):
    client = CodexClient(verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        await client.rollback_thread(args.thread_id, args.num_turns)
        print(f"Rolled back {args.num_turns} turn(s) on thread: {args.thread_id}")
    finally:
        await client.close()


async def cmd_shell(args):
    client = CodexClient(auto_approve=True, verbose=args.verbose)
    await client.connect()
    try:
        await client.initialize()
        await client.resume_thread(args.thread_id)
        await client.shell_command(args.thread_id, args.command)
        client._turn_completed = False
        await client.wait_for_turn(timeout=args.timeout)
    finally:
        await client.close()


def main():
    parser = argparse.ArgumentParser(
        description="Codex App Server Client",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Print all events to stderr")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # run
    p = subparsers.add_parser("run", help="Start a new thread and run a turn")
    p.add_argument("prompt", help="Prompt for the agent")
    p.add_argument("--cwd", default=None, help="Working directory")
    p.add_argument("--model", default=None, help="Model to use")
    p.add_argument("--effort", default=None, choices=["low", "medium", "high"], help="Reasoning effort")
    p.add_argument("--approval", default="never", choices=["never", "onRequest", "unlessTrusted", "onFailed"])
    p.add_argument("--sandbox", default="workspace-write", choices=["workspace-write", "read-only", "danger-full-access"])
    p.add_argument("--timeout", type=int, default=300, help="Turn timeout in seconds")
    p.set_defaults(func=cmd_run)

    # resume
    p = subparsers.add_parser("resume", help="Resume a thread and run a new turn")
    p.add_argument("thread_id", help="Thread ID to resume")
    p.add_argument("prompt", help="Prompt for the agent")
    p.add_argument("--model", default=None)
    p.add_argument("--effort", default=None, choices=["low", "medium", "high"])
    p.add_argument("--timeout", type=int, default=300)
    p.set_defaults(func=cmd_resume)

    # threads
    p = subparsers.add_parser("threads", help="List threads")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--archived", action="store_true", help="List archived threads")
    p.set_defaults(func=cmd_threads)

    # models
    p = subparsers.add_parser("models", help="List available models")
    p.set_defaults(func=cmd_models)

    # exec
    p = subparsers.add_parser("exec", help="Execute a command under sandbox")
    p.add_argument("command", nargs="+", help="Command and arguments")
    p.add_argument("--cwd", default=None)
    p.add_argument("--timeout", type=int, default=30, help="Command timeout in seconds")
    p.set_defaults(func=cmd_exec)

    # steer
    p = subparsers.add_parser("steer", help="Steer an active turn (append input without new turn)")
    p.add_argument("thread_id")
    p.add_argument("turn_id")
    p.add_argument("prompt")
    p.set_defaults(func=cmd_steer)

    # interrupt
    p = subparsers.add_parser("interrupt", help="Interrupt an active turn")
    p.add_argument("thread_id")
    p.add_argument("turn_id")
    p.set_defaults(func=cmd_interrupt)

    # read
    p = subparsers.add_parser("read", help="Read a stored thread without resuming")
    p.add_argument("thread_id")
    p.add_argument("--turns", action="store_true", help="Include turn history")
    p.set_defaults(func=cmd_read)

    # goal
    p = subparsers.add_parser("goal", help="Set a goal for a thread")
    p.add_argument("thread_id")
    p.add_argument("objective", help="Goal objective text")
    p.set_defaults(func=cmd_goal)

    # name
    p = subparsers.add_parser("name", help="Set a thread's display name")
    p.add_argument("thread_id")
    p.add_argument("name", help="New name for the thread")
    p.set_defaults(func=cmd_name)

    # fork
    p = subparsers.add_parser("fork", help="Fork a thread into a new thread ID")
    p.add_argument("thread_id")
    p.set_defaults(func=cmd_fork)

    # archive
    p = subparsers.add_parser("archive", help="Archive a thread")
    p.add_argument("thread_id")
    p.set_defaults(func=cmd_archive)

    # delete
    p = subparsers.add_parser("delete", help="Permanently delete a thread")
    p.add_argument("thread_id")
    p.set_defaults(func=cmd_delete)

    # rollback
    p = subparsers.add_parser("rollback", help="Roll back recent turns")
    p.add_argument("thread_id")
    p.add_argument("--num-turns", type=int, default=1, dest="num_turns")
    p.set_defaults(func=cmd_rollback)

    # shell
    p = subparsers.add_parser("shell", help="Run a shell command on a thread (outside sandbox)")
    p.add_argument("thread_id")
    p.add_argument("command", help="Shell command string")
    p.add_argument("--timeout", type=int, default=60)
    p.set_defaults(func=cmd_shell)

    args = parser.parse_args()
    asyncio.run(args.func(args))


if __name__ == "__main__":
    main()
