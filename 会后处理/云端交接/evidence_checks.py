"""本场材料的只读证据核验。没有原始导出时，不推断云端返回的内容。"""
from __future__ import annotations

import hashlib
import json
import re
import stat
import unicodedata
from datetime import datetime
from pathlib import Path

_RAW = Path('会后整理/云端原始转写.json')
_TEXT = Path('云端逐字稿.md')
_PLACEHOLDERS = {'', 'none', 'null', 'unknown', 'n/a', '未提供', '待填写', '原始工具调用id', '任务编号'}


def check_task(task: str, audio_sha: str, raw_sha: str) -> None:
    """没有服务端编号时允许用导出文件 SHA-256 去重，调用方另记来源类别。"""
    token = str(task).strip().lower()
    if token in _PLACEHOLDERS:
        raise ValueError('未提供真实转写任务编号。工具未给编号时，请使用原始导出文件的 SHA-256 并标记为导出指纹。')
    if audio_sha and re.sub(r'^(?:audio[-_.]?)?(?:sha256[-_.:]?)?', '', token) == audio_sha.lower():
        raise ValueError('音频指纹不能充当转写任务编号。请登记真实调用编号或使用原始导出文件指纹。')
    if raw_sha and token == raw_sha.lower():
        return  # 来源类别在核对交接单时检查，不能把导出指纹当作云端任务回执。


def _local(root: Path, f: Path) -> Path:
    path = f if f.is_absolute() else root / f
    if not path.is_relative_to(root) or root != root.resolve():
        raise ValueError('材料须位于本场目录内')
    here = root
    for part in path.relative_to(root).parts:
        # 每级先查自身，避免目录链接、NTFS 联接和重解析点指向场次外的文件。
        if part.endswith((' ', '.')) or ':' in part or '\0' in part:
            raise ValueError('材料路径异常')
        here = here / part
        info = here.lstat()
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError('材料路径包含链接')
    if not path.is_file() or path.stat().st_nlink > 1 or path != path.resolve():
        raise ValueError('材料缺失、存在链接或不在本场目录内')
    return path


def _hash(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _source(root, state):
    receipt = state.get('source_receipt') or {}
    if not isinstance(receipt, dict):
        return ['转写来源登记格式异常。']
    rel = (Path('WorkBuddy会议整理/AudioTranscribe.json')
           if state.get('schema') == 1 and state.get('organizer') == 'workbuddy' else _RAW)
    locked = (state.get('locked') or {}).get(rel.as_posix())
    issues = []
    task = str(state['tool_task']).strip() if 'tool_task' in state else None
    original = receipt.get('original_sha256')
    saved = receipt.get('raw_sha256')
    digest = ''
    try:
        digest = _hash(_local(root, rel))
    except FileNotFoundError:
        if saved or original or locked or state.get('source_format'):
            issues.append('云端原始转写文件缺失，无法复核来源。')
    except (ValueError, OSError, RuntimeError):
        issues.append('云端原始转写文件不是本场独立原件，无法复核来源。')
    if digest:
        if original and str(original).lower() != digest:
            issues.append('云端原始转写与登记的导出原件指纹不一致，请保留原件并核查锁定前的修改。')
        if any(v and str(v).lower() != digest for v in (saved, locked)):
            issues.append('云端原始转写文件与登记或锁定指纹不一致，须核对同一份原件。')
    if task is not None or receipt:
        try:
            check_task(task or '', str(state.get('sha256') or ''), digest)
        except ValueError as exc:
            issues.append(str(exc))
        else:
            if receipt.get('kind') == 'export_hash' and digest and task.lower() != digest:
                issues.append('无编号导出须使用原始转写文件的 SHA-256，不能用自拟编号。')
            if receipt.get('kind') == 'provider_task' and digest and task.lower() == digest:
                issues.append('原始导出指纹不是服务端任务编号，请登记为无编号导出。')
    return issues


# 只认明确说明修改原始材料的陈述，不能仅凭「清洗」「改口」或「语气词」判定。
_EDIT = re.compile(
    r'(?:转写临时文本|转写原文|原始转写|原始文本|原始逐字稿|转写原件|云端原文|原始\s*JSON|'
    r'锁定(?:\s*JSON|原件|原文|原始转写)?\s*[以之]?前)'
    r'[^；;。\n]{0,116}?(?:'
    r'[「“"]([^「」“”"\n]{1,64})[」”"]\s*(?:改为|改成|替换为|→)\s*[「“"]([^「」“”"\n]{0,64})[」”"]'
    r'|(?:删除|删掉|删去|删减|修改|改掉|移除|去掉)(?:了)?(?:一[个处]|重复的?|多余的?)?'
    r'(?:语气词|拟声词|一个字|[「“"][啊呀唉噢哦嗯呃哎。！？，、]+[」”"]))', re.I)
_NOMOD = re.compile(r'(?:未曾?|没有|不曾|禁止|不得|切勿|不能|勿|不可|严禁|如果|假设|示例|不允许|分析稿|清洗稿|纪要中|建议|可以删除)')


def _admitted_edit(text):
    for line in text.splitlines():
        for match in _EDIT.finditer(line):
            start = max(line.rfind('；', 0, match.start()), line.rfind('。', 0, match.start())) + 1
            if _NOMOD.search(line[start:match.end()]):
                continue
            if match[1] is None or match[1] != match[2]:
                return True
    return False


def _normal(text):
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', text).casefold())


_DIRECT = re.compile(
    r'(?:「([^「」\n]{4,112})」|“([^“”\n]{4,112})”|"([^"\n]{4,112})")'
    r'(?:\*\*)?\s*[\[【]A([1-9]\d{0,6})[\]】](?!\s*(?:[–—\-~至、]|[，,]?\s*[\[【]A\d))')


def _misplaced(minutes, transcript):
    """只对独立单一行号引语，且相邻原文中唯一命中时，给出可复核的纠正位置。"""
    lines = [_normal(part.split(':**', 1)[-1]) for part in transcript.splitlines()]
    issues = []
    for match in _DIRECT.finditer(minutes):
        quote = next(group for group in match.groups()[:3] if group)
        if '…' in quote or '...' in quote:
            continue
        phrase = _normal(quote)
        target = int(match[4])
        if len(phrase) < 5 or not 1 <= target <= len(lines) or phrase in lines[target-1]:
            continue
        near = [n for n in range(max(1, target-5), min(len(lines), target+5)+1)
                if phrase in lines[n-1]]
        if len(near) == 1:
            issues.append(f'纪要中 A{target} 的直接引语在该行未找到，相邻原话见 A{near[0]}，请核对回听位置。')
    return issues


# 只从场次标识或各录音文件的路径提取时间。复盘正文中常会提及其他会议。
_STAMP = re.compile(
    r'(?<!\d)(?:(?P<year>20\d\d)[年_./-]?)?(?P<month>0[1-9]|1[0-2])[月_./-]?'
    r'(?P<day>[0-3]\d)日?[\sT·_\-]+(?P<time>[0-2]\d:?[0-5]\d)'
    r'(?P<more>(?:\+[0-2]\d:?[0-5]\d)*)(?!\d)')
_KEY = re.compile(r'\d{4}-\d{4}-[0-9a-f]{8}', re.I)


def _dates(label, fallback_year=None):
    for m in _STAMP.finditer(str(label)):
        year = m['year'] or fallback_year
        if not year:
            continue
        for tm in (m['time']+m['more']).split('+'):
            try:
                yield datetime(int(year), int(m['month']), int(m['day']), int(tm[:2]), int(tm[-2:]))
            except ValueError:
                continue


def _same_session(root, state, current_id, old):
    identity = str(old.get('id') or '').strip().lower()
    ids = {str(x).strip().lower() for x in (state.get('id'), current_id) if x}
    if identity and identity in ids:
        return True
    sources = [part for part in (old.get('sources') or {}).values() if isinstance(part, dict)]
    audio = state.get('sha256', '')
    if audio and any(str(src.get('audio_sha256')).lower() == str(audio).lower() for src in sources):
        return True
    transcript=(state.get('locked') or {}).get(_TEXT.as_posix())
    if transcript and any(str(src.get('sha256')).lower()==transcript.lower() for src in sources):
        return True
    # 同分钟连开但两个均有独立交接号时，单凭时间不足以判为同一场。
    if _KEY.fullmatch(identity) and any(_KEY.fullmatch(key) for key in ids):
        return False
    stamp = next(_dates(state.get('original', '')), None) or next(_dates(root.name), None)
    if not stamp:
        return False
    materials = [identity]
    for src in sources:
        materials.extend(src.get(k, '') for k in ('file', 'audio', 'label'))
    return any(stamp in _dates(value, stamp.year) for value in materials)


def _history(root, state, data):
    previous = data.get('previous')
    seen = set()
    while previous:
        name = previous['file']
        if (not isinstance(name, str) or not name.endswith('.json') or Path(name).is_absolute()
                or any(c in name for c in ':\\?#') or '..' in Path(name).parts):
            return ['历史底稿必须是本场目录内的独立 JSON 文件。']
        path = _local(root, root / name)
        if path in seen or len(seen) >= 150:
            return ['历史底稿有循环或超出可核查长度。']
        seen.add(path)
        content = path.read_bytes()
        old = json.loads(content.decode('utf-8-sig'))
        if _same_session(root, state, data.get('id'), old):
            return ['历史链包含本场会议的旧版或重跑版。请将同场版本另作对照，前次会议只关联真正更早的场次。']
        if previous.get('sha256') and previous['sha256'] != hashlib.sha256(content).hexdigest():
            return ['历史底稿与引用时的指纹不符，请核对已归档版本。']
        previous = old.get('previous')
    return []


def evidence_issues(sess: Path, state: dict, files: dict | None = None) -> list[str]:
    """只读检查。本场无独立原件时只能比较已登记指纹及核对记录中明确的修改自述。"""
    root = Path(sess).absolute()
    problems = _source(root, state)
    if files is None:
        return problems
    for key in ('audit', 'minutes', 'data'):
        if not files.get(key):
            continue
        try:
            path = _local(root, Path(files[key]))
            text = path.read_text(encoding='utf-8-sig')
            if key == 'audit':
                if _admitted_edit(text):
                    problems.append('核对记录披露锁定前改动了原始转写。请保留未改写的导出原文，清洗只写入分析稿。')
            elif key == 'minutes' and (root / _TEXT).exists():
                problems.extend(_misplaced(text, _local(root, root / _TEXT).read_text(encoding='utf-8-sig')))
            elif key == 'data':
                problems.extend(_history(root, state, json.loads(text)))
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
            label = {'data': '复盘或历史底稿', 'audit': '核对记录', 'minutes': '纪要或逐字稿'}[key]
            problems.append(f'{label}缺失、格式或位置异常，无法核验证据。')
    return list(dict.fromkeys(problems))
