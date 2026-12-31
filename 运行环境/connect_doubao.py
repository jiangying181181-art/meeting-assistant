"""给出豆包工作官方技能导入的最小目录。不访问客户端账号或代上传。"""
from pathlib import Path
import sys, hashlib
SKILL_DIGEST = '5cab5c1eff86e3220e60bdd6079e92966a5529dbe393c8fc31914e90134d0779'

def inspect_source(project):
    project = project.resolve()
    info = project/'.doubao/skills/meeting-organize'
    meta = info/'SKILL.md'
    if not (project/'AGENTS.md').is_file() or not (project/'.codebuddy/skills/meeting-review/references/format.md').is_file():
        raise ValueError('请完整解压会议助手，包含 .doubao 和 .codebuddy。')
    if (not info.is_dir() or info.resolve()!=info or not meta.is_file() or meta.resolve()!=meta or
            meta.stat().st_nlink!=1 or list(info.iterdir())!=[meta]):
        raise ValueError('技能目录必须只包含原版 SKILL.md，不能带会议材料、子目录或链接。')
    data=meta.read_bytes()
    if hashlib.sha256(data).hexdigest()!=SKILL_DIGEST:
        raise ValueError('技能模板与原版不一致，停止接入。请用未修改的原版压缩包。')
    return info

def main():
    info=inspect_source(Path(__file__).resolve().parents[1])
    print('通过  导入目录仅包含已校验的技能说明。未写入客户端或上传文件。')
    print('1. 在豆包工作打开「设置」的技能管理页，使用「上传技能」→「选择文件夹」。')
    print('2. 只选择下面的小文件夹。不要上传整个会议项目，也不要选择录音目录。')
    print()
    print(info)
    print()
    print('3. 本地电脑模式打开“会议记录”项目。在新任务选择 meeting-organize。')
    print('4. 录音结束按 D 复制指定场次的口令，核对后粘贴到选好技能的任务中。')
    print('同名技能已存在时请勿覆盖。请确认其来源或使用本项目完整指令指向项目技能。')
    print('若客户端找不到技能，说明尚未完成接入。请勿重复上传录音。')

if __name__=='__main__':
    try:main()
    except (OSError,ValueError) as error:
        print('检查未通过。',error)
        sys.exit(1)
