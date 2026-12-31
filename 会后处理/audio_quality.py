"""现场双份录音。原声逐帧保留；meeting.wav 是 16 kHz 单声道的云端转写副本。"""
from __future__ import annotations
import contextlib, datetime, json, os, re, time, wave
from pathlib import Path
import numpy as np
import sounddevice as sd
import soxr

def limit(x):
    # 只把越过膝点的部分逐渐压低，不提升底噪，也不能还原声卡上游的削顶。
    if not x.size or np.max(np.abs(x)) <= .78:
        return x
    out = x.copy()
    idx = np.abs(out) > .78
    out[idx] = np.sign(out[idx]) * (.78 + .165*np.tanh((np.abs(out[idx])-.78)/.165))
    return out


SR=16000
VIRTUAL=re.compile(r'virtual|虚拟|远程|ToDesk|Stereo Mix|立体声混音|loopback|VB-Audio|Voicemeeter|远程音频|映射器',re.I)
def split_mode(name):
    """入口默认双路。模式前缀不进入会议名称，保留 /线上 兼容旧用法。"""
    name = name.strip()
    match = re.match(r'^[/／](现场|仅麦克风|麦克风|线上|双路)(?:\s+|$)', name)
    if match:
        return match[1] in ('线上', '双路'), name[match.end():].strip()
    return True, name

def candidates():
    default=sd.default.device[0]
    devices=list(sd.query_devices())
    apis=sd.query_hostapis()
    wasapi=next((a['default_input_device'] for a in apis if 'WASAPI' in a['name']),-1)
    found=[]
    for i,d in enumerate(devices):
        api=apis[d['hostapi']]['name']
        if d['max_input_channels']<1 or VIRTUAL.search(d['name']) or api not in ('Windows WASAPI','MME','Windows DirectSound'):continue
        priority=(0 if i==wasapi else 1 if i==default else 2 if api=='Windows WASAPI' else 3)
        for rate in dict.fromkeys((48000,int(d['default_samplerate']),44100,16000)):
            if rate<16000:continue
            for ch in ([2,1] if d['max_input_channels']>=2 else [1]):
                found.append((priority,i,rate,ch,d['name'],api))
    return sorted(found,key=lambda x:x[0])

def open_input(callback):
    for _,i,rate,ch,name,api in candidates():
        stream=None
        try:
            sd.check_input_settings(device=i,channels=ch,dtype='int16',samplerate=rate)
            stream=sd.InputStream(device=i,samplerate=rate,channels=ch,dtype='int16',blocksize=rate//10,callback=callback)
            return stream,dict(device=name,backend=api,index=i,rate=rate,channels=ch,bits=16)
        except (sd.PortAudioError,ValueError,OSError):
            if stream is not None:
                with contextlib.suppress(Exception):stream.close()
    raise RuntimeError('未能打开实体麦克风，未使用远程虚拟设备。请检查麦克风连接和权限。')

def mono(x):
    # 原声不动，仅在语音副本中处理单侧无信号、反相导致的抵消。
    if x.ndim==1:return x
    if x.shape[1]==1:return x[:,0]
    energy=np.mean(x*x,axis=0)
    y=x.mean(axis=1)
    if energy.min()<energy.max()*.015 or np.mean(y*y)<.12*energy.max():
        return x[:,int(energy.argmax())]
    return y

def pcm(signal):
    return np.clip(np.rint(signal*32768.),-32768,32767).astype('<i2').tobytes()

def wavout(path,rate,channels):
    if path.exists():raise FileExistsError(path)
    f=wave.open(str(path),'wb')
    f.setparams((channels,2,rate,0,'NONE','not compressed'))
    return f

class Recorder:
    LIMIT=2_000_000_000
    def __init__(self,folder,fmt,online=False):
        self.root=Path(folder); self.raw=self.root/'原声';self.raw.mkdir(exist_ok=True)
        self.fmt=fmt;self.rate=fmt['rate'];self.ch=fmt['channels']
        self.hi=None;self.low=None
        self.zero=None;self.previous=None;self.wall_end=None
        self.real_frames=0;self.status_error=False
        self.seconds=0;self.frames=0;self.level=-100.;self.quiet=0.;self.peak=0.;self.alert='';self.warn_until=-1
        self.res=soxr.ResampleStream(self.rate,SR,1,dtype='float32',quality='HQ') if self.rate!=SR else None
        self.meta=dict(created=datetime.datetime.now().isoformat(timespec='seconds'),format=fmt,online=online,
                       high=[],events=[],dropouts=[],total_events=0,transcription='meeting.wav',completed=False)
        self.low=wavout(self.root/'meeting.wav',SR,1)
        self.save()
    def save(self):
        try:
            path=self.raw/'录音质量.json'
            temp=path.with_suffix('.part')
            temp.write_text(json.dumps(self.meta,ensure_ascii=False,indent=2),encoding='utf8')
            for i in range(6):
                try:os.replace(temp,path);break
                except PermissionError:
                    if i==5:raise
                    time.sleep(.02*(i+1))
            self.status_error=False
        except OSError:
            self.status_error=True
    def warn(self,reason):
        if self.alert!=reason or self.seconds>=self.warn_until:
            self.meta['total_events']+=1
            if len(self.meta['events'])<1500:self.meta['events'].append(dict(second=round(self.seconds,2),reason=reason))
        self.alert=reason;self.warn_until=self.seconds+5
    def banner(self):
        if self.seconds<self.warn_until:return '注意 · '+self.alert
        return f'电平 {self.level:.0f} dBFS'
    def fill(self,duration):
        # 仅填语音版时间轴以供远端对齐，原始麦克风文件绝不插入合成采样。
        left=round(duration*self.rate)
        if left<=0:return
        self.meta['dropouts'].append(dict(at=round(self.seconds,4),missing_frames=left,
            mic_sample=self.real_frames,duration=round(left/self.rate,4)))
        while left:
            count=min(self.rate,left)
            self.push(bytes(count*self.ch*2),gap=True)
            left-=count
        self.warn('输入有缺口，语音版已补等长静音')
    def receive(self,buf,overflow,arrived,adc=None):
        duration=len(buf)/(self.rate*self.ch*2)
        if self.zero is None:self.zero=arrived-duration
        if self.previous is not None:
            prior,prev_adc,prev_dur=self.previous
            late=arrived-prior-duration
            # 有效的 ADC 时间能区分设备丢帧和 Python 回调晚到。缺少 ADC 时只补明显的中断。
            if adc is not None and prev_adc is not None and adc>prev_adc:
                delay=adc-prev_adc-prev_dur
                if delay>.045 and delay<=max(.6,late+.6):
                    self.fill(delay)
                elif late>.50 and delay<.045 and overflow:self.fill(late)
            elif late>.50:self.fill(late)
        self.previous=arrived,adc,duration
        self.wall_end=arrived
        self.real_frames+=len(buf)//(2*self.ch)
        if overflow:self.meta['overflow']=True
        return self.push(buf,overflow)
    def push(self,buf,overflow=False,*,gap=False):
        data=np.frombuffer(buf,dtype='<i2').reshape(-1,self.ch)
        if not len(data):return b''
        if not gap and not self.meta.get('archive_error'):
            try:
                if self.hi is None or (self.hi.getnframes()*self.ch*2+len(buf)>self.LIMIT):
                    if self.hi:self.hi.close()
                    part=len(self.meta['high'])+1
                    name='麦克风.wav' if part==1 else f'麦克风_{part:03d}.wav'
                    self.hi=wavout(self.raw/name,self.rate,self.ch)
                    self.meta['high'].append(dict(file=name,start=round(self.seconds,4)))
                self.hi.writeframes(buf)
            except OSError:
                self.meta['archive_error']=True;self.warn('高清原声写入异常，继续保存语音版')
        self.frames+=len(data);self.seconds=self.frames/self.rate
        x=data.astype(np.float32)/32768.
        dt=len(data)/self.rate
        self.level=float(10*np.log10(max(1e-10,float(np.mean(x*x)))))
        self.quiet=self.quiet+dt if self.level<-52 else 0
        self.peak=self.peak+dt if np.mean(np.abs(x)>.995)>.004 else 0
        if overflow:self.warn('输入溢出，可能有丢帧')
        elif self.quiet>=8:self.warn('连续低电平，请检查距离和静音')
        elif self.peak>=.19:self.meta['clipped']=True;self.warn('疑似爆音，请降低输入增益')
        y=mono(x)
        audio=pcm(limit(self.res.resample_chunk(y) if self.res else y))
        if audio:self.low.writeframes(audio)
        return audio
    def finish(self):
        try:
            if self.res:
                tail=pcm(limit(self.res.resample_chunk(np.empty(0,dtype=np.float32),last=True)))
                if tail:self.low.writeframes(tail)
        finally:
            self.low.close()
            if self.hi:
                try:self.hi.close()
                except OSError:self.meta['archive_error']=True
        self.meta.update(duration=round(self.seconds,4),samples_16k=self.low.getnframes(),completed=not self.meta.get("interrupted",False))
        self.save()

def mix_remote(folder,path,offset,*,suppress_echo=True):
    """仅在双路模式且有系统声时处理。保留两轨，临时合成成功才替换本场语音版。"""
    import soundfile as sf
    parts=list(path) if isinstance(path,(tuple,list)) else [path]
    if not parts or any(not p or not Path(p).is_file() for p in parts):raise ValueError('远端文件不可用')
    main=Path(folder)/'meeting.wav'
    tmp=Path(folder)/'原声'/'合成中.wav'
    with wave.open(str(main),'rb') as mic:
        with wavout(tmp,SR,1) as out:
            n=mic.getnframes()
            pos=0
            shift=round(offset*SR)
            previous_gain=1.0
            def output(y):
                nonlocal pos,previous_gain
                m=min(len(y),n-pos)
                if m<=0:return
                a=np.frombuffer(mic.readframes(m),'<i2').astype(np.float32)/32768.
                # 只处理交接副本，高相关的片段降低外放重影，保留部分原信号保护重叠发言。
                if suppress_echo and m>=SR//2 and y.any():
                    try:
                        from .echo_control import remove_echo
                        near,score,_=remove_echo(a,y[:m])
                        if score>=.12:
                            w=np.full(m,.86,np.float32)
                            w[:160]=np.linspace(0,.86,160)
                            w[-160:]=w[:160][::-1]
                            a=a+(near-a)*w
                    except Exception:
                        pass  # 回声估计不可用时仍交付两路混音
                # 只在听到系统声的短窗为合成留余量，不能因一声提示压低整块麦克风。
                # 2.5 ms 渐变跨块连续。门限仅控制增益，极小声的样本也会混入。
                y=y[:m]
                if previous_gain==1.0 and not y.any():
                    mix=a
                else:
                    step=SR//400
                    peaks=np.maximum.reduceat(np.abs(y),np.arange(0,m,step))
                    gains=np.where(peaks>5e-4,.7,1.0)
                    ends=np.minimum(np.arange(1,len(gains)+1)*step,m)
                    gain=np.interp(np.arange(1,m+1),np.r_[0,ends],
                                   np.r_[previous_gain,gains]).astype(np.float32)
                    previous_gain=float(gains[-1])
                    mix=(a+y)*gain
                    mask=(np.abs(mix)>.94) & ((y!=0) | (gain<1.))
                    mix[mask]=np.sign(mix[mask])*(.94+.059*np.tanh((np.abs(mix[mask])-.94)/.059))
                out.writeframes(pcm(mix))
                pos+=m
            if shift>0:output(np.zeros(min(shift,n),dtype=np.float32))
            skip=max(-shift,0)
            for part in parts:
                if pos>=n:break
                with sf.SoundFile(str(part)) as remote:
                    if remote.frames<1:raise ValueError('远端为空')
                    converter=soxr.ResampleStream(remote.samplerate,SR,1,dtype='float32',quality='HQ') if remote.samplerate!=SR else None
                    while pos<n and remote.tell()<remote.frames:
                        x=mono(remote.read(remote.samplerate*2,dtype='float32',always_2d=True))
                        y=converter.resample_chunk(x,last=remote.tell()==remote.frames) if converter else x
                        used=min(skip,len(y)); skip-=used
                        output(y[used:])
            while pos<n:output(np.zeros(min(n-pos,SR*2),dtype=np.float32))
    with wave.open(str(tmp),'rb') as check:
        if check.getnframes()!=n:raise ValueError('合成校验失败')
    os.replace(tmp,main)

