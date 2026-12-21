"""Tencent official C2C transport. No automatic replies to unbound senders."""
import asyncio,hmac,datetime as dt
from common import *
from qqbot_agent_sdk import QQApiClient,QQWebSocket,WSCallbacks,EventParser
from qqbot_agent_sdk.dto import MessageToCreate
def eligible(evt,owner):
 return bool(evt and evt.chat_scope=='c2c' and evt.message_id and owner and hmac.compare_digest(evt.user_id,owner) and evt.chat_id==owner)
def sent_at(stamp):
 import datetime as dt
 if isinstance(stamp,(float,int)) or str(stamp).isdigit():
  val=int(stamp);return val if val>10**11 else val*1000
 d=dt.datetime.fromisoformat(str(stamp).replace('Z','+00:00'))
 if not d.tzinfo:raise ValueError('timestamp')
 return int(d.timestamp()*1000)
class QQ:
 def __init__(self,handler):
  item=auth()
  self.owner=item['owner']
  self.api=QQApiClient(app_id=item['app_id'],client_secret=item['client_secret'])
  import httpx
  self.http=httpx.AsyncClient(timeout=30,follow_redirects=False)
  self.api.setup(self.http)
  self.telemetry={'received':0,'accepted':0,'last_heartbeat':0,'ready':0,'drops':0}
  self.handler=handler
  self.started=asyncio.Event();self.online=False;self.session=(None,None);self.fatal=False;self.socket=None
 async def open(self):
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
  recv=ms()
  try:
   evt=EventParser().parse(typ,raw)
   if not eligible(evt,self.owner):return
   self.telemetry['accepted']+=1
   self.telemetry.update(last_owner_event=recv)
   await self.handler(self,evt,recv)
  except Exception as e:state('channel_error','error',reason=code(e))
 async def deliver(self,evt,text,seq=2):
  if not self.online or not eligible(evt,self.owner):raise PermissionError('recipient')
  result={}
  async def post(m):
   r=await self.api.post_c2c_message(self.owner,m)
   if not r.get('id'):raise ValueError('no_ack')
   return keyhash(str(r['id']))[:16]
  result['text']=await post(MessageToCreate(msg_id=evt.message_id,msg_seq=seq,msg_type=0,content=text))
  result['text_at']=ms()
  return result
