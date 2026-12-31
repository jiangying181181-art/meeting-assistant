"""会议助手的本场交接单。只管理文件、校验来源与发布，不联网，不加载模型。"""
from __future__ import annotations
import argparse, contextlib, ctypes, datetime, hashlib, html, json, os, re, sys, tempfile, uuid, wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
sys.path[:0] = [str(HERE), str(BASE), str(BASE / '会后处理')]
from paths import RECORDINGS_DIR
from session_names import clean_title, folder_name, valid_session

ROOT = Path(RECORDINGS_DIR).resolve()
MARK = Path('会后整理/云端交接.json')
GUIDE = MARK.with_name('操作手册.html')
from cloud_publish import HOSTS, other, paths, public_transaction
from evidence_checks import check_task, evidence_issues
RAW = MARK.with_name('云端原始转写.json')
TEXT = Path('云端逐字稿.md')
HOME = MARK.with_name('会议纪要.html')
AUDITED_HOME = MARK.with_name('精审纪要.html')
PHASES = {'new':'等待领取', 'work':'已领取，等待云端逐字稿', 'text':'待整理',
          'compose':'正在整理成品', 'done':'已归档'}
ROLES = {'organize':('new','work','text','compose'), 'audit':('done',), 'review':('done',), 'all':tuple(PHASES)}
DAILY=tuple(HOSTS)
KEY = re.compile('[0-9]{4}-[0-9]{4}-[0-9A-F]{8}')

def materials(organizer):
    normal=paths(Path(),organizer=organizer)
    return {'draft':normal['minutes'].with_name('纪要初稿.md'),
            'blind':normal['minutes'].with_name('独立核对.md'),
            'clean':normal['minutes'].with_name('清洗记录.md'),
            'normal':normal}

def prompt(key, who='w', *, portable=False):
    actor={'w':'WorkBuddy','d':'豆包工作'}[who]
    skill={'w':'.codebuddy','d':'.doubao'}[who]+'/skills/meeting-organize/SKILL.md'
    if who=='d':
        # 仅现场按 D 时带入实际项目位置。手册可随整个项目移动，不嵌入机器路径。
        project='解压后的「会议记录」项目' if portable else f'项目根目录「{BASE}」'
        return (f'整理会议 {key}。豆包工作试用，请先选用 meeting-organize。禁止读取日历、日程、聊天和其他会议。'
                f'在本地电脑模式打开{project}，先读取该目录下的「{skill}」和 AGENTS.md。'
                f'按技能交接入口执行 pick {key} --role organize --actor doubao，核对编号并只处理该场返回的 meeting.wav。'
                '已领取的任务按原进度续办，禁止重复转写。仅用 MediaKit 云端转写和同端独立子任务盲核，完成对照、八卡复盘与归档，只交付会议报告。'
                '无法读取技能、录音或进行独立复核时说明具体原因并暂停，不使用本机模型或实时字幕。')
    return f'整理会议 {key}。请用 {actor} 读取本项目根的 AGENTS.md 和 {skill}，只处理本场。用本端云端转写、独立子任务复核并归档，只给我会议报告。'

def check_path(sess, rel):
    path=sess/rel
    if path.resolve()!=path or path.is_symlink() or not path.is_relative_to(sess):
        raise ValueError('本场文件路径异常，停止处理')
    return path

def digest(file):
    with file.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()

def atomic(path, data, *, create=False):
    path.parent.mkdir(exist_ok=True,parents=True)
    out=tempfile.NamedTemporaryFile('w',encoding='utf-8',dir=path.parent,suffix='.part',delete=False)
    tmp=Path(out.name)
    try:
        with out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if create:
            if os.name=='nt': tmp.rename(path)
            else: os.link(tmp,path)
        else: tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)

def save(sess, data, *, create=False):
    data['updated']=datetime.datetime.now().isoformat(timespec='seconds')
    atomic(check_path(sess,MARK),json.dumps(data,ensure_ascii=False,indent=2)+'\n',create=create)

def guide(key, note):
    title='会后操作手册'
    commands=[]
    for who,label,body in [
        ('w','WorkBuddy','在 WorkBuddy 打开解压后的「会议记录」项目，使用本端云端转写。若提示消耗积分，请先核对本场录音。'),
        ('d','豆包工作（试用）','在豆包工作「本地电脑」模式打开解压后的「会议记录」项目，先选 meeting-organize 技能，再发送下方带编号的口令。仅说「整理会议」可能打开日历，无法保证自动选中技能。若找不到技能，先确认是否已安装。使用 MediaKit 上传 meeting.wav 做云端转写，单文件最长三小时。需要带时间戳和说话人的完整结果。')]:
        commands.append(f'<section><h2>{label} · 本场口令</h2><p>{body}</p><div>{html.escape(prompt(key,who,portable=True))}</div></section>')
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · {key}</title><style>
body{{margin:3rem auto;max-width:47rem;padding:0 1.2rem;background:#f2f6f7;color:#18354a;font:17px/1.7 'Microsoft YaHei',sans-serif}}h1,h2{{line-height:1.35}}h2{{font-size:1.14rem;margin:0}}section{{background:white;border:1px solid #d1dfe3;border-radius:14px;margin:18px 0;padding:22px}}div{{background:#e4f5ee;padding:14px;overflow-wrap:anywhere;color:#125846;user-select:all}}a{{color:#095c94}}small{{color:#436377}}</style>
<small>会议助手　/　{key}</small><h1>录音已保存，按所选平台整理本场会议</h1>
<p>{html.escape(note)}</p><p><a href="../meeting.wav">核对本场录音</a>　·　<a href="../../../会后处理/使用说明.md">完整说明</a></p>
<p>WorkBuddy 可直接发送「整理会议」。豆包工作试用时先选 meeting-organize，再发送本场口令。只选一个平台，已领取的场次由原平台续办。转写已提交就不要重发。由同端独立核对、对照后完成纪要、八卡复盘和行动台账，写入本项目会议索引。无法独立复核时等待复核，不发布。归档后按 R 看会议报告。</p>
<p>点击浅绿色文字选中，按 Ctrl+C 复制。回车保存不会自动上传。黑窗口可关闭。</p>
{''.join(commands)}
<small>保留原声。若云端转写失败，就在该任务内解决后继续。会后整理不用本机模型和实时字幕。数字、姓名、承诺以原话和核实结果为准。</small></html>"""

def register(sess, note, auto_name):
    sess=Path(sess).absolute()
    if not valid_session(sess.name) or sess.resolve()!=sess or (sess/MARK).exists() or (sess/MARK.with_name('任务.json')).exists():
        raise ValueError('只接受新保存的独立场次')
    wav=check_path(sess,'meeting.wav')
    with wave.open(str(wav),'rb') as w:
        n=w.getnframes()
        if n<=0 or (w.getframerate(),w.getnchannels(),w.getsampwidth())!=(16000,1,2):
            raise ValueError('本场音频为空或格式异常')
        w.setpos(n-1)
        if len(w.readframes(1))!=2:raise ValueError('音频未完整保存')
    key=sess.name[5:10].replace('-','')+'-'+sess.name[11:15]+'-'+uuid.uuid4().hex[:8].upper()
    data=dict(schema=3,id=key,phase='new',daily_client='workbuddy',original=sess.name,auto_name=bool(auto_name),
              seconds=n/16000,sha256=digest(wav),record=note,created=datetime.datetime.now().isoformat(timespec='seconds'))
    atomic(check_path(sess,GUIDE),guide(key,note),create=True)
    save(sess,data,create=True)
    return data

def entries(root, *, isolate=False):
    if not root.is_dir():return
    for s in root.iterdir():
        if not valid_session(s.name) or not s.is_dir():continue
        try:
            if s.resolve()!=s:continue
            marker=check_path(s,MARK)
            if not marker.is_file():continue
            data=json.loads(marker.read_text('utf-8-sig'))
            if (not isinstance(data,dict) or data.get('schema')!=3 or data.get('daily_client') not in DAILY or not KEY.fullmatch(str(data.get('id','')))
                or data.get('phase') not in PHASES or data.get('original','')[:15]!=s.name[:15]
                or not isinstance(data.get('locked',{}),dict)
                or data.get('organizer',data['daily_client'])!=data['daily_client'] or data.get('auditor') is not None
                or (data['phase']=='new' and any(k in data for k in ('organizer','submitted_task','tool_task','source_receipt','result','blind_review')))
                or (data['phase']!='new' and data.get('organizer') not in HOSTS)
                or (data.get('auditor') is not None and data['auditor']!=other(data.get('organizer')))):
                raise ValueError('格式错误')
        except (OSError,ValueError,TypeError) as exc:
            msg=f'交接单异常，请核查 {s/MARK}（{exc}）'
            if not isolate:raise ValueError(msg+'。请使用正常场次的完整编号。') from exc
            print(msg,file=sys.stderr)
            continue
        yield s,data

def choose(root,key='',role='all'):
    if key and not KEY.fullmatch(key):raise ValueError('场次号格式不正确')
    hits=[(s,d) for s,d in entries(root,isolate=bool(key)) if (d['id']==key if key else
          d['phase'] in ROLES[role] and (role!='audit' or (d.get('edition')=='standard' and 'daily_client' not in d)))]
    if not hits:raise ValueError('没有本步骤可处理的交接单。先完成上一阶段，勿从历史文件猜测场次。')
    if len(hits)!=1:raise ValueError('有多场，请按编号选定一场：'+' / '.join(d['id']+' '+s.name for s,d in hits))
    return hits[0]

def locate(sess,key):
    if (sess/MARK).is_file() and check_path(sess,MARK).is_file():
        data=json.loads((sess/MARK).read_text('utf-8-sig'))
        if data['id']==key:return sess,data
    return choose(sess.parent,key)

def check_role(d,role,actor):
    if role in ('review','all'):return
    if role!='organize' or actor not in DAILY:
        raise ValueError('请在 WorkBuddy 或豆包工作中执行整理会议，同端独立复核。')
    owner=d.get('organizer')
    if owner and owner!=actor:
        raise ValueError(f'本场已由 {HOSTS[owner]} 领取，不能跨端重复处理。')

def summary(s,d):
    label='等待 WorkBuddy 或豆包工作领取' if d.get('daily_client') and d['phase']=='new' else PHASES[d['phase']]
    result={**d,'folder':str(s),'audio':str(s/'meeting.wav'),'raw':str(s/raw_path(d))}
    if 'daily_client' in d:
        result['available_clients']=list(DAILY) if d['phase']=='new' else [d['organizer']]
    owner=d.get('organizer')
    if owner in HOSTS:
        result['standard_dir']=str(paths(s,organizer=owner)['minutes'].parent)
        label=HOSTS[owner]+' '+label
        if d.get('edition')=='standard':label=HOSTS[owner]+' 标准版已归档'
        if d.get('edition')=='audited':label=f"{HOSTS[owner]} 标准版与 {HOSTS[other(owner)]} 精审版均已归档"
        result['blind_file']=str(s/materials(owner)['blind'])
        result['transcript']=str(s/TEXT)
        if d.get('schema')==3 and d['phase']=='text':
            label=HOSTS[owner]+(' 独立稿已锁定，待整理对照' if d.get('blind_review') else ' 待复核，请启动同端独立子智能体')
        if d.get('result',{}).get('report'):
            result['report']=d['result']['report']
    result['state']=label
    return result

@contextlib.contextmanager
def lock(key):
    # 内核句柄随进程退出而释放。改名时不占用会议目录。
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.CreateMutexW.restype=ctypes.c_void_p
    k.CreateMutexW.argtypes=(ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p)
    handle=k.CreateMutexW(None,0,'Local\\MeetingCloud_'+key)
    if not handle: raise ctypes.WinError(ctypes.get_last_error())
    try:
        if ctypes.get_last_error()==183:raise ValueError('本场正在交接，请勿重复操作')
        yield
    finally:k.CloseHandle(ctypes.c_void_p(handle))

def raw_path(d):
    if d.get('schema')==1 and d.get('organizer')=='workbuddy':return Path('WorkBuddy会议整理/AudioTranscribe.json')
    return RAW

def confirm(s,d):
    if digest(check_path(s,'meeting.wav'))!=d['sha256']:raise ValueError('音频版本已变化，停止交接')
    if d['phase']=='new':return
    m=materials(d['organizer'])
    allowed={p.as_posix() for p in (TEXT,raw_path(d),m['draft'],m['clean'],m['blind'],*m['normal'].values())}
    for rel,expected in d.get('locked',{}).items():
        if rel not in allowed:raise ValueError('交接清单含异常路径')
        if digest(check_path(s,rel))!=expected:raise ValueError('已交接文件发生变化，请核查 '+rel)

def freeze(s,d,*files):
    for path in files:
        d.setdefault('locked',{})[path.as_posix()]=digest(check_path(s,path))

def check_anchors(s,d,*files):
    for rel in files:
        text=check_path(s,rel).read_text('utf-8-sig')
        nums=re.findall(r'[\[【]A([0-9]+)[\]】]',text)
        if not nums or any(n.startswith('0') or not 1<=int(n)<=d['source']['lines'] for n in nums):
            raise ValueError(f'{rel} 应包含本场有效证据编号，如 [A1]，且不得有越界行号')

def anchors(s,d,*files):
    check_anchors(s,d,*files)
    freeze(s,d,*files)

def title_move(s,d,title):
    if not d['auto_name'] or not title or s.name!=d['original']:return s
    short=clean_title(title)
    if not short:raise ValueError('自动名称无有效文字')
    for i in range(1,1001):
        target=s.with_name(folder_name(s.name[:15],short,i))
        if s==target:return s
        if target.exists():continue
        try:
            s.rename(target)
            return target
        except FileExistsError:continue
        except PermissionError as exc:
            raise ValueError('会议目录被占用，请退出该目录后重试 ready。原音及初稿已保存。') from exc
    raise ValueError('同名场次过多')

def review_token(value,d):
    token=value.strip()
    if (not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.:@-]{5,159}',token)
            or re.fullmatch(r'(?i)(?:agent[-_.:]?)?(?:test|unknown|dummy|reviewer|sample|example|placeholder|pending|0+)',token)
            or token.lower() in {'self','unknown','none','null','test','agent','reviewer','id','placeholder','n.a','pending',
                *(str(d.get(k,'')).lower() for k in ['id','sha256','tool_task'])}
            or token.lower() in d.get('locked',{}).values()):
        raise ValueError('待复核，请提供同端独立子任务的实际标识，不能用主任务、场次号或文件指纹代替')
    return token

def check_blind(s,d,m):
    if d['schema']!=3:return
    record=d.get('blind_review',{})
    expected=d.get('locked',{}).get(m['blind'].as_posix())
    if (not expected or not record or record.get('sha256')!=expected or record.get('actor')!=d['organizer']
            or not review_token(record.get('id',''),d)):
        raise ValueError('待复核，须由同端独立子智能体先核对本场逐字稿，再登记并锁定独立稿')
    if digest(check_path(s,m['blind']))!=expected:
        raise ValueError('独立稿与已登记版本不符')

def _require_sources(s,d,files):
    if d['schema']!=3:return
    if not d.get('source_receipt',{}).get('raw_sha256'):
        raise ValueError('缺少原始转写接收记录')
    issues=evidence_issues(s,d,files)
    if issues:raise ValueError('交接未完成。'+' '.join(issues))
    checks=files['audit'].read_text('utf-8-sig')
    section=re.search(r'(?ms)^##[ \t]+审查差异[^\n]*\n(.*?)(?=^##[ \t]+|\Z)',checks)
    if (not section or not all(word in section[1] for word in ('初稿','独立核对','裁决'))
            or not re.search(r'[\[【]A[1-9]\d*[\]】]',section[1])):
        raise ValueError('核对记录须有“## 审查差异”，写明初稿、独立核对、裁决及本场 [A行号]，一致也须有依据')
    if json.loads(files['data'].read_text('utf-8-sig')).get('id')!=d['id']:
        raise ValueError('复盘底稿编号与本场交接单不一致')

def _receive(raw, original):
    """仅接收明确指定的本场导出文件。以字节复制，拒绝改写已有文件。"""
    from cloud_publish import _safe,_publish_once
    source=Path(original).absolute()
    if source.suffix.lower()!='.json' or str(source).startswith('\\\\') or source==raw:
        raise ValueError('请提供独立的本机本场云端 JSON 原件')
    _safe(source)
    from cloud_source import _read
    _read(source)
    fingerprint=digest(source)
    _safe(raw,output=True)
    _publish_once(raw,source.read_bytes())
    if digest(raw)!=fingerprint or digest(source)!=fingerprint:
        raise ValueError('转写导出文件在接收期间变化，不能作为来源')
    return fingerprint

@contextlib.contextmanager
def _received(raw,original):
    # 出错时只回收本次新建、字节未变的原件副本。外部原件和既有材料永不删除。
    prior=raw.exists()
    actual=_receive(raw,original)
    try:yield actual
    except Exception:
        if not prior and raw.resolve()==raw and raw.is_file() and digest(raw)==actual:raw.unlink()
        raise

def act(operation,key,*,root=ROOT,title='',audio_sha='',task='',vault=None,actor=None,review_id='',input_json='',annotations=()):
    if operation not in ('begin','submitted','source','blind','ready','finish','verify'):raise ValueError('不支持的操作')
    if not KEY.fullmatch(key):raise ValueError('请使用交接单中的完整编号')
    extra=lock('AudioTranscribe' if operation!='blind' else 'RegisterChild') if operation in ('submitted','source','blind') else contextlib.nullcontext()
    with lock(key),extra,contextlib.ExitStack() as stack:
        s,d=choose(root,key)
        state=d['phase']
        role='audit' if operation in ('audit','compare','finish-audit') else 'review' if operation in ('verify','report') else 'organize'
        check_role(d,role,actor)
        confirm(s,d)
        if state=='new' and operation!='begin':raise ValueError('请先确认整理方再领取场次')
        owner=d.get('organizer',actor)
        m=materials(owner)
        normal=m['normal']
        if operation in ('finish','finish-audit','report'):
            stack.enter_context(public_transaction(s,d,vault))
        if operation=='begin' and state=='new':
            if actor=='doubao' and d['seconds']>10800:
                raise ValueError('豆包工作单文件最多三小时。本场尚未领取，请选择支持该时长的云端工具。')
            check_path(s,normal['minutes'].parent).mkdir(exist_ok=True)
            if 'daily_client' in d:
                d['daily_client']=actor
            d.update(phase='work',organizer=actor,schema=3)
        elif operation=='submitted' and state=='work' and 'daily_client' in d:
            # 异步转写先登记任务号，客户端意外退出也能按原编号续查。
            if audio_sha!=d['sha256'] or not re.fullmatch(r'[\w.:@-]{1,160}',task):
                raise ValueError('请核对本场音频 SHA-256 并登记实际云端转写任务编号')
            check_task(task,audio_sha,'')
            if d.get('submitted_task') and d['submitted_task']!=task:
                raise ValueError('已登记其他任务，保留原任务，不能覆盖或重复提交')
            for prev,info in entries(root,isolate=True):
                if prev!=s and task in (info.get('tool_task'),info.get('submitted_task')):
                    raise ValueError('此任务已登记在其他场次，请核查')
            d['submitted_task']=task
        elif operation=='source' and state=='work':
            if audio_sha!=d['sha256'] or (task and not re.fullmatch(r'[\w.:@-]{1,160}',task)):
                raise ValueError('请核对本场音频 SHA-256 并登记实际云端转写任务编号')
            from cloud_source import convert
            raw=check_path(s,raw_path(d))
            original=stack.enter_context(_received(raw,input_json)) if input_json else None
            fingerprint=digest(raw)
            if actor=='doubao' and (not task or task.lower()==fingerprint):
                raise ValueError('豆包工作需要 MediaKit 原始任务编号，请用 --task 登记')
            if d.get('submitted_task') and d['submitted_task']!=task:
                raise ValueError('原始结果与已登记任务不一致，请核对本场转写')
            task=task or fingerprint
            check_task(task,d['sha256'],fingerprint)
            d['source_receipt']={'kind':'export_hash' if task.lower()==fingerprint else 'provider_task',
                                 'raw_sha256':fingerprint}
            if original:d['source_receipt']['original_sha256']=original
            used=set()
            for other,info in entries(root,isolate=True):
                if other!=s:used.add(info.get('locked',{}).get(TEXT.as_posix()))
                if other!=s and (info.get('locked',{}).get(raw_path(info).as_posix())==fingerprint or task in (info.get('tool_task'),info.get('submitted_task'))):
                    raise ValueError('此原生结果或工具调用已登记在其他场次，请核查，勿重复转写')
            metadata={}
            d['source']=convert(raw,check_path(s,TEXT),d['seconds'],used=used,task=task,actor=actor,metadata=metadata)
            if digest(raw)!=fingerprint:raise ValueError('原始转写在转换时变化，请核查')
            d['tool_task']=task
            d['source_format']=metadata.pop('source_format')
            d['source_receipt'].update(metadata)
            freeze(s,d,raw_path(d),TEXT)
            d['phase']='text'
        elif operation=='blind' and state=='text' and d['schema']==3:
            if d.get('blind_review'):raise ValueError('已经有独立稿，不可重复登记')
            token=review_token(review_id,d)
            for prev,info in entries(root,isolate=True):
                if prev!=s and str(info.get('blind_review',{}).get('id','')).casefold()==token.casefold():
                    raise ValueError('该独立子任务标识已在其他场次登记，请核对真实子任务')
            if any(check_path(s,rel).exists() for rel in (m['clean'],m['draft'],*normal.values())):
                raise ValueError('整理稿已经存在，不能事后补登记独立盲核。保留现有文件，请先核查。')
            path=check_path(s,m['blind'])
            if path.stat().st_nlink>1:raise ValueError('独立稿不能是其他文件的硬链接')
            anchors(s,d,m['blind'])
            body=path.read_text('utf-8-sig')
            if len(re.sub(r'[\[【]A\d+[\]】]|[\W_]', '',body))<8:
                raise ValueError('独立稿缺少实际核对结论')
            d['blind_review']={'actor':actor,'id':token,'sha256':d['locked'][m['blind'].as_posix()],
                               'registered':datetime.datetime.now().isoformat(timespec='seconds')}
        elif operation=='ready' and state=='text':
            check_blind(s,d,m)
            anchors(s,d,m['clean'],m['draft'])
            if d['schema']==3:
                def compact(rel):return ''.join(check_path(s,rel).read_text('utf-8-sig').split())
                if compact(m['blind'])==compact(m['draft']):
                    raise ValueError('纪要初稿与独立核对稿相同，须独立整理并对照')
            s=title_move(s,d,title)
            check_path(s,normal['data'].parent).mkdir(exist_ok=True)
            d['phase']='compose'
        elif operation=='finish' and state=='compose':
            from cloud_publish import publish
            check_blind(s,d,m)
            _require_sources(s,d,paths(s,organizer=owner))
            anchors(s,d,normal['minutes'],normal['audit'])
            d['result']=publish(s,state=d,organizer=owner,**({'vault':vault} if vault is not None else {}))
            freeze(s,d,*normal.values())
            d.update(phase='done',edition='standard')
        elif operation=='verify' and state=='done':
            verify_files(s,d,vault)
            return summary(s,d)
        else:raise ValueError('本步尚未就绪或已做过，勿重复操作。当前为 '+summary(s,d)['state'])
        save(s,d)
        return summary(s,d)

def verify_files(s,d,vault):
    from cloud_publish import _review,VAULT
    note=Path(vault or VAULT)/'10-Projects/会议纪要'/(s.name+'-会后整理.md')
    if not note.is_file() or note.resolve()!=note or str(note)!=d['result']['index']:
        raise ValueError('会议索引缺失或已移动，请核查 '+str(note))
    content=note.read_text('utf-8-sig')
    report=d['result'].get('report')
    if d['schema']==3:
        check_blind(s,d,materials(d['organizer']))
        if not report:raise ValueError('缺少会议报告')
    if report:
        page=check_path(s,'会议报告.html')
        if (str(page)!=report or not page.is_file() or page.stat().st_nlink!=1
                or digest(page)!=d['result'].get('report_sha256') or ']('+page.as_uri()+')' not in content):
            raise ValueError('会议报告或 索引入口发生变化，请核查原件')
    editions=[False,True] if d.get('edition')=='audited' else [False]
    for audited in editions:
        files=paths(s,organizer=d['organizer'],audited=audited)
        _require_sources(s,d,files)
        _review(files['html'],files['data'])
        for path in [s/TEXT]+[p for k,p in files.items() if k!='data']:
            if not path.is_file() or (not report and path.as_uri() not in content):
                raise ValueError('索引或链接失效，请核实 '+str(path))

def cli():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('operation',choices=['pick','begin','submitted','source','blind','ready','finish','verify'])
    p.add_argument('id',nargs='?',default='')
    p.add_argument('--actor',choices=list(HOSTS))
    p.add_argument('--role',choices=['organize','review','all'],default='all')
    p.add_argument('--title',default='')
    p.add_argument('--audio-sha',default='')
    p.add_argument('--task',default='')
    p.add_argument('--review-id',default='')
    p.add_argument('--input-json',default='')
    a=p.parse_args()
    if Path.cwd().resolve()!=BASE:
        raise ValueError('请在「会议记录」项目根目录执行，未读取场次或修改结果。')
    if a.operation=='pick':
        s,d=choose(ROOT,a.id,a.role)
        check_role(d,a.role,a.actor)
        confirm(s,d)
        response=summary(s,d)
    else:
        response=act(a.operation,a.id,actor=a.actor,title=a.title,audio_sha=a.audio_sha,task=a.task,review_id=a.review_id,input_json=a.input_json)
    print(json.dumps(response,ensure_ascii=False,indent=2))

if __name__=='__main__':
    try:cli()
    except Exception as exc:
        print('未完成：'+str(exc),file=sys.stderr)
        sys.exit(2)

