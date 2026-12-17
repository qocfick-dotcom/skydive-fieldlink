import unittest,sys,os,asyncio,ctypes
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'adapter'))
from io_watch import Watch,point
from engineering import _belongs,await_tia_tree
from codex_freefall import receipt,WindowsBridge
from desktop import Desktop
class Tests(unittest.TestCase):
    def setUp(self):
        self.w=Watch({'I10.2':'press'},'jsonl','lab',30,{'I10.2':1})
    def row(self,n,value):
        return dict(sequence=n,timestamp=f'2026-12-17T09:22:17.{n*10:03}Z',quality='Good',point='I10.2',value=value)
    def test_titles(self):
        for e in ('ap16','ap17','ap18','ap19','ap20','ap21'):
            p=Path('D:/Example/装配站.A.'+e)
            for prefix in ('Siemens  -  ','Siemens - ',''):
                self.assertTrue(_belongs('tia',p,prefix+str(p.with_suffix(''))))
            self.assertFalse(_belongs('tia',p,'Siemens  -  D:\\Elsewhere\\装配站.A'))
    def test_gap(self):
        self.w.record(dict(events=[self.row(1,0),self.row(2,1),dict(sequence=3,gap=True),self.row(4,0)]))
        self.assertEqual([x['kind'] for x in self.w.read(0)['events']],['baseline','edge','gap','baseline'])
    def test_repeat(self):
        self.w.record(self.row(1,0));self.w.record(self.row(1,1))
        self.assertEqual(self.w.samples,1)
    def test_ring(self):
        for i in range(4200):self.w.sample('I10.2',i+10,i%2)
        a=self.w.read(0,77);b=self.w.read(a['next_after'])
        self.assertEqual(a['dropped'],104)
        self.assertEqual(b['events'][0]['seq'],a['next_after']+1)
        self.assertEqual(b['dropped'],0)
    def test_freshness(self):
        self.w.sample('I10.2',111,0)
        self.w.updated['I10.2']-=5000
        self.assertEqual(self.w.read(0)['stale_points'],['I10.2'])
    def test_receipt(self):
        self.assertEqual(receipt(['press DOWN (ok)'],'dry-run'),'simulated')
        self.assertEqual(receipt(['press DOWN (denied: unknown)'],'background'),'denied')
        self.assertEqual(receipt(['press DOWN (error: timeout)'],'background'),'unknown')
    def test_focus_serial(self):
        import time
        x=Desktop('local','dry-run',10)
        x.session=SimpleNamespace(state_t=time.monotonic(),state={'ax_focus':{'role':'menuitem','title':'Test','after_cmd':'c_000001'}},serial=2,focus_moved_serial=2)
        self.assertIsNone(x.focus_info()['focus'])
        x.session.state['ax_focus']['after_cmd']='c_000002'
        self.assertEqual(x.focus_info()['focus']['title'],'Test')
        x.session.state['ax_focus']['role']='securefield'
        self.assertIsNone(x.focus_info()['focus'])
    def test_stale_ticket(self):
        b=WindowsBridge()
        b.ticket=('old',None,None,1,None);b.after=9
        asyncio.run(b.close())
        self.assertIsNone(b.ticket)
        self.assertEqual(b.after,0)
    def test_delayed_tree(self):
        p=Path('D:/Mock/A.ap20')
        ident=(123,1001,0,'test')
        with patch('engineering.gui.IsWindow',return_value=True),patch('engineering.proc.GetWindowThreadProcessId',return_value=(1,1001)),patch('engineering.gui.GetWindowText',return_value='Siemens  -  '+str(p.with_suffix(''))),patch('engineering._identity',side_effect=[ValueError('busy'),ident]),patch('winread.panel',return_value=8):
            self.assertTrue(asyncio.run(await_tia_tree(123,1001,ident,p,.75)))
if __name__=='__main__':unittest.main(verbosity=2)
