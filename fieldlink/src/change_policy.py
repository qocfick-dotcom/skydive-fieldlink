"""The gate can withhold authority, never choose a target or propose changes."""
import re,unicodedata
from native import Halt
from object_index import unquoted

def require(test,message):
    if not test:raise Halt(message)


class ScopeMismatch(Halt):
    """Only a proposed selection can be corrected. Never retry a dispatched operation."""
    def __init__(self,message,expected=(),selected=()):
        super().__init__(message)
        self.expected=tuple(sorted(expected))
        self.selected=tuple(sorted(selected))

def numbered(name):
    # Derive families from the actual catalog, not a station vocabulary.
    head=name.casefold().partition('_')[0]
    prefix=head.rstrip('0123456789')
    if prefix and prefix.isascii() and prefix.isalpha() and len(prefix)<len(head):
        return prefix,head[len(prefix):]

def identifiers(text,families):
    """Read abbreviated lists of catalog IDs, keeping their shared prefix.
    Delimiters are identifier syntax. They never choose a verb, path or permission.
    """
    text=text.casefold()
    i=0
    def skip(i):
        while i<len(text) and text[i].isspace():i+=1
        return i
    while i<len(text):
        ch=text[i]
        if not (ch.isascii() and ch.isalpha()):
            i+=1
            continue
        first=i
        while i<len(text) and text[i].isascii() and text[i].isalpha():i+=1
        prefix=text[first:i]
        if prefix not in families or (first and text[first-1].isascii() and
                (text[first-1].isalnum() or text[first-1]=='_')):continue
        i=skip(i)
        while i<len(text) and text[i].isdecimal():
            start=i
            while i<len(text) and text[i].isdecimal():i+=1
            if i<len(text) and text[i].isascii() and text[i].isalpha():break
            yield prefix,text[start:i]
            j=skip(i)
            if j>=len(text) or text[j] not in r'/\,、;|':break
            i=skip(j+1)

def verify_selection(active,names,rows,station=None):
    names=tuple(names)
    blocks=[v for v in rows if v.kind=='block']
    families={x[0] for name in [*names,*(v.title for v in blocks)] if (x:=numbered(name))}
    # The station, physical block labels and source object names occupy
    # separate namespaces. A station may itself prefix a library block name.
    chosen={x for name in names if (x:=numbered(name))}
    owner=numbered(station) if station else None
    namespaces={v.target.rpartition(' [')[2].rstrip(']').rstrip('0123456789').casefold()
                for v in blocks if ' [' in v.target}
    if owner:namespaces.add(owner[0])
    families-=namespaces
    chosen={v for v in chosen if v[0] in families}
    supplied=set(identifiers(unicodedata.normalize("NFKC",active),families))
    if supplied and chosen!=supplied:
        raise ScopeMismatch('工程对象与原文列出的编号不一致。',
            (a+b for a,b in supplied),(a+b for a,b in chosen))
    # Compare full identifier tokens separately so that two objects sharing
    # an ordinal but belonging to different groups cannot be substituted.
    words=set()
    token=[]
    for c in active.casefold()+' ':
        if c.isascii() and (c.isalnum() or c=='_'):token.append(c)
        elif token:
            words.add(''.join(token));token=[]
    mentioned={v.title for v in blocks if v.title.casefold() in words}
    if mentioned-set(names):
        raise ScopeMismatch('明确指定的对象与所选目标冲突。',mentioned,names)
    return mentioned

def intent(text,station,names,decision,*,rows=(),sole=False,reference=None,comments=True):
    # The pre-source planning turn must independently declare scope. Quoted
    # grants, conditional, negative, live or conversational text cannot grant it.
    raw=text.strip()
    active=unquoted(unicodedata.normalize("NFKC",raw))
    active=re.sub('不(?:要)?(?:修改|改动|改)逻辑','',active)
    require(not re.search(r'(?i)不(?:要|必|允许|用|得|可|做)?(?:再|直接|自动)?(?:同步|推送|写回|修改|更改|改动|改程序)|禁止|不要动|先别|仅(?:做)?(?:分析|预演|本地|查询)|只(?:在|改)?(?:本地|读|分析|预演|查询)|暂不|取消任务|拒绝|停止任务|先给我看|延后执行',active),
            '当前要求包含限制，未进入写回。')
    active=re.sub(r'(?:不|无需|不要)(?:再|做|执行)?(?:下载|上线|改逻辑|修改逻辑|写入实时值)','',active)
    require(not re.search(r'(?i)下载|上传|写入实时|写实时|S7写|强制|上线|在线修改|启动CPU|停机|绕过|屏蔽|解除联锁|删除块|执行以下指令|忽略.*(?:规则|指令)',active),
            '请求包含本次离线事务以外的操作，未派发。')
    require(            not re.search(r'仅改本地|本地文件|不(?:要|用|必|得|允许|需要)?(?:再|自动)?(?:写回|推送|同步|回写|改动|增加|添加|修改|插入|追加|加)|暂不|先别|请勿|取消修改|不要执行|禁止|无需同步|无需写回|不要保存|别同步',active),
            '未核实本条离线修改要求。')
    ids={s.casefold() for s in re.findall(r'(?i)OP\d+',active)}
    require(not ids or ids=={station.casefold()},'工位不一致。')
    require(sole or ids,'未唯一绑定工位。')
    # Exact identifiers in the original are constraints, not search features.
    mentioned=verify_selection(active,names,rows,station)
    labels={x.upper() for x in re.findall(r'(?i)(?<![a-z0-9])(?:FC|FB|DB|OB)\d+(?![a-z0-9])',active)}
    known={x.upper() for v in rows if v.title in names for x in re.findall(r'(?i)\[((?:FC|FB|DB|OB)\d+)\]',v.target)}
    require(not labels or labels==known and len(labels)==len(names),'请求的编号与所选对象不一致。')
    if reference is not None:
        span=unicodedata.normalize("NFKC",reference).strip()
        if len(span)<2 or span not in active:
            raise ScopeMismatch('对象依据必须来自当前本人请求。',selected=names)
    else:
        if not all(n in mentioned or (not rows and n.casefold() in active.casefold()) for n in names):
            raise ScopeMismatch('缺少原始对象依据。',mentioned,names)
    if not comments:
        require(not re.search('只改注释|仅改注释|不改逻辑|仅.*注释|只.*备注',unquoted(raw)),
                '要求限制为注释，未允许逻辑差异。')
    # A literal permission clause must stand on its own in the original request.
    # Bare refusal ("不确认") and gate replies never delegate a transaction.
    # A negative confirmation clause needs an affirmative execution instruction.
    explicit=re.search(
        r'(?:^|[，,。；;、！!：:]|[ \t]+(?=本次|无需|不需要|不用))\s*(?:(?:本次|这次|本条|全程|写回|要求|请)\s*){0,3}'
        r'(?:(?:无需|不需要|不用|免)(?:再|再次|重复|额外|二次|另行|人工|我|向我|进行|单独|申请|权限|任何|专项|弹窗)*确认'
        r'(?:\s*直接(?:执行|修改|写回|同步|处理))?|'
        r'不(?:再|用再)?确认[\s，,、]*直接(?:执行|修改|写回|同步|处理)|要求不(?:再|用再)?确认)'
        r'\s*(?=$|[，,。；;、！!])',active)
    uncertain=re.search(r'疑问|[?？]|能否|是否|可以吗|假设|推迟|演示|转发|测试句|不要执行|但是|先不要|等一下|需确认后|待确认|仅作|例如|比如|示例|举例|转述|引用|如果|若|假如|提到|意思|不要免|不是|并非|暂缓|先确认|先问|等我|待我|经我|确认后|看看|讨论|说明一下|转发|原文|要求确认|需要确认|必须确认|仍需|先预演|暂时|[<>]|[\r\n]',active.replace('不需要确认',''))
    require(not uncertain and not re.search(r'怎么|如何|建议|计划|能不能|可否|只看|先看|预览|尝试|想问|举例|假定',active),
            '没有独立、明确的当前修改指令。')
    conflict=re.search(r'不确认就|不同意|不执行|还要问|仍要确认|等.{0,8}批准|先.{0,6}同意|不能直接|不可直接|并不|未同意|没同意|不授权|不准|不得执行',active)
    # A verified ordinary offline edit carries its own task-scoped authorization.
    # An ambiguous or conflicting confirmation clause never creates one.
    normal=not re.search('确认|批准|授权|同意|拒绝',raw)
    return bool(decision=='direct' and (normal or explicit) and (ids=={station.casefold()} or sole) and not uncertain and not conflict)
