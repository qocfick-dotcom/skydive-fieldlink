"""QQ voice messages. Local decoder receives bounded audio only, no credentials or network access."""
import io,sys,asyncio,subprocess,urllib.parse,ipaddress,socket,os,unicodedata,re
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from common import *
def decode(data):
 import av
 if data[:10].lstrip(b'\x02').startswith(b'#!SILK'):
  import pysilk
  out=io.BytesIO()
  pysilk.decode(io.BytesIO(data),out,16000)
  raw=out.getvalue()
 else:
  if data[:4]==b'RIFF':fmt='wav'
  elif data.startswith(b'#!AMR'):fmt='amr'
  elif data.startswith(b'OggS'):fmt='ogg'
  elif data.startswith(b'ID3') or data[:1]==b'\xff':fmt='mp3'
  else:raise ValueError('audio_type')
  raw=bytearray()
  with av.open(io.BytesIO(data),format=fmt,options={'protocol_whitelist':'pipe'}) as c:
   r=av.audio.resampler.AudioResampler(format='s16',layout='mono',rate=16000)
   for f in c.decode(audio=0):
    for x in r.resample(f):raw.extend(x.to_ndarray().tobytes())
    if len(raw)>1920000:raise ValueError('audio_duration')
 if not 6400<=len(raw)<=1920000:raise ValueError('duration')
 return bytes(raw)
def transcript(audio):
 import numpy as np
 from faster_whisper import WhisperModel
 folder=HOME/'models/faster-whisper-small'
 model=WhisperModel(str(folder),local_files_only=True,device='cpu',compute_type='int8',cpu_threads=4,num_workers=1)
 wave=np.frombuffer(audio,np.int16).astype(np.float32)/32768
 if np.max(np.abs(wave))<.004:return ''
 seg,_=model.transcribe(wave,language='zh',beam_size=3,temperature=0,without_timestamps=True,condition_on_previous_text=False,
  initial_prompt='博途，程序块，工位，导航，跳转，定位，交叉引用，截图，工程状态。')
 return ''.join(x.text for x in seg if x.no_speech_prob<.75 and x.avg_logprob>-.97).strip()
def safe_url(url):
 u=urllib.parse.urlsplit(url)
 host=(u.hostname or '').lower()
 if not re.fullmatch(r'[a-z0-9.-]{1,200}',host) or '..' in host or any(c in url for c in ('\\','\r','\n','\t',' ')) or u.netloc.lower()!=host:return False
 if u.scheme!='https' or u.username or u.password or u.port not in (None,443) or not host.endswith(('.qq.com','.qpic.cn','.gtimg.cn','.qlogo.cn','.qq.com.cn','.qqcdn.com')):return False
 return True
def route_ok(ips,endpoint_sets,active):
 # 198.18/15 is accepted only in a positively identified local FlClash TUN session
 # which also virtualizes both trusted gateway names. Never accept LAN, loopback or link-local.
 fake=ipaddress.ip_network('198.18.0.0/15')
 if not ips:return False
 if all(ipaddress.ip_address(x).is_global and not ipaddress.ip_address(x).is_multicast for x in ips):return True
 def mapped(xs):return bool(xs) and all(ipaddress.ip_address(x) in fake for x in xs)
 return bool(active and mapped(ips) and len(endpoint_sets)==2 and all(mapped(xs) for xs in endpoint_sets))
async def dns_ok(host):
 async def query(name):
  return {x[4][0] for x in await asyncio.get_running_loop().getaddrinfo(name,443,type=socket.SOCK_STREAM)}
 ips=await query(host)
 if route_ok(ips,[],False):return True
 import psutil
 active=any(n.lower()=='flclash' and v.isup for n,v in psutil.net_if_stats().items())
 if not active:return False
 trusted=await asyncio.gather(query('q.qq.com'),query('api.sgroup.qq.com'))
 return route_ok(ips,trusted,active)
async def fetch(url):
 import httpx
 if not safe_url(url):raise ValueError('untrusted_media_url')
 host=urllib.parse.urlsplit(url).hostname
 if not await dns_ok(host):raise ValueError('nonpublic_media')
 buf=bytearray()
 async with httpx.AsyncClient(timeout=9,verify=True,trust_env=False,follow_redirects=False) as c:
  async with c.stream('GET',url) as r:
   r.raise_for_status()
   async for b in r.aiter_bytes():
    buf.extend(b)
    if len(buf)>4*1024*1024:raise ValueError('media_size')
 return bytes(buf)
def speech_process(data):
 v=subprocess.run([sys.executable,'-I','-B','-X','utf8',__file__,'decode'],cwd=ROOT,input=data,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=32)
 if v.returncode:raise ValueError('decoder_failed')
 return json.loads(v.stdout)
async def listen(a):
 from qqbot_agent_sdk.audio import is_voice_content_type
 if not is_voice_content_type(a.content_type,a.filename) and not a.voice_wav_url:raise ValueError('not_voice')
 ref=a.asr_refer_text.strip()
 if ref and len(ref)<=140:
  return ref,dict(asr='qq_voice_transcript'),''
 if a.size and a.size>4*1024*1024:raise ValueError('limit')
 url=a.voice_wav_url or a.resolved_url
 if url.startswith('//'):url='https:'+url
 if url.startswith('http://'):url='https://'+url[7:]
 try:
  data=await asyncio.wait_for(fetch(url),12)
  r=await asyncio.to_thread(speech_process,data)
  if not r['text']:raise ValueError('no_speech')
  return r['text'],dict(asr='whisper',codec=r['codec'],audio_ms=r['audio_ms']),ref
 except Exception as e:
  if not ref:raise
  return ref,dict(asr='qq_voice_transcript',local_reason=code(e)),''
if __name__=='__main__' and sys.argv[1:]==['decode']:
 data=sys.stdin.buffer.read(4194305)
 if len(data)>4194304:raise ValueError()
 pcm=decode(data)
 print(json.dumps(dict(text=transcript(pcm),codec='SILK' if b'#!SILK' in data[:10] else 'audio',audio_ms=len(pcm)//32)))
def speech_terms(s):
 return unicodedata.normalize('NFKC',s).strip()
