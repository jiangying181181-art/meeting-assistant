"""便携会议助手专有的 Windows 环境。仅准备录音、重采样和格式转换依赖。"""
import contextlib
import hashlib
import io
import json
import msvcrt
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
import urllib.request
import uuid
import zipfile


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
WHEEL_FILE = HERE / 'wheels.json'
WHEELS = json.loads(WHEEL_FILE.read_bytes())
TAG = 'cp313-amd64-' + hashlib.sha256(WHEEL_FILE.read_bytes()).hexdigest()[:16]
DLL_HANDLES = []


def digest(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def valid(file, item):
    return (file.is_file() and file.stat().st_size == item['size']
            and digest(file) == item['sha256'])


def fetch(item, cache):
    url = item['url']
    parsed = urlsplit(url)
    name = parsed.path.rsplit('/', 1)[-1]
    if (parsed.scheme != 'https' or parsed.netloc != 'files.pythonhosted.org'
            or not name.endswith('.whl') or Path(name).name != name or ':' in name):
        raise ValueError('依赖来源异常，请使用原包的 wheels.json。')
    dest = cache / name
    if valid(dest, item):
        return dest
    for attempt in range(3):
        part = cache / (uuid.uuid4().hex + '.part')
        try:
            print(f'下载 {name}  {item["size"]/1048576:.2f} MiB', file=sys.stderr, flush=True)
            with urllib.request.urlopen(url, timeout=90) as source, part.open('xb') as out:
                remaining = item['size']
                while remaining:
                    block = source.read(min(remaining, 262144))
                    if not block:
                        break
                    out.write(block)
                    remaining -= len(block)
                if remaining or source.read(1):
                    raise ValueError('下载大小异常')
            if not valid(part, item):
                raise ValueError('下载校验失败')
            part.replace(dest)
            return dest
        except (ValueError, OSError) as exc:
            if attempt == 2:
                raise RuntimeError(f'下载 {name} 未通过，请检查网络和磁盘后重试。') from exc
            time.sleep(attempt + 1)
        finally:
            part.unlink(missing_ok=True)


@contextlib.contextmanager
def install_lock(home):
    # 文件锁只覆盖部署。进程意外退出后，Windows 会自动释放该锁。
    with (home / 'install.lock').open('a+b') as handle:
        if handle.tell() == 0:
            handle.write(b'\0')
            handle.flush()
        handle.seek(0)
        deadline = time.monotonic() + 900
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError('正在准备另一份录音环境，请稍后再次打开。') from exc
                time.sleep(.25)
        try:
            yield
        finally:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def verify(folder):
    try:
        if folder.is_symlink() or folder.is_junction():
            return False
        info = json.loads((folder / 'verified.json').read_bytes())
        if info['tag'] != TAG or len(info['files']) < 100:
            return False
        for name, item in info['files'].items():
            rel = Path(name)
            if rel.is_absolute() or '..' in rel.parts or ':' in name or not valid(folder / rel, item):
                return False
        return True
    except (KeyError, AttributeError, ValueError, TypeError, OSError):
        return False


def expand(source, stage, entries):
    with zipfile.ZipFile(source) as wheel:
        for member in wheel.infolist():
            if member.is_dir():
                continue
            name = member.filename
            if '.data/' in name:
                if (source.name.startswith('msvc_runtime-') and '.data/data/' in name
                        and name.count('/') == 2 and name.lower().endswith('.dll')):
                    name = 'vc/' + Path(name).name
                else:
                    continue
            path = Path(name)
            if path.is_absolute() or path.anchor or '..' in path.parts or ':' in name:
                raise ValueError(f'依赖包路径无效 {name}')
            out = stage / path
            out.parent.mkdir(parents=True, exist_ok=True)
            with wheel.open(member) as stream, out.open('xb') as f:
                shutil.copyfileobj(stream, f)
            entries[name] = {'size': member.file_size, 'sha256': digest(out)}


def packages_for(home):
    folder = home / ('packages-' + TAG)
    with install_lock(home):
        if verify(folder):
            return folder
        cache = home / 'wheels'
        cache.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='cloud-stage-', dir=home) as temp:
            stage = Path(temp) / 'packages'
            stage.mkdir()
            entries = {}
            for wheel in WHEELS:
                expand(fetch(wheel, cache), stage, entries)
            (stage / 'verified.json').write_text(json.dumps({'tag': TAG, 'files': entries}), 'utf8')
            if not verify(stage):
                raise RuntimeError('依赖未能完整安装，请检查磁盘后重试。')
            if folder.is_symlink() or folder.is_junction():
                raise ValueError('独立依赖目录不能为链接。')
            if folder.exists():
                folder.rename(folder.with_name(folder.name + '.old-' + uuid.uuid4().hex))
            stage.rename(folder)
    return folder


def activate(folder):
    sys.path.insert(0, str(folder))
    for subdir in ('vc', 'numpy.libs', '_soundfile_data', '_sounddevice_data/portaudio-binaries'):
        dll_dir = folder / subdir
        if dll_dir.is_dir():
            DLL_HANDLES.append(os.add_dll_directory(str(dll_dir)))
    binaries = list((folder / 'imageio_ffmpeg' / 'binaries').glob('ffmpeg*.exe'))
    if len(binaries) != 1:
        raise RuntimeError('未找到唯一的便携版 FFmpeg。')
    ffmpeg = str(binaries[0])
    os.environ['IMAGEIO_FFMPEG_EXE'] = os.environ['MEETING_CLOUD_FFMPEG'] = ffmpeg
    return ffmpeg


def doctor(ffmpeg):
    # 不打开麦克风或回环设备，不枚举用户文件。只在内存中验证音频往返。
    import cffi
    import imageio_ffmpeg
    import numpy as np
    import pycparser
    import sounddevice
    import soundfile as sf
    import soxr

    sample = np.linspace(-.25, .25, 4800, dtype=np.float32)
    voice = soxr.resample(sample, 48000, 16000)
    with io.BytesIO() as memory:
        sf.write(memory, voice, 16000, format='WAV', subtype='PCM_16')
        memory.seek(0)
        back, rate = sf.read(memory, dtype='float32')
    if (rate != 16000 or back.shape != (1600,) or not np.isfinite(back).all()
            or not np.allclose(voice, back, atol=.00004)):
        raise RuntimeError('音频重采样或 WAV 校验失败。')
    if imageio_ffmpeg.get_ffmpeg_exe() != ffmpeg:
        raise RuntimeError('FFmpeg 未使用独立版本。')
    run = subprocess.run([ffmpeg, '-version'], timeout=20, check=True,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         creationflags=subprocess.CREATE_NO_WINDOW)
    version = run.stdout.decode('utf-8', 'replace').splitlines()[0].split()[2]
    print(f'通过  Python {sys.version.split()[0]} x64，FFmpeg {version}')
    print(f'通过  sounddevice {sounddevice.__version__}，cffi {cffi.__version__}，pycparser {pycparser.__version__}')
    print(f'通过  NumPy {np.__version__}，soxr {soxr.__version__}，soundfile {sf.__version__}')
    print('通过  48 kHz 转 16 kHz 及 WAV 读写。未录音，未调用云端服务。')


def main():
    if sys.version_info[:3] != (3, 13, 14) or sys.maxsize < 2**32:
        raise RuntimeError('请使用运行环境中的 start.ps1 启动。')
    action = sys.argv[1]
    args = json.loads(os.environ.pop('MEETING_CLOUD_ARGS'))
    home = Path(os.environ['MEETING_CLOUD_HOME']).resolve()
    os.chdir(PROJECT)
    if action == 'python':
        script = Path(args.pop(0)).resolve()
    elif action == 'record':
        script = PROJECT / '会议入口.py'
    elif action not in ('doctor','captions'):
        raise ValueError('启动模式无效。')
    if action not in ('doctor','captions') and not script.is_file():
        raise FileNotFoundError(f'指定脚本不存在 {script}')
    ffmpeg = activate(packages_for(home))
    if action in ('doctor','captions'):
        sys.path.insert(0, str(HERE))
        if action == 'captions':
            try:
                import caption_runtime
                caption_runtime.install(home, fetch, expand, install_lock)
            except Exception as error:
                print(f'字幕安装失败（{type(error).__name__}）。检查网络和磁盘后可重试。基础录音仍可使用。', file=sys.stderr)
                raise SystemExit(1)
            return
        doctor(ffmpeg)
        try:
            import caption_runtime
            if caption_runtime.open_local(home) is None:
                print('未安装可选实时字幕，可直接录音。需要字幕时双击 安装实时字幕.cmd。')
            else:
                print('通过  本地实时字幕识别器已加载，未打开麦克风。')
        except Exception:
            print('基础录音环境通过。可选字幕组件异常，请重新运行 安装实时字幕.cmd。')
        return
    sys.argv = [str(script), *args]
    sys.path[:0] = list(dict.fromkeys(map(str, (script.parent, PROJECT, PROJECT / '会后处理'))))
    runpy.run_path(str(script), run_name='__main__')


if __name__ == '__main__':
    main()
