import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from field_agent import checked
from execution import expand_exact_edits
from change_policy import intent
from native import Halt
import metrics

class Wire(unittest.TestCase):
    def setUp(self):
        self.args=dict(station='OP1',targets='Feed,Move',reference='=',authority='ask',
            scope='scl',limit='multiple',anchor='literal',wording='given',receipt='timing',
            edits=[dict(block='=',old='value := 5;',new='value := 6;')])
    def test_compact_literal_is_exact(self):
        name,args=checked(dict(tool='fieldlink_prepare',arguments=self.args))
        edits=expand_exact_edits(args)
        self.assertEqual([e['block'] for e in edits],['Feed','Move'])
        self.assertEqual(edits[1]['new'],'value := 6;')
        self.assertEqual(self.args['edits'][0]['block'],'=')
    def test_no_grouping_for_unknown_or_ambiguous_scope(self):
        for kw in (dict(limit='one'),dict(limit='diagnose'),dict(targets='Move,Move'),
                   dict(edits=self.args['edits']*2)):
            with self.assertRaises(Halt):expand_exact_edits(dict(self.args,**kw))
        with self.assertRaises(Halt):
            intent('请修改 OP1 Feed 中的注释“// Move”','OP1',['Feed','Move'],'direct',reference=None)
    def test_internal_phase_fields_are_numeric_only(self):
        data=metrics.compact(dict(received=10,id='c1fa43ac',first_args_chars=185,
            compiler_ms=dict(native=2173,diagnostics=-1,resolve='unknown',text='hidden')))
        self.assertEqual(data['compiler_ms'],dict(native=2173))
        self.assertEqual(data['first_args_chars'],185)
