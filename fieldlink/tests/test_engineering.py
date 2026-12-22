import sys,os,tempfile,unittest,asyncio,json
from pathlib import Path
from unittest.mock import patch,AsyncMock
from types import SimpleNamespace as NS
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import field_change as fc,metrics,field_agent as agent
from editor_catalog import View
from native import Halt
from common import ms

class Transaction(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root=self.root=Path(d.name).resolve()
        self.ap=root/'P.ap20';self.ap.touch()
        self.ws=root/'Vci'
        file=self.path=self.ws/'PLC/程序块/Test.scl'
        file.parent.mkdir(parents=True)
        self.original=b'FUNCTION "Test" : Void\r\n   // before\r\nEND_FUNCTION\r\n'
        file.write_bytes(self.original)
        (root/'project').mkdir()
        (root/'project/vci.yaml').write_text(f'workspace_name: MyWS\nworkspace_dir: Vci\nlocal_path: {self.ws}\nplc_name: PLC\n','utf8')
        self.text='将 OP80 Test 仅改一行注释，把“// before”改为“// after”，同步博途，编译保存，无需确认，不下载'
        self.live=True
        self.gate=NS(event=NS(content=self.text,attachments=[]),sequence=2,live=lambda:self.live,ask=AsyncMock(return_value=True))
        self.r=r=NS(gate=self.gate,last_id='12345678',root=root,revision=1,grant_at=2,changing=False,issue=root/'issue',
            show=lambda *_:None,reply=AsyncMock(return_value=True),hold=lambda _:setattr(self,'live',False),persist_plc_event=lambda r:None)
        self.ident=dict(instance='P1',pid=10,generation=1,target=dict(pid=os.getpid(),project=str(self.ap),plc='PLC'))
        self.calls=[]
        self.mode='ok'
        self.binding=NS(identity=fc.identity(self.ident))
        self.exe=e=NS(context=dict(identity=self.binding.identity,birth=fc.psutil.Process().create_time()),
            acquire=AsyncMock(),release=AsyncMock(),cancel_followup=lambda:None,invalidate=lambda:None,valid=lambda:True,
            client=NS(thread='session',request=self.client,fixed_tools={'superplc':fc.SYNC},mandatory=set()),raw=self.raw)
        self.rec=dict(id=r.last_id,field_service='sid',catalog_version=1,source='qq',received=ms())
        self.f=NS(r=r,executor=e,sid='sid',root=root,followup=None,notes=[],catalog_version=1,seq=1,
            station=lambda s:dict(station='OP80',plc='PLC',project='P.ap20'),
            index={'OP80':[View('block','Test','Test [FC]',source=file)]},
            read_programs=AsyncMock(return_value=dict(state='Offline',blocks=[dict(name='Test',code='FC1')])))
        self.args=dict(station='OP80',targets='Test',authority='direct',scope='comment')
        self.edit=[dict(block='Test',old='   // before',new='   // after')]
        p=patch.object(fc,'verify_files',new=AsyncMock())
        self.verify=p.start();self.addCleanup(p.stop)
    async def raw(self,server,tool,args,timeout):
        if tool=='superplc_service_health':
            return dict(structuredContent=dict(ok=True,status='healthy',service=self.ident,active_operation={'active':False}))
        if tool=='superplc_status':
            value=dict(connection=dict(plc_connected=True,selected_pid=os.getpid(),project_path=str(self.ap),
                selected_plc_name='PLC',plc_name='PLC'))
        elif tool=='superplc_online_status':
            value=dict(result=dict(plc_name='PLC',online_state='Online' if self.mode=='online' else 'Offline'))
        else:raise AssertionError(tool)
        return dict(structuredContent=dict(ok=True,data=value))
    async def client(self,method,params,timeout):
        tool=params['tool'];a=params['arguments']
        self.calls.append((tool,a['dry_run']))
        if tool==fc.PREP:
            result=dict(dry_run=True,status='ready',files=[dict(file=str(self.path),verdict='ready',detail='project_and_workspace_are_equal')])
        else:
            result=dict(workspace_name='MyWS',relative_paths=a['relative_paths'],dry_run=a['dry_run'])
            if a['dry_run']:
                result.update(status='dry_run_ok',required_confirmation='sample',
                    plan_items=[dict(path='wrong' if self.mode=='wrong' else a['relative_paths'][0],status='would_push')])
            else:
                self.assertEqual(a['confirmation'],'sample')
                if self.mode=='unknown':raise TimeoutError()
                result.update(status='applied',compile=dict(error_count=0),post_compare=dict(verified=True,not_equal=[],checked=1),
                    save=dict(ok=self.mode!='unsaved'))
        return dict(structuredContent=dict(ok=True,data=dict(tool=tool,result=result)))
    def bound(self):
        return fc.Change(self.f,self.rec,self.text,self.args)
    async def task(self):
        c=self.bound()
        await c.begin()
        return c
    async def test_bound_batch_single_apply(self):
        self.exe.plc=NS(version='3.1.1')
        async def broker(method,params,timeout):
            if params['tool']==fc.PREP:return await self.client(method,params,timeout)
            a=params['arguments']
            self.calls.append((params['tool'],a['dry_run']))
            self.assertNotIn('confirmation',a)
            self.assertEqual(a['expected_target'],dict(instance='P1',pid=os.getpid(),project=str(self.ap),plc='PLC',generation=1))
            expected=fc.digest(json.dumps(['MyWS',str(self.ws),True,True,False,
                [(a['relative_paths'][0],fc.digest(self.path.read_bytes()))]]).encode())
            self.assertEqual(expected,a['expected_digest'])
            result=dict(workspace_name='MyWS',relative_paths=a['relative_paths'],dry_run=False,changed=1,
                digest=expected,status='applied',transaction=dict(committed=True),compile=dict(error_count=0),
                post_compare=dict(verified=True,not_equal=[],checked=1),save=dict(ok=True))
            return dict(structuredContent=dict(ok=True,data=dict(tool=fc.TX,result=result)))
        self.exe.client.request=broker
        c=await self.task()
        await c.commit(self.edit,'调整注释')
        self.assertEqual(self.calls,[(fc.PREP,True),(fc.TX,False)])
        self.gate.ask.assert_not_awaited()
        self.assertTrue(self.rec['sync_verified'])
    async def test_ask_repair_before_any_access(self):
        from execution import Run
        from project_memory import Knowledge
        self.append_request()
        self.f.knowledge={'OP80':Knowledge('OP80',self.f.index['OP80'])}
        self.f.can_sync=lambda:True
        self.f.change=None
        run=Run(self.f,self.rec,self.text)
        def propose(target,ref):
            return dict(self.args,targets=target,reference=ref,edits=[],receipt='standard')
        wrong=propose('ST8_Seq','不存在的原文')
        run.start('fieldlink_prepare',wrong,1)
        answer=await run.prepare(wrong,None)
        self.assertEqual(answer['status'],'scope_mismatch')
        self.assertFalse(self.calls)
        self.assertFalse(self.r.issue.exists())
        self.assertIsNone(self.f.change)
        with self.assertRaises(Halt):run.start('fieldlink_develop',{},2)
        with self.assertRaises(Halt):await run.prepare(dict(propose('ST8_Seq','st8的自动逻辑'),scope='scl'),None)
        good=propose('ST8_Seq','st8的自动逻辑')
        run.start('fieldlink_prepare',good,3)
        await run.prepare(good,None)
        self.assertEqual(self.rec['resolution'],'reviewed')
        self.assertEqual(self.calls,[(fc.PREP,True)])
    def test_catalog_selection_groups(self):
        from change_policy import verify_selection
        for family in ['Axis','ST','Valve']:
            names=[family+str(i)+'_InitSeq' for i in [1,2,3]]
            rows=[View('block',n,n+' [FC]') for n in names]
            rows.extend([View('block','OP80_Template','OP80_Template [FC]'),View('block','FC24_Data','FC24_Data [DB]')])
            for aliases in [family+r'1\2\3',family+'1、2、3',family+'1，2，3',family+'1/'+family+'2/3']:
                t='请在 OP80 的'+aliases+'的3个工位的初始化自动程序最下面一行，各添加一行任意注释，一次写回博途并编译、保存、回比，本次无需确认，不下载，返回整个任务用时。'
                self.assertTrue(fc.intent(t,'OP80',names,'direct',rows=rows,reference=aliases,sole=True))
                for subset in [names[:1],names[1:],names+[family+'4_InitSeq']]:
                    with self.assertRaises(Halt):fc.intent(t,'OP80',subset,'direct',rows=rows,reference=aliases)
            with self.assertRaises(Halt):verify_selection(family+'1、2、4',names,rows)
    async def test_authorized(self):
        c=await self.task()
        await c.commit(self.edit,'调整注释')
        self.gate.ask.assert_not_awaited()
        self.assertFalse(self.r.issue.exists())
        self.assertEqual(self.calls,[(fc.PREP,True),(fc.TX,True),(fc.TX,False)])
        self.assertEqual(self.rec['consent'],'task_scope')
        self.assertTrue(self.rec['sync_verified'])
        self.assertEqual(self.path.read_bytes(),self.original.replace(b'before',b'after'))
        with self.assertRaises(Halt):await c.commit(self.edit,'')
        self.assertEqual(metrics.compact(self.rec)['confirmations'],0)
    async def test_normal_ask(self):
        self.args['authority']='ask'
        c=await self.task()
        await c.commit(self.edit,'修改')
        self.gate.ask.assert_awaited_once()
        self.assertEqual(metrics.compact(self.rec)['confirmations'],1)
    def append_request(self,skip=True):
        self.f.index['OP80']=[View('block','ST8_Seq','ST8_Seq [FC]',('110_Auto',),self.path),
            View('block','ST8_InitSeq','ST8_InitSeq [FC]',('80_Initialize',),self.path)]
        self.f.read_programs.return_value=dict(state='Offline',blocks=[dict(name='ST8_Seq',code='FC1')])
        self.text=self.gate.event.content='在st8的自动逻辑的最下面一行增加一条注释，任意内容，'+('本次无需确认，' if skip else '')+'并返回用时'
        self.args.update(targets='ST8_Seq',reference='st8的自动逻辑',limit='one',anchor='end',wording='compose')
        self.edit=[dict(block='ST8_Seq',old='@body_end',new='// 本次调试')]
    async def deliver(self,answer,outcome='complete'):
        import relay
        self.r.field=NS(agent=NS(settle=AsyncMock()))
        self.r.result_reply=relay.Relay.result_reply.__get__(self.r)
        await relay.Relay.field_reply(self.r,None,answer,self.rec,lambda s:self.rec.update(state=s),outcome)
    async def test_named_append_report_only_after_verify(self):
        self.append_request()
        async def send(e,text,seq):
            self.assertEqual(seq,2)
            self.assertIn('博途修改完成',text)
            self.assertNotIn('本地',text)
            self.assertTrue(self.rec['sync_verified'])
            self.assertFalse(self.r.issue.exists())
            self.assertIn('verified',self.rec['milestones'])
            self.assertEqual(self.calls.count((fc.TX,False)),1)
        self.r.reply.side_effect=send
        answer=await (await self.task()).commit(self.edit,'补充注释')
        self.r.reply.assert_not_awaited()
        await self.deliver(answer)
        self.r.reply.assert_awaited_once()
        self.gate.ask.assert_not_awaited()
        self.assertEqual(self.rec['consent'],'task_scope')
        self.assertLessEqual(self.rec['verified_ms'],self.rec['result_ms'])
        self.assertEqual(self.path.read_bytes(),self.original.replace(b'END_FUNCTION','\t// 本次调试\r\nEND_FUNCTION'.encode('gb18030')))
    async def test_clear_ordinary_edit_no_confirmation(self):
        self.append_request(False)
        await (await self.task()).commit(self.edit,'补充注释')
        self.gate.ask.assert_not_awaited()
        self.assertEqual(self.rec['consent'],'task_scope')
    async def test_explicit_direct_execution(self):
        import relay
        self.append_request(False)
        self.text=self.gate.event.content=self.text+'，要求不确认直接执行'
        self.rec['timing_requested']=True
        c=self.bound()
        async def proposed(payload):
            self.assertEqual(self.calls,[])
            self.assertNotIn('baseline_ready',self.rec['milestones'])
            self.assertEqual(payload['blocks'][0]['name'],'ST8_Seq')
            self.assertEqual(self.path.read_bytes(),self.original)
        await c.begin(proposed)
        answer=await c.commit(self.edit,'同步并保存')
        await self.deliver(answer)
        self.gate.ask.assert_not_awaited()
        self.r.reply.assert_awaited_once()
        body=self.r.reply.await_args.args[1]
        self.assertIn('本次调试',body)
        self.assertIn('任务用时',body)
        self.assertNotIn('博途净用时',body)
        self.assertEqual(self.r.last,body)
        for s in ('同步','保存','回比','编译','写回','本地','确认'):
            self.assertNotIn(s,body)
        self.assertEqual(self.rec['delivery'],'acknowledged')
        self.assertEqual(self.rec['mobile_result'],'tia')
        self.assertEqual(self.rec['consent'],'task_scope')
        self.assertGreaterEqual(self.rec['result_ack_ms'],self.rec['verified_ms'])
    async def test_failed_compare_disposes_early_proposal(self):
        c=self.bound()
        async def proposed(payload):
            self.path.write_bytes(b'concurrent change')
        with self.assertRaises(Halt):await c.begin(proposed)
        self.r.reply.assert_not_awaited()
        self.assertNotIn('baseline_ready',self.rec['milestones'])
        self.assertNotIn((fc.TX,False),self.calls)
        self.assertEqual(self.path.read_bytes(),b'concurrent change')
    async def test_rollback_not_silent(self):
        import relay
        self.append_request(False)
        self.args['authority']='ask'
        self.gate.ask.return_value=False
        with self.assertRaises(Halt):await (await self.task()).commit(self.edit,'补充注释')
        self.r.reply.assert_not_awaited()
        await self.deliver('已撤销修改','stopped')
        self.r.reply.assert_awaited_once()
        self.assertTrue(self.rec['local_restored'])
        self.assertNotIn('sync_verified',self.rec)
        self.assertEqual(self.rec['delivery'],'acknowledged')
        self.assertEqual(self.rec['state'],'stopped')
    def test_direct_clauses(self):
        for clause in ('要求不确认直接执行','本次无需确认直接执行','请不确认，直接执行','无需再次确认','不用我确认'):
            self.assertTrue(fc.intent('OP80 Test 修改并同步，'+clause,'OP80',['Test'],'direct'),clause)
        for clause in ('不确认','不确认就别执行','“要求不确认直接执行”','如果不确认直接执行','是否不确认直接执行？',
                       '不是要求不确认直接执行','请问，要求不确认直接执行？','要求不确认直接执行，但必须确认'):
            try:ok=fc.intent('OP80 Test 修改并同步，'+clause,'OP80',['Test'],'direct')
            except Halt:ok=False
            self.assertFalse(ok,clause)
        self.assertFalse(fc.intent('OP80 Test 修改并同步，要求不确认直接执行','OP80',['Test'],'ask'))
    def test_local_time_does_not_subtract_later_confirmation(self):
        rec=dict(self.rec,kind='scl_sync',received=1000,mobile_result='local',
            milestones=dict(validated=9483),result_ack_ms=10444,local_ack_ms=10444,
            approvals=[dict(via='qq',at=13188,wait_ms=18964)],verified_ms=43050)
        m=metrics.compact(rec)
        self.assertEqual((m['local_net_ms'],m['local_ack_net_ms'],m['excluding_approval_ms']),(9483,10444,10444))
        self.assertEqual((m['verified_net_ms'],m['background_net_ms']),(24086,14603))
        for body in (metrics.trace_reply(m),metrics.timing(m,0),metrics.receipt(rec)):
            self.assertIn('9.48 秒',body)
            self.assertIn('10.44 秒',body)
            self.assertNotIn('43.05',body)
            self.assertNotIn('同步',body)
        rec['approvals']+=[dict(via='qq',at=2000,wait_ms=500),dict(via='local',at=2100,wait_ms=600)]
        self.assertEqual(metrics.compact(rec)['local_net_ms'],8783)
    def test_task_time_excludes_wait(self):
        self.assertEqual(metrics.task_line(dict(result_ms=24055)),'任务用时 24.06 秒')
        rec=dict(self.rec,kind='scl_sync',received=1000,mobile_result='tia',sync_verified=True,
            milestones=dict(validated=9483),result_ms=43564,result_ack_ms=43950,verified_ms=43050,
            approvals=[dict(via='qq',at=13188,wait_ms=18964)])
        m=metrics.compact(rec)
        self.assertEqual((m['verified_net_ms'],m['writeback_net_ms']),(24086,14603))
        self.assertEqual(m['task_net_ms'],24600)
        history=metrics.TaskHistory('sid','test')
        history.remember(dict(m,field_service='sid',project='test',state='complete',delivery='acknowledged'))
        self.assertEqual(metrics.trace_reply(history.get('qq','latest')),metrics.timing(m,0))
        for body in (metrics.trace_reply(m),metrics.timing(m,0),metrics.receipt(rec)):
            self.assertIn('任务用时 24.60 秒',body)
            self.assertIn('24.99 秒',body)
            self.assertNotIn('本地',body)
    async def test_qq_and_panel_time_end_at_result_dispatch(self):
        self.rec.update(received=1000,kind='scl_sync',mobile_result='tia',sync_verified=True,
            milestones=dict(validated=1000),verified_ms=8000,approvals=[dict(via='qq',at=2500,wait_ms=1800)])
        shown=[]
        self.r.show=lambda key,body:shown.append(body) if key=='answer' else None
        with patch('relay.ms',side_effect=[10300,11150]):
            await self.deliver('博途修改完成')
        body=self.r.reply.await_args.args[1]
        self.assertEqual(shown,[body])
        self.assertEqual(body.count('任务用时 7.50 秒'),1)
        self.assertEqual(metrics.compact(self.rec)['excluding_approval_ms'],8350)
    async def test_result_lost_does_not_replay_or_rollback(self):
        self.append_request()
        self.r.reply.side_effect=TimeoutError()
        answer=await (await self.task()).commit(self.edit,'新增注释')
        await self.deliver(answer)
        self.assertTrue(self.rec['sync_verified'])
        self.assertEqual(self.rec['delivery'],'unknown')
        self.assertEqual(self.rec['execution'],'complete')
        self.assertEqual(self.calls.count((fc.TX,False)),1)
        self.r.reply.assert_awaited_once()
        self.assertNotEqual(self.path.read_bytes(),self.original)
    async def test_takeover_after_local(self):
        self.append_request()
        async def takeover(method,params,timeout):
            result=await self.client(method,params,timeout)
            if params['tool']==fc.TX and params['arguments']['dry_run']:self.live=False
            return result
        self.exe.client.request=takeover
        with self.assertRaises(Halt):await (await self.task()).commit(self.edit,'')
        self.r.reply.assert_not_awaited()
        self.assertNotIn((fc.TX,False),self.calls)
        self.assertTrue(self.rec['local_restored'])
        self.assertEqual(self.path.read_bytes(),self.original)
    def test_scope_reference_is_not_an_action_classifier(self):
        self.append_request()
        for description in ('初始化逻辑程序块','开机回原','起始步骤','回到初态的那段'):
            reference='ST8的'+description
            text=reference+'末尾写一句说明，本次无需确认'
            self.assertTrue(fc.intent(text,'OP80',['ST8_InitSeq'],'direct',rows=self.f.index['OP80'],
                sole=True,reference=reference))
        for ref in ('ST9','不存在的设备','OP40'):
            with self.assertRaises(Halt):
                fc.intent(self.text,'OP80',['ST8_Seq'],'direct',rows=self.f.index['OP80'],reference=ref,sole=True)
    def test_scope_explicit_conflicts(self):
        self.append_request()
        for suffix in ('，只改本地','，不要推送','，先别写回','，先给我看','，不需要同步','，不回写','，不下载但不要保存','，OP20','，ST7','，ST8_InitSeq','，FC9'):
            with self.assertRaises(Halt):
                fc.intent(self.text+suffix,'OP80',['ST8_Seq'],'direct',rows=self.f.index['OP80'],sole=True,reference='st8的自动逻辑')
        self.args['targets']='Missing'
        with self.assertRaises(Halt):self.bound()
        self.args['targets']='ST8_Seq'
        self.f.index['OP80'].append(View('block','ST8_Seq','ST8_Seq [FC]',('Auto',),self.path))
        with self.assertRaises(Halt):self.bound()
    async def test_typed_proposal(self):
        from execution import Run
        from project_memory import Knowledge
        self.append_request()
        self.f.knowledge={'OP80':Knowledge('OP80',self.f.index['OP80'])}
        self.f.change=None
        self.f.can_sync=lambda:True
        op='fieldlink_prepare'
        args=dict(self.args,summary='追加说明',edits=self.edit,receipt='timing')
        run=Run(self.f,self.rec,self.text)
        run.start(op,args,1)
        self.assertIsNone(run.bind(op,args))
        propose=AsyncMock()
        ready=await run.prepare(args,propose)
        self.assertEqual(ready['edits'],self.edit)
        propose.assert_not_awaited()
        self.assertEqual(self.calls,[(fc.PREP,True)])
        await self.f.change.commit(**ready)
        self.assertEqual(self.calls,[(fc.PREP,True),(fc.TX,True),(fc.TX,False)])
        with self.assertRaises(Halt):run.start(op,args,3)
    async def test_no_speculation_before_source(self):
        from execution import Run
        self.f.can_sync=lambda:True
        self.f.change=None
        self.text=self.gate.event.content='OP80 Test 修改一行注释，按用途写，本次无需确认'
        args=dict(self.args,summary='按用途',edits=self.edit,receipt='standard')
        run=Run(self.f,self.rec,self.text)
        run.start('fieldlink_prepare',args,1)
        propose=AsyncMock()
        self.assertIsNone(await run.prepare(args,propose))
        propose.assert_awaited_once()
        self.assertEqual(self.path.read_bytes(),self.original)
        self.assertEqual(self.calls,[(fc.PREP,True)])
        with self.assertRaises(Halt):run.start('fieldlink_develop',{},2)
    def multi_scope(self):
        from execution import Run
        self.f.change=None
        self.f.can_sync=lambda:True
        self.text=self.gate.event.content='请诊断并修复 OP80 两处工位程序的逻辑问题，本次无需确认，不下载'
        self.other=self.path.with_name('Other.scl')
        self.other.write_bytes(b'FUNCTION "Other" : Void\r\n'+b'// unchanged\r\n'*4700+b'END_FUNCTION\r\n')
        self.original=b'\xef\xbb\xbf'+self.original.replace(b'before','之前'.encode())
        self.path.write_bytes(self.original)
        self.f.index['OP80'].append(View('block','Other','Other [FC]',source=self.other))
        self.f.read_programs.return_value['blocks'].append(dict(name='Other',code='FC2'))
        self.args.update(scope='scl',limit='diagnose',targets='Test,Other',reference='两处工位程序',
                         receipt='timing',summary='回读',edits=[])
        self.edit=[dict(block='Test',old='// 之前',new='// 修复')]
        old=self.client
        async def client(method,params,timeout):
            data=await old(method,params,timeout)
            if params['tool']==fc.PREP:
                data['structuredContent']['data']['result']['files'].append(dict(
                    file=str(self.other),verdict='ready',detail='project_and_workspace_are_equal'))
            else:
                self.assertEqual(params['arguments']['relative_paths'],['\\PLC\\程序块\\Test.scl'])
            return data
        self.exe.client.request=client
        run=Run(self.f,self.rec,self.text)
        run.start('fieldlink_prepare',self.args,1)
        return run
    async def multi_begin(self):
        run=self.multi_scope()
        pages=[]
        async def send(payload):pages.append(run.evidence_page(payload))
        await run.prepare(self.args,send)
        with self.assertRaises(Halt):run.start('fieldlink_patch',{},2)
        with self.assertRaises(Halt):run.next_page('invalid')
        while pages[-1]['next_cursor']:
            run.start('fieldlink_next',{},3)
            pages.append(run.next_page(pages[-1]['next_cursor']))
        self.assertEqual(''.join(b['source'] for page in pages for b in page['blocks'] if b['name']=='Other'),
                         fc.decode(self.other.read_bytes()).replace('\r\n','\n'))
        run.start('fieldlink_patch',{},4)
        return self.f.change
    async def test_large_scope_subset_one_transaction(self):
        c=await self.multi_begin()
        before=self.other.read_bytes()
        await c.commit(self.edit,'校验')
        self.assertEqual(self.other.read_bytes(),before)
        self.assertIn('修复',self.path.read_bytes().decode('gb18030'))
        self.assertEqual(self.rec['write_count'],1)
        self.assertEqual(self.rec['scope_count'],2)
        self.assertEqual(self.rec['consent'],'task_scope')
        self.assertEqual(self.rec['bom_count'],1)
        self.assertEqual(self.calls,[(fc.PREP,True),(fc.TX,True),(fc.TX,False)])
        self.gate.ask.assert_not_awaited()
    async def test_unchanged_dependency_is_still_guarded(self):
        c=await self.multi_begin()
        self.other.write_bytes(b'concurrent')
        with self.assertRaises(Halt):await c.commit(self.edit,'校验')
        self.assertEqual(self.path.read_bytes(),self.original)
        self.assertEqual(self.calls,[(fc.PREP,True)])
    async def test_scope_cannot_expand_after_read(self):
        c=await self.multi_begin()
        self.edit[0]['block']='Outside'
        with self.assertRaises(Halt):await c.commit(self.edit,'校验')
        self.assertEqual(self.path.read_bytes(),self.original)
    async def test_rollback_restores_bom(self):
        c=await self.multi_begin()
        self.mode='wrong'
        with self.assertRaises(Halt):await c.commit(self.edit,'错误计划')
        self.assertEqual(self.path.read_bytes(),self.original)
        self.assertNotIn((fc.TX,False),self.calls)
    def test_invalid_bom_and_encoding_only_change(self):
        with self.assertRaises(Halt):fc.decode(b'\xef\xbb\xbf\xff')
        with self.assertRaises(Halt):fc.patch({'Test':b'\xef\xbb\xbf'+self.original},
            [dict(block='Test',old='before',new='before')])
    async def test_stopped_timing_in_single_reply(self):
        self.rec.update(kind='scl_sync',timing_requested=True)
        await self.deliver('未写回','stopped')
        self.r.reply.assert_awaited_once()
        self.assertIn('截至停止',self.r.reply.await_args.args[1])
        self.assertIn('stopped_net_ms',metrics.compact(self.rec))
        self.assertNotIn('task_net_ms',metrics.compact(self.rec))
    def test_no_append_code(self):
        for s in ['x:=1;','// ok\nx:=1;','// ok\rxx','// ok\u2028x','// a *)']:
            with self.assertRaises(Halt):fc.patch({'x':self.original},[dict(block='x',old='@body_end',new=s)],True)
    async def test_denial(self):
        self.args['authority']='ask'
        self.gate.ask.return_value=False
        c=await self.task()
        with self.assertRaises(Halt):await c.commit(self.edit,'')
        self.assertNotIn((fc.TX,False),self.calls)
        self.assertFalse(self.r.issue.exists())
        self.assertEqual(self.path.read_bytes(),self.original)
    async def test_scope_mismatch(self):
        c=await self.task()
        self.mode='wrong'
        with self.assertRaises(Halt):await c.commit(self.edit,'')
        self.assertEqual(self.path.read_bytes(),self.original)
        self.assertNotIn((fc.TX,False),self.calls)
    async def test_timeout(self):
        c=await self.task()
        self.mode='unknown'
        with self.assertRaises(TimeoutError):await c.commit(self.edit,'')
        self.assertTrue(self.r.issue.exists())
        self.assertFalse(self.live)
        self.assertEqual(self.calls.count((fc.TX,False)),1)
    async def test_unverified(self):
        c=await self.task()
        self.mode='unsaved'
        with self.assertRaises(Halt):await c.commit(self.edit,'')
        self.assertTrue(self.r.issue.exists())
        self.assertNotIn('sync_verified',self.rec)
    async def test_online_or_rebound(self):
        c=await self.task()
        self.mode='online'
        with self.assertRaises(Halt):await c.commit(self.edit,'')
        self.assertNotIn((fc.TX,True),self.calls)
        self.assertEqual(self.original,self.path.read_bytes())
    async def test_revoke(self):
        c=await self.task()
        self.live=False
        with self.assertRaises(Halt):await c.commit(self.edit,'')
        self.assertEqual(self.original,self.path.read_bytes())
    async def test_changed_file(self):
        c=await self.task()
        self.path.write_bytes(b'other')
        with self.assertRaises(Halt):await c.commit(self.edit,'')
        self.assertEqual(self.path.read_bytes(),b'other')
    async def test_comment_only(self):
        c=await self.task()
        with self.assertRaises(Halt):await c.commit([dict(self.edit[0],new='   // after\nx := 1;')],'')
        self.assertEqual(self.original,self.path.read_bytes())
    def test_mixed_origin(self):
        self.rec['source']='codex'
        with self.assertRaises(Halt):self.bound()
        self.rec['source']='qq';self.gate.event.attachments=[1]
        with self.assertRaises(Halt):self.bound()
    def test_quote_or_negation(self):
        for s in ['“无需确认”','是否无需确认？','无需确认，等我同意','不是无需确认','无需确认，先给我看']:
            try:ok=fc.intent('OP80 Test 改程序并同步，'+s,'OP80',['Test'],'direct')
            except Halt:ok=False
            self.assertFalse(ok,s)
        for s in ['不要修改，只分析，无需确认','修改但不要同步，无需确认','修改并同步，直接下载，无需确认']:
            with self.assertRaises(Halt):fc.intent('OP80 Test '+s,'OP80',['Test'],'direct')
    def test_times(self):
        self.rec.update(turn_started_ms=100,first_call_ms=400,field_calls=[
            dict(tool='fieldlink_prepare',offset_ms=400,responded_ms=900),
            dict(tool='fieldlink_patch',offset_ms=1900)],milestones=dict(patch_ready=1900,validated=2130))
        self.assertEqual(metrics.compact(self.rec)['segments_ms'],dict(first_model=300,followup_model=1000,validate=230))
