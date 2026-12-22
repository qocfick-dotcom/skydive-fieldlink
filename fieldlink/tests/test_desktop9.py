import sys,unittest,tempfile,json
from pathlib import Path
from types import SimpleNamespace as Box
from unittest.mock import patch,AsyncMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from window_service import Windows,norm,make_step,checked_evidence,Halt,view,ms
from relay import Relay
from field_agent import checked
from execution import Run

read=dict(app='notepad',op='read',role='document',name='文本编辑器')
press=dict(app='freefall-fixture',op='press',role='button',name='Before',expect='After',after_role='button')
def receipt(item=read):
    act=item['op']=='press'
    return dict(status='completed',verified=True,pending_index=None,steps=[
        dict(index=0,op=item['op'],pid=12,target='T'*32,before_seq=4,after_seq=5,
          condition='visible',sampled_at_ms=ms(),ms=5,verification='ui_verified' if act else 'observed',
          observed=dict(name=item.get('expect',item['name']),role=item['role'],enabled=True))])
class Contract(unittest.TestCase):
    def test_config_stamp(self):
        import skydive_executor as sk, os
        with tempfile.TemporaryDirectory() as tmp, patch.object(sk,'CONFIG',Path(tmp)/'config'):
            sk.CONFIG.write_bytes(b'a')
            original=sk.signature()
            os.utime(sk.CONFIG,(10,10))
            self.assertEqual(sk.signature(),original)
            sk.CONFIG.write_bytes(b'b')
            self.assertNotEqual(sk.signature(),original)
    def test_mixed_evidence(self):
        node=Box(path='Folder/Program',identity=7)
        catalog=Box(resolve=lambda name:node)
        f=Box(sid='f',catalog_version=2,station=lambda station:dict(station='one'),knowledge={'one':catalog})
        run=Run(f,{},'read two')
        a=dict(targets='Program',station='one',steps=[read])
        self.assertIsNone(run.bind('fieldlink_desktop',a))
        self.assertEqual(a['targets'],'Folder/Program')
    def test_schema(self):
        args=dict(steps=[read],station='-',targets='-',receipt='timing',reply_to='-')
        self.assertEqual(checked(dict(tool='fieldlink_desktop',arguments=args))[1]['steps'],[read])
        for item in (dict(read,app='QQ'),dict(read,pid='12'),dict(read,op='click'),dict(read,role='password')):
            with self.assertRaises(Halt):norm(item)
    def test_role_case(self):
        self.assertEqual(norm(dict(read,role='Document')),read)
        cb=norm(dict(app='charmap',role='ComboBox',name='字体(F):',op='read'))
        self.assertEqual(cb['role'],'combobox')
    def test_authority(self):
        with self.assertRaises(Halt):make_step(norm(press),'T'*32,False,'')
        with self.assertRaises(Halt):make_step(norm(dict(press,app='winver')),'T'*32,True,'')
        with self.assertRaises(Halt):make_step(norm(dict(press,expect='')),'T'*32,True,'')
        item=dict(app='freefall-fixture',op='type',role='field',name='Name',value='code')
        with self.assertRaises(Halt):make_step(norm(item),'T'*32,True,'other')
        self.assertEqual(make_step(item,'T'*32,True,'enter code').goal().value,'code')
    def test_no_payload(self):
        self.assertNotIn('value',view(dict(role='document',value='private')))
    def test_stale_or_forged(self):
        for change in (dict(pid=14),dict(target='A'),dict(index=2),dict(verification='observed'),
                       dict(after_seq=4),dict(observed=dict(role='button',name='Before')),dict(condition='on')):
            d=receipt(press)
            d['steps'][0].update(change)
            with self.assertRaises(Halt):
                checked_evidence(d,[make_step(press,'T'*32,True,'')],{'T'*32:dict(pid=12,app=press['app'])})
    def test_window_text_is_not_authority(self):
        r=Run(Box(sid='a',catalog_version=2),dict(source='qq'),'test')
        r.start('fieldlink_windows',{},0)
        for action in ['fieldlink_develop','fieldlink_prepare','fieldlink_show']:
            with self.assertRaises(Halt):r.start(action,{},1)
class Ordered(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        r=self.r=Relay.__new__(Relay)
        r.root=Path(tmp.name)
        r.issue=r.root/'issue'
        r.last_id='0101'
        r.paused=r.changing=False
        r.show=lambda *_:None
        r.gate=Box(live=lambda:True)
        self.sk=r.skydive=Box(live=lambda:not r.issue.exists(),busy=False,sid='777',stamp=lambda:42,r=r,root=r.root)
        self.d=self.sk.windows=Windows(self.sk)
        self.d.id='0123456789ab'
        self.f=Box(seq=4,check=lambda _:None,r=r,receipt=None,notes=[],change=None)
        self.rec=dict(id=r.last_id,source='qq',field_service='service',received=ms(),desktop_input=True)
        self.targets=[dict(app='notepad',title='tmp',pid=12,target='T'*32)]
        self.run_mock=AsyncMock(return_value=receipt())
        self.d.engine=Box(targets=Box(find=lambda _:dict(windows=self.targets)),run=self.run_mock)
        p=patch('window_service.check_policy')
        p.start()
        self.addCleanup(p.stop)
    async def test_qq_and_direct_share_session(self):
        import relay
        with patch.object(relay,'HOME',self.r.root):
            r=Relay(self.r.root,lambda *_:None)
            r.authorized=True
            r.healthy=lambda:True
            r.grant_at=ms()
            r.until=ms()+60000
            r.last_id='ff221133'
            r.reply=AsyncMock(return_value='ack')
            d=r.skydive.windows
            d.id,d.engine=self.d.id,self.d.engine
            d.engine.stop=lambda:None
            args=dict(steps=[read],station='-',targets='-')
            r.field.agent.invoke=AsyncMock(return_value=('fieldlink_desktop',args))
            await r.one(Box(attachments=[]),'check document',ms())
            self.assertEqual(r.last_metrics['state'],'complete')
            self.assertEqual(r.reply.await_count,2)
            self.assertEqual(r.last_metrics['desktop_job'],1)
            self.assertIn('文本编辑器',r.reply.await_args.args[1])
            self.assertEqual(r.field.scene()['last_desktop']['source'],'qq')
            r.last_id='ff221144'
            result=await r.external(r.field.sid,r.last_id,ms(),'fieldlink_desktop',
                     dict(text='check',plan_json=json.dumps([read]),input='no'))
            self.assertEqual(result['metrics']['desktop_job'],2)
            self.assertEqual(result['metrics']['desktop_executor'],r.last_metrics['desktop_executor'])
            self.assertEqual(result['scene']['last_desktop']['source'],'codex')
            self.assertEqual(result['scene']['context_revision'],2)
            self.assertEqual(r.reply.await_count,2)
            await r.field.close()
    async def test_same_service_cross_source(self):
        for n,source in enumerate(['qq','codex']):
            rec=dict(self.rec,id=str(n),source=source)
            await self.d.ordered(self.f,rec,[read],'')
            self.assertEqual(rec['desktop_job'],n+1)
            self.assertEqual(self.d.last['source'],source)
            self.assertEqual(rec['desktop_executor'],self.d.id)
        self.assertEqual(self.f.seq,6)
        self.assertFalse(self.r.issue.exists())
    async def test_ambiguous(self):
        self.targets*=2
        with self.assertRaises(Halt):await self.d.ordered(self.f,self.rec,[read],'')
        self.run_mock.assert_not_awaited()
    async def test_no_input_on_mixed_invalid(self):
        self.targets.append(dict(app=press['app'],title='x',pid=19,target='Y'*32))
        with self.assertRaises(Halt):await self.d.ordered(self.f,self.rec,[press,dict(read,op='type')],'')
        self.run_mock.assert_not_awaited()
    async def test_unknown_stops(self):
        self.targets[0]['app']=press['app']
        self.run_mock.return_value=dict(status='unknown',input_attempted=True)
        with self.assertRaises(Halt):await self.d.ordered(self.f,self.rec,[press],'')
        self.assertTrue(self.r.paused and self.r.issue.exists())
        self.assertEqual(self.f.seq,4)
        self.run_mock.assert_awaited_once()
    async def test_confirmed(self):
        self.targets[0]['app']=press['app']
        self.run_mock.return_value=receipt(press)
        await self.d.ordered(self.f,self.rec,[press],'')
        self.assertFalse(self.r.issue.exists())
        self.assertEqual(self.f.seq,5)
    async def test_lost_lease(self):
        self.targets[0]['app']=press['app']
        async def lose(*args):
            self.r.gate.live=lambda:False
            return receipt(press)
        self.run_mock.side_effect=lose
        with self.assertRaises(Halt):await self.d.ordered(self.f,self.rec,[press],'')
        self.assertTrue(self.r.paused)
        self.assertEqual(self.f.seq,4)
    async def test_replaced_marker(self):
        self.targets[0]['app']=press['app']
        async def replaced(*args):
            self.r.issue.write_text('{}')
            return receipt(press)
        self.run_mock.side_effect=replaced
        with self.assertRaises(Halt):await self.d.ordered(self.f,self.rec,[press],'')
        self.assertEqual(self.r.issue.read_text(),'{}')
    async def test_takeover_no_sent(self):
        self.targets[0]['app']=press['app']
        self.run_mock.return_value=dict(status='stopped',input_attempted=False,issue='user input')
        with self.assertRaises(Halt):await self.d.ordered(self.f,self.rec,[press],'')
        self.run_mock.assert_awaited_once()
        self.assertFalse(self.r.issue.exists())
