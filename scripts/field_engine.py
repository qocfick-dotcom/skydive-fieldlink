"""Small read-only tools for a single live call. No TIA session, shell or file tools."""

import asyncio
import http.client
import json
import os
import secrets
import sys
import time


def query_station(question: str, detail=False):
    conn = http.client.HTTPConnection("127.0.0.1", int(os.environ["FF_QUERY_PORT"]), timeout=10)
    try:
        body = json.dumps({"query": question[:1800], "detail": detail})
        conn.request(
            "POST",
            "/read",
            body,
            {
                "Authorization": "Bearer " + os.environ["FF_QUERY_TOKEN"],
                "Content-Type": "application/json",
            },
        )
        response = conn.getresponse()
        if response.status != 200:
            return {"error": "现场只读服务不可用，请勿推测现场状态"}
        return json.loads(response.read(80000))
    finally:
        conn.close()


def mcp_main():
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("freefall-station")

    @server.tool()
    def read_station(query: str) -> dict:
        """只读查询当前工位的 PLC 信号、最近输入变化、报警、阀岛、步骤或诊断。query 传用户原问题。请区分工程定义和当前采样。"""
        return query_station(query)

    @server.tool()
    def trace_io(query: str) -> dict:
        """查一个设备或 I/Q 地址的电气页、PLC 程序引用、HMI 标签和差异。不会写入设备。"""
        return query_station(query, True)

    server.run(transport="stdio")


async def coordinator_tools(servers):
    """Discover this session's loopback coordinator. Never delegate station commands."""
    from urllib.parse import urlsplit

    tools = set()
    for spec in servers:
        if spec.get("type") != "http":
            continue
        u = urlsplit(spec["url"])
        if u.scheme != "http" or u.hostname != "127.0.0.1" or u.path != "/mcp":
            continue
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        headers = {
            h["name"]: h["value"]
            for h in spec.get("headers", [])
            if h["name"].lower() == "authorization"
        }
        async with httpx.AsyncClient(
            headers=headers, trust_env=False, follow_redirects=False, timeout=4
        ) as client:
            async with streamable_http_client(spec["url"], http_client=client) as (rx, tx, _):
                async with ClientSession(rx, tx) as session:
                    await session.initialize()
                    tools.update(t.name for t in (await session.list_tools()).tools)
    return tools


def acp_main():
    """ACP backend with a narrow set of engineering operations, independent of microphone turns."""
    sessions = {}

    def reply(**data):
        msg = json.dumps({"jsonrpc": "2.0", **data}, ensure_ascii=False)
        sys.stdout.buffer.write(msg.encode("utf8") + b"\n")
        sys.stdout.buffer.flush()

    for raw in sys.stdin.buffer:
        msg = json.loads(raw)
        if "id" not in msg:
            continue
        method = msg.get("method")
        p = msg.get("params", {})
        rid = msg["id"]
        if method == "initialize":
            result = dict(
                protocolVersion=1,
                agentCapabilities={
                    "loadSession": False,
                    "promptCapabilities": {},
                    "mcpCapabilities": {"http": True},
                },
                agentInfo={"name": "freefall-project", "version": "1.0.0"},
            )
        elif method == "session/new":
            sid = secrets.token_hex(10)
            try:
                sessions[sid] = asyncio.run(coordinator_tools(p.get("mcpServers", [])))
            except Exception:
                reply(id=rid, error={"code": -32603, "message": "Local tool discovery failed"})
                continue
            result = {"sessionId": sid}
        elif method == "session/prompt" and p.get("sessionId") in sessions:
            texts = [x["text"] for x in p["prompt"] if x.get("type") == "text"]
            q = "\n".join(texts).rsplit("</qwen_audio_agent_backend_profile>", 1)[-1].strip()[-1800:]
            try:
                evidence = query_station(q, True)
                text = "\n".join(
                    [
                        evidence.get("summary") or evidence.get("error", "无工程结果"),
                        *evidence.get("details", []),
                    ]
                )[:2200]
            except (OSError, ValueError, KeyError):
                text = "工程查询服务无响应，尚未取得现场读数。"
            reply(
                method="session/update",
                params={
                    "sessionId": p["sessionId"],
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": text},
                    },
                },
            )
            # With ACP SDK on Windows, a coalesced end_turn can outrun the
            # notification handler. Allow it a dispatch cycle before closing.
            time.sleep(0.06)
            result = {"stopReason": "end_turn"}
        else:
            reply(id=rid, error={"code": -32601, "message": "Unsupported operation"})
            continue
        reply(id=rid, result=result)


if __name__ == "__main__":
    if sys.argv[1:] == ["--acp"]:
        acp_main()
    elif sys.argv[1:] == ["--mcp"]:
        mcp_main()
    else:
        raise SystemExit("Specify --acp or --mcp")
