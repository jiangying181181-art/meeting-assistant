"""发布前及 CI 离线复核。仅核对清单和显式指定的发布件。"""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(tracked=False, archive=None):
    meta = json.loads((ROOT/'VERSION.json').read_bytes())
    manifest = json.loads((ROOT/'发布清单.json').read_bytes())
    version = meta['version']
    tag = 'v' + version
    files = manifest['files']
    require(manifest['version'] == version == '2.1.1', '版本不匹配')
    require(meta.get('license') == 'LicenseRef-MeetingAssistant-Personal-1.0' and meta.get('commercial_use') == 'prior-written-authorization'
            and meta.get('license_file') == 'LICENSE', '发布许可信息不一致')
    require('LICENSE' in files and '商业使用必须事先取得著作权人' in (ROOT/'LICENSE').read_text(encoding='utf8'), '缺少商业授权说明')
    require(files.get('历史许可/MIT-v2.1.0.txt') == '5160f059039c9e5ebf86cd79297f279922dc5271f227728fc2fc0571f67dea0e', '历史 MIT 许可不一致')
    require(meta['asset'] == 'Meeting-Assistant-' + tag + '-Windows-x64.zip', '附件名称不匹配')
    require(len(files) == meta['file_count'] == manifest['count'], '清单数量不匹配')
    if os.environ.get('GITHUB_REF_TYPE') == 'tag':
        require(os.environ.get('GITHUB_REF_NAME') == tag, 'Git 标签与程序版本不符')
    for rel, expected in files.items():
        path = (ROOT/rel).resolve()
        require(path == ROOT/rel and ROOT in path.parents and ':' not in rel and '\\' not in rel, '文件路径有误')
        require(path.is_file() and digest(path.read_bytes()) == expected, '文件不一致 ' + rel)
        if rel.endswith('/SKILL.md'):
            fm = path.read_text('utf-8-sig').split('---', 2)[1]
            require(re.search(r'(?m)^  version: [\x22\x27]?' + re.escape(version) + r'[\x22\x27]?\s*$', fm), '技能版本有误 ' + rel)
    expected = set(files) | {'发布清单.json'}
    if tracked:
        names = subprocess.check_output(['git', 'ls-files', '-z'],cwd=ROOT).decode('utf8').split('\0')
        require(set(filter(None,names)) == expected, 'Git 跟踪文件集与清单不符')
    if archive:
        require(archive.name == meta['asset'], '下载件文件名不符')
        sidecar = Path(str(archive)+'.sha256')
        require(sidecar.read_text('utf8').strip() == digest(archive.read_bytes())+'  '+archive.name,'ZIP 校验值不符')
        with zipfile.ZipFile(archive) as z:
            names = z.namelist()
            require(len(names)==len(expected) and set(names)=={'会议记录/'+n for n in expected}, '压缩包文件集不一致')
            for name in expected:
                require(z.read('会议记录/'+name)==(ROOT/name).read_bytes(), '压缩包与源码不一致 '+name)
    print('OK', tag, len(expected), 'files', 'Git' if tracked else '', 'ZIP' if archive else '')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--tracked',action='store_true')
    parser.add_argument('--zip',type=Path)
    args = parser.parse_args()
    run(args.tracked,args.zip)
