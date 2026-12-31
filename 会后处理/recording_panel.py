"""录音时从已有音轨读取电平。只绘制窗口，不触碰音频、增益和云端资料。"""
import math
import re
import unicodedata
from itertools import islice


def snapshot(rec, online, remote, remote_note, now, *, subtitles=None):
    """返回这一帧的独立快照。断流时不把上次的响度留在屏幕上。"""
    waiting = not rec.real_frames
    stale = not waiting and rec.wall_end is not None and now - rec.wall_end > .65
    warning = [rec.alert] if rec.seconds < rec.warn_until and rec.alert else []
    remote_state = remote_note or (getattr(remote, 'status', '') if online else '')
    # 电脑可能先静默很久，中途才加入通话。设备捕获正常时等待声音，不将无播放当断流。
    connected = online and not remote_note and (
        remote_state == '系统声录制中' or remote_state.startswith('系统声长时间无信号'))
    remote_level = getattr(remote, 'level_dbfs', None) if connected else None
    if connected:
        if remote_level is None or remote_level <= -99.9:
            remote_state, remote_level = '等待电脑播放', None
        else:
            remote_state = '系统声录制中'
    elif online and remote_state not in ('', '准备系统声'):
        warning.append(remote_state)
    if subtitles is False:
        warning.append('字幕不可用，仍在录音')
    return dict(cloud=True, seconds=rec.seconds, online=online, warning='。'.join(warning),
                mic_dbfs=None if waiting or stale else rec.level,
                mic_state='等待信号' if waiting else '信号中断' if stale else '',
                remote_dbfs=remote_level, remote_state=remote_state,
                device=rec.fmt.get('device', ''),
                format=f"{rec.rate / 1000:g} kHz  {rec.ch} 声道")


def _cols(text):
    return sum(2 if unicodedata.east_asian_width(ch) in 'WFA' else 1 for ch in text)


def _meter(label, value, state, detail, width, color):
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError):
        value = None
    if value is None or not math.isfinite(value):
        ratio = 0
        level = state or '等待信号'
        color = 93 if state in ('未接入', '信号中断', '已中断') else 90
    else:
        db = max(-100., min(0., value))
        ratio = max(0., (db + 60) / 60)
        level = '静音' if db <= -99.9 else f'{db:.0f} dBFS'
        if db >= -3:
            color = 93
    # 两路共用 -60 至 0 dBFS 刻度。ASCII 在中文旧控制台也固定占一列。
    head = label + '  '
    if width < 25:
        head = label + ' '
        level = {'等待信号':'等待', '等待声音':'等待', '信号中断':'中断', '准备中':'准备',
                 '未接入':'未接', '已中断':'中断', '无信号':'无声'}.get(level, level.replace(' dBFS', ''))
    if width < 17:
        head = label[:1] + ' '
    n = max(2, min(26, width - _cols(head) - (13 if width >= 25 else 8)))
    filled = min(n, max(1, round(ratio * n))) if ratio else 0
    bar = '[' + '=' * filled + '.' * (n - filled) + ']'
    space = 9 if width >= 25 else 4
    line = head + bar + '  ' + ' ' * max(0, space - _cols(level)) + level
    if detail and _cols(line) + 3 + _cols(detail) <= width:
        line += '   ' + detail
    return line, color


def view_recording(data, name, width, height, fit, wrap, captions=None):
    """顶部优先放时间、信号和停止键。只有下方字幕取最近几行。"""
    width, limit = max(1, width), max(1, height - 1)
    online = bool(data.get('online'))
    seconds = max(0, int(data.get('seconds', 0)))
    clock = f'{seconds//3600:02d}:{seconds//60%60:02d}:{seconds%60:02d}'
    title = re.sub(r'^\d{4}-\d{2}-\d{2}_\d{4}_', '', str(name))
    active = online and data.get('remote_state', '') in ('系统声录制中', '等待电脑播放', '准备系统声')
    mode = '双路录音' if active else '仅麦克风'
    header = '录音中  ' + clock if width >= 16 else '录音 ' + clock
    if width >= 28:
        header += '   ' + mode
    if width >= 40:
        header += '   |   ' + title
    rows = []

    def add(text, color):
        if len(rows) < limit:
            rows.append((fit(text, width), color))

    add(header, 92)
    add(*_meter('麦克风', data.get('mic_dbfs'), data.get('mic_state'), data.get('format'), width, 92))
    if online:
        remote = data.get('remote_state', '')
        if remote == '等待电脑播放':
            status = '待机'
        elif remote == '系统声录制中':
            status = '等待声音'
        elif remote == '准备系统声':
            status = '准备中'
        elif '中断' in remote:
            status = '已中断'
        elif '无信号' in remote or '静音' in remote:
            status = '无信号'
        else:
            status = '未接入'
        add(*_meter('系统声', data.get('remote_dbfs'), status, remote, width, 96))

    warning = data.get('warning', '')
    stop = '回车停止并保存' if width >= 16 else '回车停止'
    if width >= 40 and data.get('device'):
        stop += '   |   ' + str(data['device'])
    if 21 <= width < 28:
        stop += '  ' + ('双路' if active else '单路')
    if warning and len(rows) + 1 >= limit:
        add('! ' + warning, 93)
    else:
        add(stop, 97)
        if warning:
            add('! ' + warning, 93)
    if captions is None:
        if width < 40:
            add(mode + '  ' + title, 96)
        if width < 40 and data.get('device'):
            add(data['device'], 90)
        if data.get('format') and not any(data['format'] in s for s, _ in rows):
            add(data['format'], 90)
        return rows
    if limit - len(rows) >= 4 and width >= 32 and height >= 12:
        header = '实时字幕  '
        if width>=42 and data.get('caption_mode'):
            header += data['caption_mode'] + '  '
        add(header + '-' * max(0,width-_cols(header)), 90)
    room = limit - len(rows)
    if room:
        # 按需从末尾取行，避免长会议为了刷新电平反复排版整屏历史。
        bottom = ((part, 96 if line[11:].startswith('[系统声]') else 97)
                  for line in reversed(captions) for part in reversed(list(wrap(line,width))))
        rows.extend(reversed(list(islice(bottom, room))))
    return rows


def live_ansi(text, color):
    """发亮的实心段表示当前强度，未点亮的部分用灰点标记。"""
    content = f'\033[{color}m' + text
    if text.startswith(('麦克风 ', '系统声 ', '麦 ', '系 ')) and color in (92, 93, 96, 90):
        def paint(m):
            on, off = m.groups()
            return ('[' + (f'\033[{color + 10}m{on}' if on else '') +
                    f'\033[0;90m{off}\033[{color}m]')
        content = re.sub(r'\[(=*)(\.*)\]', paint, content, count=1)
    return content + '\033[0m\033[K'
