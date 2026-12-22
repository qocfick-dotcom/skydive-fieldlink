"""Per-reply timing. No API arguments, headers, message bodies or recipient identifiers."""
import contextvars,time
from contextlib import contextmanager
import httpx

_current=contextvars.ContextVar('qq_http',default=None)
PHASES=('receipt','local','result','timing')
FIELDS=('client_ms','connect_ms','tls_ms','send_ms','response_ms','body_ms','http_ms','total_ms','new_connection','status','complete')

def elapsed(t):
    return round(1000*(time.monotonic()-t))

def client():
    # The SDK uses the same client for C2C receipts and replies. Keep its pool
    # through normal TIA tasks, with no background traffic or POST retries.
    return httpx.AsyncClient(timeout=30,follow_redirects=False,
        limits=httpx.Limits(max_connections=100,max_keepalive_connections=20,keepalive_expiry=60.0),
        event_hooks={'request':[on_request],'response':[on_response]})

@contextmanager
def measure(record,phase):
    mark=time.monotonic()
    row=record.setdefault('qq_http',{})[phase]={'complete':False}
    token=_current.set((row,mark))
    try:
        yield
        row['complete']=True
    finally:
        row['total_ms']=elapsed(mark)
        _current.reset(token)

async def on_request(request):
    state=_current.get()
    if state is None:return
    row,mark=state
    row['client_ms']=elapsed(mark)
    row['new_connection']=False
    starts={}
    async def trace(event,info):
        op,_,action=event.rpartition('.')
        key=op.rsplit('.',1)[-1]
        field={'connect_tcp':'connect_ms','start_tls':'tls_ms','send_request_headers':'send_ms',
               'send_request_body':'send_ms','receive_response_headers':'response_ms',
               'receive_response_body':'body_ms'}.get(key)
        if not field:return
        if action=='started':
            if key=='connect_tcp':row['new_connection']=True
            starts[op]=time.monotonic()
        elif action in ('complete','failed') and op in starts:
            row[field]=row.get(field,0)+elapsed(starts.pop(op))
    request.extensions['trace']=trace

async def on_response(response):
    state=_current.get()
    if state is None:return
    row,mark=state
    row['status']=response.status_code
    row['http_ms']=max(0,elapsed(mark)-row.get('client_ms',0))

def compact(value):
    if not isinstance(value,dict):return {}
    return {phase:{k:t[k] for k in FIELDS if type(t.get(k)) in (int,bool)}
            for phase,t in value.items() if phase in PHASES and isinstance(t,dict)}
