import unittest,sys
from pathlib import Path
from types import SimpleNamespace as NS
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from execution import Run
from editor_catalog import View
from native import Halt
from project_memory import Knowledge,build
from object_index import describe

class Runtime(unittest.TestCase):
    def setUp(self):
        self.rows=[View('block',f'Axis_{i}',f'Axis_{i} [FC{i}]',('Process',),
                        Path(f'Axis_{i}.scl'),terms=describe('// 设备用途说明','.scl')) for i in range(80)]
        self.k=Knowledge('OP1',self.rows)
        self.f=NS(sid='a',knowledge={'OP1':self.k},index={'OP1':self.rows},station=lambda s:dict(station=s),
                  change=None,catalog_version=1,can_sync=lambda:True)
        self.r=dict(source='qq')
        self.run=Run(self.f,self.r,'设备用途说明')
    def test_selection_beyond_display_page(self):
        self.assertEqual(len(self.k.context('设备用途说明')),7)
        args=dict(station='OP1',targets='#'+self.k.nodes[-1].identity)
        self.run.start('fieldlink_prepare',args,2)
        self.assertIsNone(self.run.bind('fieldlink_prepare',args))
        self.assertEqual(args['targets'],'Axis_79')
        self.assertEqual(self.k.browse('Axis',60)['objects'][-1],'Process/Axis_79')
    def test_miss_allows_investigation_but_not_scope_switch(self):
        args=dict(station='OP1',targets='NotFound')
        self.run.start('fieldlink_prepare',args,1)
        self.assertEqual(self.run.bind('fieldlink_prepare',args)['status'],'index_miss')
        self.run.start('fieldlink_search',dict(station='OP1',query='Axis'),2)
        with self.assertRaises(Halt):self.run.start('fieldlink_develop',{},3)
        with self.assertRaises(Halt):self.run.start('fieldlink_prepare',dict(station='OP2'),3)
        args['targets']='Axis_79'
        self.run.start('fieldlink_prepare',args,4)
        self.assertIsNone(self.run.bind('fieldlink_prepare',args))
        self.assertEqual(self.r['resolution'],'reviewed')
    def test_working_set_and_invalidation(self):
        self.assertIs(build('OP1',self.rows,self.k),self.k)
        self.rows[5]=replace(self.rows[5],terms=describe('"Axis_32"();','.scl'))
        k=build('OP1',self.rows,self.k)
        self.assertEqual(k.reused,79)
        self.assertEqual(k.graph['Process/Axis_32']['callers'],['Process/Axis_5'])
        self.f.catalog_version+=1
        with self.assertRaises(Halt):self.run.start('fieldlink_prepare',{},0)
    def test_failure_cannot_change_another_entry(self):
        self.r['source']='codex'
        with self.assertRaises(Halt):self.run.start('fieldlink_prepare',{},0)
        self.f.sid='other'
        with self.assertRaises(Halt):self.run.start('fieldlink_show',{},0)
    def test_duplicate_queries(self):
        self.run.guard('fieldlink_search',dict(query='x'))
        with self.assertRaises(Halt):self.run.guard('fieldlink_search',dict(query='x'))
        self.run.guard('fieldlink_search',dict(query='x',offset='20'))
    def test_collision(self):
        v=self.rows[1]
        other=replace(v,folders=('Manual',))
        k=Knowledge('OP1',[v,other])
        self.assertIsNone(k.resolve(v.title))
        self.assertIs(k.resolve('Manual/'+v.title).view,other)
    def test_multiple_ids_resolve_in_order(self):
        args=dict(station='OP1',target='Axis_7,#'+self.k.resolve('Axis_51').identity)
        self.assertIsNone(self.run.bind('fieldlink_report',args))
        self.assertEqual(args['target'],'Process/Axis_7,Process/Axis_51')
        self.assertEqual(len(self.r['object_ids']),2)
        args.update(target='Axis_7,Unknown')
        self.assertEqual(self.run.bind('fieldlink_report',args)['status'],'index_miss')

class Delivery(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_call_review_does_not_dispatch_or_loop(self):
        import asyncio
        from unittest.mock import AsyncMock,Mock
        from field_agent import FieldAgent
        from common import ms
        a=FieldAgent(NS(gate=NS(live=lambda:True),skydive=NS(stamp=lambda:1)))
        n=NS(events=asyncio.Queue(),thread='isolated',request=AsyncMock(return_value={'turn':{'id':'t'}}),
             write=AsyncMock(),proc=NS(returncode=None))
        a.client=n
        a.stamp=1
        a.rotate_after_source=Mock()
        field=NS(prompt=AsyncMock(return_value='{}'),catalog_version=1,sid='f',seq=0,resolve=Mock())
        for i in range(2):
            n.events.put_nowait(dict(method='item/tool/call',id=i,params=dict(threadId='isolated',
                turnId='t',tool='fieldlink_prepare',arguments={})))
        record=dict(received=ms())
        with self.assertRaises(Halt):await a.invoke('test',field,record)
        n.write.assert_awaited_once()
        field.resolve.assert_not_called()
        self.assertEqual(record['field_calls'],[])
        self.assertEqual(record['stop_code'],'invalid_tool_fields')

    async def test_close_only_the_model_recap(self):
        import asyncio
        from unittest.mock import AsyncMock
        from field_agent import FieldAgent
        a=FieldAgent(None)
        n=NS(events=asyncio.Queue(),thread='isolated',request=AsyncMock(),write=AsyncMock())
        await n.events.put(dict(method='item/tool/call',id=11))
        await n.events.put(dict(method='turn/completed',params=dict(turn=dict(id='t',status='interrupted'))))
        self.assertTrue(await a.finish(n,'t'))
        n.request.assert_awaited_once_with('turn/interrupt',dict(threadId='isolated',turnId='t'),timeout=1)
        self.assertIn('error',n.write.await_args.args[0])
    async def test_composed_fields(self):
        from unittest.mock import AsyncMock
        from field_service import FieldService
        rows=[dict(name='Drive',code='FC14'),dict(name='Alarm',code='FC15')]
        f=NS(check=lambda *_:None,info=lambda s,t:dict(station=s,path=t),catalog_version=1,
             graph={'OP1':{'Drive':dict(calls=['Alarm','Other'])}},read_programs=AsyncMock(return_value=dict(blocks=rows)))
        rec=dict(catalog_version=1,field_service='s')
        args=dict(target='Drive,Alarm',station='OP1',relation='number,calls',style='brief')
        result=await FieldService.project_fields(f,args,rec,'test')
        self.assertIn('Drive  FC14',result)
        self.assertIn('Alarm  FC15',result)
        self.assertIn('Drive 直接调用 Alarm',result)
        self.assertNotIn('Other',result)
        self.assertTrue(f.read_programs.await_args.kwargs['metadata_only'])
        self.assertEqual(f.read_programs.await_count,1)
    async def test_inspect_identity(self):
        from plc_link import verified_metadata
        v=View('block','Drive','Drive [FC14]')
        row=dict(name='Drive',number='14',type='FC',language='SCL')
        self.assertEqual(verified_metadata(dict(items=[row]),[v])[0]['code'],'FC14')
        for change in (dict(number=15),dict(name='Other'),dict(source='hidden')):
            with self.assertRaises(Halt):verified_metadata(dict(items=[dict(row,**change)]),[v])
