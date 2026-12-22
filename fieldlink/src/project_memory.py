"""Revision-bound engineering evidence. Ranking is a display aid, never a write ACL."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib, re, unicodedata
from math import log
from object_index import words, relations

def address(view):
    return '/'.join((*view.folders,view.title)) if view.source else view.target

def key(text):
    return unicodedata.normalize('NFKC',text).strip().casefold()

def symbol(text):
    return re.sub(r'(?<=[a-zA-Z])(?=\d)|(?<=[a-z])(?=[A-Z])',' ',text)

def labels(text):
    # Native identifiers and their subwords, including tokens such as ST12.
    return frozenset(words(text)) | frozenset(words(symbol(text)))

@dataclass(frozen=True)
class Node:
    view:object
    path:str
    identity:str
    terms:tuple

def node(station,v):
    path=address(v)
    ident=hashlib.blake2s((station+'\0'+v.kind+'\0'+path).encode(),digest_size=6).hexdigest()
    desc=v.terms
    return Node(v,path,ident,(labels(v.title),labels(' '.join(v.folders)),
        desc.title if desc else frozenset(),desc.section if desc else frozenset(),
        desc.reference if desc else frozenset()))

class Knowledge:
    """Immutable projection of one station. Store metadata only, no PLC values or grants."""
    def __init__(self,station,rows,previous=None):
        self.station=station
        old={n.path:n for n in previous.nodes} if previous else {}
        self.nodes=[]
        self.by_name=defaultdict(list)
        self.postings=defaultdict(list)
        self.directory=defaultdict(list)
        self.reused=0
        for v in rows:
            n=old.get(address(v))
            if n and n.view==v:self.reused+=1
            else:n=node(station,v)
            i=len(self.nodes)
            self.nodes.append(n)
            for name in {key(v.title),key(n.path),key(v.target),'#'+n.identity}:
                self.by_name[name].append(n)
            for term in frozenset().union(*n.terms):self.postings[term].append(i)
            group='/'.join((v.kind,*v.folders))
            self.directory[group].append(v.title if v.source else v.target)
        self.graph=relations(rows,address)
        paths={n.path:n.view.title for n in self.nodes if len(self.by_name[key(n.view.title)])==1}
        self.links={paths[p]:[paths[t] for t in rel['calls'] if t in paths]
                    for p,rel in self.graph.items() if p in paths and rel.get('calls')}
        self.all_paths=tuple(n.path for n in self.nodes)
        self.weights={term:1+log((len(rows)+1)/(1+len(ids))) for term,ids in self.postings.items()}

    def views(self,selector):
        # Group selectors address actual catalog paths, never natural-language categories.
        selected={}
        for value in selector.split(','):
            value=value.strip()
            label=value.removeprefix('block/')
            group=label.removesuffix('/**').removesuffix('/*all').rstrip('/')
            names=tuple(key(s) for s in group.split('/'))
            if not all(names) or any(s in ('.','..') for s in names):return []
            node=self.resolve(label)
            if node:matches=[node]
            else:
                matches=[n for n in self.nodes if n.view.kind=='block'
                         and tuple(key(s) for s in n.view.folders[:len(names)])==names
                         and (label.endswith('/*all') or re.search(r'\[(?:FC|FB|OB)\d*\]$',n.view.target,re.I))]
            if not matches:return []
            for n in matches:selected[n.identity]=n
        return list(selected.values())
    def resolve(self,name):
        hits=self.by_name.get(key(name),())
        if len(hits)!=1:return None
        return hits[0]

    def context(self,text,limit=7):
        # Only matching terms and bounded structural evidence leave this projection.
        # No raw comments, code fragments, user strings or guessed operations.
        keys=labels(unicodedata.normalize('NFKC',text[:3200]))
        ids={i for term in keys for i in self.postings.get(term,())}
        def rank(i):
            n=self.nodes[i]
            matched=set()
            score=0
            for weight,terms in zip((10,5,7,4,1),n.terms):
                hit=(terms&keys)-matched
                matched.update(hit)
                score+=weight*sum(self.weights[t] for t in hit)
            return -score,n.path
        result=[]
        for i in sorted(ids,key=rank)[:limit]:
            n=self.nodes[i]
            rel=self.graph.get(n.path,{})
            facts=dict(path=n.path,label=n.view.target,kind=n.view.kind,id='#'+n.identity,
                       format=n.view.source.suffix if n.view.source else '')
            for group,terms in zip(('symbol','directory','title','section','reference'),n.terms):
                hits=keys&terms
                if hits:facts[group]=sorted(hits,key=lambda t:(-self.weights[t],t))[:8]
            for k in ('callers','calls','writes','writers'):
                if rel.get(k):facts[k]=[p.split('/')[-1] for p in rel[k][:4]]
            result.append(facts)
        return result

    def browse(self,query,offset=0,limit=20):
        terms=[] if query=='*' else key(query).split()
        paths=[p for p in self.all_paths if all(t in key(p) for t in terms)]
        if not paths:paths=[x['path'] for x in self.context(query,len(self.nodes))]
        end=offset+limit
        return dict(objects=paths[offset:end],total=len(paths),next_offset=end if end<len(paths) else None)

def build(station,rows,previous):
    if previous and len(rows)==len(previous.nodes) and all(a==b.view for a,b in zip(rows,previous.nodes)):
        return previous
    return Knowledge(station,rows,previous)
