"""仅在录音时使用。识别工作独立于声卡、磁盘和界面，不保存字幕。"""
from collections import deque
import queue
import threading
import numpy as np
import soxr
from .audio_quality import mono, limit
from .echo_control import remove_echo, deduplicate, normalize, rms, RATE

BLOCK = RATE*4
PAD = int(.36*RATE)
WAIT = int(.18*RATE)


class PlaybackTap:
    """从回环线程接收已写入的有效包。保留有限历史，按原声墙钟取窗，无播放补零。"""
    def __init__(self):
        self.packets = deque(maxlen=4096)
        self.history = deque()

    def append(self, stamp, rate, channels, pcm):
        self.packets.append((stamp, rate, channels, pcm))

    def window(self, start, end):
        # 消费者在字幕线程。只有生产者追加，取走的包不会复用声卡内存。
        for _ in range(len(self.packets)):
            self.history.append(self.packets.popleft())
        while self.history and self.history[0][0] < start-1:
            self.history.popleft()
        items = []
        for stamp, rate, ch, pcm in self.history:
            if stamp >= end:
                break
            if stamp+len(pcm)/(2*ch*rate)>start:
                items.append((stamp, rate, ch, pcm))
        n = round((end-start)*RATE)
        result = np.zeros(n,np.float32)
        if not items:
            return result
        rate,ch = items[0][1:3]
        buf = np.zeros((round((end-start)*rate),ch),dtype='<i2')
        for stamp,sr,channels,data in items:
            if sr!=rate or channels!=ch:
                continue
            at = round((stamp-start)*rate)
            x = np.frombuffer(data,'<i2').reshape(-1,ch)
            lo,hi = max(0,at),min(len(buf),at+len(x))
            if hi>lo:
                buf[lo:hi] = x[lo-at:hi-at]
        sample = mono(buf.astype(np.float32)/32768.)
        if rate!=RATE:
            sample = soxr.resample(sample,rate,RATE)
        used=min(n,len(sample))
        result[:used] = sample[:used]
        return result


def separate(mic, reference):
    cleaned,score,lag = remove_echo(mic,reference,PAD)
    # 仅有同步外放、回声消除后剩余很小，避免模型将混响再次解成原句。
    if score >= .12 and rms(cleaned) < .19*rms(mic):
        # 若在外放之间或之上另有明显声音，不整段丢弃。
        h = 1600
        near = np.sqrt(np.mean(cleaned.reshape(-1,h)**2,axis=1))
        before = np.sqrt(np.mean(mic.reshape(-1,h)**2,axis=1))
        # 削顶失真的残留会随外放同步起落。不同步而又清晰的插话即使相对较弱也保留。
        x,y=near-near.mean(),before-before.mean()
        envelope=float(x@y)/(np.linalg.norm(x)*np.linalg.norm(y)+1e-10)
        independent=(near>.0035)&((near>.42*before)|((near>.012)&(envelope<.85)))
        if np.count_nonzero(independent)<2 and not np.any(independent&(near>.009)):
            cleaned = np.zeros_like(mic)
    return cleaned, score, lag


class LiveCaptions:
    def __init__(self, recognizer, dual):
        self.recognizer = recognizer
        self.tap = PlaybackTap() if dual else None
        self.queue = queue.Queue(maxsize=2)
        self.ready = deque(maxlen=10)
        self.closed = threading.Event()
        self.buffer = np.empty(0,'<i2')
        self.at = 0
        self.note = ''
        self.thread = threading.Thread(target=self._run,daemon=True,name='meeting-live-captions')
        self.thread.start()

    def feed(self, data, zero, frames):
        """以麦克风语音版实际帧位置为准，丢帧补静音后仍与系统轨同一时间轴。"""
        x = np.frombuffer(data,'<i2')
        gap = frames-len(x)-self.at-len(self.buffer)
        if gap:
            self.buffer = np.empty(0,'<i2')
            self.at = frames-len(x)
        self.buffer = np.concatenate((self.buffer,x))
        if len(self.buffer) < BLOCK+(WAIT if self.tap else 0):
            return
        while len(self.buffer)>=BLOCK+(WAIT if self.tap else 0):
            item=(self.at, zero+self.at/RATE, self.buffer[:BLOCK].copy())
            self.at += BLOCK
            self.buffer = self.buffer[BLOCK:]
            if self.queue.full():
                try:self.queue.get_nowait()
                except queue.Empty:pass
                self.note='字幕处理较慢，已跳到最新片段，录音保留'
            self.queue.put_nowait(item)

    def decode(self, audio):
        if self.closed.is_set() or rms(audio)<.0008 or np.max(np.abs(audio)) < .003:
            return ''
        st=self.recognizer.create_stream()
        st.accept_waveform(RATE,limit(audio))
        self.recognizer.decode_stream(st)
        text=' '.join(st.result.text.split())
        key=normalize(text)
        if not key or key in ('the','字幕','谢谢观看','感谢观看','thankyouforwatching'):
            return ''
        return text

    def recognize(self, start, mic):
        system=''
        score=0.
        if self.tap is not None:
            try:
                ref=self.tap.window(start-PAD/RATE,start+(BLOCK+PAD)/RATE)
                remote=ref[PAD:PAD+BLOCK]
                system=self.decode(remote)
                if self.closed.is_set():
                    return []
                mic,score,_=separate(mic,ref)
            except Exception:
                self.note='系统声字幕异常，仍保留录音'
        local=self.decode(mic)
        local=deduplicate(local,system,score)
        return [(src,s) for src,s in (('系统声',system),('现场',local)) if normalize(s)]

    def _run(self):
        while not self.closed.is_set():
            job=self.queue.get()
            if job is None or self.closed.is_set():
                break
            at, start, raw=job
            try:
                rows=self.recognize(start,raw.astype(np.float32)/32768.)
                if not self.closed.is_set():
                    second=(at+BLOCK)//RATE
                    stamp=f'{second//3600:02d}:{second//60%60:02d}:{second%60:02d}'
                    self.ready.extend(f'[{stamp}] [{src}] {s}' for src,s in rows)
            except Exception:
                self.note='字幕识别异常，仍在录音'

    def close(self):
        self.closed.set()
        while True:
            try:self.queue.get_nowait()
            except queue.Empty:break
        self.queue.put_nowait(None)
        self.thread.join(timeout=1.)
        self.ready.clear()
