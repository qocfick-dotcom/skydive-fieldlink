"""A single stdio Codex client for an explicitly bound local conversation.
ChatGPT credentials, tools and realtime signaling stay with the official CLI.
"""

import asyncio
import json
import os
import shutil
from pathlib import Path
from uuid import UUID


class LiveProblem(RuntimeError):
    """Text suitable for the local call UI. Do not expose raw CLI errors there."""


class WriterBusy(LiveProblem):
    """The open desktop still owns this conversation."""


class AppServer:
    def __init__(self, thread, root):
        self.thread = str(UUID(thread))
        self.root = Path(root).resolve()
        self.pending = {}
        self.methods = {}
        self.sequence = 0
        self.proc = self.reader = None
        self.events = asyncio.Queue()
        self.closing = False

    async def open(self):
        exe = os.environ.get("CODEX_APP_RUNTIME_CLI_PATH") or shutil.which("codex.exe")
        if not exe or not Path(exe).is_file() or Path(exe).name.lower() != "codex.exe":
            exe = shutil.which("codex.exe")
        if not exe:
            raise LiveProblem("未找到本机 Codex CLI")
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            not in {
                "OPENAI_API_KEY",
                "CODEX_API_KEY",
                "CODEX_THREAD_ID",
                "CODEX_SESSION_ID",
                "CODEX_APP_TOOLS_PIPE_PATH",
                "CODEX_TOOL_CALL_ID",
                "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
                "CODEX_CI",
            }
        }
        self.proc = await asyncio.create_subprocess_exec(
            exe,
            "--enable",
            "realtime_conversation",
            "app-server",
            "--stdio",
            cwd=self.root,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=32 * 1024 * 1024,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        self.reader = asyncio.create_task(self.receive())
        await self.request(
            "initialize",
            {
                "clientInfo": {"name": "freefall_field", "title": "Freefall Field", "version": "0.1.0"},
                "capabilities": {"experimentalApi": True},
            },
        )
        await self.write({"method": "initialized", "params": {}})
        account = await self.request("account/read", {"refreshToken": False})
        if (account.get("account") or {}).get("type") != "chatgpt":
            raise LiveProblem("请先在这台电脑上用 ChatGPT 登录 Codex")

    async def identify(self):
        data = (await self.request("thread/read", {"threadId": self.thread}))["thread"]
        if (
            data["id"] != self.thread
            or Path(data["cwd"]).resolve() != self.root
            or data.get("ephemeral")
        ):
            raise LiveProblem("当前对话和工位目录不一致，未切换对话")
        return data

    async def resume(self):
        data = await self.identify()
        page = await self.request(
            "thread/turns/list",
            {"threadId": self.thread, "sortDirection": "desc", "limit": 1, "itemsView": "notLoaded"},
        )
        last = (page["data"] or [{}])[0]
        # An active turn in the desktop's own process can appear as an unfinished
        # interrupted turn to a second stdio reader.
        if (
            data["status"]["type"] == "active"
            or last.get("status") == "inProgress"
            or (
                last.get("status") == "interrupted"
                and last.get("startedAt")
                and last.get("completedAt") is None
            )
        ):
            raise WriterBusy("当前对话由电脑端处理")
        result = await self.request(
            "thread/resume", {"threadId": self.thread, "excludeTurns": True}, timeout=32
        )
        if result["thread"]["id"] != self.thread or Path(result["thread"]["cwd"]).resolve() != self.root:
            raise LiveProblem("对话核对失败，未另建会话")

    async def media_only(self):
        # No writer handoff. Real engineering requests go only to the desktop listener.
        data = await self.request(
            "thread/start",
            {
                "ephemeral": True,
                "cwd": str(self.root),
                "sandbox": "read-only",
                "approvalPolicy": "never",
                "developerInstructions": (
                    "仅为实时媒体提供临时通道。工程问题已另交原桌面对话，"
                    "只回复“已转交”，禁止执行任务或调用工具。"
                ),
            },
            timeout=32,
        )
        info = data["thread"]
        if not info["ephemeral"] or Path(info["cwd"]).resolve() != self.root:
            raise LiveProblem("实时媒体通道校验失败")
        self.thread = info["id"]

    async def write(self, msg):
        self.proc.stdin.write(
            (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        )
        await self.proc.stdin.drain()

    async def request(self, method, params, timeout=18):
        self.sequence += 1
        n = self.sequence
        self.methods[n] = method
        pending = self.pending[n] = asyncio.get_running_loop().create_future()
        try:
            await self.write({"id": n, "method": method, "params": params})
            return await asyncio.wait_for(pending, timeout)
        finally:
            self.pending.pop(n, None)
            self.methods.pop(n, None)

    async def receive(self):
        try:
            while raw := await self.proc.stdout.readline():
                obj = json.loads(raw)
                if "method" not in obj:
                    p = self.pending.get(obj.get("id"))
                    if p and not p.done():
                        if "error" in obj:
                            err = obj["error"]
                            method = self.methods.get(obj["id"], "RPC")
                            code = err.get("code")
                            if (
                                method == "thread/resume"
                                and "active writer" in str(err.get("message", "")).lower()
                            ):
                                p.set_exception(WriterBusy("当前对话由电脑端处理"))
                            else:
                                p.set_exception(LiveProblem(f"Codex 请求失败（{method}，{code}）"))
                        else:
                            p.set_result(obj.get("result") or {})
                    continue
                if "id" in obj:
                    # No blind remote approval of a filesystem, tool or device action.
                    await self.write(
                        {
                            "id": obj["id"],
                            "error": {"code": -32000, "message": "Desktop decision required"},
                        }
                    )
                    self.events.put_nowait(("needsDesktop", {}))
                    continue
                m = obj["method"]
                params = obj.get("params") or {}
                if params.get("threadId") == self.thread and (
                    m.startswith("thread/realtime/")
                    or m in {"turn/started", "turn/completed", "item/started", "item/completed", "error"}
                ):
                    self.events.put_nowait((m, params))
        finally:
            for p in list(self.pending.values()):
                if not p.done():
                    p.set_exception(LiveProblem("本机 Codex 已断开"))
            if not self.closing:
                self.events.put_nowait(("disconnect", {}))

    async def close(self):
        self.closing = True
        if self.proc and self.proc.returncode is None:
            self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except TimeoutError:
                if self.proc.returncode is None:
                    self.proc.terminate()
                await self.proc.wait()
        if self.reader:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
