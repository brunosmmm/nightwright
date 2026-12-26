# read-only: serves the patched static files; passes GETs to the live dashboard and adds the missing links. Never forwards a POST.
import json,re,glob,urllib.request,urllib.error,mimetypes,os
from http.server import *
R='/home/bruno/work/nightwright/';H=os.path.dirname(os.path.abspath(__file__))+'/static/'
SI={}
for p in glob.glob(R+'docs/specs/*.md'):
    t=open(p).read(1500);i=re.search(r'^id: (\S+)',t,re.M);s=re.search(r'^source_idea: (IDEA-\d+)',t,re.M)
    if i and s: SI[i[1]]=s[1]
SI.update({'SPEC-0655':'IDEA-1630','SPEC-0674':'IDEA-1669','BOARDWRIGHT-0002':'IDEA-1608'})
GOOD={}
LINKS=json.load(open(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))+'/links.json'))
_L=json.load(open(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))+'/ideas.json'));_L=_L if isinstance(_L,list) else next(v for v in _L.values() if isinstance(v,list))
def clean(h):
    m=re.match(r'nwfug:\S+ \[(\S+?)\] (.*)',h);return (m[2][:1].upper()+m[2][1:]+' for '+m[1]) if m else h
IDEAS=[{'id':i['id'],'title':clean(i['heading']),'project':i.get('project') or 'No project','explored':i['state']=='INCUBATE','kind':i['kind'],'follow':i['heading'].startswith('nwfug:'),'updated':str(i.get('updated') or i.get('created') or '')[:10]} for i in _L if i['state'] in('IDEA','INCUBATE')]
IDEAS.sort(key=lambda i:i['updated'],reverse=True)
EP={'SPEC-0655','IDEA-1132','IDEA-1217','IDEA-1337'}
def idea(r):
    m=re.match(r'IDEA-\d+',r.get('campaign') or '');return r.get('idea_id') or (m and m[0]) or SI.get(r.get('spec_id'))
def snap(o):
    if isinstance(o,dict):
        if o.get('campaign') and ('spec_id' in o or 'label' in o): o['idea_id']=idea(o)
        for v in o.values(): snap(v)
    elif isinstance(o,list): [snap(v) for v in o]
def road(d):
    rows=[];out=json.dumps(d);d['ideas']=[i for i in IDEAS if '"'+i['id']+'-' not in out]
    def w(l):
        for r in l: rows.append(r);w(r['children'])
    for s in d['sections']: w(s['rows'])
    byidea={}
    for r in rows:
        if r['kind']=='epic': continue
        i=r['id'] if r['id'].startswith('IDEA') else idea({**r,'spec_id':r['id']})
        if r.get('campaign') and i: byidea[i]=r
        r['pair']=r['id'] if r['id']==i or not i else i+' / '+r['id']
    # ideas that already record `:AFTER:` links: on the map when either end is still open
    openi={i['id']:i for i in d['ideas']}
    link={i:[x for x in LINKS.get(i,{}).get('after',[]) if x in openi or x in byidea] for i in openi}
    on={i for i in openi if link[i]}|{x for v in link.values() for x in v if x in openi}
    epics={r['id'] for r in rows if r['kind']=='epic'}
    for i in sorted(on):
        o=openi[i];e=LINKS.get(i,{}).get('epic')
        r={'id':i,'title':o['title'],'short_title':o['title'],'spec_status':None,'kind':'idea','project':o['project'],'campaign':None,'state':None,'park_reason':None,'blocked_by':[],'after':link[i],'also_needs':[],'cycle':[],'frees':0,'ticked_not_closed':False,'parts':None,'note':None,'hold':None,'key':o['project']+'/'+i,'needs':[],'frees_ids':[],'parent':{'id':e,'title':None} if e in epics else None,'children':[],'action':None,'section':'idea','started':False,'progress':None,'pair':i}
        byidea[i]=r;rows.append(r)
    d['sections'].append({'key':'idea','title':'Ideas','rows':[r for r in rows if r['section']=='idea']})
    d['ideas']=[i for i in d['ideas'] if i['id'] not in on]
    for r in rows:
        for a in r['after']:
            t=byidea.get(a)
            if t and t['id'] not in r['needs']: r['needs'].append(t['id'])
        if r['id'] in EP: r['parent']={'id':'SPEC-0651','title':'nw scheduling'}
        if r['id']=='SPEC-0651': r['progress']={**(r['progress'] or {}),'finished':6,'started':1,'not_started':3,'total':10}
    for r in rows:
        seen=set()
        def go(x):
            for y in rows:
                if x in y['needs'] and y['id'] not in seen: seen.add(y['id']);go(y['id'])
        go(r['id']); r['frees_ids']=sorted(set(r['frees_ids'])|seen)
def camp(d):
    s=d.get('state')
    if isinstance(s,dict):
        x={**s,'campaign':d.get('campaign')};i=idea(x);sp=s.get('spec_id');s['pair']=' / '.join(filter(None,[i,sp])) or None
class S(BaseHTTPRequestHandler):
    def log_message(s,*a): pass
    def out(s,c,b,t):
        s.send_response(c);s.send_header('Content-Type',t);s.send_header('Content-Length',str(len(b)));s.send_header('Cache-Control','no-store');s.end_headers();s.wfile.write(b)
    def do_POST(s): s.out(403,b'{"error":"mockup: actions are off"}','application/json')
    def do_GET(s):
        p=s.path.split('?')[0]
        if not p.startswith('/api/'):
            f=H+(p.strip('/') or 'index.html')
            if '..' in p or not os.path.isfile(f): return s.out(404,b'','text/plain')
            return s.out(200,open(f,'rb').read(),{'js':'application/javascript','css':'text/css','html':'text/html; charset=utf-8'}[f.rsplit('.')[-1]])
        if p.startswith('/api/stream'): return s.out(404,b'{}','application/json')
        try: b=urllib.request.urlopen('http://127.0.0.1:8791'+s.path,timeout=25).read();c=200
        except urllib.error.HTTPError as e:
            if s.path not in GOOD: return s.out(e.code,e.read(),'application/json')
            b=GOOD[s.path]
        except Exception:
            if s.path not in GOOD: return s.out(503,b'{}','application/json')
            b=GOOD[s.path]
        d=json.loads(b)
        if not d.get('error'): GOOD[s.path]=b
        elif s.path in GOOD: d=json.loads(GOOD[s.path])
        try:
            if p=='/api/snapshot': snap(d)
            elif p=='/api/roadmap' and 'sections' in d: road(d)
            elif p.startswith('/api/campaigns/') and p.count('/')==3: camp(d)
        except Exception as e: print('transform',repr(e),flush=True)
        s.out(c,json.dumps(d).encode(),'application/json')
ThreadingHTTPServer(('127.0.0.1',8799),S).serve_forever()
