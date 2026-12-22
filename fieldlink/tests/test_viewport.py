"""Private offline grid adapter; no dispatch to the Windows desktop."""
import sys,json,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch,Mock
from types import SimpleNamespace as NS
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'adapter'))
import tia_worker as w

class TestGrid(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        f=Path(self.temp.name)/'scope.json'
        f.write_text(json.dumps(dict(state='Offline',pid=3,plc='X',path='demo.ap20',until=time.time_ns()//1000000+30000)),'utf8')
        self.nav=n=w.Navigator.__new__(w.Navigator)
        self.path=('project','X','folder')
        n.rows=[(10,('project',)),(18,('project','X')),(26,self.path)]
        n.guard=Mock();n.layout=Mock(return_value={})
        n.scope=f;n.index=3;n.pid=3;n.plc='X';n.path='demo.ap20';n.h=1;n.deadline=time.monotonic()+5
        self.state={26:0x10000};self.grid=NS(accState=self.state,accValue={0:'3:7',26:'IndentLevel=3;Text=folder'},accHitTest=Mock(side_effect=[10,18]))
        self.ui=Mock()
        self.ui.GetWindowRect.return_value=(0,0,100,100)
        self.ui.WindowFromPoint.return_value=2
        self.ui.GetWindowLong.return_value=w.wc.WS_VSCROLL
        self.ui.GetClassName.return_value='WindowsForms10.Window.8.app'
        self.ui.PostMessage.side_effect=lambda *args:self.state.update({26:0})
        for m in [patch.object(w,'gui',self.ui),patch.object(w,'send'),patch.object(w.win32process,'GetWindowThreadProcessId',return_value=(4,3)),patch.object(w.L,'grid',return_value=(2,self.grid)),patch.object(w.L,'tree_rows',return_value=n.rows)]:
            m.start();self.addCleanup(m.stop)
    def reveal(self):return self.nav.visible_row(2,self.grid,26,self.path)
    def test_verified(self):
        self.assertIs(self.reveal(),self.grid)
        self.assertEqual(self.ui.PostMessage.call_count,1)
        self.ui.PostMessage.assert_called_once_with(2,w.wc.WM_VSCROLL,w.wc.SB_PAGEDOWN,0)
    def test_child_scrollbar(self):
        self.ui.WindowFromPoint.return_value=7
        self.ui.GetParent.return_value=2
        self.assertIs(self.reveal(),self.grid)
        self.ui.PostMessage.assert_called_once_with(7,w.wc.WM_VSCROLL,w.wc.SB_PAGEDOWN,0)
    def test_wrong_control(self):
        self.ui.WindowFromPoint.return_value=7
        self.ui.GetParent.return_value=8
        with self.assertRaises(ValueError):self.reveal()
        self.ui.PostMessage.assert_not_called()
    def test_no_scrollbar(self):
        self.ui.GetWindowLong.return_value=0
        with self.assertRaises(ValueError):self.reveal()
        self.ui.PostMessage.assert_not_called()
    def test_invalid(self):
        for flag in [1,0x8000,0x10001,0x20010000]:
            self.state[26]=flag
            with self.assertRaises(ValueError):self.reveal()
        self.ui.PostMessage.assert_not_called()
    def test_scope_not_offline(self):
        p=self.nav.scope
        p.write_text(p.read_text('utf8').replace('Offline','Online'),'utf8')
        with self.assertRaises(ValueError):self.reveal()
        self.ui.PostMessage.assert_not_called()
    def test_takeover(self):
        self.nav.guard.side_effect=ValueError('User input')
        with self.assertRaises(ValueError):self.reveal()
        self.ui.PostMessage.assert_not_called()
    def test_wrong_direction(self):
        self.grid.accHitTest.side_effect=[18,10]
        with self.assertRaises(ValueError):self.reveal()
        self.assertEqual(self.ui.PostMessage.call_count,1)
    def test_late_refresh_up(self):
        self.nav.rows=[(26,self.path),(34,('later',)),(42,('last',))]
        w.L.tree_rows.return_value=self.nav.rows
        self.grid.accHitTest.side_effect=None
        self.grid.accHitTest.return_value=42
        fresh=NS(accHitTest=Mock(return_value=34),accState={26:0},accValue=self.grid.accValue)
        self.ui.PostMessage.side_effect=None
        w.L.grid.return_value=(2,fresh)
        self.assertIs(self.reveal(),fresh)
        self.assertEqual(self.ui.PostMessage.call_count,1)
        self.ui.PostMessage.assert_called_once_with(2,w.wc.WM_VSCROLL,w.wc.SB_PAGEUP,0)
    def test_changed_path(self):
        w.L.tree_rows.return_value=[]
        with self.assertRaises(ValueError):self.reveal()
        self.assertEqual(self.ui.PostMessage.call_count,1)
    def test_no_movement(self):
        self.grid.accHitTest.side_effect=None
        self.grid.accHitTest.return_value=10
        with self.assertRaises(ValueError):self.reveal()
        self.assertEqual(self.ui.PostMessage.call_count,1)
    def inspect_profile(self):
        n=self.nav
        n.input_at=7;n.brief=False;n.editor_only=True;n.sw=None
        n._full=Mock(side_effect=[ValueError('Control unavailable or busy'),{'active':['X']}])
        for m in [patch.object(w,'view',return_value='project'),patch.object(w.win32api,'GetLastInputInfo',return_value=7)]:
            m.start();self.addCleanup(m.stop)
        return n
    def test_busy_rereads_only(self):
        n=self.inspect_profile()
        self.assertEqual(n.inspect(),{'active':['X'],'read_waits':1})
        self.assertEqual(n._full.call_count,2)
        self.ui.PostMessage.assert_not_called()
    def test_takeover_during_read(self):
        n=self.inspect_profile()
        w.win32api.GetLastInputInfo.return_value=8
        with self.assertRaisesRegex(ValueError,'User input'):n.inspect()
        self.assertEqual(n._full.call_count,1)
    def test_no_retry_other_failure(self):
        n=self.inspect_profile()
        n._full.side_effect=ValueError('PID mismatch')
        with self.assertRaisesRegex(ValueError,'PID mismatch'):n.inspect()
        self.assertEqual(n._full.call_count,1)
    def test_open_wait_only_after_input(self):
        from tia_navigation import block_readback
        plan=[w.Jump(op='project'),w.Jump(op='open',target='X [FC5]')]
        self.assertFalse(block_readback(plan,'block_readback',None))
        self.assertFalse(block_readback(plan,'block_readback',0))
        self.assertFalse(block_readback(plan,'row match',1))
        self.assertTrue(block_readback(plan,'block_readback',1))
        self.nav.active=Mock(side_effect=[ValueError('Control unavailable or busy'),['X']])
        with patch.object(w.ctypes.windll.user32,'SendMessageTimeoutW',side_effect=[0,1,1]):
            self.nav.wait_block(['X'])
        self.assertEqual(self.nav.active.call_count,2)
        self.ui.PostMessage.assert_not_called()
    def test_expanded_ancestor_is_read_only(self):
        n=self.nav;n.project='project'
        n.tree_stamp=(2,'3:7')
        self.grid.accValue.update({10:'IndentLevel=1;Text=project',18:'IndentLevel=2;Text=X'})
        self.state[26]=512
        self.assertTrue(n.row(w.Jump(op='expand',target='folder'))['reused_row'])
        self.state[26]=1024
        self.assertFalse(n.expanded_ancestor('folder'))
        self.state[26]=512
        self.grid.accValue[18]='IndentLevel=2;Text=another'
        self.assertFalse(n.expanded_ancestor('folder'))
        self.ui.PostMessage.assert_not_called()
    def test_scl_args(self):
        for arg in [dict(op='viewport',target='X [DB5]',position='end'),dict(op='viewport',target='X [FC5]'),
                    dict(op='viewport',target='X [FC5]',position='page'),dict(op='open',target='X [FC5]',position='end')]:
            with self.assertRaises(ValueError):w.Jump(**arg)
    def test_bound_last_line(self):
        n=self.nav
        n.active=Mock(return_value=['X'])
        n.block_path=Mock(return_value=['X'])
        pos=[150]
        self.ui.ClientToScreen.side_effect=lambda c,p:p
        self.ui.GetClientRect.return_value=(0,0,150,110)
        self.ui.PostMessage.side_effect=lambda *args:pos.__setitem__(0,89)
        row=NS(accName={0:'SCLLine 22'},accState={0:0},accLocation=lambda *_:(0,pos[0],120,17))
        area=NS(accChildCount=23,accChild={23:NS(QueryInterface=lambda _:row)})
        bar=NS(accRole={0:3},accName={0:'Vertical'},accState={0:0})
        step=w.Jump(op='viewport',target='X [FC12]',position='end')
        with patch.object(w.L,'IA',None,create=True),patch.object(w.L,'scl_area',return_value=(2,Mock(),area)),patch.object(w.L,'children',return_value=[bar]):
            self.assertEqual(n.viewport(step)['line'],23)
            self.assertFalse(n.viewport(step)['changed'])
            n.active.return_value=['Other']
            with self.assertRaisesRegex(ValueError,'Active program changed'):n.viewport(step)
        self.ui.PostMessage.assert_called_once_with(2,w.wc.WM_VSCROLL,w.wc.SB_BOTTOM,0)
if __name__=='__main__':unittest.main()
