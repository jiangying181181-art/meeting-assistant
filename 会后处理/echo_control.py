"""现场麦克风与数字回环的声学比对。只处理副本，不写原声。"""
import re
import difflib
import numpy as np

RATE = 16000


def rms(x):
    return float(np.sqrt(np.mean(x*x)+1e-15)) if len(x) else 0.


def remove_echo(mic, ref, pad=0):
    """ref 与 mic 共用 16 kHz 时间轴，可在两端多带 pad 点。按块估计外放延迟。
    只在相关性成立时减去可预测的回声。独立发言所在的时频区域尽量保留。
    """
    n = len(mic)
    if n < 4000 or rms(mic) < .0003 or rms(ref) < .00025:
        return mic, 0., 0
    # 高频预加重，避免低频风噪、常量或长单音产生的偶合峰。
    a = mic[1:] - .9*mic[:-1]
    b = ref[1:] - .9*ref[:-1]
    size = 1 << (len(a)+len(b)-2).bit_length()
    corr = np.fft.irfft(np.fft.rfft(a,size)*np.conj(np.fft.rfft(b,size)),size)
    lags = np.arange(-1280, 5601)
    scores = np.abs(corr[lags-pad])
    best = int(np.argmax(scores))
    lag = int(lags[best])
    start = pad-lag
    y = np.zeros_like(mic)
    lo, hi = max(0,-start), min(n,len(ref)-start)
    if hi <= lo:
        return mic, 0., 0
    y[lo:hi] = ref[lo+start:hi+start]
    d = y[1:] - .9*y[:-1]
    score = min(1.,float(scores[best]/(np.sqrt(float(a@a)*float(d@d))+1e-10)))
    if score < .075 or scores[best] < 4*np.median(scores):
        return mic, 0., 0
    # 对齐后，用本块的传递函数估计扬声器至话筒的路径。弱相干频带不强消。
    win, hop = 640, 160
    window = np.sqrt(np.hanning(win)).astype(np.float32)
    def frames(x):
        v = np.pad(x, (win, win))
        return np.fft.rfft(np.lib.stride_tricks.sliding_window_view(v,win)[::hop]*window)
    m, r = frames(mic), frames(y)
    rr = np.abs(r)**2
    energy = np.sum(rr,axis=0)
    cross = np.sum(m*np.conj(r),axis=0)
    strength = np.abs(cross)**2/(energy*np.sum(np.abs(m)**2,axis=0)+1e-10)
    path = cross/(energy+1e-6+np.max(energy)*1e-7)
    echo = r*path*np.clip((strength-.025)*6,0,1)
    residual = m-echo
    # 给失配和房间短混响留余量。独立近讲信号明显强于回声时不关门。
    power = np.abs(echo)**2
    tail = np.zeros_like(power)
    for k in range(1,5):
        tail[k:] += power[:-k]*(.45**k)
    power += tail
    rr = np.abs(residual)**2
    residual *= np.maximum(.035,rr/(rr+1.55*power+1e-12))
    chunks = np.fft.irfft(residual,win)*window
    out = np.zeros(n+2*win, np.float32)
    for j in range(win//hop):
        values = chunks[j::win//hop].reshape(-1)
        out[j*hop:j*hop+len(values)] += values
    out = out[win:win+n]*(2*hop/(win-1))
    return out, score, lag


def normalize(s):
    return re.sub(r'[\W_]+','',s.casefold())


def deduplicate(local, system, score):
    """仅在同步音频真有回声时比较文本。保留同段现场新增的话和数字、否定差异。"""
    a,b = normalize(local),normalize(system)
    if not a or not b or score < .075:
        return local
    # 在包含匹配之前保护反对、纠正和数值。小数点与正负号不能被标点归一化吞掉。
    def critical(text):
        return re.findall(r'[+\-负]?\d+(?:[.．:：]\d+)*[%％]?|[一二三四五六七八九十百千万亿两零〇点半]+|不|没|别|无|否|未|非|勿|禁|错|反对|拒绝|取消',text)
    if critical(local)!=critical(system):
        return local
    if a==b or (len(a)>=2 and a in b and score>.16):
        return ''
    if len(b)>=3 and b in a:
        # 删去原样串入的一句，不抹去剩下现场话语。
        pos = a.find(b)
        indexes = [i for i,c in enumerate(local) if normalize(c)]
        if len(indexes)==len(a):
            return (local[:indexes[pos]]+local[indexes[pos+len(b)-1]+1:]).strip(' ,，。、！？!?')
    if min(len(a),len(b))>=5 and score>.16:
        match = difflib.SequenceMatcher(None,a,b,autojunk=False)
        if match.ratio()>=.84 and len(a)<=len(b) and not any(
            op=='delete' and i<j for op,i,j,_,_ in match.get_opcodes()):
            return ''
    return local
