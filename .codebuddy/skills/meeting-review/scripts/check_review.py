"""Offline meeting-review V2. All evidence addresses are relative to the HTML's folder."""
from pathlib import Path
import json, re, wave, hashlib, html, sys, csv, io, argparse
from urllib.parse import quote
from html.parser import HTMLParser
from collections import Counter
ASSETS = Path(__file__).resolve().parents[1]/'assets'
VERSION='2.0'
def need(ok,reason):
    if not ok: raise ValueError(reason)

def read(p):
    return p.read_text('utf-8-sig')
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def inside(root,name):
    need(isinstance(name,str) and name and not any(c in name for c in ('\\',':','?','#')) and '..' not in Path(name).parts,'使用目录内相对路径及正斜线')
    p=(root/name).resolve()
    need(not Path(name).is_absolute() and p.is_relative_to(root.resolve()) and p.is_file(), '源文件缺失或越界 '+name)
    return p
def time10(s):
    m,sec=s.split(':')
    v=round(float(sec)*10)
    need(0<=v<=600,'原始秒数越界')
    return int(m)*600+v
def fmt(v):
    return f'{v//600:02d}:{v%600//10:02d}.{v%10}'
def esc(x):
    return html.escape(str(x),quote=True)
def check_text(x):
    need(isinstance(x,str) and x.strip() and not re.search(r'待填写|TODO|…{2,}|[XY] 元|占位符|(?:^|\s)N 个|择机|持续跟进|尽快',x),'空值或占位 '+str(x)[:42])
    return x
def rows(data,key,cols,allow_empty=False):
    seq=data[key]
    need(isinstance(seq,list) and (seq or allow_empty),'缺少内容 '+key)
    for row in seq:
        need(isinstance(row,list) and len(row)==cols,'列数错误 '+key)
        for c in row: check_text(c)
    return seq

def sources(data,root,freeze=False):
    evidence={}; meta={}; paths=set()
    for sid,src in data['sources'].items():
        need(re.fullmatch('[A-Z]',sid),'来源须为单个大写字母')
        p=inside(root,src['file'])
        need(p not in paths and p.suffix.lower() in ('.md','.txt'),'来源重复或文件类型不支持')
        paths.add(p)
        lines=read(p).splitlines()
        h=digest(p)
        if freeze and 'sha256' not in src: src['sha256']=h
        need(src['sha256']==h,'原始材料已变动，另建版本 '+sid)
        label=check_text(src['label'])
        need(label not in [s['label'] for s in meta.values()],'场次重名')
        audio=src.get('audio')
        duration=None
        if audio:
            wav=inside(root,audio)
            need(wav.suffix.lower()=='.wav' and wav.parent==p.parent,'同目录 WAV 才能回听')
            with wave.open(str(wav),'rb') as w: duration=round(w.getnframes()*10/w.getframerate())
            if freeze and 'duration' not in src: src['duration']=duration
            need(src['duration']==duration,'录音时长变动')
        gaps=[]; last=0; count=0; rollover=0
        plain=src.get('mode','timed')=='lines'
        need(not (plain and audio),'无时间戳不绑定录音时间')
        for i,line in enumerate(lines,1):
            if plain:
                if not line.strip():continue
                start=end=None; tag=''; msg=line.strip()
            else:
                m=re.fullmatch(r'\*\*\[(\d+:\d\d\.\d)-(\d+:\d\d\.\d)\] (S\d+):\*\*\s*(.*)',line)
                if not m:
                    need(not line.startswith('**['),f'无法解析 {sid}{i}')
                    continue
                start,end=map(time10,m.group(1,2)); tag,msg=m.group(3,4)
                rollover+=int(':60.0' in line[:25])
                need(start<=end and (duration is None or end<=duration+2),f'时间越界 {sid}{i}')
                if start-last>=300:gaps.append((last,start))
                last=max(last,end)
            count+=1
            evidence[sid+str(i)]=(sid,start,end,tag,msg)
        need(count,'没有可核对的转写行 '+sid)
        if duration and duration-last>=300:gaps.append((last,duration))
        if src.get('supplement'):
            extra=inside(root,src['supplement'])
            need(extra.parent==p.parent and extra.suffix=='.txt','辅助字幕须同目录')
            sha=digest(extra)
            if freeze and 'supplement_sha256' not in src:src['supplement_sha256']=sha
            need(src['supplement_sha256']==sha,'辅助字幕已变动')
        meta[sid]=dict(label=label,count=count,duration=duration,last=last,roll=rollover,gaps=gaps,file=src['file'],audio=audio)
    need(meta,'缺少来源')
    for key,doc in data.get('documents',{}).items():
        need(re.fullmatch(r'W[0-9]{2,4}',key),'书证编号须为 W 加 2–4 位数字')
        file=inside(root,doc['file'])
        need(file not in paths,'会议转写不能当独立书证')
        h=digest(file)
        if freeze and 'sha256' not in doc:doc['sha256']=h
        need(doc['sha256']==h,'书证已变动 '+key)
        check_text(doc['locator']);check_text(doc['finding'])
    return evidence,meta

def tasks(d):
    result={}
    for row in rows(d,'actions',7,True):
        key,state,item,owner,due,test,refs=row
        need(re.fullmatch('[A-Z][0-9]{2,4}',key) and key not in result,'任务号无效或重复 '+key)
        need(state in ['口头认领','同意另谈','口头意向','已议定','建议待认领','待确认','已暂停','已撤回','已交付'],'未知行动状态')
        if state=='建议待认领':
            need(owner.startswith('建议') and due.startswith('建议'),'建议的负责人和期限须标明建议')
        if state=='待确认':
            need('待确认' in owner and due in ('未约定','待确认'),'未决事项不得设定已确认负责人或日期')
        if state in ['口头认领','口头意向','同意另谈','已议定','已交付']:
            need('建议' not in owner and not due.startswith('建议'),'建议与已定任务混写')
        result[key]=row
    need(result or d.get('no_actions'),'空任务表必须说明原因')
    return result

def previous_tasks(prev,root,seen):
    p=inside(root,prev['file'])
    need(p not in seen and len(seen)<150,'历史引用循环或过长')
    need(p.suffix=='.json' and digest(p)==prev['sha256'],'前次底稿不匹配')
    old=json.loads(read(p))
    active=tasks(old)
    history_data=old.get('previous')
    if history_data:
        _,earlier=previous_tasks(history_data,root,seen|{p})
        for key,state,_,_ in history_data['review']:
            if state=='未提及' and key not in active:
                active[key]=earlier[key]
    return old,active

def history(d,root,current):
    prev=d.get('previous')
    if not prev:return []
    old,oldtasks=previous_tasks(prev,root,set())
    need(old['project']==d['project'] and old['id']!=d['id'],'跨项目或自我引用')
    lookup={}
    for key,status,reason,refs in rows(prev,'review',4,True):
        need(key in oldtasks and key not in lookup and status in ('延续','变更','暂停','撤回','已交付','未提及'),'上次任务状态错误')
        if status=='未提及':need(refs=='无' and key not in current,'未提及不能自动销项或重派')
        else:
            need(refs!='无' and key in current,'变更须引用新证据并沿用编号')
            st=current[key][1]
            expect={'已交付':'已交付','暂停':'已暂停','撤回':'已撤回','延续':oldtasks[key][1]}.get(status)
            if expect:need(st==expect,'上次和本次任务状态冲突')
            elif status=='变更':need(st not in ['已交付','已撤回','已暂停'],'变更不得代替单独销项')
        lookup[key]=[key,oldtasks[key][2],status,reason,refs]
    need(set(lookup)==set(oldtasks),'必须逐项核对上次行动')
    return list(lookup.values())

def ledger_csv(current):
    buf=io.StringIO(newline='')
    out=csv.writer(buf)
    out.writerow(['编号','状态','事项','责任口径','时点','验收建议','依据'])
    for row in current.values():
        out.writerow([("'"+v if v.lstrip().startswith(('=','+','-','@')) else v) for v in row])
    return buf.getvalue().encode('utf-8-sig')

def render(d,root):
    need(d['version']==VERSION and d['mode'] in ['内部','商务'],'版本或场型不匹配')
    for k in ['title','id','project','scope','missing','summary','focus','next','risk','boundary','method','cutoff','asset','question']:
        check_text(d[k])
    ev,meta=sources(d,root)
    actions=tasks(d); prior=history(d,root,actions)
    cited={}
    def ref(key):
        need(key in ev,'未知原文行 '+key)
        cited[key]=True
        sid,a,b,who,msg=ev[key]
        addr=fmt(a) if a is not None else '行'+key[1:]
        return f'<a class="ref" href="#e-{key}" title="{esc(msg[:100])}">{key} · {addr}</a>'
    def refs(ids):
        need(bool(ids.strip()),'证据为空')
        return '<span class="refs">'+' '.join(ref(k) for k in ids.split())+'</span>'
    def badge(text):
        color={'建议待认领':'blue','待确认':'org','已暂停':'gray','已撤回':'gray','已交付':'grn','已议定':'grn','口头认领':'org','P0':'red','P1':'org','P2':'gray'}.get(text,'gray')
        return f'<span class="tag t-{color}">{esc(text)}</span>'
    def table(header,body,widths=None):
        need(body and all(len(r)==len(header) for r in body),'空表或列数不一致')
        cols=''.join(f'<col style="width:{x}%">' for x in (widths or []))
        return '<div class="tablewrap"><table><colgroup>'+cols+'</colgroup><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in header)+'</tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td data-title="{esc(h)}">{x}</td>' for h,x in zip(header,row))+'</tr>' for row in body)+'</tbody></table></div>'
    def grid(items):
        return '<div class="grid">'+''.join(f'<div class="kpi"><div class="v">{esc(x)}</div><div class="k">{esc(y)}</div></div>' for x,y in items)+'</div>'
    def box(text,cls='callout'):
        return f'<div class="{cls}">{text}</div>'
    def details(title,text):
        return '<details><summary>'+esc(title)+'</summary>'+text+'</details>'
    titles=['会议目标与实际进展','事实底账','断点与可能原因','各方诉求与分歧','待交付物','认领与下一步','下次会议口径','下一场只验一件事']
    if d['mode']=='商务':
        titles[0]='洽谈目标与实际进展';titles[3]='客户信号与异议';titles[6]='话术与边界'
    ids=['L0','L1','L2','L3','05','06','07','08']
    blocks=[]
    def card(content):
        i=len(blocks); key=ids[i]
        blocks.append(f'<section id="c{key}" class="card"><div class="sec-t"><span class="sec-n">{key}</span><h2>{titles[i]}</h2></div>{content}</section>')
    def flat(key,head,widths):
        return table(head,[[*(esc(c) for c in r[:-1]),refs(r[-1])] for r in rows(d,key,len(head))],widths)
    total=sum(s['count'] for s in meta.values())
    length=fmt(sum(s['duration'] for s in meta.values())) if all(s['duration'] for s in meta.values()) else '未测'
    nums=rows(d,'numbers',5,True)
    lead=box('<b>材料与用途</b>　'+esc(d['scope'])+'<br><b>证据缺口</b>　'+esc(d['missing'])+'<br><b>统计方法</b>　'+esc(d['method'])+f' 本次选取 {len(nums)} 条数字记录。<br><b>内部复盘</b>　全篇不外发。对外材料另行核验、审批。','declare')
    lead+=box('<div class="lb">本次判断</div><p>'+esc(d['summary'])+' <strong class="hit">'+esc(d['focus'])+'</strong></p>'+refs(d['basis']),'verdict')
    card(flat('goals',['议题','会中可确认','还不能确认','回查'],[16,34,30,20]))
    srcrows=[]; tracks=[]; gaprows=[]
    for sid,s in meta.items():
        duration=s['duration']
        srcrows.append([esc(sid+' · '+s['label']),f'<a href="{quote(s["file"])}">{esc(s["file"])}</a>',str(s['count']),fmt(duration) if duration else '未测',fmt(s['last']) if s['last'] else '未测'])
        seg=rows(d['sources'][sid],'segments',3)
        bounds=[]; linebounds=[]
        for start,name,key in seg:
            need(key.startswith(sid) and key in ev,'主题来源不符')
            need(start=='0' or (start in ev and start.startswith(sid)),'主题起点串场或缺失')
            startline=0 if start=='0' else int(start[1:])
            need((not linebounds and start=='0') or (linebounds and startline>linebounds[-1]),'主题起点重复或倒序')
            linebounds.append(startline)
            if duration:
                a=0 if start=='0' else ev[start][1]
                need(start=='0' or start.startswith(sid),'时间轴串场')
                need((not bounds and a==0) or (bounds and bounds[-1]<a<duration),'时间轴断裂或次序错误')
                bounds.append(a)
        if duration:bounds.append(duration)
        for j,(start,name,key) in enumerate(seg):
            interval='未测'
            need(linebounds[j]<=int(key[1:]) and (j+1==len(seg) or int(key[1:])<linebounds[j+1]),'主题引用跨越段落 '+key)
            if duration:
                a,b=bounds[j:j+2]; interval=fmt(a)+' – '+fmt(b)
                need(a<=ev[key][1]<b,'主题引用在所标区间外 '+key)
            tracks.append([esc(sid),interval,esc(name),ref(key)])
        for a,b in s['gaps']:gaprows.append([sid,fmt(a)+' – '+fmt(b),fmt(b-a)])
    facts=grid([(length,'录音合计 · 分:秒'),(total,'索引发言段 / 原文行'),(len(nums),'入账数字记录 · 非全量'),(len(gaprows) if all(z['duration'] for z in meta.values()) else '未测','至少 30 秒无转写区间')])
    facts+=table(['场次','原始转写','记录数','录音长度','末段止于'],srcrows,[20,38,12,15,15])
    facts+=details('两场主题时间轴' if len(meta)==2 else '主题时间轴',table(['场次','录音位置','主题 · 区间含空档，分界为复盘归纳','示例'],tracks,[9,25,46,20]))
    if gaprows:
        totals='　'.join(sid+' 场 '+str(len(s['gaps']))+' 段' for sid,s in meta.items() if s['duration'])
        facts+=details('转写空档 · '+totals+'　不据此认定静音或没有决议',table(['场次','起止','时长'],gaprows))
    for sid,src in d['sources'].items():
        if src.get('supplement'):
            lines=read(inside(root,src['supplement'])).splitlines()
            highlights=[]
            for n,reason in rows(src,'extra_lines',2):
                need(1<=int(n)<=len(lines),'字幕行越界')
                highlights.append([sid+' · '+n,esc(lines[int(n)-1]),esc(reason)])
            facts+=details(src['label']+' · 实时字幕抽查，未分人，仅作回听线索',table(['字幕行','自动字幕原文','需核对'],highlights,[15,42,43]))
    if any(z['duration'] for z in meta.values()):
        facts+=box('时间从录音起点计算，区间含未转写部分。分人标签不能确认真人身份。'+('原稿秒数为 60.0 时按进位展示。' if any(z['roll'] for z in meta.values()) else ''),'note')
    else:facts+=box('没有录音时长依据，完整空档与净时长均未测。','note')
    nrows=[]; seen=set()
    for what,token,key,kind,verify in nums:
        need(key in ev and token in ev[key][-1] and (key,token) not in seen,'数词与原文不匹配或重复 '+key)
        seen.add((key,token))
        need(kind in ['口述','转述','举例','提议','更正'],'数字分类错误')
        proof_id=d.get('number_proofs',{}).get(key+'|'+token)
        if proof_id:need(proof_id in d.get('documents',{}),'未找到独立书证')
        status=(' · 参照 '+proof_id) if proof_id else ' · 待核'
        nrows.append([esc(what),esc(token),ref(key),esc(kind)+status,esc(verify)])
    need(set(d.get('number_proofs',{}))<={k+'|'+t for k,t in seen},'书证未绑定数字行')
    if nums:
        facts+='<h3>关键数字逐条核对</h3>'+table(['对象','原文数词','位置','性质','核实前的边界'],nrows,[18,17,19,14,32])
    else:facts+=box('本次未选取数字，原因见统计方法。')
    if d.get('documents'):
        facts+=details('书面依据 · 范围限所列事项，不替代人工核证',table(['编号','来源','页码或行号','核对结果'],[[k,esc(v['file']),esc(v['locator']),esc(v['finding'])] for k,v in d['documents'].items()]))
    facts+=box('<b>对外红线</b>　'+esc(d['risk'])+refs(d['risk_refs']),'warn')
    card(facts)
    chain='<div class="chain">'
    reasons=rows(d,'analysis',3)
    for i,(claim,meaning,keys) in enumerate(reasons):
        chain+=box(f'<span class="idx">{i+1}</span><b>{esc(claim)}</b>　{esc(meaning)}'+box(refs(keys),'why'),'node root' if i==0 else 'node')
    chain+='</div>'+box('<b>需要排除的另一种解释</b>　'+esc(check_text(d['alternative']))+refs(d['alternative_refs']))
    card(chain)
    quotes=''
    for key,text,meaning in rows(d,'quotes',3,True):
        need(key in ev and text in ev[key][-1],'引语不属于指定原文 '+key)
        quotes+=box('<p>“'+esc(text)+'”</p>'+box(ref(key)+'　'+esc(meaning),'src'),'quote')
    card(quotes+flat('signals',['焦点','原文支持的诉求','仍需核实','依据'],[15,34,31,20]))
    items=[]; top=[]; known=set()
    for key,level,name,limit,act in rows(d,'deliverables',5,True):
        need(key not in known and re.fullmatch('M[0-9]{2,4}',key) and level in ('P0','P1','P2') and act in actions,'材料编号、优先级或行动引用有误')
        known.add(key)
        if level=='P0': top.append((key,name))
        _,state,_,owner,due,test,keys=actions[act]
        items.append([f'<span id="{key}">{key}</span> '+badge(level)+'<br><b>'+esc(name)+'</b>',esc(limit)+refs(keys),f'<a href="#{act}">{act}</a> '+esc(state)+'<br>'+esc(owner)+'<br><span class="when">时点 · '+esc(due)+'</span>',esc(test)])
    if not top:check_text(d['no_p0'])
    gate=' · '.join(f'<a href="#{k}">{k} {esc(n)}</a>' for k,n in top) if top else esc(d['no_p0'])
    card(box('<b>现有材料与检索范围</b>　'+esc(d['asset'])+refs(d['asset_refs']))+
         box('<b>建议的 P0 条件</b>　'+gate,'gate')+
         (table(['优先级 / 材料','现状与边界','关联行动 / 时点','建议验收'],items,[20,28,25,27]) if items else ''))
    track=[]
    replies=Counter(a[1] for a in actions.values())
    counts='　·　'.join(f'{esc(k)} {n}' for k,n in replies.items())
    for key,state,item,owner,due,test,keys in actions.values():
        if state in ('已议定','口头认领','口头意向','同意另谈','已交付'):
            proof=check_text(d.get('receipts',{}).get(key,''))
            need(any(k in ev and proof in ev[k][-1] for k in keys.split()),'承诺缺原话或原话不匹配 '+key)
            if due!='未约定':need(any(due in ev[k][-1] for k in keys.split()),'期限必须是原文连续片段 '+key)
        track.append([f'<span id="{key}">{key}</span><br>'+badge(state),esc(item)+refs(keys),esc(owner)+'<br><span class="when">时点 · '+esc(due)+'</span>',esc(test)])
    taskhtml=box('原话认领仅说明发言时作出表示。验收栏为复盘建议。标为建议的动作和时点须另行确认。','note')
    if counts: taskhtml=box('<b>行动分类</b>　'+counts)+taskhtml
    if prior:
        taskhtml+='<h3>上次行动回看</h3>'+table(['编号','上次事项','本次变化','依据'],[[k,esc(it),esc(st+' · '+why),refs(ks) if ks!='无' else '本场无记录'] for k,it,st,why,ks in prior])
    if track:
        for label,statuses in [('会上已有回应',['口头认领','口头意向','同意另谈','已议定','已交付']),('尚未确认或已变更',['待确认','已暂停','已撤回']),('复盘建议 · 尚未认领',['建议待认领'])]:
            group=[row for row,a in zip(track,actions.values()) if a[1] in statuses]
            if group:taskhtml+='<h3>'+label+'</h3>'+table(['编号 / 状态','事项与依据','发言或责任口径 / 时间','建议验收'],group,[15,33,24,28])
    else:taskhtml+=esc(check_text(d['no_actions']))
    card(taskhtml)
    card(flat('language',['场景','应避免的推断','下一次可追问','根据'],[14,29,38,19])+box('<b>使用边界</b>　'+esc(d['boundary']),'warn'))
    need(len(rows(d,'result',2))==4,'须四格定性')
    card(grid(d['result'])+box('<b>'+esc(d['question'])+'</b><br>'+esc(d['next']))+box('<b>同一份 P0 清单</b>　'+gate,'gate')+refs(d['next_refs']))
    links=''.join(f'<a href="#c{k}">{k} {s}</a>' for k,s in zip(ids,['目标','事实','诊断','分歧','材料','行动','口径','验收']))
    appendix=[]
    for k in sorted(cited,key=lambda s:(s[0],int(s[1:]))):
        sid,a,b,who,msg=ev[k]; s=meta[sid]
        info=f'{k}　{esc(s["label"])} · 第 {k[1:]} 行'
        if a is not None:info+=f' · {fmt(a)}–{fmt(b)} · {who}'
        audio=f'<a href="{quote(s["audio"])}#t={a/10:.1f},{b/10:.1f}">听该段</a>' if s['audio'] else ''
        appendix.append(f'<details id="e-{k}"><summary>{info}</summary><p>{esc(msg)}</p>{audio}　<a href="#c06">行动表</a></details>')
    data={'title':esc(d['title']),'meta':esc(d['cutoff']+'　｜　'+d['mode']+'复盘　｜　'+d['id']),'lead':lead,'style':read(ASSETS/'style.css'),'cards':'\n'.join(blocks),'nav':links,'proof':'\n'.join(appendix),'num':str(len(cited))}
    return re.sub(r'\{\{(\w+)\}\}',lambda m:data[m[1]],read(ASSETS/'template.html'))

class DOM(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack=[]; self.cards=[]; self.anchor=set(); self.ids=set();self.count=Counter()
    def handle_starttag(self,tag,attrs):
        a=dict(attrs); css=a.get('class','').split()
        if tag not in ('meta','br','hr','col','link'): self.stack.append(tag)
        if 'id' in a:
            need(a['id'] not in self.ids,'重复标识');self.ids.add(a['id'])
        if 'card' in css:self.cards.append(a['id'])
        for key in css:self.count[(self.cards[-1] if self.cards else '',key)]+=1
        if tag=='a' and a['href'].startswith('#'):self.anchor.add(a['href'][1:])
    def handle_endtag(self,tag):
        need(self.stack and self.stack.pop()==tag,'HTML 闭合错误 '+tag)
    def verify(self,text):
        self.feed(text);self.close()
        need(not self.stack and self.cards==['c'+k for k in 'L0 L1 L2 L3 05 06 07 08'.split()],'HTML 骨架错误')
        need(self.anchor<=self.ids,'引用跳转失效')
        for k,cls,n in [('cL1','kpi',4),('c08','kpi',4),('cL1','warn',1),('c07','warn',1),('cL2','root',1)]:
            need(self.count[k,cls]==n,'卡片项目数量错误 '+k+' '+cls)
        need(self.count['cL3','quote']==self.count['cL3','src'],'原话未配对')
        need(self.count['cL2','node']==self.count['cL2','why'],'缺诊断依据')

def check(text,d,root):
    DOM().verify(text)
    need(text==render(d,root),'成品与来源底稿重建结果不一致，请修改底稿并重建')
def write_once(path,content,replace):
    if path.exists():
        if path.read_bytes()==content:return
        need(replace and not path.is_symlink(),'目标已存在，请另存版本或明确重建 '+path.name)
    path.write_bytes(content)
def main():
    cli=argparse.ArgumentParser(description='meeting-review 2.0 / 只读检查默认为 HTML 同名底稿或复盘底稿目录')
    cli.add_argument('html',type=Path)
    cli.add_argument('--data',type=Path)
    cli.add_argument('--build',action='store_true')
    cli.add_argument('--replace',action='store_true')
    args=cli.parse_args()
    h=args.html.absolute();root=h.parent
    need(h.suffix=='.html' and not h.is_symlink(),'只支持独立 .html 文件')
    data=args.data or h.with_suffix('.json')
    if not data.exists() and not args.data:data=root/'复盘底稿'/h.stem.replace('_复盘_','_')/'review.json'
    need(data.suffix=='.json' and data.is_file(),'缺 V2 证据底稿，不能按 V2 验收旧稿')
    d=json.loads(read(data))
    csvfile=data.with_name(data.stem+'_行动台账.csv')
    if args.build:
        need(not h.exists() or not args.replace or '会议复盘　/　V2' in read(h),'拒绝覆盖旧版或无关文件')
        need(not data.is_symlink() and not csvfile.is_symlink(),'底稿或台账不得为符号链接')
        sources(d,root,True)
        output=render(d,root)
        check(output,d,root)
        need(not h.exists() or args.replace or read(h)==output,'已存在 HTML，另存或明确 --replace')
        write_once(csvfile,ledger_csv(tasks(d)),args.replace)
        updated=(json.dumps(d,ensure_ascii=False,indent=2)+'\n').encode('utf8')
        if not data.is_symlink() and json.loads(read(data))!=d:write_once(data,updated,True)
        write_once(h,output.encode('utf8'),args.replace)
    check(read(h),d,root)
    need(csvfile.read_bytes()==ledger_csv(tasks(d)),'行动台账与底稿不符')
    print(f'PASS V2 结构、来源、引用、数字片段、时间轴、任务和成品一致 | {len(d["sources"])} 场 {len(d["actions"])} 项行动 {len(d["numbers"])} 条选取数字 | 语义与身份须另审')
if __name__=='__main__':
    try:main()
    except (ValueError,KeyError,IndexError,TypeError,OSError,wave.Error) as e:
        print('FAIL',e);sys.exit(1)

