"""Freefall Field Call launcher. No TIA attachment or PLC connections."""

import argparse
import asyncio
import ipaddress
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "adapter"))


def arguments():
    state = Path(os.environ["LOCALAPPDATA"]) / "Freefall-Codex" / "fieldcall"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--lan", action="store_true", help="Local WebRTC: prefer physical USB Ethernet, then Wi-Fi"
    )
    parser.add_argument("--bind", help="Business WLAN IPv4, never a controller interface")
    parser.add_argument("--project", type=Path)
    parser.add_argument("--station", default="")
    parser.add_argument("--plc", default="")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--app", default="")
    parser.add_argument("--host", default="")
    parser.add_argument("--hmi-port", type=int, default=0)
    parser.add_argument("--pdf", type=Path, action="append", default=[])
    parser.add_argument("--source", choices=("hmi", "superplc"), default="hmi")
    parser.add_argument(
        "--provider", help="Optional Freefall live backend, phone must opt in", default=""
    )
    parser.add_argument("--port", type=int, default=8743)
    parser.add_argument("--panel", type=int, default=18743)
    parser.add_argument("--state", type=Path, default=state)
    parser.add_argument("--hours", type=int, choices=range(1, 13), default=4)
    parser.add_argument(
        "--model",
        type=Path,
        default=Path(os.environ["LOCALAPPDATA"])
        / "Programs"
        / "CodexVoice"
        / "models"
        / "faster-whisper-small",
    )
    parser.add_argument("--clip", type=Path, default=ROOT / "local" / "fieldcall" / "clip")
    parser.add_argument("--open", action="store_true")
    parser.add_argument(
        "--codex-thread", default="", help="Exact desktop Codex conversation ID for this station"
    )
    parser.add_argument(
        "--voice-setup", action="store_true", help="Open the local live voice setup panel"
    )
    parser.add_argument(
        "--mobile", action="store_true", help="Start a temporary, encrypted cellular phone entry"
    )
    args = parser.parse_args()
    if args.codex_thread:
        from uuid import UUID

        args.codex_thread = str(UUID(args.codex_thread))
        if args.provider:
            parser.error("Choose a single voice provider")
    if not args.bind:
        if not args.mobile and not args.voice_setup:
            args.lan = True
        args.bind = "127.0.0.1"
    addr = ipaddress.IPv4Address(args.bind)
    if not (
        addr.is_loopback
        or any(
            addr in ipaddress.ip_network(x) for x in ("192.168.0.0/16", "172.16.0.0/12", "10.0.0.0/8")
        )
    ):
        parser.error("Select a private WLAN or loopback interface")
    args.registry = args.state / "session.json"
    return args


def main():
    from fieldcall.project import Project

    args = arguments()
    if args.registry.exists() and args.open:
        from field_bridge import endpoint, exchange

        try:
            port, key, target = endpoint(args.registry)
            exchange(registry=args.registry)
        except (OSError, ValueError, KeyError):
            pass
        else:
            if args.project and str(args.project.resolve()) != target["project"]:
                raise ValueError("原工程的通话仍在运行，请先在通话台结束服务。")
            if args.codex_thread and args.codex_thread != target.get("codex_thread"):
                raise ValueError("当前通话台绑定了不同对话，请先结束旧服务。")
            if args.mobile or args.lan:
                import http.client

                client = http.client.HTTPConnection("127.0.0.1", port, timeout=15 if args.lan else 4)
                try:
                    client.request(
                        "POST", "/mobile" if args.mobile else "/lan", headers={"X-Field": key}
                    )
                    if client.getresponse().status != 200:
                        raise RuntimeError("请检查通话台的网络入口和正在进行的通话。")
                finally:
                    client.close()
            view = "?voice=1" if args.voice_setup else "?lan=1" if args.lan else ""
            os.startfile(f"http://127.0.0.1:{port}/{view}#{key}")
            return
    proj = Project(
        args.project, args.plc, args.station, args.root, args.hmi_port, args.app, args.host, args.pdf
    )
    if args.lan and args.bind != "127.0.0.1":
        raise ValueError("自动选卡用 --lan，固定地址用 --bind。")
    from fieldcall.gateway import Gateway

    asyncio.run(Gateway(args, proj).run())


if __name__ == "__main__":
    if sys.stderr is None:
        import ctypes

        sys.stdout = sys.stderr = open(os.devnull, "w")
        try:
            main()
        except Exception as exc:
            ctypes.windll.user32.MessageBoxW(None, str(exc)[:350], "Skydive FieldLink · 现场通话", 16)
    else:
        main()
