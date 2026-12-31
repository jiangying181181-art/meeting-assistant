"""Windows 会议窗口。录音中给出计时和设备提示，会后只等待本场快捷键。"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
if __package__:
    from .recording_panel import view_recording, live_ansi
else:
    from recording_panel import view_recording, live_ansi

BASE = Path(__file__).resolve().parents[1]


def elapsed(seconds):
    s = max(0, int(seconds))
    return f'{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}'


def fit(text, width):
    result = []
    for c in str(text):
        if unicodedata.category(c).startswith('C'):
            c = ' '
        w = 2 if unicodedata.east_asian_width(c) in ('W', 'F', 'A') else 1
        if width < w:
            break
        width -= w
        result.append(c)
    return ''.join(result)


def wrap_text(text, width):
    text = ''.join(' ' if unicodedata.category(ch).startswith('C') else ch for ch in str(text))
    while text:
        line = fit(text, width)
        if not line:
            break
        yield line
        text = text[len(line):]


def view(data, name, state, width, height, extra=()):
    rows = []

    def add(text, color=97):
        rows.extend((line, color) for line in wrap_text(text, width))

    compact = width < 58 or height < 16
    limit = max(1, height - (3 if state == '待开始' else 1))
    if state == '录音中':
        return view_recording(data, name, width, height, fit, wrap_text, extra if data.get('caption_mode') else None)
    elif state == '待开始':
        if not compact or (height >= 12 and width >= 30):
            add('个人非商业免费 商用须书面授权' if compact else '个人非商业使用免费，商用须事先取得书面授权。见 LICENSE。',90)
        add('默认双路 含通知音' if compact else '默认双路    录麦克风和系统声，含电脑通知音。',93)
        add('/现场 仅麦克风' if compact else '仅麦克风    输入 /现场 或 /现场 会议名。',96)
        add('回车开始/保存' if compact else '回车开始录音，再按回车保存。电脑中途才出声也会录入。',92)
        add('W 复制 WorkBuddy' if compact else 'WorkBuddy 在「会议记录」发「整理会议」，多场按 W 复制。', 92)
        add('D 复制 豆包工作试用' if compact else '豆包工作（试用）先选 meeting-organize，再按 D 复制。', 93)
        add('先选meeting-organize' if compact else '豆包只发四字可能误查日历，请粘贴完整口令。', 93)
        add('会议名可留空' if compact else '会议名可留空。请保持默认播放设备不变。/线上 仍可使用。')
        if not compact:
            add('留空时先按时间保存，整理后再命名。')
            add('保存后按 W 或 D 复制本场口令，按 R 打开归档后的会议报告。')
            add('需要实时字幕可预先双击「安装实时字幕.cmd」。', 90)
            add('请等窗口显示“录音中”再讲话。', 93)
    elif data.get('id'):
        key = data['id']
        note = data.get('record', '')
        warn = note.startswith('需核查')
        hint = extra[0] if extra else ''
        if compact:
            add(key if width < 25 else ('需核查 ' if warn else '已保存 ') + key, 93 if warn else 92)
            add('会议记录 整理会议', 96)
            add('W 复制 WorkBuddy', 92)
            add('D 复制 豆包工作试用', 93)
            add('先选meeting-organize', 93)
            add('R 报告 O 手册 F 目录')
            add('N 新开 Q 关闭' + (' 需核查' if warn else ''), 93 if warn else 97)
            if hint:
                if hint.startswith('已复制'):
                    hint = '已复制 先选技能' if '豆包工作' in hint else '已复制 WorkBuddy'
                hint = fit(hint, width)
        else:
            add('录音已保存    ' + key, 92)
            add('在「会议记录」项目每场只选一端。', 96)
            add('W 复制 WorkBuddy 口令    D 复制 豆包工作试用口令', 92)
            add('WorkBuddy 只有一场待办时可发「整理会议」。', 96)
            add('豆包工作（试用）先选 meeting-organize，再按 D 复制。', 93)
            add('豆包只发四字可能误查日历，请粘贴完整口令。', 93)
            add('R 打开会议报告    O 操作手册    F 本场目录')
            add('N 新开会议        Q 关闭本窗口')
        if hint:
            add(hint, 93)
        if warn:
            add(note.split('。')[0], 93)
        add('已领取的场次请回原平台继续，勿重复提交。')
        add('若提示使用积分，请核对本场后确认。', 93)
        add('若需上传附件，按 F 找到 meeting.wav。')
        add('整理和独立复核完成后，按 R 看归档的会议报告。', 92)
        add('口令只会复制到剪贴板，录音不会自动上传。', 90)
        add(name, 90)
        if not warn:
            add(note, 90)
    else:
        add('会议助手  /  ' + state, 93)
        for text in extra:
            add(text)
    return rows[:limit]


def copy_prompt(text):
    clip = Path(os.environ['SystemRoot']) / 'System32/clip.exe'
    subprocess.run([str(clip)], input=text.encode('utf-16le'), creationflags=subprocess.CREATE_NO_WINDOW,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=4)


def new_window():
    # 运行固定的相对文件名。项目路径由 cwd 传递，即使有空格也不会被当作命令解析。
    cmd = Path(os.environ['SystemRoot']) / 'System32/cmd.exe'
    if not (BASE / '启动会议助手.cmd').is_file():
        raise FileNotFoundError('请检查启动会议助手.cmd 是否完整。')
    return subprocess.Popen([str(cmd), '/d', '/c', r'.\启动会议助手.cmd'], cwd=BASE,
                            creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True)


def handoff_keys(console, session, data):
    """只处理本场的本地操作。窗口空闲时不读交接单，不轮询云端。"""
    import msvcrt
    from 会后处理.云端交接 import handoff as bridge

    if not console.interactive:
        for line, _ in view(data, session.name, '已保存', 100, 40):
            print(line)
        print('WorkBuddy 本场口令  整理会议 ' + data['id'])
        print('豆包工作（试用）请先选 meeting-organize，再从操作手册复制完整口令。')
        return
    hint = ''
    while True:
        console.draw(session.name, '已保存', data, hint)
        if not msvcrt.kbhit():
            time.sleep(.15)
            continue
        key = msvcrt.getwch()
        if key in ('\x00', '\xe0'):
            msvcrt.getwch()
            continue
        key = key.lower()
        if key == 'q':
            return
        try:
            if key in ('w', 'd'):
                session, current = bridge.locate(session, data['id'])
                if current.get('phase') == 'done':
                    hint = '已归档，按 R 查看会议报告。'
                    continue
                owner = current.get('organizer')
                if owner and owner != ('workbuddy' if key == 'w' else 'doubao'):
                    target = {'workbuddy':'WorkBuddy', 'doubao':'豆包工作'}.get(owner, '原平台')
                    hint = f'请回 {target} 继续'
                    continue
                text = bridge.prompt(data['id'], key)
                if not text.startswith('整理会议 ' + data['id']):
                    hint = '交接程序版本不符，请重开窗口。'
                    continue
                copy_prompt(text)
                hint = ('已复制，发到 WorkBuddy「会议记录」。' if key == 'w'
                        else '已复制豆包工作试用口令，选 meeting-organize 后粘贴。')
            elif key == 'n':
                new_window()
                hint = '已打开新会议窗口。'
            elif key in ('f', 'o', 'r'):
                session, current = bridge.locate(session, data['id'])
                if key == 'r' and current['phase'] != 'done':
                    hint = '本场还未归档。' + bridge.PHASES[current['phase']]
                    continue
                if key == 'f':
                    path = session
                else:
                    path = bridge.check_path(session, bridge.GUIDE if key == 'o' else '会议报告.html')
                available = path.is_dir() if key == 'f' else path.is_file()
                if available:
                    os.startfile(str(path))
                    hint = ''
                else:
                    hint = '未找到文件，请按 F 查看本场目录。'
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            hint = '本次操作未完成，请先核对本场交接单。'


class Console:
    def __init__(self):
        self.interactive=sys.stdout.isatty() and sys.stdin.isatty() and os.name=='nt'
        self.last_title=None
        self.vt=False
        self.previous_size=None
        self.last_draw=0
        self.previous_frame=None
        if self.interactive:
            k=ctypes.windll.kernel32
            self.h=ctypes.c_void_p(k.GetStdHandle(-11))
            self.mode=ctypes.c_ulong()
            self.vt=bool(k.GetConsoleMode(self.h,ctypes.byref(self.mode)) and k.SetConsoleMode(self.h,self.mode.value|5))
    def draw(self, name, state, data, *extra, force=False):
        if not self.interactive:return
        t=time.monotonic()
        title=f'会议助手 V2.1.1 | {name} | {state}'
        if state=='待开始':title+=' | 个人非商业免费 商用须事先书面授权'
        if state=='录音中' and data.get('warning'):title+=' | '+data['warning']
        if title==self.last_title and not force and t-self.last_draw<(.08 if state=='录音中' else .28):return
        self.last_draw=t
        try:
            k=ctypes.windll.kernel32
            if title!=self.last_title:
                k.SetConsoleTitleW(title)
                self.last_title=title
            cols,height=os.get_terminal_size(sys.stdout.fileno())
            width=max(2,min(116,cols-2))
            frame=view(data,name,state,width,height,extra)
            size=(cols,height,len(frame),state)
            if frame==self.previous_frame and size==self.previous_size:return
            if state=='录音中':
                # 只更新变化行。字幕换行时不清空状态栏，缩小窗口后也不会遗留旧行。
                reset = not self.previous_size or self.previous_size[:2] != size[:2] or self.previous_size[-1] != state
                previous = [] if reset else self.previous_frame
                changed = [(i, frame[i] if i < len(frame) else ('', 97))
                           for i in range(max(len(frame), len(previous)))
                           if i >= len(frame) or i >= len(previous) or frame[i] != previous[i]]
                if self.vt:
                    chunk = '\033[2J' if reset else ''
                    for i, (line, color) in changed:
                        chunk += f'\033[{i+1};1H' + live_ansi(line, color)
                    sys.stdout.write(chunk)
                else:
                    # 旧终端按实际光标位置擦除行尾，不猜汉字或特殊字符的宽度。
                    import struct
                    raw=ctypes.create_string_buffer(22)
                    written=ctypes.c_ulong()
                    if reset and k.GetConsoleScreenBufferInfo(self.h,raw):
                        sx,sy=struct.unpack_from('hh',raw)
                        k.FillConsoleOutputCharacterW(self.h,ctypes.c_wchar(' '),sx*sy,0,ctypes.byref(written))
                    for i,(line,_) in changed:
                        if not k.SetConsoleCursorPosition(self.h,i<<16):
                            continue
                        sys.stdout.write(line)
                        sys.stdout.flush()
                        if k.GetConsoleScreenBufferInfo(self.h,raw):
                            sx,_,x,y=struct.unpack_from('hhhh',raw)
                            if y==i and x<sx:
                                k.FillConsoleOutputCharacterW(self.h,ctypes.c_wchar(' '),sx-x,(y<<16)|x,ctypes.byref(written))
            elif self.vt:
                clear='\033[2J' if size!=self.previous_size else ''
                text='\r\n'.join(f'\033[{c}m{v}\033[0m\033[K' for v,c in frame)
                sys.stdout.write(clear+'\033[H'+text)
            else:
                # 兼容未启用虚拟终端的旧控制台。
                if self.previous_size!=size:
                    raw=ctypes.create_string_buffer(22)
                    if k.GetConsoleScreenBufferInfo(self.h,raw):
                        import struct
                        sx,sy=struct.unpack_from('hh',raw)
                        written=ctypes.c_ulong()
                        k.FillConsoleOutputCharacterW(self.h,ctypes.c_wchar(' '),sx*sy,0,ctypes.byref(written))
                k.SetConsoleCursorPosition(self.h,0)
                sys.stdout.write('\n'.join(v+' '*max(0,width-len(v.encode('gbk','replace'))) for v,_ in frame))
            sys.stdout.flush()
            self.previous_size=size
            self.previous_frame=frame
        except (OSError,ValueError):
            # 刷新失败也不能打断正在保存的录音。
            self.previous_size=None
    def restore(self):
        if self.vt:
            ctypes.windll.kernel32.SetConsoleMode(self.h,self.mode.value)
