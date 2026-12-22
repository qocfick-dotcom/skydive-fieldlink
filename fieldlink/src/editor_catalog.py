"""Resolve one explicit offline editor request from project metadata, never from screen text."""
from dataclasses import dataclass,replace,field
from pathlib import Path
import json,re
from common import ROOT
from native import Halt

@dataclass(frozen=True)
class View:
    kind:str
    title:str
    target:str
    folders:tuple=()
    source:Path|None=None
    explicit_code:bool=False
    terms:object=field(default=None,repr=False)
    stamp:tuple=field(default=(),repr=False)
    @property
    def marker(self):
        return {'observe':'editor_readback','project':'project_foreground','table':'active_table_path','block':'active_block_path','network':'network_editor'}[self.kind]
    def matches(self,state):
        if self.kind=='observe':
            if state.get('input_attempted') is not False or state.get('view') not in ('project','portal','minimized'):
                raise Halt('未能核实博途界面，未执行输入。')
            return True
        if (state.get('view')!='project' or state.get('input_attempted') is not False
                or state.get('foreground') is not True or state.get('minimized')):return False
        if self.kind=='project':return state.get('foreground') is True and not state.get('minimized')
        if self.kind=='network':return state.get('network_active') is True
        if self.kind=='table':return state.get('active_table')==[self.target]
        return (state.get('active')==[*self.folders,self.target.rsplit(' [',1)[0]]
                and self.live_block(state)==self.target)
    def live_block(self,state):
        """VCI numbers can differ from TIA. Resolve by exact folder, type and name."""
        name,code=self.target[:-1].rsplit(' [',1)
        expected=re.fullmatch(r'(FC|FB|OB|DB)\d{0,6}',code)
        if not expected:raise Halt('缺少程序块类型。')
        matches=[]
        for path in state.get('block_paths',[]):
            if not isinstance(path,list) or path[:-1]!=list(self.folders) or not path:continue
            m=re.fullmatch(r'([^\[\]\\]+) \[(FC|FB|OB|DB)(\d{1,6})\]',path[-1])
            if m and m[1]==name:matches.append((path[-1],m[2]))
        if not matches:return None
        if len(matches)!=1 or matches[0][1]!=expected[1]:
            raise Halt('博途内块名不唯一或块类型不符，未打开。')
        label=matches[0][0]
        if self.explicit_code and label!=self.target:
            raise Halt('指定编号与博途中的实际程序块不符，未打开。')
        return label
    def resolve(self,state):
        label=self.live_block(state)
        if not label:raise Halt('无法从博途项目树核实唯一程序块，未打开。')
        return replace(self,title=label,target=label)
    def branch(self,spec):
        if self.kind=='project':return [{'op':'project'}]
        branch={'network':(), 'table':(spec['cpu_label'],spec['folder']),
                'block':(spec['cpu_label'],'程序块',*self.folders)}[self.kind]
        return [{'op':'project'},*({'op':'expand','target':f} for f in branch)]
    def remaining_branch(self,spec,current):
        """Only omit ancestors actually populated in this operation's live tree.
        The navigator still checks PLC, row uniqueness, state and foreground.
        Always re-read the full target path before attempting open.
        """
        plan=self.branch(spec)
        if (self.kind!='block' or current.get('view')!='project' or current.get('minimized')
            or current.get('input_attempted') is not False or not current.get('editor_only')
            or current.get('checked_path')):return plan
        # A reported block establishes that the containing path is expanded.
        # Leave the last folder for a fresh row lookup even if its siblings exist.
        skip=1
        for path in current.get('block_paths') or []:
            if not isinstance(path,list) or not path or not isinstance(path[-1],str):continue
            if not re.fullmatch(r'[^\[\]\\]+ \[(?:FC|FB|OB|DB)\d{1,6}\]',path[-1]):continue
            shared=0
            for a,b in zip(path[:-1],self.folders):
                if a!=b:break
                shared+=1
            skip=max(skip,3+shared)
        return plan[min(skip,len(plan)-1):]
    def plan(self,spec):
        if self.kind=='project':return self.branch(spec)
        if self.kind=='block' and not re.search(r' \[(?:FC|FB|OB|DB)\d{1,6}\]$',self.target):
            raise Halt('尚未核实完整块编号，未打开。')
        op={'table':'tag_table','block':'open','network':'network'}[self.kind]
        return [*self.branch(spec),{'op':op,'target':self.title if self.kind=='network' else self.target}]

def configs(root):
    from common import HOME
    path=HOME/'table_targets.json'
    if not path.is_file():return
    for s in json.loads(path.read_text('utf-8-sig')):
        if root.name==s['workspace']:yield s

def project(root,s):
    p=root/s['project']
    if (not p.is_absolute() or not p.is_file() or p.resolve()!=p or not p.is_relative_to(root)
            or not re.fullmatch(r'\.ap\d{2}',p.suffix,re.I)):
        raise Halt('博途工程绑定已变，请核实。')
    return p

def safe(p,root):
    return p.is_file() and p.resolve()==p and p.is_relative_to(root)

def folder_ok(parts):
    return len(parts)<=8 and all(re.fullmatch(r'[\w .()&\[\]\-]{1,96}',p) and p==p.strip() for p in parts)

def stamp(path):
    s=path.stat()
    return s.st_mtime_ns,s.st_size,s.st_ino

def header_text(path,limit=8192):
    # A VCI may contain both UTF-8 and legacy Chinese exports. A bounded
    # prefix may cut off the final character, so decode up to a full line.
    with path.open('rb') as f:data=f.read(limit+1)
    if data.startswith((b'\xff\xfe',b'\xfe\xff')):return data[:limit].decode('utf-16','replace')
    if len(data)>limit:data=data[:limit].rpartition(b'\n')[0] or data[:limit]
    try:return data.decode('utf-8-sig')
    except UnicodeDecodeError:return data.decode('gb18030','replace')

def block_header(path,raw=None):
    if raw is None:raw=header_text(path)
    if path.suffix.lower()=='.scl':
        m=re.match(r'\s*(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK)\s+"([^"\r\n]+)"',raw)
        num=re.search(r'(?mi)^\s*//\s*NUMBER\s+(\d{1,6})\s*$',raw[:1024])
        types={'FUNCTION_BLOCK':'FB','FUNCTION':'FC','ORGANIZATION_BLOCK':'OB','DATA_BLOCK':'DB'}
        if m and m[2]==path.stem:return types[m[1]]+(num[1] if num else '')
    else:
        m=re.search(r'<SW\.Blocks\.(FC|FB|OB|GlobalDB|InstanceDB)\b',raw)
        name=re.search(r'<Name>([^<]+)</Name>',raw)
        num=re.search(r'<Number>(\d{1,6})</Number>',raw)
        if m and name and num and name[1]==path.stem:return ('DB' if m[1].endswith('DB') else m[1])+num[1]

def target(root,s):
    p=project(root,s)
    view=s['view']
    if view.source and not safe(view.source,root):raise Halt('离线工程中没有唯一对应的目标。')
    if view.source and view.stamp and stamp(view.source)!=view.stamp:raise Halt('工程索引已变化，未沿用原目标。')
    if view.kind=='block' and block_header(view.source)!=view.target.rsplit('[',1)[-1][:-1]:
        raise Halt('程序块编号已变，已停止。')
    return p
