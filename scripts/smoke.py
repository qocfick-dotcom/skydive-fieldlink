"""Check the public MCP server over stdio, no screen, shell input or PLC needed."""
import asyncio
import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main():
    env = dict(os.environ, FREEFALL_DECIDER="local",
               FF_FIELD_CATALOG=str(ROOT / "examples/field-guide.json"))
    params = StdioServerParameters(command=sys.executable,
        args=["-I", "-B", "-X", "utf8", str(ROOT / "adapter/codex_freefall.py")],
        cwd=ROOT, env=env)
    async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as session:
        await session.initialize()
        names = [t.name for t in (await session.list_tools()).tools]
        assert len(names) == len(set(names)) == 49
        assert {"freefall_workbench", "freefall_tia_navigate", "freefall_apps", "freefall_switch", "freefall_scene", "freefall_takeover", "freefall_field_status", "freefall_field_report", "freefall_tia_tree", "freefall_step", "windows_mcp_batch",
                "freefall_editor_focus", "freefall_bind_editor"} <= set(names)

        async def call(name, **params):
            r = await session.call_tool(name, params)
            if r.isError:
                raise RuntimeError(r.content[0].text)
            return json.loads(r.content[0].text)

        state = await call("freefall_status")
        assert not state["connected"]
        print(state["release"], len(names), "tools")
        result = await call("freefall_field_guide", project="DEMO", station="A",
                            topic="alarm", alarm=17)
        assert result["status"] == "example" and not result["live_sample"]
        print(result["operator"])
        start = await call("freefall_io_start", source="jsonl", label="synthetic",
                           points={"I10.2":"fixture"}, active={"I10.2":1},
                           seconds=20, path=str(ROOT / "examples/events.jsonl"), history=True)
        watch = start["watch_id"]
        try:
            async with asyncio.timeout(6):
                while True:
                    batch = await call("freefall_io_poll", watch_id=watch)
                    if batch["events"] and batch["events"][-1]["kind"] == "gap":
                        break
                    if batch["status"] in ("ended", "failed", "expired"):
                        raise RuntimeError(batch["status"])
                    await asyncio.sleep(.05)
            assert [e.get("pulse_ms") for e in batch["events"] if "pulse_ms" in e] == [200]
            print("PASS: 200 ms pulse in replay, gap recorded. No live values.")
        finally:
            await call("freefall_io_stop", watch_id=watch)


if __name__ == "__main__":
    asyncio.run(main())
