"""Only simple, explicitly shared local files. No remote paths or caller-controlled Office arguments."""
import sys,os,json,hashlib,zipfile,re,asyncio,subprocess,ctypes,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from common import *
from xml.etree import ElementTree as ET
BASE=HOME/'shared'
def files():
 if BASE.resolve()!=BASE or BASE.stat(follow_symlinks=False).st_file_attributes&1024:return {}
 return {f.name:f for f in BASE.iterdir() if f.suffix.lower() in ('.xlsx','.docx','.txt') and not f.name.startswith(('~','.')) and f.is_file() and not f.stat(follow_symlinks=False).st_file_attributes&1024 and f.stat().st_nlink==1 and f.stat().st_size<=2097152}
def checked(p):
 b=p.read_bytes()
 if not b or len(b)>2097152:raise ValueError('size')
 if p.suffix.lower()!='.txt':
  with zipfile.ZipFile(p) as z:
   if sum(i.file_size for i in z.infolist())>12000000 or len(z.namelist())>400:raise ValueError('unpack')
   for name in z.namelist():
    if re.search('vba|activex|externallink|embeddings|connections|oleobject|customui|macrosheet|webextension',name,re.I):raise ValueError('unsupported')
    if name.lower().endswith(('.rels','.xml')):
     d=z.read(name)
     if b'<!DOCTYPE' in d.upper() or b'<!ENTITY' in d.upper() or b'\x00' in d:raise ValueError('xml')
     root=ET.fromstring(d)
     for node in root.iter():
      if node.tag.split('}')[-1] in ('f','fldSimple','instrText','altChunk','object','fldChar') or node.get('TargetMode','').lower()=='external':raise ValueError('dynamic')
 return hashlib.sha256(b).hexdigest()
def normalize(v):return ''.join(str(v).split())
def office(name,query):
 p=files()[name];sig=checked(p)
 from win32com.client import DispatchEx
 if p.suffix.lower()=='.docx':
  with zipfile.ZipFile(p) as z:
   xml=ET.fromstring(z.read('word/document.xml'))
   text=''.join(t.text or '' for t in xml.iter('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t'))
  if len(text)>8400:raise ValueError('long_document')
  app=DispatchEx('Word.Application');doc=None
  try:
   app.Visible=False;app.AutomationSecurity=3;app.DisplayAlerts=0;app.Options.UpdateLinksAtOpen # do not change global options
   doc=app.Documents.Open(str(p),ConfirmConversions=False,ReadOnly=True,AddToRecentFiles=False,Visible=False,PasswordDocument='R7:no-password')
   got=doc.Content.Text.replace('\r','\n').strip()
   if not doc.ReadOnly or not Path(doc.FullName).samefile(p) or normalize(got)!=normalize(text):raise ValueError('word')
   x=dict(source='Word + DOCX XML',name=name,text=got)
  finally:
   # Word may exit when its final hidden document closes. Release once.
   app.Quit(SaveChanges=0)
 elif p.suffix.lower()=='.xlsx':
  import openpyxl
  from openpyxl.utils import range_boundaries,get_column_letter
  b=openpyxl.load_workbook(p,read_only=True,keep_links=False)
  try:
   tab,sep,region=query.partition('!')
   if not sep:region=query if query not in b.sheetnames else '';tab=query if query in b.sheetnames else b.active.title
   tab=tab.strip("'")
   sheet=b[tab]
   region=region.upper().replace('$','') or sheet.calculate_dimension()
   if not re.fullmatch('[A-Z]{1,3}[1-9][0-9]{0,5}(:[A-Z]{1,3}[1-9][0-9]{0,5})?',region):raise ValueError('range')
   left,top,right,bottom=range_boundaries(region)
   if right<left or bottom<top or (right-left+1)*(bottom-top+1)>240:raise ValueError('size')
   region=get_column_letter(left)+str(top)+':'+get_column_letter(right)+str(bottom)
   a=[list(r) for r in sheet.iter_rows(min_row=top,max_row=bottom,min_col=left,max_col=right,values_only=True)]
  finally:b.close()
  app=DispatchEx('Excel.Application');book=None
  try:
   app.Visible=False;app.AutomationSecurity=3;app.EnableEvents=False;app.DisplayAlerts=False
   book=app.Workbooks.Open(str(p),UpdateLinks=0,ReadOnly=True,AddToMru=False,Password='R7:no-password')
   got=book.Worksheets(tab).Range(region).Value2
   got=[list(r) for r in got] if isinstance(got,tuple) else [[got]]
   if not book.ReadOnly or not Path(book.FullName).samefile(p) or got!=a:raise ValueError('excel')
   x=dict(source='Excel MCP + Excel COM + XML',name=name,sheet=tab,region=region,rows=a)
  finally:
   if book:book.Close(False)
   app.Quit()
 else:raise ValueError('office')
 if sig!=checked(p) or len(json.dumps(x,ensure_ascii=False))>9000:raise ValueError('changed_or_large')
 x['sha']=sig
 return x
async def documents(name,query,acquire):
 p=files()[name]
 if p.suffix.lower() not in ('.xlsx','.docx'):raise ValueError('document')
 proc=await asyncio.create_subprocess_exec(sys.executable,'-I','-B','-X','utf8',__file__,name,query,stdout=-1,stderr=-1,creationflags=subprocess.CREATE_NO_WINDOW)
 try:out,err=await asyncio.wait_for(proc.communicate(),32)
 except BaseException:
  if proc.returncode is None:proc.terminate();await proc.wait()
  raise
 if proc.returncode:
  if os.environ.get('R7_LOCAL_TEST')=='1':print(err.decode('utf8','replace')[-430:],file=sys.stderr)
  raise ValueError('document_unverified')
 x=json.loads(out)
 if 'rows' in x:
  c=await acquire('excel')
  start,end=x['region'].split(':')
  r=await c.call_tool('read_data_from_excel',dict(filepath=str(p),sheet_name=x['sheet'],start_cell=start,end_cell=end))
  if r.isError:raise ValueError('excel_mcp')
  res=json.loads(r.content[0].text)
  if res['sheet_name']!=x['sheet'] or res['range']!=x['region']:raise ValueError('range')
  from openpyxl.utils import range_boundaries
  l,t,h,b=range_boundaries(x['region'])
  cells={(i['row'],i['column']):i['value'] for i in res['cells']}
  if [[cells[i,j] for j in range(l,h+1)] for i in range(t,b+1)]!=x['rows']:raise ValueError('mismatch')
 if x.pop('sha')!=checked(p):raise ValueError('changed')
 return x
async def note(name,acquire):
 from clients import tool
 import win32gui as gui,win32process as wp
 p=files()[name]
 if p.suffix.lower()!='.txt':raise ValueError('text')
 sig=checked(p);text=p.read_text(encoding='utf-8-sig')
 if not 0<len(text)<=7200 or '\0' in text:raise ValueError('text')
 ff=await acquire('freefall')
 exe=Path(os.environ['WINDIR'])/'System32/notepad.exe'
 si=subprocess.STARTUPINFO();si.dwFlags|=1;si.wShowWindow=4
 proc=subprocess.Popen([str(exe),str(p)],startupinfo=si)
 w=0;edit=0
 try:
  for _ in range(35):
   wins=[]
   gui.EnumWindows(lambda h,_: wins.append(h) if wp.GetWindowThreadProcessId(h)[1]==proc.pid and gui.GetClassName(h)=='Notepad' and p.stem in gui.GetWindowText(h) else None,None)
   if len(wins)==1:
    w=wins[0];edit=gui.FindWindowEx(w,0,'Edit',None)
    if edit:break
   await asyncio.sleep(.12)
  if not edit:raise ValueError('notepad')
  found=await tool(ff,'freefall_apps',profiles=['notepad'])
  hit=[x for x in found['windows'] if x['pid']==proc.pid and p.stem in x['title']]
  if len(hit)!=1:raise ValueError('window')
  buf=ctypes.create_unicode_buffer(9000)
  if not ctypes.windll.user32.SendMessageTimeoutW(ctypes.c_void_p(edit),13,len(buf),buf,2,1000,None):raise ValueError('read')
  if buf.value.replace('\r\n','\n')!=text or checked(p)!=sig:raise ValueError('changed')
  return dict(source='记事本 + Freefall + 文本原件',name=name,text=text)
 finally:
  if edit and proc.poll() is None and gui.IsWindow(w) and wp.GetWindowThreadProcessId(w)[1]==proc.pid and not gui.SendMessage(edit,0x00B8,0,0):
   gui.PostMessage(w,16,0,0)
if __name__=='__main__':print(json.dumps(office(*sys.argv[1:]),ensure_ascii=False))