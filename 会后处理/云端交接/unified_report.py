"""合并本场已有材料供本地阅读。只渲染，不联网、不写入、不再解释口述内容。"""
from __future__ import annotations

import csv
import html
import io
import json
from pathlib import Path
import re
from urllib.parse import quote
import wave


def esc(s):
    return html.escape(str(s), quote=True)


def _link(sess, f):
    return esc(quote(f.relative_to(sess).as_posix(), safe='/'))


def _read(path, default=''):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('报告材料必须使用本场实际路径')
    if not path.exists():
        return default
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError('报告材料必须是独立文件')
    return path.read_text(encoding='utf-8-sig')


def _duration(sess):
    f = sess / 'meeting.wav'
    if f.resolve() != f or not f.is_file() or f.stat().st_nlink != 1:
        return 0
    try:
        with wave.open(str(f), 'rb') as w:
            return w.getnframes() / w.getframerate()
    except (EOFError, OSError, ValueError, wave.Error, ZeroDivisionError):
        return 0


_ROW = re.compile(r'^\*\*\[(\d{1,6}):([0-5]\d(?:\.\d{1,3})?)-(\d{1,6}):([0-5]\d(?:\.\d{1,3})?)\]\s+(S\d+):\*\*\s*(.*)')
_REF = re.compile(r'\[A([1-9]\d{0,7})\]|【A([1-9]\d{0,7})】|(?<![0-9A-Za-z_])A([1-9]\d{0,7})(?![0-9A-Za-z_])')
_FORMAT = re.compile(r'\*\*([^*\n]+?)\*\*|\x60([^\x60\n]+?)\x60')
_TABLE_RULE = re.compile(r'\s*:?-{2,}:?\s*')
_LIST = re.compile(r'^(?:(\d{1,5})[.)]|[-*+])\s+(.+)')


def _transcript(sess, seconds):
    clips, rows = {}, []
    for n, line in enumerate(_read(sess/'云端逐字稿.md').splitlines(), 1):
        m = _ROW.fullmatch(line)
        who, speech, marker = '', line, f'A{n}'
        if m:
            start = int(m[1]) * 60 + float(m[2])
            end = int(m[3]) * 60 + float(m[4])
            who, speech = m[5], m[6]
            if 0 <= start < end <= seconds + .2 and start < seconds:
                key = f'{start},{round(min(end, seconds), 5)}'
                clips[str(n)] = (key, f'{m[1]}:{m[2]}')
                marker = (f'<a class="clip" data-row="{n}" href="meeting.wav#t={key}" '
                          f'target="_blank" rel="noopener">{m[1]}:{m[2]} · A{n}</a>')
        rows.append(f'<li id="A{n}"><div>{marker} <b>{esc(who)}</b></div><span>{esc(speech)}</span></li>')
    return clips, ''.join(rows), len(rows)


def _inline(text, clips):
    def link(m):
        n = next(x for x in m.groups() if x)
        if n not in clips:
            return f'<span class="unlinked" title="此行没有可回听的时间范围">A{n}</span>'
        key, stamp = clips[n]
        return (f'<a class="clip" data-row="{n}" href="meeting.wav#t={key}" '
                f'aria-label="回听 A{n}，{stamp}" title="回听 {stamp}" '
                f'target="_blank" rel="noopener">A{n}</a>')

    def fmt(m):
        return f'<strong>{m[1]}</strong>' if m[1] else f'<code>{m[2]}</code>'

    return _REF.sub(link, _FORMAT.sub(fmt, esc(text)))


def _cells(line):
    return [x.strip().replace(r'\|', '|') for x in re.split(r'(?<!\\)\|', line.strip().strip('|'))]


def _markdown(text, clips):
    """支持常见纪要 Markdown 子集。文稿中的 HTML、链接与脚本一律作为文本。"""
    lines = [line.strip() for line in text.splitlines()]
    body, i = [], 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line:
            continue
        title = re.fullmatch(r'(#{1,6})\s+(.+)', line)
        if title:
            h = min(4, max(2, len(title[1])))
            body.append(f'<h{h}>{_inline(title[2], clips)}</h{h}>')
        elif '|' in line and i < len(lines) and '|' in lines[i] and all(
                _TABLE_RULE.fullmatch(c) for c in _cells(lines[i])):
            heads = _cells(line)
            i += 1
            table = []
            while i < len(lines) and '|' in lines[i]:
                table.append(_cells(lines[i]))
                i += 1
            width = max([len(heads), *(len(row) for row in table)])
            heads.extend([''] * (width-len(heads)))
            body.append('<div class="matrix" tabindex="0"><table><thead><tr>')
            body.extend(f'<th scope="col">{_inline(x, clips)}</th>' for x in heads)
            body.append('</tr></thead><tbody>')
            for row in table:
                body.append('<tr>')
                for k in range(width):
                    val = row[k] if k < len(row) else ''
                    body.append(f'<td data-label="{esc(heads[k])}"><div>{_inline(val, clips)}</div></td>')
                body.append('</tr>')
            body.append('</tbody></table></div>')
        elif _LIST.match(line):
            number = _LIST.match(line)[1]
            ordered = bool(number)
            body.append(f'<ol start="{int(number)}">' if ordered else '<ul>')
            i -= 1
            while i < len(lines):
                item = _LIST.match(lines[i])
                if not item or bool(item[1]) != ordered:
                    break
                body.append(f'<li>{_inline(item[2], clips)}</li>')
                i += 1
            body.append('</ol>' if ordered else '</ul>')
        elif line.startswith('>'):
            body.append(f'<blockquote>{_inline(line.lstrip("> "), clips)}</blockquote>')
        elif re.fullmatch(r'[-*_]{3,}', line):
            body.append('<hr>')
        else:
            body.append(f'<p>{_inline(line, clips)}</p>')
    return ''.join(body)


def _minutes(markdown, clips):
    # 标题、来源、指纹等信息先收起；未识别的前言仍原样显示。
    heading = re.search(r'(?m)^##[ \t]', markdown)
    if not heading:
        return _markdown(markdown, clips)
    front, body = markdown[:heading.start()].strip(), markdown[heading.start():]
    candidates = [ln for ln in front.splitlines() if ln.strip()]
    if not candidates or not all(
        re.match(r'^(?:# 会议纪要|(?:- )?(?:\*\*)?(?:场次|整理方|复核方|精审方|来源|声明|引用|日期|时间|录音|编号)(?:\*\*)?[：:])', ln)
        for ln in candidates
    ):
        return _markdown(markdown, clips)
    listening = ' · 未回听原声' if re.search(r'未(?:逐秒|实际)?回听(?:原声|音频)', front) else ''
    return (f'<details class="source"><summary>来源与核对范围{listening}</summary>'
            + _markdown(front, clips) + '</details>' + _markdown(body, clips))


def _ledger(rows, clips):
    cards = []
    for row in rows:
        code, state, task, owner, due, acceptance, evidence = (row+['']*7)[:7]
        tone = 'pending' if any(word in state for word in ('待', '未', '意向', '建议', '提议')) else 'firm'
        cards.append(f'''<article class="task"><div class="tag {tone}">{esc(state or '未标注')}</div>
<h3><small>{esc(code)}</small> {_inline(task, clips)}</h3><dl>
<dt>责任口径</dt><dd>{_inline(owner or '未确认', clips)}</dd>
<dt>时点</dt><dd>{_inline(due or '未约定', clips)}</dd>
<dt>验收建议</dt><dd>{_inline(acceptance or '未填写', clips)}</dd>
<dt>依据</dt><dd>{_inline(evidence or '未填写', clips)}</dd></dl></article>''')
    return ''.join(cards) or '<p>本版没有已登记的行动项。</p>'


def _edition(sess, files, key, label, clips, *, active, audited, combined):
    data = json.loads(_read(files['data'], '{}') or '{}')
    minutes = _read(files['minutes'])
    checks = _read(files['audit'])
    actions = list(csv.reader(io.StringIO(_read(files['csv']))))[1:]
    summary = str(data.get('summary') or '').strip()
    summary = f'<div class="summary"><b>本场结论</b><p>{_inline(summary,clips)}</p></div>' if summary else ''
    check_title = '审查差异' if audited or combined else '整理方自查'
    label = esc(label)
    title = f'<span class="by">{label}</span>'
    links = {k: _link(sess, files[k]) for k in ('html','csv')}
    iframe = (f'<iframe src="{links["html"]}" loading="lazy" sandbox="allow-scripts allow-popups" '
              f'title="{label} · 八卡复盘"></iframe>') if files['html'].is_file() else ''
    full = (f'<a class="launch" href="{links["html"]}" target="_blank" rel="noopener">单独打开复盘 ↗</a>'
            if iframe else '<span>复盘文件未生成。</span>')
    csv_link = (f'<a class="launch" href="{links["csv"]}" download>下载台账 ↓</a>'
                if files['csv'].is_file() else '')
    # 对照时优先展示差异结论，完整清洗与审查记录仍按原顺序保留。
    diffs = re.search(r'(?ms)^##[ \t]+[^\n]*(?:差异|主要修订|差别|修正项)[^\n]*\n.*?(?=^##[ \t]+|\Z)', checks)
    compare = (_markdown(diffs.group(0), clips) +
               '<details><summary>展开完整核对记录</summary>'+_markdown(checks, clips)+'</details>'
               if diffs and (audited or combined) else _markdown(checks, clips))
    default = ' is-default' if active else ''
    return f'''
<section class="panel paper{default}" id="minutes-{key}" data-kind="minutes" data-version="{key}">
<div class="bar"><h2>会议纪要</h2>{title}</div>{summary}
<div class="prose">{_minutes(minutes, clips) or '未提供纪要。'}</div></section>
<section class="panel" id="review-{key}" data-kind="review" data-version="{key}">
<div class="bar"><h2>深度复盘</h2>{title}{full}</div>{iframe}</section>
<section class="panel" id="actions-{key}" data-kind="actions" data-version="{key}">
<div class="bar"><h2>行动台账 <small>{len(actions)} 项</small></h2>{title}{csv_link}</div>
<div class="tasks">{_ledger(actions, clips)}</div></section>
<section class="panel paper" id="audit-{key}" data-kind="audit" data-version="{key}">
<div class="bar"><h2>{check_title}</h2>{title}</div>
<div class="prose">{compare or '本版未提供核对记录。'}</div></section>'''


def render(sess: Path, *, organizer: str, audited: bool, combined: bool = False, warnings=()) -> str:
    """以场次目录为基准生成离线报告，调用方负责完整性校验、发布与归档。"""
    from cloud_publish import HOSTS, other, paths
    sess = Path(sess).absolute()
    if sess.resolve() != sess or not sess.is_dir():
        raise ValueError('请使用场次实际目录')
    seconds = _duration(sess)
    clips, rows, count = _transcript(sess, seconds)
    standard = HOSTS[organizer] + (' · 整理与复核' if combined else ' · 标准版')
    options = [("standard", standard)]
    if audited:
        options.insert(0, ('audited', HOSTS[other(organizer)]+' · 独立精审版'))
    editions = []
    for i, (key, label) in enumerate(options):
        current = key == 'audited'
        files = paths(sess, organizer=organizer, audited=current)
        if i == 0:
            latest = json.loads(_read(files['data'],'{}') or '{}')
        editions.append(_edition(sess, files, key, label, clips, active=i==0, audited=current, combined=combined))
    versions = ''.join(f'<a data-switch="{k}" href="#minutes-{k}">{esc(label)}</a>' for k,label in options)
    if warnings and isinstance(warnings, str):
        warnings = (warnings,)
    issues = [str(t) for t in (warnings or ()) if t]
    if not seconds:
        issues.append('找不到可播放的原声文件，可查看逐字稿。')
    elif count != len(clips):
        issues.append('部分段落缺少有效时间范围，未生成对应的回听链接。')
    alert = (f'<details class="warning"><summary>有 {len(issues)} 项需核实 · {_inline(issues[0][:68], clips)}</summary>'
             '<ul>'+''.join(f'<li>{_inline(w, clips)}</li>' for w in issues)+'</ul></details>' if issues else '')
    info = re.fullmatch(r'(\d{4})-(\d\d)-(\d\d)_(\d\d)(\d\d)(?:_(.*))?', sess.name)
    title, stamp = sess.name, ''
    if info:
        title = info[6] or latest.get('project') or '会议报告'
        stamp = f'{info[1]} 年 {int(info[2])} 月 {int(info[3])} 日　{info[4]}:{info[5]}'
    duration = f'{int(seconds)//60} 分 {round(seconds % 60, 2):g} 秒' if seconds else '原声不可用'
    fields = {
        'title': esc(title), 'stamp': esc(stamp), 'duration': duration,
        'project': esc(latest.get('project') or '会议记录'), 'rows': rows, 'count': str(count),
        'default': options[0][0], 'versions': versions, 'panels': ''.join(editions), 'warnings': alert,
        'audit': '审查差异' if audited or combined else '核对记录',
        'audio': '<audio id="audio" preload="none" controls src="meeting.wav"></audio>' if seconds else '',
        'replay': '<a class="launch" href="meeting.wav" target="_blank" rel="noopener">打开原声 ↗</a>' if seconds else '',
    }
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf-8-sig')
    return re.sub(r'@@(\w+)@@',lambda m:fields[m[1]],template)

