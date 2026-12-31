"""核验本场整理与独立核对结果、制作 V2 页面并发布单场索引。不执行任何模型。"""
from pathlib import Path
import contextlib
import contextvars
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import tempfile

PROJECT = Path(__file__).resolve().parents[2]
VAULT = PROJECT / '会议索引'
RECORDINGS = PROJECT / '会议录音文件'
HOSTS={'workbuddy':'WorkBuddy','doubao':'豆包工作'}
CHECKERS={name:PROJECT/'.codebuddy/skills/meeting-review/scripts/check_review.py' for name in HOSTS}

def other(host):
    raise ValueError('本版本要求在领取端独立复核。')

def paths(sess, *, organizer, audited=False):
    host=other(organizer) if audited else organizer
    out=sess/(HOSTS[host]+('专业精审' if audited else '会议整理'))
    data=out/'复盘底稿/review.json'
    return dict(home=sess/'会后整理'/('精审纪要.html' if audited else '会议纪要.html'),
                html=sess/('精审复盘.html' if audited else '会议复盘.html'),
                csv=data.with_name('review_行动台账.csv'), minutes=out/'会议纪要.md',
                audit=out/'核对记录.md', data=data)



def _safe(path, *, output=False):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(f'拒绝被重定向的会议文件或目录 {path}')
    if output and not path.exists():
        return
    if not path.is_file() or not path.stat().st_size:
        raise ValueError(f'会议文件缺失或为空 {path}')
    if path.stat().st_nlink > 1:
        raise ValueError(f'拒绝有多个硬链接的会议文件 {path}')


def _read(path):
    _safe(path)
    return path.read_text(encoding='utf-8-sig')


def _sources(sess, data, transcript):
    sources = data.get('sources', {})
    a = sources.get('A', {})
    if (set(sources) != {'A'} or a.get('file') != transcript.name
            or a.get('audio') != 'meeting.wav' or a.get('mode', 'timed') != 'timed'
            or 'supplement' in a or 'extra_lines' in a or data.get('documents')):
        raise ValueError('仅可使用本场 A 的云端逐字稿.md 和 meeting.wav，不接受字幕或其他材料')
    # V2 会只读递归核验 previous 的摘要和行动。只允许本场目录内的历史底稿副本。
    previous = data.get('previous')
    seen = set()
    while previous:
        name = previous['file']
        p = sess / name
        if (Path(name).is_absolute() or any(c in name for c in ':\\?#')
                or '..' in Path(name).parts or p.suffix != '.json'
                or p in seen or len(seen) >= 150):
            raise ValueError('历史底稿须为本场目录内的独立 JSON 副本，禁止循环或跨目录')
        seen.add(p)
        old = json.loads(_read(p))
        if old['project'] != data['project']:
            raise ValueError('历史底稿与当前项目不符')
        previous = old.get('previous')


def _review(html_path, data_path, *flags):
    host=next((key for key,label in HOSTS.items() if data_path.parent.parent.name==label+('专业精审' if html_path.name=='精审复盘.html' else '会议整理')),None)
    if not host:raise ValueError('未识别本版成果目录，请核对执行端')
    checker = CHECKERS[host]
    result = subprocess.run(
        [sys.executable, '-I', '-B', '-X', 'utf8', str(checker),
         str(html_path), '--data', str(data_path), *flags],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=180, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode or not result.stdout.startswith('PASS V2 '):
        raise ValueError('V2 校验失败，未发布索引。' + (result.stdout or result.stderr).strip()[:600])


def _literal(text):
    return re.sub(r'([\\\x60*_[\]~#!|])', r'\\\1', html.escape(text, quote=False))


def _publish_once(note, content, *, previous=None):
    # 在目标目录准备完整文件，用独占式发布防止覆盖已有人工笔记。
    handle = tempfile.NamedTemporaryFile(dir=note.parent, suffix='.tmp', delete=False)
    temp = Path(handle.name)
    try:
        with handle as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if previous is not None:
            if note.is_symlink() or note.resolve()!=note or not note.is_file():
                raise ValueError('原索引已移动，停止精审索引更新')
            current=note.read_bytes()
            if current==content:return
            if current!=previous:raise ValueError('原索引已被编辑，保留原件和标准版')
            temp.replace(note)
            return
        try:
            if os.name == 'nt':
                temp.rename(note)
            else:
                note.hardlink_to(temp)
        except FileExistsError:
            if note.is_symlink() or note.read_bytes() != content:
                raise FileExistsError(f'文件已存在且内容不同，已保留原件 {note}') from None
    finally:
        temp.unlink(missing_ok=True)


def _home(sess, minutes, project, lines, actions, *, organizer, audited=False, combined=False):
    """只排版定稿。方括号行号直接跳至录音，所有模型文字先转义。"""
    times = {}
    for i,line in enumerate(lines, 1):
        stamp = re.match(r'^\*\*\[(\d+):([\d.]+)-(\d+):([\d.]+)\]', line)
        if stamp:
            a,b,c,d = stamp.groups()
            times[str(i)] = f'{60*int(a)+float(b):.1f},{60*int(c)+float(d):.1f}'
    def cite(m):
        clip = times.get(m[1])
        return f'<a class="clip" href="../meeting.wav#t={clip}" target="_blank">回听 A{m[1]}</a>' if clip else m[0]
    body=[]
    for raw in _read(minutes).splitlines():
        raw=raw.strip()
        if not raw:continue
        title=re.match(r'^#{1,6}\s+(.+)',raw)
        tag='h2' if title else 'p'
        text=html.escape(title[1] if title else raw)
        text=re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>',text)
        text=re.sub(r'[\[【]A([1-9]\d*)[\]】]',cite,text)
        body.append(f'<{tag}>{text}</{tag}>')
    files=paths(sess, organizer=organizer, audited=audited)
    entries=[('八卡复盘',files['html']),('行动台账',files['csv']),('核对记录',files['audit']),
             ('逐字稿',sess/'云端逐字稿.md'),('纪要原稿',minutes)]
    if audited:entries.append(('查看标准版', paths(sess,organizer=organizer)['home']))
    nav=[(name,item.relative_to(sess).as_posix()) for name,item in entries]
    label=HOSTS[organizer]
    reviewer=HOSTS[other(organizer)] if audited else ''
    version=reviewer+' 独立精审版' if audited else label+' 标准版'
    credit=f'{label} 整理，{reviewer} 独立精审。' if audited else f'{label} 根据云端逐字稿整理并自查。'
    if combined and not audited:credit=f'{label} 整理，已完成同端独立复核与对照。'
    buttons=''.join(f'<a href="../{path}">{label}</a>' for label,path in nav)
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>会议纪要 · {html.escape(project)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><style>
*{{box-sizing:border-box}}body{{margin:auto;max-width:54rem;background:#f2f6f5;color:#143345;font:17px/1.8 'Microsoft YaHei',sans-serif;padding:2rem 1rem 4rem;overflow-wrap:anywhere}}
header{{background:#103949;color:#fff;padding:2rem;border-radius:16px}}h1{{font-size:1.55rem;line-height:1.5}}nav{{display:flex;gap:.6rem;flex-wrap:wrap}}nav a{{color:#123b3d;background:#c8f3e6;padding:.22rem .72rem;border-radius:5px;text-decoration:none}}
small{{font-size:.84rem}}main{{padding:1.4rem 1.6rem;background:white;border-radius:16px;margin-top:1rem}}h2{{font-size:1.2rem;margin:1.45rem 0 .8rem;border-left:4px solid #118b79;padding-left:.7rem}}main>:first-child{{margin-top:0}}p{{margin:.6em 0}}.clip{{color:#006e68;font-size:.85em;white-space:nowrap}}a:hover{{text-decoration:underline}}
@media(max-width:550px){{main,header{{padding:1rem}}}}@media print{{header,body{{background:white;color:black}}nav{{display:none}}}}
</style><header><small>{version}　/　{html.escape(project)}　/　{actions} 项行动</small>
<h1>{html.escape(sess.name)}</h1><nav>{buttons}</nav></header><main>{''.join(body)}</main>
<p><small>{credit}点击行号可回听原录音。对外引用前请核实姓名、数字和承诺。</small></p></html>""".encode('utf8')


def _index_part(sess,project,*,organizer,audited=False):
    f=paths(sess,organizer=organizer,audited=audited)
    links=[('打开纪要',f['home']),('纪要原稿',f['minutes']),('八卡复盘',f['html']),
           ('行动台账',f['csv']),('核对记录',f['audit'])]
    if not audited:
        links.extend([('云端逐字稿',sess/'云端逐字稿.md'), ('本场文件夹',sess)])
    heading=f'\n## {HOSTS[other(organizer)]} 独立精审版\n\n' if audited else f'# {_literal(sess.name)}\n\n关联项目　{_literal(project)}\n\n## {HOSTS[organizer]} 标准版\n\n'
    return (heading + ' · '.join(f'[{label}]({p.as_uri()})' for label,p in links)+'\n').encode('utf8')


REPORT='会议报告.html'
_writes=contextvars.ContextVar('meeting_publication',default=None)

def _pending(sess):
    return sess/'会后整理/.报告待提交.json'

def _recover(sess,state,vault):
    """进程意外终止后，下一次写入前只恢复已知的系统字节版本。"""
    flag=_pending(sess)
    _safe(flag,output=True)
    if not flag.exists():return
    data=json.loads(_read(flag))
    result=state.get('result',{})
    if data.get('id')!=state['id'] or not result:
        raise ValueError('报告恢复记录与场次不符，保留文件待核')
    page=sess/REPORT
    _safe(page,output=True)
    actual=page.read_bytes() if page.exists() else None
    sha=hashlib.sha256(actual).hexdigest() if actual is not None else None
    expected=result.get('report_sha256')
    if expected and sha==expected:
        # 交接单已提交，或在替换报告之前中断。
        flag.unlink()
        return
    if sha and sha!=data.get('next'):
        raise ValueError('报告在中断后有人工改动，保留现状')
    if expected:
        old=data['old'].encode('utf8')
        if hashlib.sha256(old).hexdigest()!=expected:raise ValueError('恢复稿与上次交接不符')
        _publish_once(page,old,previous=actual)
    else:
        # 一次性整合旧版。旧笔记只能由原模板重新生成，禁止写入记录内的任意路径。
        project=result['project']
        note=Path(vault or VAULT).absolute()/'10-Projects/会议纪要'/(sess.name+'-会后整理.md')
        if str(note)!=result['index'] or (Path(vault or VAULT)==VAULT and sess.parent!=RECORDINGS):
            raise ValueError('旧版笔记的目标目录与交接记录不符')
        _safe(note)
        original=_index_part(sess,project,organizer=state['organizer'])
        if state.get('edition')=='audited':original+=_index_part(sess,project,organizer=state['organizer'],audited=True)
        if note.read_bytes()!=original:_publish_once(note,original,previous=_single(sess,project))
        # 首次整合产生的页面在下一次发布时逐字节比对，保留任何冲突文件。
    flag.unlink()

@contextlib.contextmanager
def public_transaction(sess,state,vault):
    """仅回退本次确实发布且未被用户再编辑的入口，交接单也须保存成功。"""
    _recover(sess,state,vault)
    journal=[]
    token=_writes.set(journal)
    try:
        yield
    except Exception:
        for target,old,written in reversed(journal):
            if target.is_file() and target.resolve()==target and target.read_bytes()==written:
                if old is None:target.unlink()
                else:_publish_once(target,old,previous=written)
        raise
    else:
        for target,old,written in journal:
            if target==_pending(sess) and target.is_file() and target.resolve()==target and target.read_bytes()==written:
                with contextlib.suppress(OSError):target.unlink()
    finally:
        _writes.reset(token)

def _put(target,content,previous=None):
    _safe(target,output=True)
    if target.exists() and target.read_bytes()==content:return
    _publish_once(target,content,previous=previous)
    if _writes.get() is not None:_writes.get().append((target,previous,content))

def _single(sess,project):
    return (f'# {_literal(sess.name)}\n\n关联项目　{_literal(project)}\n\n'
            f'[打开会议报告]({(sess/REPORT).as_uri()})\n').encode('utf8')

def _publish_report(sess,note,project,*,organizer,audited,state,old_note=None,issues=()):
    from unified_report import render
    report=sess/REPORT
    _safe(report,output=True)
    current=state.get('result',{})
    previous=None
    if current.get('report'):
        if current['report']!=str(report):raise ValueError('原报告位置与本场不符')
        previous=report.read_bytes()
        if hashlib.sha256(previous).hexdigest()!=current.get('report_sha256'):
            raise ValueError('原会议报告被改动，保留原件')
    if state.get('schema') in (1,2):
        from evidence_checks import evidence_issues
        issues=list(issues)
        for is_extra in ([False,True] if audited else [False]):
            issues.extend(evidence_issues(sess,state,paths(sess,organizer=organizer,audited=is_extra)))
    issues=list(dict.fromkeys([*current.get('warnings',[]),*issues,*state.get('source',{}).get('warnings',[])]))
    data=render(sess,organizer=organizer,audited=audited,
                combined=state.get('schema')==3 and bool(state.get('blind_review')),warnings=issues).encode('utf8')
    if current and _writes.get() is not None:
        record=dict(id=state['id'],old=previous.decode('utf8') if previous else '',
                    next=hashlib.sha256(data).hexdigest())
        _put(_pending(sess),json.dumps(record,ensure_ascii=False).encode('utf8'))
    _put(report,data,previous)
    _put(note,_single(sess,project),old_note)
    return dict(report=str(report),report_sha256=hashlib.sha256(data).hexdigest(),warnings=issues)

def migrate_report(sess,state,*,vault=None,annotations=()):
    """只整合既有成果。旧版未按新标准审核，疑点随报告展示。"""
    where=Path(vault or VAULT).absolute()/'10-Projects/会议纪要'
    if where.resolve()!=where or (Path(vault or VAULT)==VAULT and
            (sess.parent!=RECORDINGS or not (VAULT/'10-Projects/会议纪要').is_dir())):
        raise ValueError('知识库或场次路径不符')
    note=where/(sess.name+'-会后整理.md')
    _safe(note)
    owner=state['organizer']
    project=state['result']['project']
    audited=state['edition']=='audited'
    old=b''
    for is_extra in ([False,True] if audited else [False]):
        old+=_index_part(sess,project,organizer=owner,audited=is_extra)
    for item in annotations:
        refs=re.findall(r'\[A([1-9]\d*)\]',item)
        if not refs or any(int(n)>state['source']['lines'] for n in refs):
            raise ValueError('历史稿核查提示必须有本场有效行号')
    if note.read_bytes()!=old:raise FileExistsError('原笔记已人工编辑，保留原件')
    return _publish_report(sess,note,project,organizer=owner,audited=audited,state=state,old_note=old,issues=annotations)

def publish(sess: Path, *, organizer, vault=VAULT, audited=False, state=None) -> dict:
    """默认独立交付标准版。vault 是知识库根目录，隔离测试必须显式传入测试库。"""
    sess = Path(sess).absolute()
    vault = Path(vault).absolute()
    if vault != VAULT or organizer not in HOSTS or audited:raise ValueError('只支持当前项目由领取客户端独立复核和发布。')
    where = vault / '10-Projects/会议纪要'
    if sess.resolve() != sess or where.resolve() != where or not where.is_dir():
        raise ValueError('请核实本场路径和已有知识库会议纪要目录')
    if vault == VAULT and (sess.parent != RECORDINGS or not (vault / '10-Projects/会议纪要').is_dir()):
        raise ValueError('请确认会议录音文件和本项目的会议索引目录')
    files=paths(sess,organizer=organizer,audited=audited)
    minutes, audit = files['minutes'],files['audit']
    transcript = sess / '云端逐字稿.md'
    data_path, page, ledger = files['data'],files['html'],files['csv']
    note = where / (sess.name + '-会后整理.md')
    home=files['home']
    _safe(sess / 'meeting.wav')
    for path in (page, ledger, note, home):
        _safe(path, output=True)
    data = json.loads(_read(data_path))
    _sources(sess, data, transcript)
    lines = _read(transcript).splitlines()
    if not lines or any(not line.startswith('**[') for line in lines):
        raise ValueError('须使用一行一条、有时间戳的云端逐字稿')
    for path in (minutes, audit):
        body = _read(path)
        refs = re.findall(r'(?<![a-zA-Z0-9])A([1-9][0-9]*)(?![a-zA-Z0-9])', body)
        if not any(int(n) <= len(lines) for n in refs):
            raise ValueError(f'{path.name} 缺少可回查的 A 行号')
        for n in re.findall(r'[\[【]A([0-9]+)[\]】]', body):
            if not 1 <= int(n) <= len(lines) or n.startswith('0'):
                raise ValueError(f'{path.name} 引用行号 A{n} 不存在')
    project = data['project']
    if not re.fullmatch(r'[^\r\n]{1,96}', project) or not project.strip():
        raise ValueError('project 须为单行项目简称')

    previous=None
    state=state or {}
    content=_single(sess,project)
    combined=state.get('schema')==3 and bool(state.get('blind_review'))
    if audited:
        # 加审只更新同一报告，保留原版及索引。旧版首次升级须核对原索引。
        standard=paths(sess,organizer=organizer)
        for path in standard.values():_safe(path)
        if json.loads(_read(standard['data']))['project']!=project:
            raise ValueError('精审项目与标准版不一致，请核对场次')
        previous=content if state.get('result',{}).get('report') else _index_part(sess,project,organizer=organizer)
        if not note.is_file() or note.read_bytes()!=previous:
            raise FileExistsError(f'标准版索引缺失或已人工编辑，保留现有文件 {note}')
    elif note.exists() and note.read_bytes()!=content:
        raise FileExistsError(f'已保留原有笔记，请核实冲突 {note}')
    # --build 仅会在底稿内冻结来源指纹和 WAV 时长。严禁 --replace。
    _review(page, data_path, '--build')
    _review(page, data_path)
    home.parent.mkdir(exist_ok=True)
    _put(home, _home(sess,minutes,project,lines,len(data['actions']),organizer=organizer,audited=audited,combined=combined))
    metadata=_publish_report(sess,note,project,organizer=organizer,audited=audited,state=state,old_note=previous)
    return dict(**metadata,home=str(home), html=str(page), csv=str(ledger), index=str(note), minutes=str(minutes),
                audit=str(audit), actions=len(data['actions']), project=project)
