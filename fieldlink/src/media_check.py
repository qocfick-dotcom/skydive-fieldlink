"""Operator-enabled QQ media lab. Send only the pinned test fixtures on a private request.
Inbound file data is never used as instructions, never opened, and never echoed to a different identity.
"""
import asyncio,hashlib,base64,json,re,urllib.parse
from common import *
from channel import eligible
from qqbot_agent_sdk.dto import MessageToCreate,RichMediaMessage,MediaInfo
from qqbot_agent_sdk.audio import is_voice_content_type
from voice import fetch,safe_url
SAMPLES=HOME/'media'
def kind(a):
 ct=a.content_type.lower()
 if is_voice_content_type(ct,a.filename) or a.voice_wav_url:return 'voice'
 if ct.startswith('image/'):return 'image'
 if ct.startswith('video/'):return 'video'
 return 'file'
def media_requested(evt):
 return (not evt.attachments and evt.content.strip() in ('收发测试','素材测试','多媒体测试')) or bool(len(evt.attachments)==1 and kind(evt.attachments[0])!='voice')
async def output(q,e,live=lambda:True):
 if not eligible(e,q.owner):raise PermissionError('owner')
 manifest=json.loads((SAMPLES/'samples.json').read_text(encoding='utf8'))
 results={}
 for i,ext in enumerate(('png','mp4','silk','txt'),1):
  if not live() or (HOME/'stop').exists() or not q.online:break
  p=SAMPLES/('FF-QQ.'+ext);b=p.read_bytes()
  if len(b)>500000 or hashlib.sha256(b).hexdigest()!=manifest[p.name]:raise ValueError('sample')
  try:
   result=await q.api.upload_c2c_file(q.owner,RichMediaMessage(file_type=i,file_data=base64.b64encode(b).decode(),file_name=p.name if i==4 else '',srv_send_msg=False))
   ref=result['file_info']
   if not ref:raise ValueError('no_ref')
   if not live() or (HOME/'stop').exists():break
   response=await q.api.post_c2c_message(q.owner,MessageToCreate(msg_id=e.message_id,msg_seq=i,msg_type=7,media=MediaInfo(file_info=ref)))
   if response.get('id'):results[ext]=dict(confirmed=ms(),hash=keyhash(response['id'])[:16])
   else:results[ext]=dict(error='unconfirmed')
  except Exception as exc:
   m=re.search(r'(?:code[\'":= ]+)(\d{3,10})',str(exc))
   results[ext]=dict(error=code(exc),provider_code=m[1] if m else None)
  await asyncio.sleep(.31)
 return results
async def inspect_one(evt,folder):
 a=evt.attachments[0];k=kind(a)
 r=dict(kind=k,declared_bytes=a.size)
 if k=='voice' or a.size>4194304:return dict(r,reason='unsupported')
 url=a.resolved_url
 if url.startswith('http://'):url='https://'+url[7:]
 if not safe_url(url):return dict(r,reason='outside_qq_cdn')
 try:
  b=await asyncio.wait_for(fetch(url),15)
  if not b:return dict(r,reason='empty')
  r['actual_bytes']=len(b);r['digest']=hashlib.sha256(b).hexdigest()
  r['identical_sample']=(SAMPLES/'samples.json').is_file() and r['digest'] in json.loads((SAMPLES/'samples.json').read_text(encoding='utf8')).values()
  if k=='image' and not b.startswith((b'\x89PNG',b'\xff\xd8\xff',b'GIF8',b'RIFF')):return dict(r,reason='format')
  if k=='video' and b[4:8]!=b'ftyp':return dict(r,reason='format')
  # No unpacking or parsing of returned files. No user-supplied paths or extensions.
  import win32crypt
  blob=win32crypt.CryptProtectData(b,'R7 QQ inbound sample',None,None,None,1)
  if hashlib.sha256(win32crypt.CryptUnprotectData(blob,None,None,None,1)[1]).hexdigest()!=r['digest']:raise ValueError('verify')
  with (folder/'inbound.bin.dpapi').open('xb') as h:h.write(blob)
  r['verified']=True
 except Exception as ex:
  r['reason']=str(ex) if str(ex) in ('nonpublic_media','media_size','untrusted_media_url') else code(ex)
 return r
async def exchange(q,e,folder):
 if not q.online or not eligible(e,q.owner) or not media_requested(e) or (HOME/'stop').exists():raise PermissionError('scope')
 start=ms()
 if e.attachments:
  meta=await inspect_one(e,folder)
  what={'image':'图片','video':'短视频','file':'文件'}[meta['kind']]
  text=('已校验'+what+'，共 '+str(meta['actual_bytes'])+' 字节，摘要 '+meta['digest'][:10]) if meta.get('verified') else ('已收到'+what+'事件，文件内容未完成校验。')
  info=dict(direction='receive',attachment=meta,ok=bool(meta.get('verified')))
  if (HOME/'stop').exists():raise RuntimeError('stopped')
  info['reply']=await q.deliver(e,text,seq=1)
 else:
  result=await output(q,e)
  ok=len(result)==4 and all(v.get('confirmed') for v in result.values())
  info=dict(direction='send',items=result,ok=ok)
 info['elapsed_ms']=ms()-start
 return info
