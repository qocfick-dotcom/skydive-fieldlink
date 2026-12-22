import asyncio,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from common import ms
from native import Halt
from editor_catalog import View
from project_memory import Knowledge
from policy import QQGate,Review,download_intent
from field_service import FieldService
from execution import Run
import plc_queries

class Startup(unittest.IsolatedAsyncioTestCase):
    async def test_bound_history_before_first_event(self):
        import relay
        from common import keyhash
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            (root/'qq.bound').touch()
            with patch.object(relay,'R7',root),patch.object(relay,'HOME',root),patch.object(relay,'QQ') as qq:
                r=relay.Relay(root,Mock())
                relay.save(r.saved,dict(root=str(root),owner=keyhash('one'),thread='stored'))
                r.restore()
                self.assertIsNone(r.thread)
                seen=[]
                async def connect():seen.append(r.thread)
                qq.return_value=NS(owner='one',open=connect)
                await r.listen_qq()
                self.assertEqual(seen,['stored'])
                other=relay.Relay(root,Mock())
                qq.return_value=NS(owner='other',open=AsyncMock())
                await other.listen_qq()
                self.assertIsNone(other.thread)
                qq.return_value.open.assert_awaited_once()
                other.saved.write_text('{','utf8')
                await other.listen_qq()
                self.assertIsNone(other.thread)
                self.assertEqual(qq.return_value.open.await_count,2)

class Gate(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.r=r=NS(paused=False,ending=False,healthy=lambda:True,authorized=True,job=None,
             until=ms()+120000,grant_at=ms(),revision=0,field=NS(sid='s'),last_id='original',
             reply=AsyncMock(),show=Mock(),qq=NS(owner='self'))
        self.g=QQGate(r)
        self.g.begin(self.event('task',mid='first'))
    def event(self,content,owner='self',mid='second',at=None):
        return NS(content=content,attachments=[],user_id=owner,chat_id=owner,chat_scope='c2c',
                  timestamp=at or ms(),message_id=mid)
    async def begin(self):
        task=asyncio.create_task(self.g.ask('确认范围','DEADBEEF'))
        await asyncio.sleep(0)
        self.assertIsNotNone(self.g.pending)
        message=self.r.reply.await_args.args[1]
        self.assertNotIn('DEADBEEF',message)
        self.assertNotIn('original',message)
        self.assertNotIn('摘要',message)
        return task
    async def test_owner_only(self):
        task=await self.begin()
        self.assertFalse(await self.g.consume(self.event('确认','someone-else'),ms()))
        for event in [self.event('确认',at=ms()-5000),self.event('确认',mid='first'),self.event('确认 DEADBEAF')]:
            await self.g.consume(event,ms())
            self.assertFalse(self.g.pending[4].done())
        self.assertTrue(await self.g.consume(self.event('确认'),ms()))
        self.assertTrue(await task)
        self.assertTrue(await self.g.consume(self.event('确认'),ms()))
        self.assertIsNone(self.g.pending)
    async def test_decline(self):
        task=await self.begin()
        await self.g.consume(self.event('拒绝'),ms())
        self.assertFalse(await task)
    async def test_changed_grant(self):
        task=await self.begin()
        self.r.grant_at+=1
        await self.g.consume(self.event('确认'),ms())
        self.assertFalse(self.g.pending[4].done())
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
    def test_session_bootstrap(self):
        n=NS(limited=False,documents_only=False,mandatory=set(),review=NS(identity=None),
             field_context={},gate=self.g,query_jobs=set())
        with patch.object(plc_queries,'profile',return_value={'superplc_status','superplc_session'}):
            self.assertTrue(plc_queries.scoped(n,'superplc_session',{}))
            self.assertFalse(plc_queries.scoped(n,'superplc_session',dict(force=True)))
            n.mandatory.add(('superplc','superplc_session'))
            self.assertFalse(plc_queries.scoped(n,'superplc_session',{}))

class Scope(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        (self.root/'P.ap20').touch()
        self.cfg=dict(project='P.ap20',station='OP10',plc='Test')
        self.t='请把 OP10 的完整程序直接下载到 192.0.2.1。'
    def intent(self,t):
        return download_intent(t,dict(station='OP10',address='192.0.2.1',reference=t,scope='software'),self.cfg,self.root)
    def test_direct_requires_complete_request(self):
        self.assertTrue(self.intent(self.t))
        for text in ('“'+self.t+'”','不要'+self.t,'是否'+self.t,self.t+'然后停机',self.t.replace('OP10','OP20'),
                     self.t.replace('完整程序','单个块'),self.t.replace('.1。','.2。')):
            self.assertIsNone(self.intent(text))
    def test_previews_are_exact(self):
        r=Review(self.root)
        p=self.intent(self.t)
        b=dict(pid=31,path=p['path'],plc='Test',at=ms())
        r.observe(dict(tool='superplc_session'),{},b,True)
        args=dict(address=p['address'],download_scope='software',confirmation='DOWNLOAD_TO_PLC')
        self.assertFalse(r.direct_download(p,args,self.t))
        r.observe(dict(tool='superplc_download_preview',arguments=dict(address=p['address'])),
                  dict(plc_name='Test',project_name='P',target=p['address'],online_state='Offline'),b,True)
        self.assertTrue(r.direct_download(p,args,self.t))
        for change in [dict(stop_before=True),dict(start_after=True),dict(address='192.0.2.100'),
                       dict(download_scope='hardware'),dict(pc_interface_name='different')]:
            self.assertFalse(r.direct_download(p,dict(args,**change),self.t))
        r.begin()
        self.assertFalse(r.direct_download(p,args,self.t))

class Groups(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.k=Knowledge('A',[View('block',name,f'{name} [{code}]',folder,Path(name+'.scl'))
                        for name,code,folder in [('One','FC',('Group',)),('Two','FB6',('Group','Child')),
                                ('Data','DB5',('Group',)),('Else','FC9',('Group2',))]])
    def test_groups(self):
        self.assertEqual([n.view.title for n in self.k.views('block/Group/**')],['One','Two'])
        self.assertEqual(len(self.k.views('Group/*all')),3)
        self.assertEqual(len(self.k.views('Two,One,Two')),2)
        self.assertFalse(self.k.views('Group/**,Missing'))
    def test_dynamic_binding(self):
        f=NS(knowledge={'A':self.k},station=lambda s:dict(station='A'),sid='x',catalog_version=1)
        a=dict(station='A',target='block/Group/**')
        run=Run(f,{},'查看整组')
        self.assertIsNone(run.bind('fieldlink_show',a))
        self.assertEqual(a['target'],'Group/One,Group/Child/Two')
    async def test_real_numbered_editor_labels(self):
        f=NS(knowledge={'A':self.k},station=lambda s:dict(station='A',project='P.ap20',plc='PLC'),
             catalog_version=1,info=Mock(),check=Mock(),r=NS(show=Mock()),seq=1)
        fault={}
        async def run(source,sid,name,args,*other):
            path=args['target'].split('/')
            f.seq+=1
            f.last=dict(station='A',target=path[-1]+(' [FC506]' if path[-1]=='One' else ' [FB13]'),
                        active=path,project='P',pid=7,plc='PLC',online='Offline',foreground=True,verified_by='active_block_path')
            if path[-1]=='Two':f.last.update(fault)
        f.execute=run
        async def group(rec):
            return await FieldService.open_views(f,'codex','id',dict(station='A',target='Group/**'),rec,Mock(),'')
        rec={}
        self.assertIn('Two [FB13]',await group(rec))
        self.assertEqual(rec['view_done'],2)
        self.assertTrue(rec['view_verified'])
        for fault in [dict(pid=9),dict(online='Online'),dict(active=['Other','Two']),dict(target='Two [DB13]'),
                      dict(target='Three [FB13]'),dict(foreground=False),dict(verified_by='unverified')]:
            rec={}
            with self.assertRaisesRegex(Halt,'1/2'):await group(rec)
            self.assertEqual(rec['view_done'],1)

    async def test_partial_never_claims_success(self):
        f=NS(knowledge={'A':self.k},station=lambda s:dict(station='A',project='P.ap20',plc='PLC'),catalog_version=1,
             info=Mock(),check=Mock(),r=NS(show=Mock()),seq=1)
        async def run(source,sid,name,args,*other):
            if args['target'].endswith('Two'):raise Halt('stop')
            f.last=dict(station='A',target='One [FC9]',active=['Group','One'],project='P',plc='PLC',pid=7,
                        online='Offline',foreground=True,verified_by='active_block_path')
        f.execute=run
        rec={}
        with self.assertRaisesRegex(Halt,'1/2'):
            await FieldService.open_views(f,'qq','id',dict(station='A',target='Group/**'),rec,Mock(),'')
        self.assertEqual(rec['view_done'],1)
        self.assertNotIn('view_verified',rec)
