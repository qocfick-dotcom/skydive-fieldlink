"""Freefall R9. Target-scoped UI conditions. No implicit substring verification."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from freefall.commands import element_name, element_role, quote

RELEASE = '9.0.0'
PROTECTED = {'password', 'securefield', 'terminal'}
MARKS = {'[✓]':'on', '[ ]':'off', '[-]':'mixed'}

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

class Control(Strict):
    name: str = Field(default='', max_length=199)
    role: str = Field(default='', max_length=64)
    automation_id: str = Field(default='', max_length=199)
    layer: Literal['','main','menu','popover','sheet','dialog'] = ''
    dialog: str = Field(default='', max_length=199)

    @model_validator(mode='after')
    def validate_name(self):
        if not self.name.strip() and not self.automation_id.strip():
            raise ValueError('Use exact name or automation_id')
        if any(x and (not x.isprintable() or not x.strip()) for x in
               (self.name,self.role,self.automation_id,self.dialog)):
            raise ValueError('Invalid control identity')
        if self.role in PROTECTED:
            raise ValueError('Protected control')
        return self

    def matches(self,e):
        return ((not self.role or element_role(e)==self.role)
                and (not self.name or element_name(e)==self.name)
                and (not self.automation_id or e.get('id')==self.automation_id)
                and (not self.layer or e.get('layer','main')==self.layer)
                and (not self.dialog or e.get('dialog')==self.dialog))

    def resolve(self,t):
        hits=[(n,e) for n,e in t.elements.items() if self.matches(e)]
        if len(hits)>1:
            raise ValueError('Ambiguous control. Specify role, id and layer')
        if not hits:
            return None
        if element_role(hits[0][1]) in PROTECTED or hits[0][1].get('password'):
            raise ValueError('Protected control')
        return hits[0]

def describe(e):
    result=dict(name=element_name(e),role=element_role(e),
                automation_id=e.get('id',''),layer=e.get('layer','main'),
                enabled=e.get('enabled',True) is True and not e.get('disabled'))
    if e.get('dialog'):
        result['dialog']=e['dialog']
    if 'value' in e:
        result['value']=e['value']
        if element_role(e) in ('checkbox','radio','tab','button') and e['value'] in MARKS:
            result['state']=MARKS[e['value']]
    return result

def complete(t):
    if t.truncated or not t.elements:
        raise ValueError('Incomplete control tree')

class Expect(Strict):
    control: Control
    test: Literal['visible','absent','enabled','disabled','value','on','off','mixed']='visible'
    value: str|None = Field(default=None,max_length=199)

    @model_validator(mode='after')
    def valid(self):
        if (self.test=='value') != (self.value is not None) or self.value=='':
            raise ValueError('Only value test takes a nonempty value')
        return self

    def evaluate(self,t):
        complete(t)
        hit=self.control.resolve(t)
        if not hit:
            return self.test=='absent',None
        data=describe(hit[1])
        expected=dict(visible=True, absent=False,enabled=data['enabled'],disabled=not data['enabled'],
                      value=data.get('value')==self.value)
        return expected.get(self.test,data.get('state')==self.test),data

class Step(Strict):
    target: str = Field(min_length=16,max_length=64,description='Opaque token from freefall_find')
    op: Literal['read','wait','verify','press','type','scroll']
    control: Control|None=None
    expect: Expect|None=None
    text: str=Field(default='',max_length=160)
    wheel: int=Field(default=0,ge=-10,le=10)
    timeout_ms: int=Field(default=3000,ge=100,le=30000)
    skip_if_satisfied: bool=False

    @property
    def writes(self): return self.op in ('type','press','scroll')

    @model_validator(mode='after')
    def validate_step(self):
        if (self.op in ('read','press','type','scroll')) != (self.control is not None):
            raise ValueError('read/press/type/scroll require an exact control')
        if (self.op in ('press','scroll','verify','wait')) != (self.expect is not None):
            raise ValueError('press/scroll/wait/verify require expect, type reads back text automatically')
        if (self.op=='type') != bool(self.text) or (self.op=='scroll') != bool(self.wheel):
            raise ValueError('type requires text and scroll requires nonzero wheel')
        if self.text and (not self.text.isprintable() or ' '.join(self.text.split())!=self.text):
            raise ValueError('Use a single nonempty line with exact readable whitespace')
        if self.skip_if_satisfied and not self.writes:
            raise ValueError('skip_if_satisfied applies only to actions')
        if self.writes and not self.control.role:
            raise ValueError('Actions require a role')
        return self

    def goal(self):
        if self.op=='type':
            return Expect(control=self.control,test='value',value=self.text)
        return self.expect or Expect(control=self.control)

    def command(self,t,engineering=False):
        complete(t)
        sel=self.control
        hit=sel.resolve(t)
        if not hit: raise ValueError('Target absent')
        n,e=hit
        if not describe(e)['enabled']:
            raise ValueError('Disabled target')
        modal=any(x.get('dialog') or x.get('layer') in ('dialog','sheet') for x in t.elements.values())
        menu=any(x.get('layer') in ('menu','popover') for x in t.elements.values())
        if menu and sel.layer not in ('menu','popover'):
            raise ValueError('Menu requires explicit layer')
        if modal and (not sel.dialog or e.get('dialog')!=sel.dialog):
            raise ValueError('Unexpected dialog. Inspect and specify exact dialog')
        if engineering:
            from takeover import NAV, ROLES
            if self.op!='press' or modal or menu or sel.role not in ROLES or element_name(e).casefold() not in NAV:
                raise ValueError('Use dedicated, verified engineering tools')
        if self.op=='type':
            if sel.role not in ('field','combobox') or e.get('value'):
                raise ValueError('Only a named empty field can receive text')
            return f'type #{n} '+quote(self.text)
        if self.op=='press':
            if sel.role not in ('button','tab','menuitem','checkbox','radio','row','link','cell'):
                raise ValueError('Unsupported press role')
            return f'press #{n}'
        if self.op=='scroll':
            return f"scroll {e['x']+e['w']//2} {e['y']+e['h']//2} 0 {self.wheel}"
        raise ValueError('Not an action')
