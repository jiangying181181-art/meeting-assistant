"""拖入本地文件或文件夹。保留源文件，每个录音独立生成一份交接单。"""
from __future__ import annotations

import subprocess
import sys
import wave
from pathlib import Path

import imageio_ffmpeg

from meeting_live import make_session
from 会后处理.meeting_console import Console, elapsed, handoff_keys
from 会后处理.云端交接 import handoff as bridge

AUDIO_EXT = {
    '.m4a', '.mp3', '.amr', '.3gp', '.wav', '.aac', '.ogg', '.flac', '.wma', '.mp4',
    '.opus', '.webm', '.mov', '.mkv', '.m4b', '.aif', '.aiff', '.caf', '.3g2',
    '.spx', '.gsm', '.au', '.voc', '.w64', '.raw', '.alac',
}


def files_for(targets):
    for target in targets:
        path = Path(target)
        if path.is_file():
            # 明确拖入单个文件时，即使没有常见扩展名，也尝试解码其音轨。
            yield path
        elif path.is_dir():
            for item in sorted(path.iterdir()):
                if item.suffix.lower() in AUDIO_EXT and item.is_file():
                    yield item
        else:
            print('文件或目录不存在。' + str(path))


def convert_to_wav16k(src, dst_wav):
    target = Path(dst_wav)
    temp = target.with_name('导入中.wav')
    cmd = [
        imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-n', '-loglevel', 'error', '-xerror',
        '-protocol_whitelist', 'file', '-i', str(Path(src).resolve()), '-map', '0:a:0', '-vn',
        '-ar', '16000', '-ac', '1', '-c:a', 'pcm_s16le', str(temp),
    ]
    result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode != 0:
        raise RuntimeError('音频转换失败。' + result.stderr.decode('utf-8', 'replace')[:180])
    with wave.open(str(temp), 'rb') as audio:
        size = audio.getnframes()
        if size <= 0 or audio.getparams()[:3] != (1, 2, 16000):
            raise ValueError('导入音频为空或格式异常。')
        audio.setpos(size - 1)
        if len(audio.readframes(1)) != 2:
            raise ValueError('音频末尾不完整。')
    # Windows 上如果已有同名文件，rename 会失败，绝不替换已有录音。
    temp.rename(target)
    return size / 16000


def main():
    files = list(files_for(sys.argv[1:]))
    if not files:
        print('未找到录音。请拖入音频、带音轨的视频或包含录音的文件夹。')
        return 1

    print(f'待导入 {len(files)} 个文件。', flush=True)
    ready = []
    for index, src in enumerate(files, 1):
        print(f'\n[{index}/{len(files)}] 正在导入 {src.name}', flush=True)
        try:
            sess = make_session('导入')
            print(f'本场目录  {sess}', flush=True)
            duration = convert_to_wav16k(src, sess / 'meeting.wav')
            note = f'导入已保存 {elapsed(duration)}'
            data = bridge.register(sess, note, auto_name=True)
            ready.append((sess, data))
            print(note, flush=True)
            if len(files) > 1:
                print(f"WorkBuddy 本场口令  整理会议 {data['id']}")
        except Exception as exc:
            print(f'未完成导入。{str(exc)[:220]} 原文件保留。', flush=True)

    if len(files) == 1 and ready:
        console = Console()
        try:
            handoff_keys(console, *ready[0])
        finally:
            console.restore()
    elif ready:
        print('WorkBuddy 请在「会议记录」项目逐场发送带编号口令。每场只选一端，独立复核通过后才归档。')
        print('豆包工作（试用）请先选 meeting-organize，再从各场操作手册复制豆包完整口令。仅发四字可能误查日历。')
        print('如提示使用积分，请核对本场后确认。归档后打开各场的会议报告.html。')
        if len(ready) == len(files) and sys.stdin.isatty() and sys.stdout.isatty():
            input('各场操作手册在会后整理目录。回车关闭本窗口。')
    return 0 if len(ready) == len(files) else 1


if __name__ == '__main__':
    raise SystemExit(main())
