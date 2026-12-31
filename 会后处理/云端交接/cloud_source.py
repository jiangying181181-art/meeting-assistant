"""把指定的完整云端转写映射为 V2 逐行证据。仅读该次工具结果，不读字幕。"""
from __future__ import annotations

import json
import hashlib
import math
import os
import re
import stat
import tempfile
if __package__:
    from . import mediakit_source
else:
    import mediakit_source
from pathlib import Path

# m:ss.mmm 包含一位秒数及超过 59 分钟的合法写法。用整数毫秒避免跨分钟舍入错误。
_ROW = re.compile(
    r"\[([0-9]{1,6}):([0-9]{1,2})(?:\.([0-9]{1,3}))?,"
    r"([0-9]{1,6}):([0-9]{1,2})(?:\.([0-9]{1,3}))?,([0-9]{1,6})\][ \t]*(.*)"
)


def _ms(minutes, seconds, fraction):
    sec = int(seconds)
    sub = int((fraction or "").ljust(3, "0"))
    if sec > 60 or (sec == 60 and sub):
        raise ValueError("云端时间戳的秒数越界")
    return (int(minutes) * 60 + sec) * 1000 + sub


def _stamp(ms):
    ticks = (ms + 50) // 100
    return f"{ticks // 600:02d}:{ticks // 10 % 60:02d}.{ticks % 10}"


def _unique(items):
    obj = {}
    for key, value in items:
        if key in obj:
            raise ValueError("转写 JSON 含重复字段")
        obj[key] = value
    return obj


def _segments(data):
    """读取已有的带说话人和秒数的完整云端分段，不用大模型改写或补全发言。"""
    rows=data['segments']
    origin=data.get('source')
    if not isinstance(origin,str) or not re.search(r'\b(?:WorkBuddy|Doubao|MediaKit)\b|豆包工作|云端转写',origin,re.I):
        raise ValueError('请提供有云端来源标识的完整逐句结果')
    if data.get('status','completed')!='completed' or not isinstance(rows,list) or not rows:
        raise ValueError('云端分段未完成或没有有效发言')
    def at(x):
        if type(x) not in (int,float) or not math.isfinite(x) or not 0<=x<86400*7:
            raise ValueError('时间必须是非负秒数')
        minute,ms=divmod(round(x*1000),60000)
        return f'{minute}:{ms//1000}.{ms%1000:03d}'
    lines=[]
    for row in rows:
        if not isinstance(row,dict):raise ValueError('云端分段格式有误')
        who=re.fullmatch(r'S?([0-9]{1,6})',str(row.get('speaker')))
        body=row.get('text')
        if not who or not isinstance(body,str) or not body.strip() or len(body.splitlines())!=1:
            raise ValueError('发言必须有原始匿名编号和逐句正文')
        lines.append(f"[{at(row.get('start'))},{at(row.get('end'))},{who[1]}] {body}")
    return '\n'.join(lines)


def _read(raw, *, task='', duration=None, metadata=None, actor=None):
    if not raw.is_file() or not 0 < raw.stat().st_size <= 32 * 1024**2:
        raise ValueError("请提供本场完整云端转写 JSON 文件")
    data = json.loads(raw.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    layers = mediakit_source.extract(data, _unique)
    data = layers[-1]
    info = metadata if metadata is not None else {}
    if 'subtitles' in data:
        if actor not in (None,'doubao'):
            raise ValueError('MediaKit 原生结果应由豆包工作领取，其他端请核对实际云端来源')
        parsed, details=mediakit_source.adapt(layers,task=task,duration=duration)
        info.update(details)
        return _segments(parsed)
    if 'segments' in data and 'type' not in data:
        info['source_format']='segments'
        # 通用分段必须来自已有云端导出，不把补写的字段当成 MediaKit 原生结果。
        if actor=='doubao' and not re.search(r'豆包工作|Doubao|MediaKit',str(data.get('source','')),re.I):
            raise ValueError('请核对本场豆包工作云端转写来源')
        if actor=='doubao':
            info['provider_task']=mediakit_source._check_terminal(layers,task,duration)
        return _segments(data)
    if actor=='doubao':
        raise ValueError('豆包工作不能登记为 WorkBuddy 原生任务')
    info['source_format']='AudioTranscribe'
    if not isinstance(data, dict) or data.get("type") != "audio_transcribe_tool_result":
        raise ValueError("须提供本次云端原生工具结果或带来源的逐句分段")
    if data.get("status") != "completed" or not isinstance(data.get("text"), str) or not data["text"].strip():
        raise ValueError("原生转写尚未完成，或没有可核的发言")
    return data["text"]


def _validate_paths(raw, dest):
    if raw.suffix.lower() != ".json" or dest.suffix.lower() != ".md":
        raise ValueError("输入需为原生 JSON，输出需为 Markdown 逐字稿")
    for path in (raw, dest):
        if ".." in path.parts or ":" in str(path)[len(path.drive):]:
            raise ValueError("不允许父目录跳转或备用数据流")
        for item in (path, *path.parents):
            try:
                info = item.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("转写路径不可使用链接或重解析点")
    if dest.parent not in (raw.parent, raw.parent.parent) or not dest.parent.is_dir():
        raise ValueError("逐字稿必须在本场原生结果目录或其会议目录")


def _publish(dest, content):
    """先完整写入同目录临时文件，发布时不覆盖其他进程创建的版本。"""
    def compare():
        if not dest.is_file() or dest.stat().st_size != len(content) or dest.read_bytes() != content:
            raise ValueError("已有逐字稿与本次转写不一致，保留原稿，需核对场次或另存版本")

    if dest.exists():
        compare()
        return
    handle = tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".part", delete=False)
    tmp = Path(handle.name)
    try:
        with handle as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        try:
            if os.name == "nt":
                tmp.rename(dest)
            else:
                os.link(tmp, dest)
        except FileExistsError:
            compare()
    finally:
        tmp.unlink(missing_ok=True)


def convert(raw: Path, dest: Path, duration: float, *, used=(), task='', actor=None, metadata=None) -> dict:
    """duration 为本场已关闭的 WAV 秒数。按原文顺序保留匿名编号和重叠发言。"""
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not 0 < duration < math.inf:
        raise ValueError("无效录音时长")
    raw, dest = Path(raw).absolute(), Path(dest).absolute()
    try:
        _validate_paths(raw, dest)
        text = _read(raw,task=task,duration=duration,actor=actor,metadata=metadata)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("本场云端转写结果无法完整读取") from exc

    total = round(duration * 1000)
    rows, speakers, warnings = [], set(), []
    last_start = last_end = 0
    # 与 V2 保持 30 秒的常规提示。短会的起尾缺口按比例收紧。
    edge = min(30000, max(1000, total // 10))
    for no, line in enumerate(text.splitlines(), 1):
        match = _ROW.fullmatch(line)
        if not match or not match[8].strip() or re.search(r"[\x00-\x08\x0e-\x1f\x7f]", line):
            raise ValueError(f"原生结果第 {no} 行缺少完整时间、说话人或正文，不可跳过")
        start = _ms(*match.group(1, 2, 3))
        end = _ms(*match.group(4, 5, 6))
        if start < last_start or end < start or start >= total or end > total + 200:
            raise ValueError(f"原生结果第 {no} 行时间倒序或超过本场录音，需核对原件")
        if start - last_end >= (edge if no == 1 else 30000):
            kind = "开头" if no == 1 else "中间"
            warnings.append(f"{kind} {_stamp(last_end)}–{_stamp(start)} 无转写覆盖，需查原声")
        last_start, last_end = start, max(last_end, end)
        who = f"S{int(match[7]):02d}"
        speakers.add(who)
        rows.append(f"**[{_stamp(start)}-{_stamp(end)}] {who}:** {match[8].strip()}\n")
    if total - last_end >= edge:
        warnings.append(f"结尾 {_stamp(last_end)}–{_stamp(total)} 无转写覆盖，需查原声")
    content="".join(rows).encode("utf-8")
    if hashlib.sha256(content).hexdigest() in used:
        raise ValueError("同份转写已被其他场次使用，请核对原音和原生任务")
    try:
        _publish(dest, content)
    except OSError as exc:
        raise ValueError("云端逐字稿写入失败，未覆盖原有版本") from exc
    return dict(lines=len(rows), speakers=len(speakers), warnings=warnings)
