"""录音目录、会后任务和知识库入口共用的本地场次名。"""
import re
import unicodedata
from datetime import datetime

STAMP = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{4}')
# Windows 路径分隔符、V2 来源链接及 Obsidian 链接保留符，尽量保留字面意思。
REPLACE = str.maketrans('<>:"/\\|?*#[]^', '＜＞：＂／＼｜？＊＃［］＾')
LIMIT = 96

def clean_title(raw):
    text = ''.join(' ' if c.isspace() else c for c in raw
                   if c.isspace() or unicodedata.category(c) not in ('Cc','Cf','Cs'))
    text = unicodedata.normalize('NFC', ' '.join(text.split())).translate(REPLACE)
    text = text.rstrip(' .')
    # 给分析缓存文件、自动复盘和重名编号预留空间。截断时避开 UTF-16 代理对。
    return text.encode('utf-16-le')[:LIMIT*2].decode('utf-16-le','ignore').rstrip(' .')

def folder_name(stamp, title, number=1):
    base = stamp + ('_'+title if title else '')
    return base if number==1 else f'{base}_第{number}场'

def valid_session(label):
    if not isinstance(label,str) or not STAMP.fullmatch(label[:15]):return False
    try:datetime.strptime(label[:15],'%Y-%m-%d_%H%M')
    except ValueError:return False
    tail=label[15:]
    if not tail:return True
    if not tail.startswith('_') or not 2<=len(tail)<=LIMIT+14:return False
    title=tail[1:]
    if clean_title(title)==title:return True
    # 满长度的名称仍允许在末尾追加冲突序号。
    match=re.fullmatch(r'(.+)_第[0-9]+场',title)
    return bool(match and clean_title(match[1])==match[1])

