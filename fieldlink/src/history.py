"""Project-bound native thread picker. No turn bodies are loaded by this menu."""
import datetime, re, asyncio, time
from common import scrub
from native import Native,Halt

def caption(t):
    raw=t.get('name') or t.get('preview') or ''
    raw=scrub(raw).strip()
    if raw.startswith(('# AGENTS.md','<','data:')):raw=''
    raw=re.sub(r'https?://\S+|[A-Za-z0-9+/=_-]{42,}','…',raw)
    return ' '.join(raw.split())[:46] or '未命名对话'

class History:
    def __init__(self,root):
        self.root=root
        self.items=[]
        self.cursors={True:None,False:None}
        self.until=0
    async def load(self):
        reader=Native(self.root,lambda *args:None)
        results={t['id']:t for t in self.items}
        try:
            async with asyncio.timeout(50):
                await reader.connect()
                for indexed,cur in list(self.cursors.items()):
                    args=dict(cwd=str(self.root),modelProviders=[],archived=False,limit=100,
                        sortKey='updated_at',sourceKinds=['cli','vscode','appServer'],useStateDbOnly=indexed)
                    if cur:args['cursor']=cur
                    ans=await reader.request('thread/list',args)
                    nxt=ans.get('nextCursor')
                    if nxt and nxt!=cur:self.cursors[indexed]=nxt
                    else:self.cursors.pop(indexed,None)
                    for t in ans['data']:
                        if not reader.matches(t) or t['id'] in results:continue
                        when=datetime.datetime.fromtimestamp(t['updatedAt']).strftime('%m-%d %H:%M')
                        results[t['id']]=dict(id=t['id'],title=caption(t),time=when,stamp=t['updatedAt'])
        finally:await reader.close()
        seen={x['id'] for x in self.items}
        self.items.extend(sorted((x for sid,x in results.items() if sid not in seen),key=lambda x:-x['stamp']))
        self.until=time.monotonic()+600
    async def page(self,offset):
        if offset and self.expired():raise Halt('请重新发送「对话列表」')
        if offset+10>len(self.items) and self.cursors:await self.load()
        rows=self.items[offset:offset+10]
        parts=[self.root.name+' · 已有对话']
        for i,t in enumerate(rows,offset+1):
            parts.append(f"{i}. {t['time']}  {t['title']}  · {t['id'][-6:]}")
        if not rows:parts.append('暂无更多可用对话。')
        else:parts.append('发「进入对话 编号」继续对话，原对话被占用时会创建手机分支。')
        if len(self.items)>offset+len(rows) or self.cursors:parts.append('发「更多对话」翻页。')
        return '\n'.join(parts),offset+len(rows)
    def expired(self):
        return time.monotonic()>self.until
    async def confirm(self,sid):
        if self.expired():raise Halt('对话列表已过期，请刷新')
        item=next((t for t in self.items if t['id']==sid),None)
        if not item:raise Halt('请选择当前列表中的对话')
        reader=Native(self.root,lambda *args:None)
        try:
            await reader.connect()
            turn=await reader.validate(sid)
            if not turn:raise Halt('空对话无法接入，请选择已完成的对话')
            return item,turn
        finally:await reader.close()
