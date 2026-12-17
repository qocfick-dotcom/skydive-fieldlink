"""Local interactive setup. Only the bundled, throwaway test window is selected."""
import asyncio
import subprocess
import sys
from pathlib import Path

ADAPTER = Path(__file__).resolve().parents[1] / "adapter"
sys.path.insert(0, str(ADAPTER))
from desktop import Desktop


async def main():
    if not sys.stdin.isatty():
        raise SystemExit("Open an interactive Windows terminal to review the native prompt.")
    print("Test window only. Read the prompt and accept or decline. No hardware connection.")
    app = await asyncio.create_subprocess_exec(
        str(ADAPTER / "freefall-fixture.exe"), stdin=subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE)
    bridge = Desktop("freefall-fixture", "dry-run", 30)
    try:
        ready = await asyncio.wait_for(app.stdout.readline(), 10)
        if ready.strip() != f"ready pid={app.pid}".encode():
            raise RuntimeError("Test window unavailable")
        await bridge.start(editor_pid=app.pid, terminal=True)
        # This one-frame check owns the fixture task. Let the native client
        # finish it normally before the local transport closes.
        await bridge.session.emit("task.updated", task_id=1, state="done", title="Private window test")
        if await asyncio.wait_for(bridge.proc.wait(), 5) != 0:
            raise RuntimeError("Native test window client failed to finish")
        print("Private test window connected. No input sent.")
    finally:
        await bridge.close()
        if app.returncode is None:
            try:
                app.terminate()
            except ProcessLookupError:
                pass
        await app.wait()


if __name__ == "__main__":
    asyncio.run(main())
