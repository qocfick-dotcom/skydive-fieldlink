"""Local host-only bridge to an already paired Field Call. No controller or TIA access."""
from pathlib import Path
import re
import os
import http.client
import asyncio
import json
import time

def endpoint(registry=None):
    f=registry or Path(os.environ["LOCALAPPDATA"])/"Freefall-Codex"/"fieldcall"/"session.json"
    d=json.loads(f.read_text("utf8"))
    m=re.fullmatch(r"http://127\.0\.0\.1:(\d{1,5})/#([\w-]{32})",d.pop("dashboard"))
    if not m:
        raise ValueError("Invalid local session")
    return int(m[1]),m[2],d

def exchange(body=None,registry=None):
    port,key,identity=endpoint(registry)
    if body:
        if any(body[k]!=identity[k] for k in ("project","plc","host")):
            raise ValueError("Field Call is bound to a different target")
    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=3)
    try:
        payload=json.dumps(body) if body else None
        if payload and len(payload)>900000:
            raise ValueError("Reduce poll batch size")
        conn.request("POST" if body else "GET","/feed" if body else "/info?brief=1",payload,
                     {"X-Field":key,"Content-Type":"application/json"})
        resp=conn.getresponse()
        if resp.status!=200:
            raise ValueError("Field Call unavailable or mismatched: "+str(resp.status))
        data=json.loads(resp.read(1000000))
        if body:
            return data
        return dict(identity,**{k:data[k] for k in ("connected","source","state","points","engine")})
    finally:
        conn.close()

def register(server):
    @server.tool()
    async def freefall_field_status()->dict:
        """Inspect Field Call binding and signal readiness. Never returns session secrets, images or transcripts."""
        try:
            return await asyncio.to_thread(exchange)
        except (OSError,ValueError,KeyError):
            return {"connected":False,"state":"No local Field Call available"}

    @server.tool()
    async def freefall_field_report(project_path:str,plc:str,expected_host:str,
            captured_ms:int,diagnostic:list[str]|None=None,poll_result:dict|None=None)->dict:
        """Forward a fresh read-only diagnostic summary or an existing SuperPLC S7 watch poll batch
        to a paired phone. Exact absolute project_path, PLC name and host required. Use actual
        capture time in Unix milliseconds. No secrets, writes, arbitrary commands or new sessions.
        Poll batches require the PC operator to select the SuperPLC source at launch."""
        if not Path(project_path).is_absolute() or not expected_host or not (diagnostic or poll_result):
            raise ValueError("Supply target and fresh evidence")
        if not 0<=int(time.time()*1000)-captured_ms<30000:
            raise ValueError("Expired evidence")
        body=dict(project=str(Path(project_path).resolve()),plc=plc,host=expected_host,
                  diagnostic=diagnostic,batch=poll_result,at=captured_ms)
        return await asyncio.to_thread(exchange,body)
