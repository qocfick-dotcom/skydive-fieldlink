"""Paired Windows-only benchmark. Visible, non-activating test windows, no live projects.
Pass --r4 the frozen R4 adapter directory. Both versions run the same R5 fixture.
"""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import math
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
APP = "freefall-fixture"
LABELS = ["Press me", "Properties", "Details", "Press me"]
PLAN = [dict(op="press", target=a, role="button", expect=b, expect_role="button")
        for a,b in zip(LABELS, LABELS[1:])]


def ms(start):
    return round((time.perf_counter()-start)*1000, 2)


@asynccontextmanager
async def session(folder):
    spec = StdioServerParameters(command=sys.executable,
        args=["-I", "-B", "-X", "utf8", str(folder/"codex_freefall.py")],
        cwd=folder.parent, env=dict(os.environ, FREEFALL_DECIDER="local"))
    async with stdio_client(spec) as (rd,wr), ClientSession(rd,wr) as s:
        init = await s.initialize()
        async def call(name, **kwargs):
            async with asyncio.timeout(30):
                res = await s.call_tool("freefall_"+name, kwargs)
            if res.isError:
                raise ValueError(res.content[0].text[:280])
            result = json.loads(res.content[0].text)
            assert "fixture-secret" not in str(result)
            if name == "scene" and kwargs.get("image", True):
                assert len(res.content)==2 and res.content[1].type=="image"
            return result
        call.instructions = init.instructions or ""
        call.schemas = {t.name:t.inputSchema for t in (await s.list_tools()).tools}
        yield call


@asynccontextmanager
async def fixture(exe):
    fx = await asyncio.create_subprocess_exec(str(exe), stdin=-1, stdout=-1,
        creationflags=subprocess.CREATE_NO_WINDOW,env=dict(os.environ, FF_FIXTURE_NAV="1"))
    try:
        assert await line(fx)==f"ready pid={fx.pid}"
        # Keep the synthetic window at the bottom of the Z order without
        # moving the user's mouse or activating an application.
        import win32gui, win32process, win32con, win32api
        def place(h, _):
            if win32process.GetWindowThreadProcessId(h)[1]==fx.pid and win32gui.GetClassName(h)=="FreefallFixture":
                win32gui.SetWindowPos(h,win32con.HWND_BOTTOM, max(0,win32api.GetSystemMetrics(0)-470),
                                      max(0,win32api.GetSystemMetrics(1)-270),0,0,
                                      win32con.SWP_NOSIZE|win32con.SWP_NOACTIVATE)
        win32gui.EnumWindows(place,None)
        await asyncio.sleep(.55)  # DWM startup excluded equally in both arms
        yield fx
    finally:
        if fx.returncode is None:
            fx.terminate()
        await fx.wait()


async def line(fx):
    return (await asyncio.wait_for(fx.stdout.readline(), 3)).decode("utf8").strip()


def control(state, title):
    hits = [x.split()[0] for x in state["controls"] if ' button "' + title + '"' in x]
    assert len(hits)==1, (title,state)
    return hits[0]


async def actual(fx, title, value):
    assert await line(fx)=="clicked "+title
    assert await line(fx)=="pressed name="+value


async def bench(call, fx, version, runs, samples):
    tag = "R"+str(version)
    # Test process is the only candidate for this executable name.
    import win32gui, win32process
    def check(h, _):
        if win32gui.IsWindowVisible(h) and win32gui.GetClassName(h)=="FreefallFixture":
            assert win32process.GetWindowThreadProcessId(h)[1]==fx.pid
    win32gui.EnumWindows(check, None)
    if version == 5:
        items=(await call("apps", profiles=["fixture"]))["windows"]
        assert len(items)==1 and items[0]["pid"]==fx.pid
    start = time.perf_counter()
    state = await call("fast", app=APP, mode="background")
    samples[tag+"_connect"].append(ms(start))
    value = "工位复核"+str(fx.pid)
    field, = [x.split()[0] for x in state["controls"] if ' field "Name"' in x]
    start = time.perf_counter()
    state = await call("fast", app=APP,mode="background",snapshot=state["snapshot"],
                       line=f'type {field} "{value}"')
    assert state.get("verified") and value in str(state["controls"])
    samples[tag+"_type"].append(ms(start))
    for n in range(runs):
        start = time.perf_counter()
        times = []
        for a,b in zip(LABELS,LABELS[1:]):
            t = time.perf_counter()
            state = await call("fast",app=APP, mode="background",snapshot=state["snapshot"],
                               line="press "+control(state,a))
            assert state["outcome"]=="acknowledged"
            if not any(' button "'+b+'"' in x for x in state["controls"]):
                state = await call("wait_for",condition="visible",target=b,role="button")
            control(state,b)
            await actual(fx,a,value)
            times.append(ms(t))
        samples[tag+"_three"].append(ms(start))
        samples[tag+"_single"].extend(times)
        # Change the button externally. Neither adapter knows when the update occurs.
        await asyncio.sleep((.08,.14,.23,.30)[n%4])
        fx.stdin.write(b"show\n")
        await fx.stdin.drain()
        assert await line(fx)=="changed Details"
        t = time.perf_counter()
        state=await call("wait_for",target="Details",condition="visible",role="button")
        assert state.get("verified")
        control(state,"Details")
        samples[tag+"_external"].append(ms(t))
        state=await call("fast",app=APP,mode="background",snapshot=state["snapshot"],
                         line="press "+control(state,"Details"))
        await actual(fx,"Details",value)
        if not any(' button "Press me"' in x for x in state["controls"]):
            state=await call("wait_for",target="Press me",role="button")
        control(state,"Press me")
    if version == 5:
        state = await call("switch", target=items[0]["target"],mode="background")
        for n in range(runs):
            t = time.perf_counter()
            result = await call("takeover",app=APP,snapshot=state["snapshot"],
                                goal="test view sequence",reason="ui_only",steps=PLAN)
            if result.get("issue")=="user input":
                # An operator interruption is not a completed task or a reason
                # to replay anything. Check the fixture's own receipts up to a
                # new independent reset marker and record the interruption.
                samples["interrupted"].append(ms(t))
                fx.stdin.write(b"reset\n")
                await fx.stdin.drain()
                count = 0
                while (message := await line(fx)) != "changed Press me":
                    assert count < 3 and message == "clicked "+LABELS[count], message
                    assert await line(fx) == "pressed name="+value
                    count += 1
                assert len(result["steps"]) <= count <= len(result["steps"])+int(result["pending"] is not None)
                state=await call("wait_for",target="Press me",role="button")
                control(state,"Press me")
                print("PAUSED by user",count,"of 3",flush=True)
                continue
            assert result["verified"] and len(result["steps"])==3,result
            state=result["state"]
            control(state,LABELS[-1])
            for name in LABELS[:-1]:
                await actual(fx,name,value)
            samples["R5_plan"].append(ms(t))
    await call("disconnect")
    # A final marker must be the next message. Detect a duplicate last press too.
    fx.stdin.write(b"reset\n")
    await fx.stdin.drain()
    assert await line(fx)=="changed Press me"
    print("PASS",tag, "round",len(samples[tag+"_connect"]),runs,"cycles", flush=True)


async def switching(call, exe, folder, samples):
    other=folder/(APP+"-b.exe")
    shutil.copy2(exe,other)
    async with fixture(exe) as a, fixture(other) as b:
        items=(await call("apps",profiles=["fixture","fixture_b"]))["windows"]
        tokens={w["pid"]:w["target"] for w in items}
        assert set(tokens)=={a.pid,b.pid}
        prev = None
        for n,fx in enumerate((a,b,a,b,a,b)):
            start=time.perf_counter()
            state=await call("switch",target=tokens[fx.pid],mode="background")
            assert state["window_pid"]==fx.pid
            samples["R5_switch"].append(ms(start))
            app=state["app"]
            if prev:
                try:
                    await call("fast",app=app,mode="background",snapshot=prev,line="press #2")
                except ValueError as exc:
                    assert "snapshot mismatch" in str(exc)
                else:
                    raise AssertionError("old ticket accepted")
            if n<2:
                state=await call("fast", app=app, mode="background", snapshot=state["snapshot"],
                                 line=f'type #1 "工位{fx.pid}"')
                assert state.get("verified")
            assert "工位"+str(fx.pid) in str(state["controls"])
            label=LABELS[n//2]
            state=await call("fast",app=app,mode="background",snapshot=state["snapshot"],
                             line="press "+control(state,label))
            await actual(fx,label,"工位"+str(fx.pid))
            prev = state["snapshot"]
        observed = await call("scene",app=app,ocr=True, image=True)
        print("PASS scene",observed.get("paired"),"OCR",len(observed.get("ocr",[])),observed.get("ocr_status"),flush=True)
        if "ocr" in observed:
            assert "name" in str(observed["ocr"]).casefold()
        no_change = await call("scene", app=app,after_seq=100000,wait_ms=150, image=False)
        assert no_change["status"]=="no_visual_change"
        denied = await call("takeover",app=app, snapshot=prev,reason="denied",goal="refusal",
                            steps=[dict(op="press",target="Properties",expect="Details")])
        assert not denied["input_attempted"] and denied["status"]=="blocked"
        await call("disconnect")
        for fx in (a,b):
            fx.stdin.write(b"reset\n")
            await fx.stdin.drain()
            assert await line(fx)=="changed Press me"
        print("PASS six switches, five stale tickets, both private fields isolated",flush=True)


async def main(args):
    from collections import defaultdict
    samples=defaultdict(list)
    exe=ROOT/"adapter/freefall-fixture.exe"
    with tempfile.TemporaryDirectory() as td:
        async with session(args.r4.resolve()) as a, session(args.r5.resolve()) as b:
            assert len(a.schemas)==37 and all(b.schemas[k]==v for k,v in a.schemas.items())
            assert "Computer Use" in b.instructions
            print("PASS schemas",len(a.schemas),len(b.schemas), (await a("status"))["release"], (await b("status"))["release"],flush=True)
            for version in [4,5,5,4]*args.repeat:
                async with fixture(exe) as fx:
                    await bench(a if version==4 else b,fx,version,args.cycles,samples)
            await switching(b,exe,Path(td),samples)
    for k,v in samples.items():
        print(k,len(v),"median",round(statistics.median(v),1),"p95",sorted(v)[math.ceil(.95*len(v))-1])
    if args.output:
        args.output.write_text(json.dumps(samples,indent=2),encoding="utf8")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--r4",type=Path,required=True)
    p.add_argument("--r5",type=Path,default=ROOT/"adapter")
    p.add_argument("--cycles",type=int,choices=range(1,11),default=5)
    p.add_argument("--repeat",type=int,choices=range(1,5),default=1)
    p.add_argument("--output",type=Path)
    asyncio.run(main(p.parse_args()))
