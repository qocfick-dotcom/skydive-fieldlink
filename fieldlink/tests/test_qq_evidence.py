"""Task evidence is local, opt-in and bound to the original QQ event."""
import json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from editor_catalog import View
import qq_original,metrics,fieldlink_mcp

class LocalLogs(unittest.TestCase):
    def setUp(self):
        self.r=dict(id='abcd1234',project='P',field_service='c'*32,source='qq',received=123)
        self.text='  只看 OP80 的测试程序，拉到最后一行  \r\n🍀 '
    def test_diagnostic(self):
        qq_original.capture(self.r,self.text)
        self.assertNotIn(self.text.strip(),json.dumps(self.r,ensure_ascii=False))
        self.assertEqual(qq_original.original(self.r)['text'],self.text)
        self.assertEqual(qq_original.original(dict(self.r,id='deadbeef'))['status'],'unavailable')
        self.assertNotIn('qq_original',metrics.compact(self.r))
        with tempfile.TemporaryDirectory() as t,patch.object(fieldlink_mcp,'HOME',Path(t)):
            (Path(t)/'task-123-abcd1234.json').write_text(json.dumps(self.r),'utf8')
            self.assertNotIn('qq_original',fieldlink_mcp.fieldlink_trace('abcd1234'))
            self.assertEqual(fieldlink_mcp.fieldlink_trace('abcd1234',include_qq_text=True)['qq_original']['text'],self.text)
    def test_no_fallback_to_cleartext(self):
        with patch.object(qq_original.win32crypt,'CryptProtectData',side_effect=OSError()):
            qq_original.capture(self.r,self.text)
        self.assertEqual(qq_original.original(self.r)['status'],'unavailable')
        self.assertNotIn(self.text.strip(),json.dumps(self.r,ensure_ascii=False))
    def test_old_and_local(self):
        self.assertEqual(qq_original.original(self.r)['status'],'not_recorded')
        self.r['source']='codex'
        qq_original.capture(self.r,self.text)
        self.assertNotIn('qq_original',self.r)
    def test_verified_end(self):
        b='Example [FC90]'
        self.r.update(kind='offline_block',navigation=[dict(verified=True,block=b,verified_by='active_scl_line_visible')],
                      position_line=72)
        self.assertEqual(metrics.editor_evidence(self.r),dict(block=b,line=72,position='unknown'))
        self.r.update(position_verified='end',verified_block=b)
        self.assertEqual(metrics.editor_evidence(self.r)['position'],'end')
        self.r['verified_block']='Other [FC91]'
        self.assertEqual(metrics.editor_evidence(self.r)['position'],'unknown')

class Tree(unittest.TestCase):
    def setUp(self):
        self.v=View('block','Demo','Demo [FC]',('Group','Sub'))
        self.spec=dict(cpu_label='CPU',folder='PLC变量')
        self.current=dict(editor_only=True,input_attempted=False,view='project',foreground=True,
                          block_paths=[['Group','Neighbor','Example [FB201]']])
    def test_skip_populated_path(self):
        self.assertEqual(self.v.remaining_branch(self.spec,self.current),[dict(op='expand',target='Sub')])
        self.assertEqual(len(self.v.branch(self.spec)),5)
    def test_no_prior_or_unverified_path(self):
        for item in (dict(editor_only=False),dict(checked_path=True),dict(minimized=True),
                     dict(input_attempted=True),dict(view='portal')):
            self.assertEqual(self.v.remaining_branch(self.spec,dict(self.current,**item)),self.v.branch(self.spec))
        self.assertEqual(len(self.v.remaining_branch(self.spec,dict(self.current,block_paths=[]))),4)
        current=dict(self.current,block_paths=[['Other','Sub','Example [FC7]']])
        self.assertEqual(len(self.v.remaining_branch(self.spec,current)),2)
