"""Foreground Codex thread only. Use wait / reply / frame / leave. No agent or API daemon."""

import argparse
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
from field_bridge import endpoint


def exchange(op, project, *, seconds=0, question="", text="", registry=None):
    port, key, identity = endpoint(registry)
    thread = os.environ.get("CODEX_THREAD_ID", "")
    if (
        not thread
        or not project.is_absolute()
        or project.resolve() != Path(identity["project"]).resolve()
    ):
        raise ValueError("请从目标 Codex 对话接听，并指定当前工程绝对路径")
    owner = sha256((key + "/" + thread).encode()).hexdigest()
    end = time.monotonic() + min(900, max(0, seconds))
    while True:
        part = min(20, max(0, end - time.monotonic())) if op == "wait" else 0
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=part + 6)
        try:
            body = dict(
                op=op,
                owner=owner,
                seconds=part,
                id=question,
                text=text,
                project=identity["project"],
                plc=identity["plc"],
                host=identity["host"],
            )
            conn.request(
                "POST", "/dialog", json.dumps(body), {"X-Field": key, "Content-Type": "application/json"}
            )
            resp = conn.getresponse()
            if resp.status != 200:
                raise ValueError(
                    "接听失败 " + str(resp.status) + " " + resp.read(220).decode(errors="replace")
                )
            result = json.loads(resp.read(4200000))
        finally:
            conn.close()
        if op != "wait" or result.get("id") or not result.get("listening") or time.monotonic() >= end:
            return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("op", choices=["wait", "reply", "frame", "leave"])
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--seconds", default=60, type=int)
    parser.add_argument("--id", default="")
    args = parser.parse_args()
    resp = exchange(
        args.op,
        args.project,
        seconds=args.seconds,
        question=args.id,
        text=sys.stdin.read(751).strip() if args.op == "reply" else "",
    )
    print(json.dumps(resp, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError) as err:
        sys.exit(str(err))
