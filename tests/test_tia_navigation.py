"""TIA UI navigation checks, no editor required."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'adapter'))
import tia_layout as L
from tia_navigation import Jump
from tia_worker import cell, execute_mouse, Navigator, view


def fixture():
    cols=['Object','ReferenceLocation','Device','Address','Access']
    names={i:'ColumnHeaderRow0:Caption_'+k for i,k in enumerate(cols,2)}
    values={0:'3:5'}
    for j,row in enumerate([
        ['IndentLevel=1;Text="Inputs".Switch','','PLC_1','%DB1.DBX0.0',''],
        ['IndentLevel=2;Text=Map','','PLC_1','%FC3',''],
        ['IndentLevel=3;Text=','@Map ▶ 程序代码','','','写入']
    ],1):
        values.update({j*6+i:v for i,v in enumerate(row,2)})
    return SimpleNamespace(accValue=values,accName=names)


class TestTIA(unittest.TestCase):
    def test_plan_type(self):
        Jump(op='member',target='Inputs [DB1]',member='Switch')
        Jump(op='follow',target='Map [FC3]',member='Switch',access='write',line=123)
        for data in [dict(op='press',target='Enter'),dict(op='open',target='下载'),
                     dict(op='member',target='Map [FC3]',member='Switch'),
                     dict(op='open',target='Map [FC3]',x=12),
                     dict(op='portal',target='folder'),dict(op='open',target='Main [OB1]',access='read'),
                     dict(op='follow',target='Map [FC3]',member='Switch\nOther')]:
            with self.assertRaises(ValueError):Jump(**data)

    def test_no_cross_plc(self):
        rows=[(1,('Demo','PLC_1 [CPU 1]','程序块','Map [FC3]')),
              (2,('Demo','PLC_11 [CPU 2]','程序块','Map [FC3]'))]
        self.assertEqual(L.tree_target(rows,'Demo','PLC_1','Map [FC3]')[0],1)
        for bad in (rows+rows,rows[1:]):
            with self.assertRaises(ValueError):L.tree_target(bad,'Demo','PLC_1','Map [FC3]')

    def test_ancestry(self):
        a=SimpleNamespace(accValue={0:'4:2',5:'IndentLevel=1;Text=Demo',8:'IndentLevel=2;Text=PLC',
                                     11:'IndentLevel=3;Text=A',14:'IndentLevel=3;Text=B'})
        self.assertEqual(list(L.tree_rows(a))[-1][1],('Demo','PLC','B'))
        a.accValue[14]='IndentLevel=5;Text=Orphan'
        with self.assertRaises(ValueError):list(L.tree_rows(a))

    def test_reference_identity(self):
        args=['PLC_1','Inputs','Switch','Map','FC3','write']
        self.assertEqual(L.reference(fixture(),*args)[0],21)
        for index,bad in enumerate(['PLC_2','Other','Other','Wrong','FC30','read']):
            wrong=args.copy()
            wrong[index]=bad
            with self.assertRaises(ValueError):L.reference(fixture(),*wrong)

    def test_ambiguous_link(self):
        grid=fixture()
        grid.accValue[0]='4:5'
        for j in range(20,25):grid.accValue[j+6]=grid.accValue[j]
        with self.assertRaises(ValueError):L.reference(grid,'PLC_1','Inputs','Switch','Map','FC3','write')

    def test_actual_double_click(self):
        with patch('tia_worker.gui.PostMessage') as send:
            execute_mouse(1,(45,36),True)
            self.assertEqual([a.args[1] for a in send.call_args_list],[512,513,514,515,514])

    def test_stale_cell(self):
        o=SimpleNamespace(accLocation=lambda i:(100,200,100,18),accHitTest=lambda x,y:17,
                          accValue={17:'Demo'},accState={17:0})
        self.assertEqual(cell(o,17,'Demo'),(150,209))
        with self.assertRaises(ValueError):cell(o,17,'Wrong')
        o.accState[17]=0x10000
        with self.assertRaises(ValueError):cell(o,17,'Demo')
        o.accState[17]=0
        o.accHitTest=lambda x,y:18
        with self.assertRaises(ValueError):cell(o,17,'Demo')

    def test_view_from_active_pane(self):
        self.assertEqual(view({}), 'unknown')
        self.assertEqual(view({1:(0,'fileAutomation-FrameApplication-ApplicationFrame.foo',(), '')}), 'portal')
        self.assertEqual(view({1:(0,'test.ProjectNavigatorViewFrame',(), '')}), 'project')

    def test_read_only_busy_retry(self):
        from _ctypes import COMError
        import time
        nav=Navigator.__new__(Navigator)
        nav.deadline=time.monotonic()+1
        busy=COMError(-2147417846,'busy',None)
        with patch.object(nav,'guard'),patch.object(nav,'active',side_effect=[busy,['Map']]) as read:
            self.assertEqual(nav.until(nav.active,'selection'),['Map'])
            self.assertEqual(read.call_count,2)
        with patch.object(nav,'guard'),patch.object(nav,'active',side_effect=COMError(-2147024891,'denied',None)) as read:
            with self.assertRaises(COMError):nav.until(nav.active,'selection')
            self.assertEqual(read.call_count,1)

    def test_block_outside_programs(self):
        nav=Navigator.__new__(Navigator)
        path=('Demo','PLC_1','Backup','Map [FC3]')
        with patch.object(nav,'tree',return_value=(1,None,7,path)):
            with self.assertRaises(ValueError):nav.block_path('Map [FC3]')

    def test_stop_before_next(self):
        nav=Navigator.__new__(Navigator)
        with patch.object(nav,'guard'),patch.object(nav,'row',side_effect=ValueError('uncertain')) as step,patch('tia_worker.send'):
            with self.assertRaises(ValueError):nav.run([Jump(op='open',target='Main [OB1]')]*2)
            self.assertEqual(step.call_count,1)
