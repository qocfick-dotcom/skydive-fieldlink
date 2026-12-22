import sys,unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import test_engineering as te
from block_read import BlockRead,merge_source
from editor_catalog import View
from project_memory import Knowledge
from object_index import describe
from execution import Run,source_pages
from native import Halt
from field_agent import checked
import field_change as fc

class Context(unittest.IsolatedAsyncioTestCase):
    def test_unicode_giant_line(self):
        text='变量\t"\n'+'长'*300000+'END'
        pages=source_pages(dict(blocks=[dict(name='Big',content=text)]))
        self.assertGreater(len(pages),1)
        self.assertEqual(''.join(b['content'] for p in pages for b in p['blocks']),text)

    def test_page_drift(self):
        a=dict(name='M',number='3',source='foo',length=6,modified_date='a')
        next_page=dict(a,source='bar',offset=3,truncated=False)
        with self.assertRaises(Halt):merge_source(a,dict(next_page,modified_date='b'))
        with self.assertRaises(Halt):merge_source(a,dict(next_page,offset=4))
        merge_source(a,next_page)
        self.assertEqual(a['source'],'foobar')

    async def test_batch_and_continuation(self):
        names=['Block'+str(i) for i in range(73)]
        batches=[]
        async def job(steps,ident,record,checkpoint=None):
            args=steps[-1]['arguments']
            batch=args['names']
            more=args.get('offset',0)
            items=[]
            for n in batch:
                long=n=='Block10'
                text='x'*(49000 if long else 4)
                items.append(dict(name=n,type='FC',number='7',length=len(text),offset=more,
                                  source=text[more:more+42000],truncated=long and not more))
            if more:return [dict(items=items)]
            batches.append(len(batch))
            return [dict(result=dict(plc_name='PLC',online_state='Offline')),dict(items=items)]
        task=NS(check=lambda:None,verify_context=AsyncMock(),checkpoint=None,rec={})
        data=await BlockRead.inspect_set(task,NS(job=job),names,dict(identity='id'),None,False)
        self.assertEqual(batches,[32,32,9])
        self.assertEqual([r['name'] for r in data[1]['items']],names)
        self.assertEqual(len(data[1]['items'][10]['source']),49000)

    def test_graph_hops_and_cycle(self):
        rows=[View('block',n,n+' [FC]',('G',),Path(n+'.scl'),terms=describe('"'+callee+'"();','.scl'))
              for n,callee in [('A','B'),('B','C'),('C','A'),('D','D')]]
        k=Knowledge('S',rows)
        run=Run(NS(catalog_version=1,sid='id',knowledge={'S':k}),{},'')
        run.evidence_page(dict(station='S',blocks=[dict(name='A',source='...')]))
        args=dict(origin='A',relation='calls',targets='*')
        self.assertEqual(run.dependency_nodes(args)[0].view.title,'B')
        with self.assertRaises(Halt):run.dependency_nodes(dict(args,targets='D'))
        with self.assertRaises(Halt):run.dependency_nodes(dict(args,origin='B'))
        run.loaded.update(['G/B','G/C'])
        self.assertEqual(run.dependency_nodes(dict(args,origin='C')),[])

    async def test_large_exact_one_commit(self):
        case=te.Transaction()
        case.setUp()
        self._cleanups.extend(case._cleanups)
        case._cleanups=[]
        names=['Unit_'+str(i) for i in range(12)]
        paths=[];edits=[];rows=[]
        for n in names:
            p=case.path.with_name(n+'.scl')
            p.write_bytes(('FUNCTION "'+n+'" : Void\r\n'+'// aaaaaaaaaa\r\n'*1800+
                         'BEGIN\r\n  #x:=1;\r\n  #y:=2;\r\n  #z:=3;\r\nEND_FUNCTION\r\n').encode())
            rows.append(View('block',n,n+' [FC]',source=p))
            paths.append(p)
            for i,sym in enumerate('xyz',1):edits.append(dict(block=n,old=f'#{sym}:={i};',new=f'#{sym}:={i+1};'))
        f=case.f
        f.index['OP80']=rows;f.can_sync=lambda:True;f.change=None
        f.read_programs.return_value['blocks']=[dict(name=n,code='FC'+str(i)) for i,n in enumerate(names)]
        case.text=case.gate.event.content='请修复 OP80 各单元算法，本次无需确认，不下载'
        args=dict(station='OP80',targets=','.join(names),reference='各单元算法',authority='direct',
                  scope='scl',limit='diagnose',receipt='timing',edits=[],summary='诊断')
        async def client(method,params,timeout):
            res=await case.client(method,params,timeout)
            r=res['structuredContent']['data']['result']
            if params['tool']==fc.PREP:
                r['files']=[dict(file=str(p),verdict='ready',detail='project_and_workspace_are_equal') for p in paths]
            elif r['dry_run']:r['plan_items']=[dict(path=s,status='would_push') for s in r['relative_paths']]
            else:r['post_compare']['checked']=len(names)
            return res
        case.exe.client.request=client
        run=Run(f,case.rec,case.text)
        run.start('fieldlink_prepare',args,1)
        async def deliver(payload):
            page=run.evidence_page(payload)
            while run.pages:page=run.next_page(page['next_cursor'])
        await run.prepare(args,deliver)
        self.assertGreater(case.rec['scope_bytes'],252000)
        run.stage(edits[:10])
        self.assertEqual(case.calls,[(fc.PREP,True)])
        patch=checked(dict(tool='fieldlink_patch',arguments=dict(edits=edits[10:],reply_to='-',summary='修复',receipt='timing')))
        await f.change.commit(run.staged+patch[1]['edits'],'修复')
        self.assertEqual(case.calls,[(fc.PREP,True),(fc.TX,True),(fc.TX,False)])
        self.assertEqual(case.rec['edit_count'],36)
        self.assertTrue(all(b'#z:=4;' in p.read_bytes() for p in paths))
        case.gate.ask.assert_not_awaited()
        self.assertTrue(case.rec['sync_verified'])
