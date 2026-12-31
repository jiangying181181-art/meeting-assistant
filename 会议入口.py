"""双击录一场，拖入文件或文件夹则仅导入录音。"""
import sys


def main():
    if sys.argv[1:]:
        from import_recording import main as import_audio
        return import_audio()
    from meeting_live import main as record
    return record()


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (EOFError, KeyboardInterrupt):
        print('\n已退出。')
