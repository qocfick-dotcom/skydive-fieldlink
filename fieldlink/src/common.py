import os,sys,json,time,uuid,ctypes,hashlib,logging
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
import re
HOME=Path(os.environ['LOCALAPPDATA'])/'Freefall-FieldLink'
R7=HOME  # Public R7 and R10 use the same user-scoped QQ binding.
for k in ('QQ_TOKEN_URL','QQ_PORTAL_HOST','QQ_API_BASE'):os.environ.pop(k,None)
logging.disable(logging.CRITICAL)
def ms():return time.time_ns()//1000000
def ensure():
 if ctypes.windll.shell32.IsUserAnAdmin():raise PermissionError('ordinary_user_only')
 import win32file,win32security as s,win32api,win32con,pywintypes
 tok=s.OpenProcessToken(win32api.GetCurrentProcess(),win32con.TOKEN_QUERY)
 sid=s.GetTokenInformation(tok,s.TokenUser)[0];tok.Close()
 sa=pywintypes.SECURITY_ATTRIBUTES()
 sa.SECURITY_DESCRIPTOR=s.ConvertStringSecurityDescriptorToSecurityDescriptor('D:P(A;OICI;FA;;;'+s.ConvertSidToStringSid(sid)+')',1)
 try:win32file.CreateDirectory(str(HOME),sa)
 except pywintypes.error as ex:
  if ex.winerror!=183:raise
 if HOME.stat(follow_symlinks=False).st_file_attributes&1024:raise PermissionError('reparse')
 sd=s.GetFileSecurity(str(HOME),s.OWNER_SECURITY_INFORMATION|s.DACL_SECURITY_INFORMATION)
 acl=sd.GetSecurityDescriptorDacl()
 if sd.GetSecurityDescriptorOwner()!=sid or not acl or acl.GetAceCount()!=1 or acl.GetAce(0)[2]!=sid:raise PermissionError('not_private')
def save(path,data):
 tmp=path.with_name('.'+uuid.uuid4().hex+'.tmp')
 tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')
 for i in range(12):
  try:os.replace(tmp,path);return
  except PermissionError:time.sleep(.03)
 raise OSError('state unavailable')
def auth():
 import win32crypt
 return json.loads(win32crypt.CryptUnprotectData((HOME/'qq.bound').read_bytes(),b'FieldLink-R7',None,None,1)[1])
def state(key,name,**attrs):save(HOME/(key+'.json'),dict(state=name,stamp=ms(),**attrs))
def code(e):
 while hasattr(e,'exceptions') and e.exceptions:e=e.exceptions[0]
 return type(e).__name__+(('_'+str(e.retcode)) if isinstance(getattr(e,'retcode',None),int) else '')
def keyhash(*raw):return hashlib.sha256('\n'.join(raw).encode('utf8')).hexdigest()

def scrub(s):
 s=re.sub(r'(?im)^.*(?:cookie\s*[:=]|凭据[：:]|client[_-]?secret|access[_-]?key|"?(?:pwd|passphrase|password|api[_-]?key|appsecret|access[_-]?token|refresh[_-]?token)"?\s*[:=]).*$','[敏感字段已省略]',s)
 s=re.sub(r'(?i)-----BEGIN [^\n]*PRIVATE KEY-----[\s\S]*?(?:-----END [^\n]*PRIVATE KEY-----|\Z)','[已省略]',s)
 s=re.sub(r'(?im)^.*(?:authorization:|password\s*[:=]|api[_-]?key\s*[:=]|secret\s*[:=]|token\s*[:=]|appsecret|私钥\s*[:：]|密码\s*[:：]|BEGIN [A-Z ]*PRIVATE KEY).*$', '[敏感字段已省略]',s)
 s=re.sub(r'(?i)(?:sk-[A-Za-z0-9_-]{17,}|Bearer\s+\S+|https?://[^\s?]+\?[^\s]+)','[已省略]',s)
 return s.replace(str(Path.home()),'%USERPROFILE%').replace(str(Path.home()).replace('\\','/'),'%USERPROFILE%')
