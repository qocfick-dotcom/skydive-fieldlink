"""Run a local read-only station view without opening phone access or a PLC connection."""
import argparse
import asyncio
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
from aiohttp import web
from fieldcall.project import Project
from fieldcall.signals import Signals
from fieldcall.station import StationView
from io_watch import now_ms


def example():
    # These addresses exist only in the training example.
    rows = {
        "I10.2": ("复位按钮", "iReset"), "I10.3": ("启动按钮", "iStart"),
        "I11.0": ("托盘到位", "iPalletIn"), "I11.1": ("定位销伸出到位", "iPinOut"),
        "I11.2": ("夹紧到位", "iClampClosed"), "I11.3": ("松开到位", "iClampOpen"),
        "Q15.0": ("定位销伸出阀", "oPinOut"), "Q15.1": ("夹紧电磁阀", "oClamp"),
        "Q16.0": ("工作指示灯", "oRunLamp"), "Q16.1": ("报警指示灯", "oAlarmLamp"),
    }
    return SimpleNamespace(
        station="OP12", plc="PLC_OP12", file=Path("Training_OP12.ap20"),
        labels={k: name for k, (name, _) in rows.items()},
        rows={k: dict(symbol=s) for k, (_, s) in rows.items()}, conflicts=set(),
        pages={k: {f"训练图纸 p.{10+i//3}"} for i,k in enumerate(rows)},
        refs={k: [f"Station12.scl L{20+i}"] for i,k in enumerate(rows)},
        alarm={"A032": {"text": "夹紧到位等待超时"}},
        steps={"blockCodes": {"7": "等待夹紧反馈"}, "units": {
            "U1": {"auto": {"steps": {"30": {"text": "工件夹紧"}}}}}},
    )


async def playback(sig):
    # Replay synthetic *measurements* through the same ingestion path. No I/O command exists.
    script = [(-2300, "I11.0", 1), (-2050, "Q15.0", 1), (-1820, "I11.1", 1),
              (-1500, "Q15.1", 1), (-1300, "I11.3", 0), (-720, "Q16.1", 1),
              (-440, "I10.2", 1), (-240, "I10.2", 0)]
    while True:
        sig.gap("模拟回放")
        values = dict.fromkeys(sig.p.labels, 0)
        values["I11.3"] = 1

        def emit(at):
            sig.image(dict(at=at, source="sim", quality="good", io=dict(values),
                           alarms=["A032"] if values["Q16.1"] else [],
                           seq={"U1": {"StepNo": 30, "BlockCode": 7}}), True)

        now = now_ms()
        emit(now - 2400)
        for offset, k, v in script:
            values[k] = v
            emit(now + offset)
        while now_ms() - now < 12000:
            emit(now_ms())
            await asyncio.sleep(.4)


@web.middleware
async def private(req, handler):
    res = await handler(req)
    res.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                        "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                        "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; "
                        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"})
    return res


async def serve(args):
    p = example() if args.demo else Project(args.project, args.plc, args.station, args.root,
                                             args.hmi_port, args.app, args.host)
    sig = Signals(p, lambda _: None) if args.demo or args.hmi else None
    view = StationView(p, lambda: (sig, None), demo=args.demo)
    app = web.Application(middlewares=[private])
    view.mount(app)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    jobs = []
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        view.authority = "127.0.0.1:" + str(runner.addresses[0][1])
        if sig:
            jobs.append(asyncio.create_task(playback(sig) if args.demo else sig.follow()))
        if not args.demo:
            jobs.append(asyncio.create_task(asyncio.to_thread(p.add_pdfs)))
        os.startfile("http://" + view.authority + "/station#" + view.key)
        print("工位诊断已开启。按 Ctrl+C 退出，关闭网页 90 秒后自动结束。")
        while time.monotonic() - view.last_seen < 90:
            await asyncio.sleep(2)
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        await runner.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--demo", action="store_true")
    choice.add_argument("--project", type=Path)
    parser.add_argument("--station", default="")
    parser.add_argument("--plc", default="")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--hmi", action="store_true", help="Read the existing local HMI mapping")
    parser.add_argument("--hmi-port", type=int, default=0)
    parser.add_argument("--app", default="")
    parser.add_argument("--host", default="")
    args = parser.parse_args()
    if args.demo and args.hmi:
        parser.error("演示不能读取现场数据")
    try:
        asyncio.run(serve(args))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        if sys.stderr is not None:
            raise
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(exc)[:350], "Freefall · 工位诊断", 16)


if __name__ == "__main__":
    main()
