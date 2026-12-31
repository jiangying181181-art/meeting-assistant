"""从豆包工作 MediaKit 终态原件抽取逐句证据。只做确定性格式转换。"""
from __future__ import annotations

import json
import math
import re

_SUCCESS = {'success', 'succeeded', 'completed', 'complete', 'done', 'finished', 'ok'}
_WRAPPERS = ('content', 'result', 'data', 'output', 'response', 'payload')


def _candidate(value, unique, depth=0):
    """接受单一结果或工具原生包装。只认明确的数据层，不在字幕正文中找指令。"""
    if depth > 7:
        raise ValueError('转写结果嵌套层级异常')
    if isinstance(value, str):
        if not value.lstrip().startswith('{'):
            return
        value = json.loads(value, object_pairs_hook=unique)
    if not isinstance(value, dict):
        return
    if 'subtitles' in value or 'segments' in value or value.get('type') == 'audio_transcribe_tool_result':
        yield [value]
        return
    for key in _WRAPPERS:
        if key in value:
            for branch in _candidate(value[key], unique, depth+1):
                yield [value]+branch


def extract(data, unique):
    candidates = list(_candidate(data,unique))
    if len(candidates)!=1:
        raise ValueError('须提供当前任务的单份云端原生工具结果或带来源的逐句分段')
    return candidates[0]


def _check_terminal(layers, task, duration):
    """任务号来自实际回执。分离的终态文件可由 source --task 携带回执编号。"""
    ids = set()
    for layer in layers:
        if 'task_id' in layer:
            ident=layer['task_id']
            if type(ident) not in (str,int) or not re.fullmatch(r'[\w.:@-]{1,160}',str(ident)):
                raise ValueError('豆包转写原件任务编号无效')
            ids.add(str(ident))
        for key in ('status','task_status','state'):
            if key in layer and str(layer[key]).lower() not in _SUCCESS:
                raise ValueError('豆包云端转写未成功完成，请核对原任务状态')
        if (layer.get('error') or layer.get('success') is False
                or layer.get('has_more') or layer.get('truncated') or layer.get('is_truncated')):
            raise ValueError('豆包转写报错或返回内容不完整，请取得完整终态结果')
        if 'duration' in layer:
            seconds = layer['duration']
            if type(seconds) not in (float,int) or not 0 < seconds <= 10800.2:
                raise ValueError('豆包返回的录音时长无效或超过三小时上限')
            if duration and abs(seconds-duration)>1:
                tip = ''
                rows = layers[-1].get('subtitles')
                if isinstance(rows,list):
                    ends = [row.get('end_time') for row in rows if isinstance(row,dict)]
                    ends = [t for t in ends if type(t) in (float,int) and 0 <= t <= 10800.2]
                    if ends and max(ends)>seconds:
                        tip = (f'有 {sum(t>seconds for t in ends)} 段字幕晚于回执总时长，'
                               f'最晚结束于 {max(ends):.3f} 秒。')
                raise ValueError(f'豆包返回的录音时长与本场不符。原音 {duration:.3f} 秒，'
                                 f'回执 {seconds:.3f} 秒，差 {abs(seconds-duration):.3f} 秒。'
                                 f'{tip}时长差不能直接当作漏录。请保留原件并核对同一任务，'
                                 '不要重复提交或跳过校验。已暂停整理和归档。')
    if len(ids)>1 or task and ids and task not in ids:
        raise ValueError('原件任务编号和本场登记的转写任务不一致')
    return next(iter(ids),'')


def adapt(layers, *, task='', duration=None):
    """保留原始匿名标签的对应关系。数字编号沿用，其他标识按第一次出现顺序编号。"""
    source=layers[-1]
    if 'subtitles' not in source:
        raise ValueError('未找到豆包 MediaKit 字幕段')
    provider_id=_check_terminal(layers,task,duration)
    rows=source['subtitles']
    if not isinstance(rows,list) or not rows or 'segments' in source:
        raise ValueError('豆包云端转写未完成或含多种结果')
    labels=[]
    parts=[]
    for i,row in enumerate(rows,1):
        if not isinstance(row,dict):
            raise ValueError(f'豆包原件第 {i} 段结构异常')
        speaker=row.get('speaker')
        if type(speaker) not in (str,int) or not re.fullmatch(r'[^\x00-\x1f\x7f]{1,160}',str(speaker)) or not str(speaker).strip():
            raise ValueError(f'豆包原件第 {i} 段缺少有效说话人，请检查原任务是否打开说话人识别')
        who=str(speaker)
        if who.casefold().strip() in ('none','null','unknown','未知','-1'):
            raise ValueError(f'豆包原件第 {i} 段无法区分说话人，保留原件待核')
        labels.append(who)
        parts.append(dict(start=row.get('start_time'),end=row.get('end_time'),text=row.get('subtitle_text')))
    unique=list(dict.fromkeys(labels))
    if len(unique)>999999:
        raise ValueError('豆包返回的说话人数量超出允许范围')
    numbers=[re.fullmatch(r'[Ss]?(\d{1,6})',name) for name in unique]
    mapping={k:int(m[1]) for k,m in zip(unique,numbers) if m}
    if len(set(mapping.values()))!=len(unique):
        mapping={k:i for i,k in enumerate(unique,1)}
    for item,who in zip(parts,labels):
        item['speaker']=mapping[who]
    # 不在交接摘要中回显潜在真实名。每个 S 编号对应的原标签可由原件首现行反查。
    first={}
    for i,item in enumerate(parts,1):
        first.setdefault('S%02d'%item['speaker'],i)
    metadata={'source_format':'MediaKit','speaker_first_row':first}
    if provider_id:
        metadata['provider_task']=provider_id
    return dict(source='豆包工作 MediaKit 云端转写',segments=parts),metadata