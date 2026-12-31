"""随项目移动。录音和交接单始终留在本份会议记录项目中。"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
RECORDINGS_DIR = HERE / '会议录音文件'
