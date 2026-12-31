"""回车录一场，再次回车保存。会后支持 WorkBuddy 及豆包工作试用，录音时不向云端上传。"""
from __future__ import annotations

import contextlib
import ctypes
import datetime
import hashlib
import msvcrt
import os
import queue
import shutil
import time
from pathlib import Path
from 会后处理.recording_panel import snapshot

from paths import RECORDINGS_DIR as ROOT
from 会后处理 import audio_quality as aq
from 会后处理.meeting_console import Console, elapsed, handoff_keys
from 会后处理.session_names import clean_title, folder_name


class RecordingBusy(RuntimeError):
    pass


@contextlib.contextmanager
def recording():
    """同一项目一次只占用一个录音流。窗口可以并存，退出进程会自动释放句柄。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    identity = hashlib.sha256(os.fsencode(os.path.normcase(ROOT))).hexdigest()[:24]
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, False, 'Local\\PortableMeetingCapture_' + identity)
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    try:
        if error == 183:  # ERROR_ALREADY_EXISTS
            raise RecordingBusy('本项目已有窗口正在录音。请先在原窗口按回车保存。')
        yield
    finally:
        kernel.CloseHandle(handle)


def make_session(name=''):
    stamp = datetime.datetime.now().strftime('%Y-%m-%d_%H%M')
    title = clean_title(name)
    number = 1
    while True:
        path = Path(ROOT) / folder_name(stamp, title, number)
        try:
            path.mkdir(parents=True, exist_ok=False)
            return path
        except FileExistsError:
            number += 1


def _stop_requested():
    if not msvcrt.kbhit():
        return False
    key = msvcrt.getwch()
    if key in ('\x00', '\xe0'):
        msvcrt.getwch()
    return key == '\r'


def _optional_subtitles(online):
    """不要求安装字幕，任何加载异常都不能影响核心采集。"""
    home = os.environ.get('MEETING_CLOUD_HOME')
    if not home:
        return None, ''
    try:
        from 运行环境 import caption_runtime
        recognizer = caption_runtime.open_local(Path(home))
        if recognizer is None:
            return None, ''
        from 会后处理.live_captions import LiveCaptions
        return LiveCaptions(recognizer, online), ''
    except Exception:
        return None, '字幕不可用，仍在录音。会后可重新安装字幕'


def _collect(sess, console, online):
    """以采样帧计时。回调只入队，录制线程写入原声与转写副本。"""
    console.draw(sess.name, '准备中', {}, '看到“录音中”即可讲话，按回车结束。')
    frames = queue.SimpleQueue()

    def callback(indata, count, timing, status):
        frames.put((bytes(indata), bool(status), time.monotonic(), getattr(timing, 'inputBufferAdcTime', None)))

    remote = None
    remote_note = ''
    broken = False
    stream, fmt = aq.open_input(callback)
    try:
        rec = aq.Recorder(sess, fmt, online)
    except BaseException:
        stream.close()
        raise
    quality = f"{fmt['rate']/1000:g} kHz  {fmt['channels']} 声道"

    subtitles = None
    subtitle_note = ''
    recent = []

    def show(force=False):
        frame = snapshot(rec, online, remote, remote_note, time.monotonic())
        if subtitles is not None:
            while subtitles.ready:
                recent.append(subtitles.ready.popleft())
                del recent[:-80]
                force = True
            dual = online and frame['remote_state'] in ('准备系统声', '系统声录制中', '等待电脑播放')
            frame['caption_mode'] = '[现场]  [系统声]' if dual else '[现场]'
        note = subtitle_note or (subtitles.note if subtitles is not None else '')
        if note:
            frame['warning'] = '。'.join(filter(None, (frame['warning'], note)))
        console.draw(sess.name, '录音中', frame, *recent, force=force)

    try:
        subtitles, subtitle_note = _optional_subtitles(online)
        if online:
            try:
                from 会后处理.online_track import Loopback
                remote = Loopback(sess)
                if subtitles is not None:
                    remote.caption_tap = subtitles.tap
                remote.start()
            except Exception:
                remote_note = '系统声不可用，仅录麦克风'
        try:
            stream.start()
            last = disk_check = time.monotonic()
            if not console.interactive:
                print('录音中，按回车停止并保存。', flush=True)
            try:
                show(True)
                while not _stop_requested():
                    now = time.monotonic()
                    if now >= disk_check:
                        disk_check = now + 5
                        try:
                            if shutil.disk_usage(sess).free < 2_000_000_000:
                                rec.warn('可用空间不足 2 GB')
                        except OSError:
                            rec.warn('无法读取磁盘余量，请检查存储空间')
                    show()
                    try:
                        buf, overflow, ts, adc = frames.get(timeout=.2)
                    except queue.Empty:
                        gap = time.monotonic() - last
                        if gap > 2:
                            rec.warn('输入断流，请检查麦克风')
                            if not stream.active or gap >= 12:
                                broken = True
                                break
                        continue
                    last = ts
                    data = rec.receive(buf, overflow, ts, adc)
                    if subtitles is not None and data and not subtitle_note:
                        try:
                            subtitles.feed(data, rec.zero, rec.low.getnframes())
                        except Exception:
                            subtitle_note = '字幕处理异常，仍在录音'
                            subtitles.closed.set()
            except KeyboardInterrupt:
                pass
        finally:
            end_requested = time.monotonic()
            if subtitles is not None:
                subtitles.closed.set()
            recent.clear()
            try:
                stream.stop()
            except Exception:
                broken = True
            if remote is not None:
                try:
                    remote.stop()
                except Exception:
                    remote_note = '系统声异常，保留麦克风'
            console.draw(sess.name, '保存中', {}, '正在保存本场音频，请勿关窗。', force=True)
            while not frames.empty():
                rec.receive(*frames.get_nowait())
            if rec.wall_end is not None:
                # 队列中的尾音已经入库，只有实际缺失的时间需要补齐。
                gap = min(end_requested - rec.wall_end, end_requested - rec.zero - rec.seconds)
                if gap > .5:
                    rec.fill(gap)
    except BaseException:
        broken = True
        raise
    finally:
        with contextlib.suppress(Exception):
            stream.close()
        if subtitles is not None:
            with contextlib.suppress(Exception):
                subtitles.close()
        rec.meta['interrupted'] = broken or not rec.real_frames
        rec.finish()
    if not rec.real_frames:
        raise RuntimeError('没有收到录音帧，请检查麦克风。未提交空录音。')
    return rec, quality, remote, remote_note


def _mix(sess, console, rec, remote, note):
    try:
        if note or not remote or remote.started_at is None or not remote.path:
            raise ValueError('无可用的系统声音轨')
        rec.meta['remote_status'] = remote.status
        rec.meta['remote_longest_quiet_s'] = round(getattr(remote, 'max_silence', 0), 2)
        parts = list(getattr(remote, 'paths', None) or [remote.path])
        rec.meta['remote_files'] = [p.name for p in parts]
        if '静音' in remote.status:
            return remote.status
        offset = remote.started_at - rec.zero
        console.draw(sess.name, '双路合成中', {}, '原声已保存，正在对齐麦克风和系统声。', force=True)
        aq.mix_remote(sess, parts, offset)
        rec.meta['remote_offset'] = round(offset, 4)
        return '已合成双路' if remote.status == '系统声已保存' else '系统声部分中断，已合成可用片段'
    except Exception as exc:
        rec.meta['mix_error'] = type(exc).__name__
        return note or '系统声未合成，仅保留麦克风'


def capture(sess, console, online=False):
    with recording():
        rec, quality, remote, note = _collect(sess, console, online)
    # 释放录音互斥后再合成，其他窗口无需等待合成、计算摘要或用户按键。
    if online:
        note = _mix(sess, console, rec, remote, note)
        rec.meta['remote'] = note
    issues = []
    if rec.meta['interrupted']:
        issues.append('麦克风中断')
    if rec.meta['dropouts'] or rec.meta.get('overflow'):
        issues.append('录音缺口或丢帧')
    if rec.meta.get('clipped'):
        issues.append('疑似爆音')
    if rec.meta.get('archive_error'):
        issues.append('高清原声异常')
    if rec.quiet >= rec.seconds - .001:
        issues.append('麦克风全程低电平')
    if online and note not in ('已合成双路', '系统声全程静音'):
        issues.append(note)
    rec.meta['issues'] = issues
    rec.save()
    if rec.status_error:
        issues.append('质量记录未写入')
    warning = ('需核查 · ' + '、'.join(issues) + '。') if issues else ''
    return (warning + f'已保存 {elapsed(rec.seconds)}  {quality}  {note}').strip()


def main():
    from 会后处理.云端交接 import handoff as bridge

    console = Console()
    try:
        while True:
            console.draw('新会议', '待开始', {}, force=True)
            if not console.interactive:
                print('默认录麦克风和系统声（含通知音），仅录麦克风请在名称前输入 /现场 和空格。')
                print('WorkBuddy 在「会议记录」发「整理会议」。豆包工作（试用）请先选 meeting-organize，再用本场完整口令。')
            name = input(('\n' if console.interactive else '') + '会议名称（选填）> ')
            online, name = aq.split_mode(name.strip())
            sess = make_session(name)
            try:
                record = capture(sess, console, online)
                break
            except RecordingBusy as exc:
                # 仅移除本窗口刚取得的空目录。若已有文件则保留。
                with contextlib.suppress(OSError):
                    sess.rmdir()
                print(f'\n{exc}', flush=True)
                if not console.interactive:
                    return 1
                if input('回车重试，输入 Q 关闭本窗口。').strip().lower() == 'q':
                    return 0
            except Exception as exc:
                print(f'\n录音未正常完成。{exc}\n已写入的文件保留在 {sess}', flush=True)
                return 1
        try:
            data = bridge.register(sess, record, auto_name=not clean_title(name))
        except Exception as exc:
            print(f'\n录音保留在 {sess}。未能生成交接单，请勿重复录制。{exc}', flush=True)
            return 1
        handoff_keys(console, sess, data)
        return 0
    finally:
        console.restore()


if __name__ == '__main__':
    raise SystemExit(main())
