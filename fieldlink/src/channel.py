"""Tencent official C2C transport. No automatic replies to unbound senders."""
import asyncio,hmac,datetime as dt
from common import *
def eligible(evt,owner):
 return bool(evt and evt.chat_scope=='c2c' and evt.message_id and owner and hmac.compare_digest(evt.user_id,owner) and evt.chat_id==owner)
def sent_at(stamp):
 import datetime as dt
 if isinstance(stamp,(float,int)) or str(stamp).isdigit():
  val=int(stamp);return val if val>10**11 else val*1000
 d=dt.datetime.fromisoformat(str(stamp).replace('Z','+00:00'))
 if not d.tzinfo:raise ValueError('timestamp')
 return int(d.timestamp()*1000)

def count(t,key):
 t[key]=t.get(key,0)+1

def snapshot(t):
 # Never persist SDK payloads, account identifiers, session IDs or message bodies.
 fields=('received','c2c','accepted','filtered','malformed','handler_errors',
         'last_event','last_owner_event','last_heartbeat','ready','drops',
         'tasks','status_queries','outgoing','acknowledged','unconfirmed','last_ack_at')
 return {k:t.get(k,0) for k in fields if type(t.get(k,0)) is int}

class QQ:
 def __init__(self,handler):
  from qqbot_agent_sdk import QQApiClient
  item=auth()
  self.owner=item['owner']
  self.api=QQApiClient(app_id=item['app_id'],client_secret=item['client_secret'])
  import qq_timing
  self.http=qq_timing.client()
  self.api.setup(self.http)
  self.telemetry={'received':0,'accepted':0,'last_heartbeat':0,'ready':0,'drops':0}
  self.handler=handler
  self.started=asyncio.Event();self.online=False;self.session=(None,None);self.fatal=False;self.socket=None
 async def open(self):
  from qqbot_agent_sdk import QQWebSocket,WSCallbacks
  loop=asyncio.get_running_loop()
  def mark(value):
   self.online=value
   if value:
    self.telemetry['ready']=ms()
    loop.call_soon_threadsafe(self.started.set)
   else:self.telemetry['drops']+=1
  def fail(*args):
   self.fatal=True;self.online=False;loop.call_soon_threadsafe(self.started.set)
  cb=WSCallbacks(on_message_event=self.accept,on_connected=lambda:mark(True),on_disconnected=lambda:mark(False),
    on_fatal_error=fail,get_token=self.api.ensure_token_sync,get_session=lambda:self.session,on_heartbeat_ack=lambda:self.telemetry.update(last_heartbeat=ms()),
    set_session=lambda x,y:setattr(self,'session',(x,y)),set_heartbeat_interval=lambda x:None,clear_token=self.api.clear_token,
    fail_pending=lambda *a:None,get_gateway_url=self.api.get_gateway_url_sync)
  await self.api.ensure_token()
  url=await self.api.get_gateway_url()
  if not url.startswith('wss://'):raise ValueError('secure_gateway_required')
  self.socket=QQWebSocket(callbacks=cb)
  self.socket.start(url,loop)
  await asyncio.wait_for(self.started.wait(),30)
  if self.fatal or not self.online:raise ConnectionError('gateway_not_ready')
 async def close(self):
  if self.socket:await self.socket.async_stop()
  await self.http.aclose()
  self.online=False
 async def accept(self,typ,raw):
  self.telemetry['received']+=1
  self.telemetry.update(last_event=ms())
  if typ!='C2C_MESSAGE_CREATE' or not self.handler:return
  count(self.telemetry,'c2c')
  recv=ms()
  try:
   from qqbot_agent_sdk import EventParser
   evt=EventParser().parse(typ,raw)
   if not evt or not evt.message_id:
    count(self.telemetry,'malformed')
    return
   if not eligible(evt,self.owner):
    count(self.telemetry,'filtered')
    return
  except Exception as e:
   count(self.telemetry,'malformed')
   state('channel_error','error',reason=code(e))
   return
  self.telemetry['accepted']+=1
  self.telemetry.update(last_owner_event=recv)
  try:await self.handler(self,evt,recv)
  except Exception as e:
   count(self.telemetry,'handler_errors')
   state('channel_error','error',reason=code(e))
 async def deliver(self,evt,text,seq=2):
  if not self.online or not eligible(evt,self.owner):raise PermissionError('recipient')
  from qqbot_agent_sdk.dto import MessageToCreate
  result={}
  async def post(m):
   count(self.telemetry,'outgoing')
   try:
    r=await self.api.post_c2c_message(self.owner,m)
    if not r.get('id'):raise ValueError('no_ack')
   except (Exception,asyncio.CancelledError):
    count(self.telemetry,'unconfirmed')
    raise
   count(self.telemetry,'acknowledged')
   self.telemetry['last_ack_at']=ms()
   return keyhash(str(r['id']))[:16]
  result['text']=await post(MessageToCreate(msg_id=evt.message_id,msg_seq=seq,msg_type=0,content=text))
  result['text_at']=ms()
  return result
