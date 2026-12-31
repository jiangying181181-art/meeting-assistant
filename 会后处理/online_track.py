"""可选的系统播放声轨。只有主程序显式调用 start() 才访问默认播放设备。"""
import ctypes as ct
import math
import struct
import threading
import time
import wave
from contextlib import ExitStack, closing, contextmanager
from functools import partial
from pathlib import Path
from uuid import UUID


_P, _U32, _U64 = ct.c_void_p, ct.c_uint32, ct.c_uint64
_LOOPBACK = 0x00020000           # AUDCLNT_STREAMFLAGS_LOOPBACK
_SILENT, _BAD_TIME = 2, 4        # AUDCLNT_BUFFERFLAGS
_TICKS = 10_000_000              # WASAPI 把 QPC 时间戳换算为 100 ns
_PART_BYTES = 2_000_000_000      # PCM 数据上限，向下取整到完整采样帧
_WARN_SECONDS = 60


def _guid(value):
    return (ct.c_ubyte * 16).from_buffer_copy(UUID(value).bytes_le)


def _method(obj, slot, *types):
    """按 Windows SDK 的 COM 接口顺序绑定方法，HRESULT 失败时抛出 OSError。"""
    table = ct.cast(obj, ct.POINTER(ct.POINTER(_P))).contents
    signature = ct.WINFUNCTYPE(ct.HRESULT, _P, *types)
    return partial(signature(table[slot]), obj)


def _format(address):
    tag, channels, rate, _, align, bits = struct.unpack('<HHIIHH', ct.string_at(address, 16))
    if tag == 0xfffe:  # WAVEFORMATEXTENSIBLE
        if ct.c_uint16.from_address(address + 16).value < 22:
            raise ValueError('音频格式不完整')
        sub = UUID(bytes_le=ct.string_at(address + 24, 16))
        if sub not in (UUID('00000001-0000-0010-8000-00aa00389b71'),
                       UUID('00000003-0000-0010-8000-00aa00389b71')):
            raise ValueError('不支持的音频编码')
        tag = sub.time_low
    if not (1 <= channels <= 32 and 8000 <= rate <= 384000 and align * 8 == channels * bits):
        raise ValueError('播放设备参数异常')
    if not ((tag == 3 and bits == 32) or (tag == 1 and bits in (16, 24, 32))):
        raise ValueError('不支持的音频编码')
    return channels, rate, align, tag


def _pcm16(data, tag, width):
    if tag == 1 and width == 2:
        return data
    import numpy as np
    if tag == 1:   # 整数 PCM 高位对齐，保留最高两字节
        return np.frombuffer(data, np.uint8).reshape(-1, width)[:, -2:].tobytes()
    samples = np.frombuffer(data, '<f4')
    return np.clip(np.rint(samples * 32768), -32768, 32767).astype('<i2').tobytes()


class _Capture:
    def __init__(self, client, capture, fmt):
        self.channels, self.rate, self.align, self.tag = fmt
        self.start = _method(client, 10)
        self.stop = _method(client, 11)
        self._get = _method(capture, 3, _P, _P, _P, _P, _P)
        self._release = _method(capture, 4, _U32)

    def read(self):
        data, count, flags, stamp = _P(), _U32(), _U32(), _U64()
        self._get(ct.byref(data), ct.byref(count), ct.byref(flags), None, ct.byref(stamp))
        n = count.value
        if not n:  # AUDCLNT_S_BUFFER_EMPTY，不应调用 ReleaseBuffer
            return None
        try:
            silent = flags.value & _SILENT
            if n > self.rate or (not silent and not data.value):
                raise OSError('无效播放数据')
            raw = None if silent else ct.string_at(data, n * self.align)
        finally:
            self._release(n)
        timestamp = None if flags.value & _BAD_TIME else stamp.value / _TICKS
        pcm = (bytes(n * self.channels * 2) if raw is None else
               _pcm16(raw, self.tag, self.align // self.channels))
        return timestamp, pcm


@contextmanager
def _render_device():
    """仅打开 eRender 回环。初始化、取包、关闭、释放都在同一后台线程。"""
    import numpy  # 在启动数据流之前预热浮点转换
    ole = ct.OleDLL('ole32')
    with ExitStack() as stack:
        ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        stack.callback(ct.windll.ole32.CoUninitialize)

        def acquire(call, *args):
            obj = _P()
            call(*args, ct.byref(obj))
            stack.callback(_method(obj, 2))  # IUnknown::Release
            return obj

        enumerator = acquire(ole.CoCreateInstance,
                             _guid('bcde0395-e52f-467c-8e3d-c4579291692e'), None, 1,
                             _guid('a95664d2-9614-4f35-a746-de8db63617e6'))
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender, eMultimedia)
        device = acquire(_method(enumerator, 4, _U32, _U32, _P), 0, 1)
        client = acquire(_method(device, 3, _P, _U32, _P, _P),
                         _guid('1cb9ad4c-dbfa-4c32-b178-c2f568a703b2'), 1, None)
        mix = _P()
        _method(client, 8, _P)(ct.byref(mix))  # IAudioClient::GetMixFormat
        stack.callback(ct.windll.ole32.CoTaskMemFree, mix)
        fmt = _format(mix.value)
        initialize = _method(client, 3, _U32, _U32, ct.c_int64, ct.c_int64, _P, _P)
        initialize(0, _LOOPBACK, _TICKS // 2, 0, mix, None)  # 共享模式，500 ms 缓冲
        capture = acquire(_method(client, 14, _P, _P),
                          _guid('c8adbd64-e71e-48a0-a4de-185c395cd317'))
        yield _Capture(client, capture, fmt)


class _Volumes:
    """分卷共用一条时间轴。只有正常关闭并验过末帧的卷才交给后续混音。"""
    def __init__(self, target, source, paths):
        self.target, self.paths = target, paths
        self.channels, self.rate = source.channels, source.rate
        self.stride = self.channels * 2
        self.capacity = _PART_BYTES // self.stride
        self.frames = 0
        self._files = ExitStack()
        self._wav = None

    def _open(self):
        number = len(self.paths) + 1
        self._part = (self.target if number == 1 else
                      self.target.with_name(f'{self.target.stem}_{number:03d}.wav'))
        file = self._files.enter_context(self._part.open('xb'))
        self._wav = self._files.enter_context(wave.open(file, 'wb'))
        self._wav.setparams((self.channels, 2, self.rate, 0, 'NONE', 'not compressed'))
        self._checkpoint = 0

    def append(self, data):
        if not self.capacity or len(data) % self.stride:
            raise ValueError('系统声数据未按整帧对齐')
        while data:
            if self._wav is None:
                self._open()
            available = (self.capacity - self._wav.getnframes()) * self.stride
            chunk, data = data[:available], data[available:]
            self._wav.writeframesraw(chunk)
            self.frames += len(chunk) // self.stride
            if self._wav.getnframes() == self.capacity:
                self.close()
            elif self._wav.getnframes() - self._checkpoint >= self.rate:
                self._wav.writeframes(b'')  # 定期更新 WAV 头，降低意外关窗造成的损失
                self._checkpoint = self._wav.getnframes()

    def close(self):
        wav, self._wav = self._wav, None
        self._files.close()
        if wav is None or not wav.getnframes():
            return
        frames = wav.getnframes()
        with wave.open(str(self._part), 'rb') as check:
            if check.getparams()[:4] != (self.channels, 2, self.rate, frames):
                raise OSError('系统声 WAV 头异常')
            check.setpos(frames - 1)
            if len(check.readframes(1)) != self.stride:
                raise OSError('系统声末帧不完整')
        self.paths.append(self._part)


def _signal_span(pcm, channels):
    """按包找有效电平区间，仅用于提醒。低电平和脉冲仍原样保存在音轨里。"""
    import numpy as np
    data = np.frombuffer(pcm, '<i2').reshape(-1, channels)
    # 至少 5% 的采样帧有任一通道达到约 -54 dBFS，排除零星尖峰与极低底噪。
    active = np.flatnonzero(((data >= 64) | (data <= -64)).any(axis=1))
    if active.size >= 2 and active.size * 20 >= len(data):
        return int(active[0]), int(active[-1]) + 1
    return None


class _Timeline:
    """声卡无播放时可能完全不发包，按单调时钟补齐空白，避免后续发言提前。"""
    def __init__(self, out, zero, report):
        self.out, self.zero = out, zero
        self.rate, self.stride = out.rate, out.stride
        self.tap = None
        self.has_nonzero = False
        self.last_signal = 0
        self._report = report

    def pad(self, frame):
        while frame > self.out.frames:
            n = min(frame - self.out.frames, self.rate)
            self.out.append(bytes(n * self.stride))
        self._report((self.out.frames - self.last_signal) / self.rate)

    def frame(self, seconds):
        return round((seconds - self.zero) * self.rate)

    def packet(self, timestamp, pcm, now, stop):
        current = self.out.frames
        length = len(pcm) // self.stride
        # Windows 版 CPython 的 monotonic 与 WASAPI 共用 QueryPerformanceCounter。
        if timestamp is None or not now - 1 <= timestamp <= now + .05:
            # 错误时间戳下仍连续写出同一批包，不把它们挤到相同的时间点。
            pos = self.frame(now) - length
            if current and abs(pos - current) < self.rate // 2:
                pos = current
        else:
            pos = self.frame(timestamp)
        if current and abs(pos - current) < self.rate * .003:
            pos = current  # 避免相邻包的亚毫秒抖动造成断音
        if stop is not None:
            pcm = pcm[:max(0, self.frame(stop) - pos) * self.stride]
        pcm = pcm[max(0, current - pos) * self.stride:]
        if pcm:
            if pos > current:
                self.pad(pos)
            start = self.out.frames
            self.out.append(pcm)
            # 先写原声，再转交不可变的 PCM 包。字幕故障不能影响捕获。
            if self.tap is not None:
                try:
                    self.tap.append(self.zero+start/self.rate, self.rate, self.stride//2, pcm)
                except Exception:
                    self.tap = None
            # 只有全零轨可免混音。低电平告警不能用来丢弃安静的人声。
            if not self.has_nonzero and pcm.count(0) != len(pcm):
                self.has_nonzero = True
            span = _signal_span(pcm, self.out.channels)
            if span is not None:
                self._report((start + span[0] - self.last_signal) / self.rate)
                self.last_signal = start + span[1]
            self._report((self.out.frames - self.last_signal) / self.rate)


class Loopback:
    """一场一个实例。未调用 start 时不创建线程、访问声卡或写文件。"""
    def __init__(self, session_path):
        self._target = Path(session_path) / '原声' / '远端.wav'
        self._end = threading.Event()
        self._thread = None
        self._stop_at = None
        self.started_at = None
        self.paths = []
        self.max_silence = 0.0
        self.caption_tap = None
        self._meter = None
        self.status = '系统声关闭'

    @property
    def path(self):
        return self.paths[0] if self.paths else None

    @staticmethod
    def _held_level(now, stamp, level):
        # 保留很短的响声，让低频刷新的窗口也看得到。0.2 秒后回落，0.5 秒归零。
        age = now - stamp
        if age <= .2:
            return level
        if age >= .5:
            return -100.0
        return level - (level + 100.0) * ((age - .2) / .3)

    def _measure(self, pcm, now):
        """仅测真实的声卡包。各声道一起求均方，避免反相抵消和 int16 平方溢出。"""
        import numpy as np
        samples = np.frombuffer(pcm, '<i2')
        if not len(samples):
            return
        energy = float(np.einsum('i,i->', samples, samples, dtype=np.float64))
        db = 10.0 * math.log10(max(1e-10, energy / (len(samples) * 32768.0**2)))
        held = self._meter
        if held is not None and db < self._held_level(now, held[0], held[1]):
            self._meter = (held[0], held[1], now)
        else:
            self._meter = (now, db, now)

    @property
    def level_dbfs(self):
        """最近系统声包的 RMS 电平，静音 -100.0。尚无包、断流或已停止返回 None。"""
        # 单写线程一次替换整个元组，读取方只取一个快照，不碰设备、锁或音频文件。
        snapshot = self._meter
        if snapshot is None or self._stop_at is not None:
            return None
        stamp, level, received = snapshot
        now = time.monotonic()
        if now - received >= .5:
            return None
        return self._held_level(now, stamp, level)

    def _report(self, silent_seconds):
        self.max_silence = max(self.max_silence, silent_seconds)
        self.status = ('系统声长时间无信号，请检查播放设备'
                       if silent_seconds >= _WARN_SECONDS else '系统声录制中')

    def start(self):
        if self._thread or self._end.is_set():
            return
        self.status = '准备系统声'
        try:
            self._thread = threading.Thread(target=self._run, name='WASAPI-loopback', daemon=True)
            self._thread.start()
        except Exception:
            self._thread = None
            self.status = '系统声启动失败'

    def stop(self):
        if self._stop_at is None:
            self._stop_at = time.monotonic()
            self._end.set()
        if self._thread:
            self._thread.join(timeout=.4)
            if self._thread.is_alive():
                self.status = '系统声收尾超时'

    def _run(self):
        try:
            if self._end.is_set():
                self.status = '系统声未启动'
                return
            if self._target.exists():
                raise FileExistsError
            with _render_device() as source:
                self._target.parent.mkdir(parents=True, exist_ok=True)
                if self._end.is_set():
                    self.status = '系统声未启动'
                    return
                with closing(_Volumes(self._target, source, self.paths)) as out:
                    source.start()
                    self.started_at = time.monotonic()
                    try:
                        timeline = _Timeline(out, self.started_at, self._report)
                        timeline.tap = self.caption_tap
                        self.status = '系统声录制中'
                        self._record(source, timeline)
                    finally:
                        source.stop()
                    # Stop 冻结缓冲区，写完回车前的尾音。最多保留一秒余量。
                    remaining = source.rate
                    while remaining > 0 and (packet := source.read()) is not None:
                        timeline.packet(*packet, time.monotonic(), self._stop_at)
                        remaining -= len(packet[1]) // timeline.stride
                    timeline.pad(timeline.frame(self._stop_at))
                if self.paths:
                    self.status = '系统声已保存' if timeline.has_nonzero else '系统声全程静音'
                else:
                    self.status = '系统声未启动'
        except FileExistsError:
            self.status = '系统声录制中断' if self.paths else '系统声文件已存在'
        except Exception:
            self.status = '系统声不可用' if self.started_at is None else '系统声录制中断'
        finally:
            self._meter = None

    def _record(self, source, timeline):
        while not self._end.is_set():
            packet = source.read()
            now = time.monotonic()
            if packet is None:
                if timeline.frame(now) - timeline.out.frames > timeline.rate:
                    timeline.pad(timeline.frame(now - .5))
                # 没有播放时系统可能完全不给包，提醒不应等到下次来包才出现。
                silent = timeline.frame(now) - timeline.last_signal
                if silent >= _WARN_SECONDS * timeline.rate:
                    self._report(silent / timeline.rate)
                self._end.wait(.01)
            else:
                timeline.packet(*packet, now, self._stop_at)
                try:
                    self._measure(packet[1], now)
                except Exception:
                    # 电平显示失败时继续采集，保留录音和原有设备状态。
                    self._meter = None
