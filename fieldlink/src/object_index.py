"""Local retrieval over a VCI export. Only query terms and known object names leave this module."""
from collections import defaultdict
from dataclasses import dataclass
import re

WORDS=re.compile(r'[\u3400-\u9fff]+|[a-zA-Z][a-zA-Z0-9]{1,55}')
def words(s):
    for m in WORDS.finditer(s.casefold()):
        word=m[0]
        if word.isascii():
            if not re.fullmatch('op[0-9]+',word):yield word
        else:
            for i in range(len(word)-1):yield word[i:i+2]

@dataclass(frozen=True)
class Description:
    title:frozenset
    section:frozenset
    reference:frozenset
    calls:frozenset
    reads:frozenset
    writes:frozenset

def describe(raw,suffix):
    """Index header, regions and direct symbolic operands without interpreting instructions."""
    titles=[];sections=[];notes=[];calls=set();reads=set();writes=set()
    if suffix=='.scl':
        raw=re.sub(r'\(\*.*?(?:\*\)|\Z)',' ',raw,flags=re.S)
        for line in raw.splitlines():
            code,_,comment=line.partition('//')
            code=code.strip()
            if comment and len(notes)<100:
                note=comment.strip()[:160]
                if not code and not titles and re.search(r'[\u3400-\u9fff]{2}|[a-zA-Z]{3}',note) and not re.match(r'(?i)^NUMBER\b',note):
                    titles.append(note)
                notes.append(note)
            if re.match(r'(?i)^TITLE\b',code):titles.append(code)
            if re.match(r'(?i)^REGION\b',code):sections.append(code[6:])
            if '"' not in code:continue
            code=re.sub(r"'(?:[^']|'')*'"," ",code)
            # Direct VCI symbol edges, not a claim of reachability or dynamic dispatch.
            for m in re.finditer(r'(?<![.#])"([\w .\-]{1,96})"',code):
                name=m[1];rest=code[m.end():].lstrip()
                if rest.startswith('('):calls.add(name)
                elif re.match(r'^(?:\.[\w]+|\[[^;\]]{0,100}\])*\s*:=',rest):writes.add(name)
                else:reads.add(name)
    else:
        titles=re.findall(r'<Text>([^<>]{2,140})</Text>',raw)[:2]
        calls.update(re.findall(r'<CallInfo\b[^>]{0,200}?\bName="([\w .\-]{1,96})"',raw))
        reads.update(re.findall(r'<Component Name="([\w .\-]{1,96})"',raw))
    def lex(lines):return frozenset(words(' '.join(lines)[:8000]))
    return Description(lex(titles),lex(sections),lex(notes),frozenset(calls),frozenset(reads),frozenset(writes))

def unquoted(text):
    return re.sub(r'''“[^”]*”|「[^」]*」|『[^』]*』|‘[^’]*’|"[^"]*"|'[^']*'|\x60[^\x60]*\x60''',' ',text)

RELATIONS=('calls','callers','references','referenced_by','writes','writers')
def relations(rows,address):
    """Ambiguous symbols stay unresolved. Match only names in the same station."""
    byname=defaultdict(list)
    for v in rows:
        if v.source:byname[v.title.casefold()].append(address(v))
    graph=defaultdict(lambda:defaultdict(set))
    for v in rows:
        if not v.terms:continue
        src=address(v)
        for edge,back,targets in [('calls','callers',v.terms.calls),('references','referenced_by',v.terms.reads|v.terms.writes),('writes','writers',v.terms.writes)]:
            for name in targets:
                ids=byname.get(name.casefold(),())
                if len(ids)!=1 or ids[0]==src:continue
                graph[src][edge].add(ids[0]);graph[ids[0]][back].add(src)
    return {src:{k:sorted(v) for k,v in edges.items()} for src,edges in graph.items()}
