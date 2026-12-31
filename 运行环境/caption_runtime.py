"""按需安装双路实时字幕。录音时只离线读取已校验的文件。"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SV = 'sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17'
PREFIX = 'https://huggingface.co/csukuangfj/' + SV.replace('-int8', '') + '/resolve/'
FILES = {
    'model.int8.onnx': (
        239233841, 'c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51',
        PREFIX + '6a65851692da9706cbddfac66ea9b96ebb1dee21/model.int8.onnx'),
    'tokens.txt': (
        315894, 'f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc',
        PREFIX + '86f7114c4a83bcba0c609dd8d8dfa730d967ade9/tokens.txt'),
}
BACKUP = (163002883, '7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e',
          'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/' + SV + '.tar.bz2')
SPEC = Path(__file__).with_name('caption_wheels.json')
HANDLES = []


def location(home):
    spec_id = hashlib.sha256(SPEC.read_bytes()).hexdigest()[:16]
    return home / ('captions-' + spec_id)


def recognized(home):
    return (location(home) / 'verified.json').is_file()


class _Https(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != 'https':
            raise ValueError('拒绝非 HTTPS 跳转')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _copy(stream, dest, spec, label):
    expected, sha, _ = spec
    got, h = 0, hashlib.sha256()
    last = time.monotonic()
    with dest.open('wb') as out:
        while piece := stream.read(1024 * 1024):
            got += len(piece)
            if got > expected:
                raise ValueError('下载内容超出预期大小')
            h.update(piece)
            out.write(piece)
            if time.monotonic() - last >= 3 or got == expected:
                print(f'  {label}  {got*100//expected}%  {got/1048576:.1f} MiB', flush=True)
                last = time.monotonic()
    if got != expected or h.hexdigest() != sha:
        raise ValueError('下载未完整或 SHA-256 不匹配')


def _download(spec, dst):
    size, _, url = spec
    req = Request(url, headers={'User-Agent': 'meeting-assistant/2.1.1', 'Accept-Encoding': 'identity'})
    opener = build_opener(_Https())
    for attempt in range(2):
        try:
            with opener.open(req, timeout=45) as data:
                if data.status != 200 or int(data.headers.get('Content-Length', size)) != size:
                    raise ValueError('响应不是预期文件')
                _copy(data, dst, spec, dst.name)
            return
        except (OSError, http.client.HTTPException, ValueError) as ex:
            reason = f'HTTP {ex.code}' if isinstance(ex, HTTPError) else type(ex).__name__
            if isinstance(ex, HTTPError):
                ex.close()
            if attempt or isinstance(ex, ValueError) or reason in ('HTTP 401', 'HTTP 403', 'HTTP 404'):
                raise RuntimeError(f'{urlsplit(url).hostname} 下载或校验失败（{reason}）') from None
            time.sleep(1)


def _models(stage):
    try:
        for name, spec in FILES.items():
            _download(spec, stage / name)
    except RuntimeError as err:
        print(f'{err}，尝试从上游 GitHub 下载。', flush=True)
        archive = stage.parent / 'captions.tar.bz2'
        _download(BACKUP, archive)
        wanted = {SV + '/' + name for name in FILES}
        with tarfile.open(archive, 'r|bz2') as tf:
            for member in tf:
                if member.name not in wanted:
                    continue
                name = Path(member.name).name
                if not member.isfile() or member.size != FILES[name][0]:
                    raise ValueError('模型压缩包成员异常')
                with tf.extractfile(member) as src:
                    _copy(src, stage / name, FILES[name], name)
                wanted.remove(member.name)
                if not wanted:
                    break
            if wanted:
                raise ValueError('模型压缩包缺少必要文件')


def _verified(folder):
    if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
        return False
    try:
        entries = json.loads((folder / 'verified.json').read_bytes())
        if not isinstance(entries, dict) or not entries:
            return False
        for name, info in entries.items():
            rel = Path(name)
            if rel.anchor or '..' in rel.parts or ':' in name:
                return False
            p = folder / 'lib' / rel
            if not p.is_file() or not p.resolve().is_relative_to(folder) or p.stat().st_size != info['size']:
                return False
            with p.open('rb') as src:
                if hashlib.file_digest(src, 'sha256').hexdigest() != info['sha256']:
                    return False
        for name, (size, sha, _) in FILES.items():
            p = folder / name
            if p.is_symlink() or not p.is_file() or p.stat().st_size != size:
                return False
            with p.open('rb') as src:
                if hashlib.file_digest(src, 'sha256').hexdigest() != sha:
                    return False
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _probe(folder):
    packages = folder / 'lib'
    native = packages / 'sherpa_onnx/lib'
    if not native.is_dir():
        raise RuntimeError('缺少实时字幕运行组件')
    HANDLES.append(os.add_dll_directory(str(native)))
    sys.path.insert(0, str(packages))
    import sherpa_onnx
    if not Path(sherpa_onnx.__file__).resolve().is_relative_to(packages):
        raise RuntimeError('未加载此版本的字幕组件')
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(folder / 'model.int8.onnx'), tokens=str(folder / 'tokens.txt'),
        use_itn=True, num_threads=4)


def open_local(home):
    """录音入口绝不下载或修复。没有安装时返回 None。"""
    if not recognized(home):
        return None
    folder = location(home)
    if not _verified(folder):
        raise RuntimeError('字幕组件不完整')
    return _probe(folder)


def install(home, fetch, expand, install_lock):
    """只供用户双击安装实时字幕.cmd 触发。与基础录音组件分开安装。"""
    folder = location(home)
    lock_dir = home / 'captions-install'
    lock_dir.mkdir(exist_ok=True)
    with install_lock(lock_dir):
        if not _verified(folder):
            if folder.is_symlink() or folder.is_junction():
                raise RuntimeError('字幕缓存不能是目录链接')
            cache = home / 'wheels'
            cache.mkdir(exist_ok=True)
            print('正在准备可选字幕模块。首次联网下载约 246 MiB，录音本身无需这些文件。', flush=True)
            with tempfile.TemporaryDirectory(dir=home, prefix='caption-stage-') as temp:
                stage = Path(temp) / 'ready'
                packages = stage / 'lib'
                packages.mkdir(parents=True)
                entries = {}
                for spec in json.loads(SPEC.read_bytes()):
                    expand(fetch(spec, cache), packages, entries)
                _models(stage)
                (stage / 'verified.json').write_text(json.dumps(entries), 'utf8')
                if not _verified(stage):
                    raise RuntimeError('字幕文件校验失败')
                if folder.exists():
                    folder.rename(folder.with_name(folder.name + '.old-' + str(time.time_ns())))
                stage.rename(folder)
    # 实际加载识别器以验证本机能使用这些二进制文件，不采集音频。
    _probe(folder)
    print('实时字幕已安装并通过校验。请重新打开会议助手，录音时自动显示。')
