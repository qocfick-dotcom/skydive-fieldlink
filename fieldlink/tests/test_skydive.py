"""Isolated executor tests. No Codex process, live QQ, desktop or PLC."""
import asyncio,os,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch,AsyncMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from common import ms
import evidence,skydive_executor as sk,relay,field_ipc,field_service,field_agent
from native import Halt
from table_route import EditorRun

class Loop(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root=Path(d.name).resolve()/'Testing'
        root.mkdir()
        project=root/'example.ap20'
        project.touch()
        base=project.parent/'Vci'/'PLC_TEST'
        tables=base/'PLC 变量'
        tables.mkdir(parents=True)
        (tables/'OtherTable.xml').touch()
        blocks=base/'程序块'/'Group'
        blocks.mkdir(parents=True)
        (blocks/'Example.scl').write_text('FUNCTION "Example" : Void\n// NUMBER 17\n','utf8')
        import json
        (root/'table_targets.json').write_text(json.dumps([dict(station='OP10',plc='PLC_TEST',workspace='Testing',tables={},project=project.name,folder='PLC 变量',cpu_label='PLC_TEST')]),'utf8')
        self.calls=[];self.ident='one';self.ok=True;self.proc_count=0;self.closed=0
        session=self
        class Fake:
            def __init__(self,root,show):
                self.proof=evidence.Evidence(root)
                self.proc=None
            async def start(self,old):
                session.proc_count+=1
                self.proc=NS(returncode=None);self.thread='test'
            async def close(self):
                session.closed+=1
            async def request(self,method,payload,timeout):
                tool=payload['tool']
                session.calls.append(tool)
                service=dict(instance=session.ident,pid=193,target=dict(pid=os.getpid(),project=str(project),plc='PLC_TEST'))
                x=dict(ok=True)
                if tool=='superplc_service_health':
                    x.update(status='healthy',active_operation={'active':False},service=service)
                elif tool=='superplc_status':
                    x.update(data=dict(connection=dict(plc_connected=True,selected_pid=os.getpid(),project_path=str(project),plc_name='PLC_TEST',selected_plc_name='PLC_TEST')),mcp_health=dict(service=service))
                elif tool=='superplc_online_status':x.update(data=dict(result=dict(plc_name='PLC_TEST',online_state='Offline')))
                elif tool=='freefall_lab_route':
                    assert payload['arguments']==dict(dedicated=True,locatable=False,visual=False,blocked=False)
                    x.update(route='dedicated_mcp')
                elif tool=='freefall_tia_inspect':
                    x.update(pid=os.getpid(),plc='PLC_TEST',verified=True,status='completed',input_attempted=False,steps=[],view='project',foreground=True,active_table=['OtherTable'])
                else:raise AssertionError(tool)
                return {'structuredContent':x}
        for p in (patch('common.HOME',root),patch.object(sk,'Native',Fake),patch.object(sk,'signature',return_value=(1,2)),patch.object(evidence,'HOME',root)):
            p.start();self.addCleanup(p.stop)
        r=self.r=NS(root=root,last_id='unit',gate=NS(live=lambda:self.ok),issue=root/'unresolved.json',grant_at=ms(),until=ms()+90000,
                    revision=0,changing=False,show=lambda *_:None)
        self.runner=r.skydive=sk.Skydive(r)
        self.addAsyncCleanup(self.runner.close)
    def spec(self,key):
        cfg,=self.runner.configs
        return dict(cfg,existing_only=True,view=field_service.find(field_service.catalog(self.r.root,cfg),key))
    async def dispatch(self):
        rec=dict(received=ms())
        work=EditorRun(self.r,self.spec('OtherTable'),rec,lambda *_:None)
        await work.run()
        self.assertFalse(list(self.r.root.glob('scope-*.json')))
        return rec
    async def prime(self):
        self.runner.prepare()
        if self.runner.task:await self.runner.task
        self.assertTrue(self.runner.snapshot()['prepared'])
        self.assertFalse(list(self.r.root.glob('scope-*.json')))
    async def test_reuse(self):
        await self.prime()
        a=await self.dispatch()
        await self.prime()
        b=await self.dispatch()
        self.assertTrue(a['context_reused'] and b['context_reused'])
        self.assertEqual((a['executor_id'],1),(b['executor_id'],self.proc_count))
        self.assertEqual(self.calls.count('superplc_online_status'),2)
        self.assertEqual(self.calls.count('superplc_status'),1)
        self.assertNotIn('freefall_tia_navigate',self.calls)
        self.assertNotIn('freefall_lab_route',self.calls)
    async def test_new_epoch_only_before_first_operation(self):
        await self.prime()
        e=self.runner
        old=e.context['identity']
        e.context['identity']=old[:6]+(4,)
        orig=e.raw
        async def new_version(server,tool,args,timeout=65):
            data=await orig(server,tool,args,timeout)
            packet=data['structuredContent']
            if tool=='superplc_service_health':packet['service'].update(generation=5)
            if tool=='superplc_status':packet['mcp_health']['service'].update(generation=5)
            return data
        e.raw=new_version
        rec={}
        await e.refresh_version(rec)
        self.assertEqual((rec['previous_generation'],rec['refreshed_generation']),(4,5))
        self.assertEqual(e.context['identity'][6],5)
        self.assertEqual(self.calls.count('superplc_status'),2)
        self.assertNotIn('superplc_connect',self.calls)
        e.context['identity']=old[:6]+(4,)
        with self.assertRaises(Halt):await e.refresh_version(dict(read_complete_ms=14))
        e.context['identity']=('unknown',)+old[1:6]+(4,)
        with self.assertRaises(Halt):await e.refresh_version({})
        self.assertEqual(self.calls.count('superplc_status'),2)
    async def test_changed_target(self):
        await self.prime()
        self.ident='changed'
        with self.assertRaises(Halt):await self.dispatch()
        self.assertNotIn('freefall_tia_inspect',self.calls)
        self.assertIsNone(self.runner.client)
    async def test_stale(self):
        await self.prime()
        self.runner.next['at']-=56000
        self.assertEqual((await self.dispatch())['context_mode'],'verified_read')
        self.assertEqual(self.calls.count('superplc_status'),1)
        self.assertIsNone(self.runner.next)
    async def test_followup_is_one_shot(self):
        r=self.runner
        self.r.running=True
        r.prepare(after_navigation=True)
        await r.task
        old=r.next
        self.assertIsNotNone(r.followup_timer)
        r.followup_timer.cancel()
        old['at']-=44000
        r._followup(old,r.generation)
        await r.task
        self.assertIsNone(r.followup_timer)
        self.assertIsNot(old,r.next)
        self.assertEqual(self.calls.count('superplc_status'),2)
        self.assertFalse(list(self.r.root.glob('scope-*.json')))
        self.assertEqual(self.calls.count('superplc_online_status'),0)
        self.assertEqual((await self.dispatch())['context_mode'],'verified_read')
    async def test_followup_cannot_cross_target(self):
        await self.prime()
        self.r.running=True
        self.runner.next['at']-=44000
        self.ident='changed'
        self.runner._followup(self.runner.next,self.runner.generation)
        await self.runner.task
        self.assertIsNotNone(self.runner.error)
        self.assertEqual(self.calls.count('superplc_status'),1)
        self.assertIsNone(self.runner.next)
    async def test_followup_skips_active_job_and_drops_on_park(self):
        r=self.runner
        self.r.running=True
        r.prepare(after_navigation=True)
        await r.task
        handle=r.followup_timer
        await r.park()
        self.assertTrue(handle.cancelled())
        await self.prime()
        r.next['at']-=44000
        self.r.job=object()
        r._followup(r.next,r.generation)
        self.assertTrue(r.task.done())
        self.assertEqual(self.calls.count('superplc_status'),2)
    async def test_position_same_program_without_second_open(self):
        await self.prime()
        orig=self.runner.raw
        moves=[]
        async def desktop(server,tool,args,timeout=65):
            if tool=='freefall_lab_route':
                self.assertTrue(args['locatable'])
                return {'structuredContent':dict(route='freefall')}
            if tool=='freefall_tia_inspect':
                result=await orig(server,tool,args,timeout)
                result['structuredContent'].update(active=['Group','Example'],block_paths=[['Group','Example [FC17]']])
                return result
            if tool=='freefall_tia_navigate':
                step,=args['steps']
                moves.append(step['op'])
                result=dict(step,editor=['Group','Example'],block=step['target'],line=114,verified_by='active_scl_line_visible')
                return {'structuredContent':dict(pid=os.getpid(),plc='PLC_TEST',verified=True,status='completed',
                                                steps=[result],input_attempted=True)}
            return await orig(server,tool,args,timeout)
        self.runner.raw=desktop
        rec=dict(received=ms())
        spec=dict(self.spec('Example'),position='end')
        answer=await EditorRun(self.r,spec,rec,lambda *_:None).run()
        self.assertIn('第 114 行',answer)
        self.assertEqual(moves,['viewport'])
        self.assertIn('position_ms',rec)
        self.assertEqual(rec['position_verified'],'end')
        self.assertEqual(rec['verified_block'],'Example [FC17]')
        self.assertFalse(self.r.issue.exists())
    async def test_expires_during_read(self):
        await self.prime()
        original=self.runner.raw
        async def slow_read(server,tool,args,timeout=65):
            data=await original(server,tool,args,timeout)
            if tool=='freefall_tia_inspect' and self.runner.next:
                self.runner.next['at']-=56000
                data['structuredContent']['active_table']=['PreviouslyActive']
            return data
        self.runner.raw=slow_read
        rec=await self.dispatch()
        self.assertEqual(rec['context_mode'],'fresh')
        self.assertEqual(self.calls.count('superplc_status'),2)
        self.assertEqual(self.calls.count('freefall_tia_inspect'),2)
        self.assertEqual(len(rec['navigation']),2)
        self.assertNotIn('freefall_tia_navigate',self.calls)
    async def test_invalid_tools(self):
        for obj in [dict(tool='shell',arguments={}),dict(tool='fieldlink_show',arguments=dict(station='OP10',target='OtherTable',steps=[])),
                    dict(tool='fieldlink_observe',arguments=dict(station=False)),dict(tool='fieldlink_develop',arguments=dict(command='x'))]:
            with self.assertRaises(Halt):field_agent.checked(obj)
        for target in ['..','/etc','Example [FB17]','OtherTable; run','..\\Example']:
            with self.assertRaises(Halt):self.spec(target)
    async def test_lean_only_when_broker_supports_it(self):
        self.assertEqual(sk.status_args({}),{})
        self.assertEqual(sk.status_args({'status_options':{'include_tree_preview':'true'}}),{})
        previous=self.runner.raw
        async def raw(server,tool,args,timeout=65):
            value=await previous(server,tool,args,timeout)
            if tool=='superplc_service_health':
                value['structuredContent']['status_options']={'include_tree_preview':True}
            if tool=='superplc_status':
                self.assertEqual(args,{'include_tree_preview':False})
                value['structuredContent']['data']['tree_preview_included']=False
            return value
        self.runner.raw=raw
        await self.prime()
        self.assertTrue((await self.dispatch())['preflight_lean'])
    def test_block_tool_needs_existing_approval(self):
        with patch.object(Path,'read_text',return_value='[mcp_servers.superplc.tools.superplc_read_block]\napproval_mode="prompt"'):
            self.assertFalse(sk.can_read_blocks())
    async def batch_case(self,*,changed=False,short=False):
        folder=self.r.root/'Vci/PLC_TEST/程序块/Group'
        (folder/'Other.scl').write_text('FUNCTION "Other" : Void\n','utf8')
        r=self.session()
        f=r.field
        await f.refresh()
        rec=dict(received=ms(),field_service=f.sid,catalog_version=f.catalog_version,source='qq')
        f.begin_message(rec,True)
        f.receipt.set()
        with patch.object(sk,'can_read_blocks',return_value=True):
            f.executor.prepare()
            await f.executor.task
        original=f.executor.raw
        async def read(server,tool,args,timeout=65):
            if tool!='superplc_read_block':return await original(server,tool,args,timeout)
            self.calls.append(tool)
            names=args['target_blocks']
            self.assertEqual(names,['Example','Other'])
            raw='\n\n// ----- NEXT BLOCK -----\n\n'.join('// SuperPLC block export: '+n+'\n// kind: SCL_SOURCE\n// meta\nBEGIN\nprivate_fixture\nEND_FUNCTION' for n in names)
            art=dict(kind='block_read',meta=dict(target=names),preview=raw,length=len(raw)+int(short))
            if changed:self.ident='other'
            return dict(structuredContent=dict(ok=True,data=dict(artifact=art,target=names)))
        f.executor.raw=read
        data=await f.read_programs(dict(station='OP10',targets='Example,Other'),rec,'OP10 对比两个块')
        self.assertEqual(len(data['blocks']),2)
        self.assertEqual(self.calls.count('superplc_status'),1)
        self.assertEqual(self.calls.count('superplc_read_block'),1)
        self.assertNotIn('freefall_tia_navigate',self.calls)
        self.assertNotIn('private_fixture',str(rec)+str(f.handoff()))
        self.assertFalse(list(self.r.root.glob('scope-*.json')))
        answer,outcome=await f.fulfill('qq','fieldlink_conclusion',dict(answer='结果'),rec,lambda *_:None,'分析')
        self.assertEqual(outcome,'complete')
        self.assertIn('结果',answer)
        self.assertTrue(rec['context_reused'])
        self.assertEqual(relay.metrics.compact(rec)['batch_calls'],1)
    async def test_batch(self):await self.batch_case()
    async def test_batch_rejects_truncation(self):
        with self.assertRaisesRegex(Halt,'不完整'):await self.batch_case(short=True)
    async def test_batch_rejects_target_change(self):
        with self.assertRaisesRegex(Halt,'已变化'):await self.batch_case(changed=True)
    async def test_pick_failure_no_replay(self):
        with patch.object(relay,'HOME',self.r.root):
            r=relay.Relay(self.r.root,lambda *_:None)
            r.last_id='12345678';r.healthy=lambda:True;r.authorized=True;r.until=self.r.until
            r.ready=AsyncMock();r.reply=AsyncMock(return_value='ack')
            r.field.agent.invoke=AsyncMock(side_effect=TimeoutError())
            with patch.object(EditorRun,'run',AsyncMock()) as editor:
                await r.one(NS(attachments=[]),'OP10呃打开装置调用的程序',ms())
                editor.assert_not_called()
            r.ready.assert_not_called()
            self.assertEqual(r.reply.await_count,2)
            self.assertEqual(r.last_metrics['state'],'stopped')
            self.assertEqual(r.last_metrics['dispatch_path'],'field')
            r.field.agent.invoke.assert_awaited_once()
            self.assertFalse(r.issue.exists())

    async def project_view(self,initial,after=None):
        await self.prime()
        original=self.runner.raw
        self.plans=[]
        root=self.r.root
        cfg,=self.runner.configs
        spec=self.spec('@project')
        self.assertTrue(spec['existing_only'])
        async def desktop(server,tool,args,timeout=65):
            if tool=='freefall_lab_route' and args['locatable']:
                self.assertFalse(args['dedicated'])
                return {'structuredContent':dict(route='freefall')}
            if tool=='freefall_tia_inspect':
                res=await original(server,tool,args,timeout)
                res['structuredContent'].update(after if self.plans else initial)
                return res
            if tool=='freefall_tia_navigate':
                self.assertTrue(args['foreground'])
                self.plans.append(args['steps'])
                self.assertEqual(self.plans,[[dict(op='project')]])
                return {'structuredContent':dict(pid=os.getpid(),plc='PLC_TEST',verified=True,status='completed',
                                                steps=[dict(op='project',view='project')],input_attempted=True)}
            return await original(server,tool,args,timeout)
        self.runner.raw=desktop
        self.rec=dict(received=ms())
        return await EditorRun(self.r,spec,self.rec,lambda *_:None).run()
    async def test_workspace_already_front(self):
        answer=await self.project_view(dict(view='project',foreground=True))
        self.assertFalse(self.plans)
        self.assertIn('前台',answer)
        self.assertEqual(self.rec['context_mode'],'verified_read')
        self.assertEqual(self.rec['navigation'][-1]['verified_by'],'project_foreground')
    async def test_workspace_background(self):
        await self.project_view(dict(view='project',foreground=False),dict(view='project',foreground=True))
        self.assertEqual(self.rec['route'],'freefall')
        self.assertEqual(self.rec['kind'],'offline_project')
        self.assertEqual(self.calls.count('freefall_tia_inspect'),2)
        self.assertFalse(self.r.issue.exists())
    async def test_workspace_minimized(self):
        await self.project_view(dict(view='minimized',foreground=False,minimized=True),dict(view='project',foreground=True))
        self.assertEqual(len(self.plans),1)
    async def test_workspace_portal(self):
        await self.project_view(dict(view='portal',foreground=True),dict(view='project',foreground=True))
        self.assertEqual(len(self.plans),1)
    async def test_workspace_lost_foreground(self):
        with self.assertRaises(Halt):
            await self.project_view(dict(view='portal',foreground=True),dict(view='project',foreground=False))
        self.assertEqual(len(self.plans),1)
        self.assertTrue(self.r.issue.exists())
        self.assertTrue(self.rec['pending_input'])
    def session(self):
        patcher=patch.object(relay,'HOME',self.r.root)
        patcher.start();self.addCleanup(patcher.stop)
        r=relay.Relay(self.r.root,lambda *_:None)
        r.last_id='12345678';r.healthy=lambda:True;r.authorized=True;r.until=self.r.until
        r.grant_at=ms();r.running=True
        r.ready=AsyncMock();r.reply=AsyncMock(return_value='ack')
        r.field.agent.invoke=AsyncMock(return_value=('fieldlink_show',dict(station='OP10',target='OtherTable')))
        r.endpoint.start()
        self.addAsyncCleanup(r.field.close)
        self.addAsyncCleanup(r.endpoint.close)
        return r
    def clarify(self,r,**changes):
        rec=dict(id='ab650e34',delivery='acknowledged',state='clarify',field_service=r.field.sid)
        rec.update(changes)
        r.field.save_question(rec,'把 OP10 的目标调到前台','需要哪一项？')
    async def test_continue_goal(self):
        r=self.session()
        self.clarify(r)
        f=r.field;rec={}
        f.begin_message(rec,True)
        self.assertNotIn('unresolved_question',f.scene())
        self.assertIn('调到前台',(await f.prompt('OtherTable',True)))
        f.resolve(rec,'ab650e34')
        self.assertEqual(rec['reply_to'],'ab650e34')
        self.assertIn('需要哪一项',f.handoff()['unresolved_question']['question'])
        self.clarify(r,id='48d78abc')
        f.begin_message({},True)
        self.assertIn('调到前台',f.followup['request'])
        f.resolve({},'-')
        self.assertNotIn('unresolved_question',f.handoff())
        self.assertIsNone(f.pending)
    async def test_expire_clear_and_changed_lease(self):
        r=self.session()
        f=r.field
        for key in ('at','grant','revision','service','special'):
            self.clarify(r)
            f.pending[key]=0 if key!='revision' else -1
            f.begin_message({},key!='special')
            self.assertIsNone(f.followup)
            with self.assertRaises(Halt):f.resolve({},'ab650e34')
        self.clarify(r,delivery='unknown')
        self.assertIsNone(f.pending)
        self.clarify(r,state='stopped')
        self.assertIsNone(f.pending)
    async def test_only_matched_continuation(self):
        r=self.session()
        self.clarify(r)
        r.field.begin_message({},True)
        with self.assertRaises(Halt):r.field.resolve({},'12345678')
        self.assertNotIn('unresolved_question',r.field.scene())
        rec=dict(received=ms())
        with self.assertRaises(Halt):
            await r.field.execute('qq',r.field.sid,'fieldlink_show',dict(station='OP10',target='OtherTable'),rec,lambda *_:None,'OP20')
        self.assertFalse(self.calls)
    async def test_parameter_read_not_view(self):
        r=self.session()
        self.clarify(r)
        async def choose(text,field,record):
            field.resolve(record,'ab650e34')
            return 'fieldlink_develop',dict(goal='将工程属性调到前台',visible='属性',image='-')
        r.field.agent.invoke=choose
        async def work(text):
            self.assertEqual(text,'属性')
            ctx=r.native.field_context
            self.assertIn('调到前台',ctx['unresolved_question']['request'])
            self.assertEqual(ctx['expected_result']['visible'],'属性')
            return '只读参数如下'
        r.native=NS(work=work,limited=False,calls=[('superplc_hw_read_device','completed')],images=())
        r.remember=lambda:None
        await r.one(NS(attachments=[]),'属性',ms())
        self.assertEqual(r.last_metrics['state'],'unverified')
        self.assertEqual(r.last_metrics['reply_to'],'ab650e34')
        self.assertFalse(r.last_metrics['view_verified'])
        self.assertNotIn('只读参数',r.last)
        self.assertIsNone(r.native.field_context)
        self.assertIsNone(r.field.followup)
        self.assertFalse(r.issue.exists())
    async def test_match_foreground(self):
        from native import verified_view
        binding=dict(pid=25,plc='test')
        view=dict(status='completed',verified=True,pid=25,plc='test',foreground=True,
                  active_table=['MyTable'],view='project',input_attempted=False)
        item=dict(server='freefall',tool='freefall_tia_inspect',result=dict(structuredContent=view))
        self.assertTrue(verified_view(item,'MyTable',binding))
        self.assertFalse(verified_view(item,'OtherTable',binding))
        self.assertFalse(verified_view(item,'MyTable',dict(binding,pid=24)))
        view.update(foreground=False)
        self.assertFalse(verified_view(item,'MyTable',binding))
    async def test_v3_qq_lookup_then_codex_inspect(self):
        # Real FieldLink IPC in a temporary directory, deterministic broker/QQ fixtures.
        import uuid,time
        r=self.session()
        original=sk.Native.request
        jobs={}
        async def request(n,method,payload,timeout):
            tool=payload['tool'];args=payload['arguments']
            if tool not in ('superplc_submit','superplc_job'):
                x=await original(n,method,payload,timeout)
                d=x['structuredContent']
                if tool=='superplc_status':d['mcp_health']['service']['generation']=3
                if tool=='superplc_service_health':
                    d.update(server_version='3.0.0',status_options=dict(include_tree_preview=True))
                    d['service']['generation']=3
                return x
            self.calls.append(tool)
            action=tool[9:]
            packet=dict(ok=True,action=action)
            if action=='submit':
                event='evt_'+uuid.uuid4().hex
                jobs[event]=args['arguments']['steps']
                packet.update(status='accepted',event_id=event,tool='superplc_batch')
            else:
                event=args['event_id']
                target=dict(pid=os.getpid(),project=str(r.root/'example.ap20'),plc='PLC_TEST')
                groups=[]
                for st in jobs.pop(event):
                    name=st['tool'][9:]
                    data=dict(target=target,generation=3)
                    if name=='online_status':data.update(result=dict(online_state='Offline',plc_name='PLC_TEST'))
                    else:
                        row=dict(kind='block',type='FC',number=17,name='Example',observed_at=time.time())
                        data.update(total=1,items=[row])
                        if name=='inspect':
                            text='// SuperPLC block export: Example\n// kind: SCL_SOURCE\n// meta\n// number: 17\n// type: FC\nBEGIN\nprivate_fixture'
                            row.update(source=text,truncated=False,length=len(text),offset=0)
                    groups.append(dict(tool=st['tool'],result=dict(ok=True,action=name,data=data)))
                batch=dict(ok=True,action='batch',data=dict(items=groups,target=target,generation=3))
                packet.update(data=dict(state='succeeded',event_id=event,tool='superplc_batch',lane='tia',result=batch))
            return dict(structuredContent=packet)
        with patch.object(sk.Native,'request',request),patch.object(sk,'can_read_blocks',return_value=True),patch.object(sk.plc_link,'enabled',return_value=True):
            r.skydive.prepare()
            await r.skydive.task
            self.assertEqual(r.skydive.plc.count,1)
            await r.field.prompt('查询 Example 的块号',True)
            meta=dict(field_service=r.field.sid,project=r.root.name,grant_at=r.grant_at,authorized=True)
            async def call(name,**kw):return await field_ipc.call(meta,name,kw,home=r.root,deadline=4)
            r.field.agent.invoke.return_value=('fieldlink_lookup',dict(station='OP10',kind='block',query='Example'))
            await r.one(NS(attachments=[]),'查询 Example 的块号',ms())
            m=r.last_metrics
            self.assertEqual(m['state'],'complete')
            self.assertEqual(m['plc_state'],'succeeded')
            self.assertIn('FC17',r.last)
            self.assertEqual(m['plc_matches'],1)
            self.assertEqual(r.reply.await_count,2)
            result=await call('fieldlink_blocks',station='OP10',targets='Example')
            self.assertIn('private_fixture',result['blocks'][0]['content'])
            self.assertEqual(result['metrics']['executor_id'],m['executor_id'])
            self.assertEqual(result['metrics']['context_before'],m['context_revision'])
            self.assertEqual(result['metrics']['plc_steps'],2)
            self.assertEqual(result['metrics']['batch_calls'],1)
            self.assertEqual(result['scene']['last_lookup']['source'],'qq')
            self.assertTrue(result['metrics']['context_reused'])
            result=await call('fieldlink_blocks',station='OP10',targets='FC17')
            self.assertEqual(result['metrics']['batch_calls'],2)
            self.assertEqual(result['metrics']['executor_id'],m['executor_id'])
            self.assertEqual(result['blocks'][0]['code'],'FC17')
            self.assertNotIn('private_fixture',str(result['scene']))
            for path in r.root.glob('task-*.json'):
                self.assertNotIn('private_fixture',path.read_text('utf8'))
            self.assertEqual(self.calls.count('superplc_status'),1)
            self.assertEqual(self.calls.count('superplc_submit'),5)
            self.assertEqual(self.calls.count('superplc_job'),5)
            self.assertFalse(jobs)
            self.assertEqual(self.proc_count,1)
            self.assertEqual(r.reply.await_count,2)
    async def test_idle_is_published_before_ipc_reply(self):
        r=self.session()
        r.since=ms()
        r.skydive.prepare()
        await r.skydive.task
        meta=dict(field_service=r.field.sid,project=r.root.name,grant_at=r.grant_at,authorized=True)
        with patch.object(relay,'state') as publish:
            for _ in range(2):
                publish.reset_mock()
                result=await field_ipc.call(meta,'fieldlink_observe',dict(station='OP10'),home=r.root,deadline=4)
                self.assertTrue(publish.called)
                self.assertEqual(publish.call_args.args,('service','listening'))
                current=publish.call_args.kwargs
                self.assertEqual(current['last'],result['task_id'])
                self.assertFalse(current['busy'])
                self.assertEqual(current['active_ms'],0)
                self.assertEqual(current['field_service'],r.field.sid)
                self.assertFalse(r.paused)
    async def test_shared_qq_and_codex(self):
        r=self.session()
        r.skydive.prepare()
        await r.skydive.task
        meta=dict(field_service=r.field.sid,project=r.root.name,grant_at=r.grant_at,authorized=True)
        async def call(name,**kw):return await field_ipc.call(meta,name,kw,home=r.root,deadline=4)
        from qq_original import original
        import json
        raw='  操作原话 \r\n'
        await r.one(NS(attachments=[],content=raw),raw.strip(),ms())
        path,=r.root.glob('task-*-12345678.json')
        record=json.loads(path.read_text('utf-8-sig'))
        self.assertEqual(original(record)['text'],raw)
        self.assertNotIn(raw.strip(),json.dumps(record,ensure_ascii=False))
        self.assertTrue(r.last_metrics['has_qq_text'])
        self.assertNotIn('qq_original',r.last_metrics)
        self.assertEqual(r.last_metrics['state'],'complete')
        self.assertEqual(r.reply.await_count,2)
        r.ready.assert_not_called()
        snap=await call('context')
        self.assertEqual(snap['last_verified']['source'],'qq')
        self.assertEqual(snap['last_verified']['active'],['OtherTable'])
        self.assertEqual(snap['executor_id'],r.last_metrics['executor_id'])
        result=await call('fieldlink_observe',station='OP10')
        self.assertEqual(result['metrics']['context_before'],snap['context_revision'])
        self.assertEqual(result['metrics']['executor_id'],snap['executor_id'])
        self.assertEqual(result['metrics']['executor_job'],2)
        self.assertEqual(result['scene']['last_verified']['source'],'codex')
        self.assertEqual(self.proc_count,1)
        self.assertEqual(r.reply.await_count,2)
        self.assertEqual(self.calls.count('superplc_status'),1)
        self.assertNotIn('freefall_tia_navigate',self.calls)
        self.assertIn('codex',await r.field.prompt('再看这个',False))
        self.assertEqual((await call('search',station='OP10',query='Example'))['objects'],['Group/Example'])
    async def test_knowledge_index_and_incremental_refresh(self):
        r=self.session()
        p=r.root/'Vci/PLC_TEST/程序块/Group'
        f=p/'Recipe.scl'
        f.write_bytes('FUNCTION "Recipe" : Void\nBEGIN\n// 主轴机械防护\n"Example"(); // "Unused"();\nEND_FUNCTION'.encode('gb18030'))
        await r.field.refresh()
        info=r.field.info('OP10','Example')
        self.assertEqual(info['relations']['callers'],['Group/Recipe'])
        self.assertEqual(r.field.search('OP10','主轴防护')[0],'Group/Recipe')
        self.assertEqual(r.field.report('OP10','Recipe','calls','names'),'Example')
        original=r.field.index['OP10']
        r.field.built=0
        with patch('field_service.header_text',side_effect=AssertionError('unnecessary parse')):
            await r.field.refresh()
        self.assertTrue(all(x is y for x,y in zip(original,r.field.index['OP10']) if x.source))
        f.write_text('FUNCTION "Recipe" : Void\nBEGIN\n// 移动升降台\nEND_FUNCTION','utf8')
        with self.assertRaises(Halt):r.field.info('OP10','Recipe')
        r.field.built=0;await r.field.refresh()
        self.assertGreater(r.field.catalog_version,info['catalog_version'])
        self.assertNotIn('callers',r.field.info('OP10','Example')['relations'])
        self.assertFalse(r.field.search('OP10','主轴防护'))
        self.assertEqual(r.field.search('OP10','移动升降台'),['Group/Recipe'])
    async def test_object_data_never_becomes_a_tool(self):
        r=self.session()
        p=r.root/'Vci/PLC_TEST/程序块/Group/Start.scl'
        p.write_text('FUNCTION "Start" : Void\nBEGIN\n// 测试功能  DO_NOT_FORWARD_ME\n// "Example"();\nEND_FUNCTION','utf8')
        snapshot=await r.field.prompt('测试功能',True)
        self.assertNotIn('DO_NOT_FORWARD_ME',snapshot)
        self.assertIn('Group/Start',snapshot)
        self.assertFalse(r.field.info('OP10','Start')['relations'])
        with self.assertRaises(Halt):r.field.info('OP10','测试功能')
        self.assertFalse(self.calls)
    async def test_park_preserves_process_and_revokes_scope(self):
        await self.prime()
        old=self.runner.sid
        await self.runner.park()
        self.assertIsNone(self.runner.next)
        self.assertIsNone(self.runner.client.proof.binding)
        result=await self.dispatch()
        self.assertEqual(old,result['executor_id'])
        self.assertEqual(result['context_mode'],'verified_read')
        self.assertEqual(self.calls.count('superplc_status'),1)
    async def test_result_receipt_includes_delivery(self):
        r=self.session()
        rec=dict(received=5000,first_call_ms=700,timing_requested=True,opened_ms=2150,verified_ms=2450)
        with patch.object(relay,'ms',side_effect=[7500,8250,9060]):
            await r.result_reply('evt','main',2,rec)
        self.assertEqual(rec['result_ms'],2500)
        self.assertEqual(rec['result_ack_ms'],3250)
        self.assertEqual(rec['timing_ack_ms'],4060)
        self.assertIn('目标程序激活  2.15 秒',relay.metrics.receipt(rec))
        self.assertEqual(rec['timing_delivery'],'acknowledged')
        self.assertEqual(r.reply.await_count,2)
        body=r.reply.await_args_list[1].args
        self.assertEqual(body[2],3)
        self.assertIn('3.25 秒',body[1])
        self.assertIn('0.75 秒',body[1])
    async def test_receipt_loss_does_not_replay(self):
        r=self.session()
        rec=dict(received=ms(),timing_requested=True)
        r.reply.side_effect=['ok',TimeoutError()]
        await r.result_reply('evt','done',3,rec)
        self.assertEqual(rec['delivery'],'acknowledged')
        self.assertEqual(rec['timing_delivery'],'unknown')
        self.assertEqual([x.args[2] for x in r.reply.await_args_list],[3,4])
        r.reply.reset_mock()
        r.reply.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):
            await r.result_reply('evt','failed',2,dict(received=ms(),timing_requested=True))
        self.assertEqual(r.reply.await_count,1)
    async def test_report_through_full_service(self):
        r=self.session()
        await r.field.refresh()
        rec=dict(id='1234abcd',source='qq',field_service=r.field.sid,received=ms(),catalog_version=r.field.catalog_version)
        r.field.begin_message(rec,True)
        arg=dict(station='OP10',target='Example',relation='location',style='paths')
        answer,state=await r.field.fulfill('qq','fieldlink_report',arg,rec,lambda *_:None,'查位置')
        self.assertEqual((state,answer),('complete','Group/Example'))
        self.assertEqual(rec['kind'],'offline_index')
        self.assertFalse(self.calls)
    async def test_index_miss_provides_evidence_without_acting(self):
        r=self.session()
        await r.field.refresh()
        rec=dict(id='fedcba43',source='qq',field_service=r.field.sid,received=ms(),catalog_version=r.field.catalog_version)
        r.field.begin_message(rec,True)
        args=dict(station='OP10',target='Exam')
        lookup=await r.field.read('fieldlink_object',args,rec)
        self.assertEqual(lookup['status'],'index_miss')
        self.assertIn('Group/Example',lookup['paths'])
        self.assertIsNone(r.field.alternatives(dict(args,target='Example'),rec,''))
        rec['catalog_version']+=1
        with self.assertRaises(Halt):r.field.alternatives(args,rec,'')
        self.assertFalse(self.calls)
    async def test_mid_turn_evidence(self):
        r=self.session()
        await r.field.refresh()
        rec=dict(id='fedcba43',source='qq',field_service=r.field.sid,received=ms(),catalog_version=r.field.catalog_version)
        r.field.begin_message(rec,True)
        lookup=await r.field.read('fieldlink_object',dict(station='OP10',target='Example'),rec)
        self.assertEqual(lookup['path'],'Group/Example')
        self.assertFalse(self.calls)
        r.field.receipt.set()
        result=await r.field.read('fieldlink_survey',dict(station='OP10'),rec)
        self.assertEqual(result['verified']['active'],['OtherTable'])
        with self.assertRaises(Halt):await r.field.read('fieldlink_survey',dict(station='OP10'),rec)
        self.assertEqual(self.calls.count('freefall_tia_inspect'),1)
        self.assertEqual(len(r.field.handoff()['current_evidence']),2)
        self.assertNotIn('current_evidence',r.field.scene())
        self.assertNotIn('freefall_tia_navigate',self.calls)
    async def test_shared_local_request_is_scoped(self):
        r=self.session()
        self.clarify(r)
        await r.field.refresh()
        meta=dict(field_service=r.field.sid,project=r.root.name,grant_at=r.grant_at,authorized=True)
        snap=await field_ipc.call(meta,'object',dict(station='OP10',target='Example'),home=r.root,deadline=4)
        self.assertEqual(snap['path'],'Group/Example')
        result=await field_ipc.call(meta,'fieldlink_request',dict(text='显示 OtherTable'),home=r.root,deadline=4)
        self.assertEqual(result['metrics']['source'],'codex')
        self.assertEqual(r.field.pending['id'],'ab650e34')
        self.assertEqual(result['scene']['last_lookup']['path'],'OtherTable')
        r.reply.assert_not_called()
        r.field.agent.invoke=AsyncMock(return_value=('fieldlink_develop',{}))
        with self.assertRaises(ValueError):
            await field_ipc.call(meta,'fieldlink_request',dict(text='外部请求'),home=r.root,deadline=4)
        r.ready.assert_not_called()
    async def test_busy_and_stale(self):
        r=self.session()
        meta=dict(field_service=r.field.sid,project=r.root.name,grant_at=r.grant_at,authorized=True)
        async def call():return await field_ipc.call(meta,'fieldlink_show',dict(station='OP10',target='OtherTable'),home=r.root,deadline=3)
        r.job=asyncio.current_task()
        with self.assertRaises(ValueError):await call()
        r.job=None
        meta['grant_at']-=1
        with self.assertRaises(ValueError):await call()
        self.assertFalse(self.calls)
    async def test_cross_station(self):
        r=self.session()
        await r.one(NS(attachments=[]),'打开OP20',ms())
        self.assertEqual(r.last_metrics['state'],'stopped')
        r.ready.assert_not_called()
        self.assertFalse(self.calls)
    async def test_invalidation(self):
        await self.prime()
        self.runner.invalidate()
        self.assertFalse((await self.dispatch())['context_reused'])
        self.r.revision+=1
        await self.dispatch()
        self.assertEqual(self.proc_count,2)
    async def test_exclusive(self):
        await self.prime()
        await self.runner.acquire({})
        with self.assertRaises(Halt):await self.runner.acquire({})
        await self.runner.release(False)
        self.assertFalse(self.runner.busy)
    async def test_expired(self):
        await self.prime()
        self.ok=False
        with self.assertRaises(Halt):await self.dispatch()
        self.assertEqual(self.closed,1)
        self.assertNotIn('freefall_tia_inspect',self.calls)
    async def test_catalog(self):
        f=self.spec
        self.assertEqual(f('FC17')['view'].plan(dict(cpu_label='PLC_TEST',folder='PLC 变量'))[-1],dict(op='open',target='Example [FC17]'))
        for text in ('不要打开OP10的FC17','OP10打开FC17并下载','OP10打开FC17打开OtherTable','OP20打开FC17','OP10打开OtherTable？','打开OP10的FC18'):
            with self.assertRaises(Halt):f(text)
        other=self.r.root/'Vci/PLC_TEST/程序块/Group/Another.scl'
        other.write_text('FUNCTION "Another" : Void\n// NUMBER 17\n','utf8')
        with self.assertRaises(Halt):f('FC17')

    async def test_name_and_online_number(self):
        group=self.r.root/'Vci/PLC_TEST/程序块/Group'
        for name in ('OP10_ST3Alarm','OP20_ST3Alarm','OP10_ST4Alarm'):
            (group/(name+'.scl')).write_text('FUNCTION "'+name+'" : Void\n// NUMBER 167\n','utf8')
        f=self.spec
        v=f('OP10_ST3Alarm')['view']
        self.assertEqual(v.title,'OP10_ST3Alarm')
        state=dict(block_paths=[['Group','OP10_ST3Alarm [FC8]']],view='project',
                   active=['Group','OP10_ST3Alarm'],input_attempted=False,foreground=True)
        self.assertFalse(v.resolve(state).matches(dict(state,foreground=False)))
        self.assertFalse(v.resolve(state).matches(dict(state,minimized=True)))
        self.assertTrue(v.resolve(state).matches(state))
        self.assertEqual(v.resolve(state).target,'OP10_ST3Alarm [FC8]')
        with self.assertRaises(Halt):f('OP10_ST3Alarm然后下载')
        with self.assertRaises(Halt):f('OP20_ST3Alarm')
        with self.assertRaises(Halt):f('OP10_ST3Alarm [FC167]')['view'].resolve(state)
        with self.assertRaises(Halt):v.resolve(dict(block_paths=[['Other','OP10_ST3Alarm [FC8]']]))
        with self.assertRaises(Halt):v.resolve(dict(block_paths=state['block_paths']*2))

    async def test_sequence_without_export_number(self):
        base=self.r.root/'Vci/PLC_TEST/程序块'
        for folder,stem in (('80_Initialize','ST2_InitSeq'),('110_Auto','ST2_Seq'),
                            ('80_Initialize','ST2_InitSeq_DB'),('80_Initialize','OP20_ST2_InitSeq'),
                            ('80_Initialize','ST20_InitSeq'),('90_Other','ST2_Seq')):
            path=base/folder/(stem+'.scl')
            path.parent.mkdir(exist_ok=True)
            path.write_text('FUNCTION "'+stem+'" : Void\nBEGIN\nEND_FUNCTION','utf8')
        spec=self.spec('ST2_InitSeq')
        view=spec['view']
        self.assertEqual(view.title,'ST2_InitSeq')
        self.assertTrue(all(t['op']!='open' for t in view.branch(spec)))
        with self.assertRaises(Halt):view.plan(spec)
        invalid=dict(block_paths=[['80_Initialize','ST2_InitSeq [FB222]']])
        with self.assertRaises(Halt):view.resolve(invalid)
        result=view.resolve(dict(block_paths=[['80_Initialize','ST2_InitSeq [FC222]']]))
        self.assertEqual(result.plan(spec)[-1],dict(op='open',target='ST2_InitSeq [FC222]'))
        auto=self.spec('110_Auto/ST2_Seq')['view']
        self.assertEqual(auto.folders,('110_Auto',))
        with self.assertRaises(Halt):self.spec('ST2_Seq')

    async def test_closed_folder_requires_fresh_number(self):
        folder=self.r.root/'Vci/PLC_TEST/程序块/Group'
        (folder/'ST2_InitSeq.scl').write_text('FUNCTION "ST2_InitSeq" : Void\n','utf8')
        await self.prime()
        original=self.runner.raw
        plans=[]
        async def desktop(server,tool,args,timeout=65):
            if tool=='freefall_lab_route':
                self.assertTrue(args['locatable'])
                return {'structuredContent':dict(route='freefall')}
            if tool=='freefall_tia_inspect':
                res=await original(server,tool,args,timeout)
                res['structuredContent'].update(block_paths=[['Group','ST2_InitSeq [FC222]']] if plans else [],
                    active=['Group','ST2_InitSeq'] if len(plans)==2 else ['Group','Example'])
                return res
            if tool=='freefall_tia_navigate':
                steps=args['steps']
                plans.append(steps)
                return {'structuredContent':dict(pid=os.getpid(),plc='PLC_TEST',verified=True,status='completed',
                                                steps=steps,input_attempted=True)}
            return await original(server,tool,args,timeout)
        self.runner.raw=desktop
        rec=dict(received=ms())
        spec=self.spec('ST2_InitSeq')
        answer=await EditorRun(self.r,spec,rec,lambda *_:None).run()
        self.assertIn('ST2_InitSeq [FC222]',answer)
        self.assertEqual(plans,[spec['view'].branch(spec),[dict(op='open',target='ST2_InitSeq [FC222]')]])
        self.assertEqual(self.calls.count('freefall_tia_inspect'),3)
        self.assertEqual(rec['context_mode'],'prepared')
        self.assertTrue(all(x['verified'] for x in rec['navigation']))
        self.assertFalse(self.r.issue.exists())

class ReadProfile(unittest.TestCase):
    def test_only_fixed_readonly_host_uses_lean_editor(self):
        from native import config
        with patch.object(Path,'read_text',return_value='[mcp_servers.freefall]\nenabled=true'):
            def profile(**kw):
                return config('f'*32,**kw)['mcp_servers']['freefall']['args']
            base=profile(limited=True)
            fixed=profile(limited=True,editor_only=True)
            self.assertNotIn('fieldlink_editor_only=1',base)
            self.assertNotIn('fieldlink_editor_only=1',profile(monitor=True,editor_only=True))
            pos=fixed.index('fieldlink_editor_only=1')
            self.assertEqual(fixed[pos-1],'-X')
            self.assertEqual(Path(fixed[pos+1]).name,'r6_host.py')
            self.assertEqual(fixed[:pos-1]+fixed[pos+1:],base)

if __name__=='__main__':unittest.main()
