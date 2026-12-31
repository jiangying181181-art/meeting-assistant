"""会议复盘 V2 离线回归。运行 python -B -X utf8 test_review.py。
所有素材均为临时合成数据。不读取真实项目或会议录音。
"""
import json
import re
import subprocess
import sys
import tempfile
import unittest
import wave
from copy import deepcopy
from pathlib import Path

import check_review as rv


class ReviewTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="meeting-review-")
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.first = self.meeting("一", "我今晚发报名空表。")
        self.html = self.verified(self.first)

    def meeting(self, name, response="", delivered=False):
        # A1 为各场共同的估计，A2 仅在确有认领或交付原话时存在。
        path = self.root / f"第{name}场.md"
        text = "**[00:00.0-00:03.0] S01:** 预计有30个座位，尚未清点。\n"
        if response:
            text += "**[00:03.0-00:06.0] S02:** " + response + "\n"
        path.write_text(text, encoding="utf-8")
        d = {
            "version": rv.VERSION, "mode": "内部", "title": "座位复核",
            "id": f"R{name}", "project": "体验课", "scope": "本场转写",
            "missing": "无座位图", "method": "只登记容量估计",
            "summary": "会中提到座位估计。", "focus": "尚待现场核实。",
            "basis": "A1", "asset": "仅见口述估计", "asset_refs": "A1",
            "cutoff": "2025-06-12", "next": "下次查验座位图。",
            "question": "实有多少座位？", "next_refs": "A1",
            "risk": "人数尚未核实", "risk_refs": "A1",
            "boundary": "对外不能承诺名额",
            "alternative": "发言人可能尚未拿到清单。", "alternative_refs": "A1",
            "sources": {"A": {"file": path.name, "label": f"第{name}场",
                              "segments": [["0", "座位", "A1"]]}},
            "goals": [["容量", "有人作出估计", "实际座位数", "A1"]],
            "numbers": [["座位", "30个", "A1", "口述", "待现场核对"]],
            "analysis": [["缺少清点", "名额可能变化", "A1"]],
            "quotes": [["A1", "预计有30个座位", "口头估计"]],
            "signals": [["座位数", "需要核实", "现场情况", "A1"]],
            "language": [["确认名额", "可以坐满", "清点后有多少座位？", "A1"]],
            "result": [["有", "估计"], ["未知", "容量"], ["未确认", "人数"], ["未见", "座位图"]],
            "actions": [], "receipts": {}, "deliverables": [],
        }
        if response:
            d["actions"] = [["T01", "已交付" if delivered else "口头认领", "发报名空表",
                             "S02 发言人", "昨天" if delivered else "今晚", "收件人能打开空表", "A2"]]
            d["receipts"] = {"T01": response}
            d["deliverables"] = [["M01", "P0", "报名空表", "不含姓名", "T01"]]
        else:
            d.update(no_actions="仅讨论容量，未派发任务。", no_p0="未讨论交付物。")
        rv.sources(d, self.root, True)
        return d

    def verified(self, data):
        html = rv.render(data, self.root)
        rv.check(html, data, self.root)
        return html

    def previous(self, old, new, review):
        path = self.root / (old["id"] + ".json")
        path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        new["previous"] = {"file": path.name, "sha256": rv.digest(path), "review": review}
        return new

    def test_modes_and_untimed_lines(self):
        self.assertIn("各方诉求与分歧", self.html)
        self.first["mode"] = "商务"
        self.assertIn("客户信号与异议", self.verified(self.first))
        src = self.first["sources"]["A"]
        (self.root / "简记.txt").write_text("预计有30个座位，尚未清点。\n我今晚发报名空表。\n", encoding="utf-8")
        del src["sha256"]
        src.update(file="简记.txt", mode="lines")
        rv.sources(self.first, self.root, True)
        self.assertIn("行1", self.verified(self.first))

    def test_html_mutations(self):
        # 成品层变异一律复用原底稿。先验明确实改动了页面，避免空跑。
        h = self.html
        mutations = {
            "删除所有表格": re.sub(r"<table\b.*?</table>", "", h, flags=re.S),
            "删除标题保留编号": re.sub(r"<h2>.*?</h2>", "", h, flags=re.S),
            "删除诊断锚点": re.sub(r'<div class="why">.*?</div>', "", h, flags=re.S),
            "时间戳越界": h.replace("A1 · 00:00.0", "A1 · 999:99.9"),
            "重复根因": h.replace('<div class="chain">', '<div class="chain"><div class="node root"></div>'),
            "删除P0行": re.sub(r'<tr><td [^>]*><span id="M01">.*?</tr>', "", h, flags=re.S),
            "清空行动行": re.sub(r'<tr><td [^>]*><span id="T01">.*?</tr>', "", h, flags=re.S),
            "删除对外红线": re.sub(r'<div class="warn">.*?</div>', "", h, count=1, flags=re.S),
            "待核改已核": h.replace("口述 · 待核", "口述 · 已核"),
            "夸大数字记录数": h.replace("选取 1 条数字记录", "选取 42000 条数字记录"),
            "整页藏入注释": "<!--" + h + "-->",
            "去掉首个编号": h.replace('<span class="sec-n">L0</span>', ""),
            "去掉闭合标签": h.replace("</html>", ""),
        }
        for label, changed in mutations.items():
            with self.subTest(case=label):
                self.assertNotEqual(h, changed)
                with self.assertRaises(ValueError):
                    rv.check(changed, self.first, self.root)

    def test_source_and_ledger_mutations(self):
        # 直接篡改底稿然后重建，不能只靠 HTML 字节差异拦截。
        for field, col, replacement in [
            ("quotes", 1, "实际能坐30人"), ("quotes", 0, "A2"),
            ("numbers", 1, "300个"), ("actions", 4, "明天"),
            ("actions", 5, "尽快"), ("deliverables", 4, "T09"),
            ("analysis", 2, "A99"), ("signals", 3, "B1")
        ]:
            with self.subTest(field=field, value=replacement):
                d = deepcopy(self.first)
                d[field][0][col] = replacement
                with self.assertRaises(ValueError):
                    rv.render(d, self.root)
        self.first["receipts"]["T01"] = "答应明天传表"
        with self.assertRaises(ValueError):
            rv.render(self.first, self.root)

    def test_original_change_never_refreezes_silently(self):
        src = self.first["sources"]["A"]
        path = self.root / src["file"]
        path.write_text(rv.read(path) + "\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            rv.sources(self.first, self.root, True)
        with self.assertRaises(ValueError):
            rv.check(self.html, self.first, self.root)

    def test_recording_boundary(self):
        # 6 秒合成静音仅用于时长核验。
        with wave.open(str(self.root / "原音.wav"), "wb") as w:
            w.setparams((1, 1, 8000, 0, "NONE", "NONE"))
            w.writeframes(b"\x80" * (6 * 8000))
        src = self.first["sources"]["A"]
        src.update(audio="原音.wav", segments=[["0", "估计", "A1"], ["A2", "认领", "A2"]])
        rv.sources(self.first, self.root, True)
        self.assertIn("00:03.0 – 00:06.0", self.verified(self.first))
        src["segments"][1][2] = "A1"
        with self.assertRaises(ValueError):
            rv.render(self.first, self.root)

    def test_history_missing_is_not_delivery(self):
        silent = [["T01", "未提及", "本场只谈容量", "无"]]
        second = self.previous(self.first, self.meeting("二"), silent)
        self.assertIn("未提及", self.verified(second))
        for bad in [[], [["T01", "已交付", "未提及", "无"]], [["T01", "未提及", "无", "A1"]]]:
            d = deepcopy(second)
            d["previous"]["review"] = bad
            with self.assertRaises(ValueError):
                rv.render(d, self.root)
        third = self.meeting("三", "我昨天已发报名空表。", delivered=True)
        self.previous(second, third, [["T01", "已交付", "本次明确反馈", "A2"]])
        self.assertIn("上次行动回看", self.verified(third))
        for bad in [[], silent, [["T01", "变更", "本次明确反馈", "A2"]]]:
            d = deepcopy(third)
            d["previous"]["review"] = bad
            with self.assertRaises(ValueError):
                rv.render(d, self.root)
        (self.root / "R一.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            rv.render(third, self.root)

    def test_history_needs_closure_evidence(self):
        third = self.meeting("三", "我昨天已发报名空表。", delivered=True)
        d = self.previous(self.first, third, [["T01", "已交付", "本次明确反馈", "A2"]])
        self.verified(d)
        for status, key in [("变更", "A2"), ("延续", "A2"), ("已交付", "无"), ("已交付", "B1")]:
            with self.subTest(status=status, ref=key):
                d["previous"]["review"] = [["T01", status, "反馈", key]]
                with self.assertRaises(ValueError):
                    rv.render(d, self.root)

    def test_cli_csv_integrity(self):
        (self.root / "复盘.json").write_text(json.dumps(self.first, ensure_ascii=False), encoding="utf-8")
        cmd = [sys.executable, "-B", "-X", "utf8", rv.__file__, "复盘.html"]
        def invoke(*opts):
            return subprocess.run(cmd + list(opts), cwd=self.root, capture_output=True, encoding="utf-8")
        for opts in [("--build",), ()]:
            result = invoke(*opts)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (self.root / "复盘_行动台账.csv").write_bytes(b"edited")
        result = invoke()
        self.assertEqual(result.returncode, 1)
        self.assertIn("台账", result.stdout)



    def test_replies_and_missing_time(self):
        for state in ['同意另谈','口头意向','口头认领','已议定','已交付']:
            d=deepcopy(self.first)
            d['actions'][0][1]=state
            self.assertIn('未测',self.verified(d))
            d['receipts']={}
            with self.assertRaises(ValueError):
                rv.render(d,self.root)
        d=self.meeting("四")
        d['numbers']=[]
        self.assertIn("本次未选取数字",self.verified(d))

    def test_written_evidence_and_correct_source(self):
        d=deepcopy(self.first)
        d["documents"]={"W01":{"file":"座位表.txt","locator":"第1行","finding":"可用座位30个"}}
        d["number_proofs"]={"A1|30个":"W01"}
        p=self.root/"座位表.txt"
        p.write_text("可用座位30个","utf-8")
        rv.sources(d,self.root,True)
        self.assertIn('参照 W01',self.verified(d))
        p.write_text("本次仅十个","utf-8")
        with self.assertRaises(ValueError):
            rv.render(d,self.root)
        d["documents"]["W01"]["file"]=d["sources"]["A"]["file"]
        with self.assertRaises(ValueError):
            rv.render(d,self.root)


    def test_no_audio_cannot_mix_sessions_or_leave_times_unchecked(self):
        d=deepcopy(self.first)
        d['sources']['B']=self.meeting("二")['sources']['A']
        d['sources']['B']['segments']=[['0','另一次容量','B1']]
        self.verified(d)
        d['sources']['A']['segments'].append(['B1','另一场起点','A2'])
        with self.assertRaises(ValueError):
            rv.render(d,self.root)
        for state in ('同意另谈','口头意向'):
            d=deepcopy(self.first)
            d['actions'][0][1]=state
            d['actions'][0][4]='下周四'
            with self.assertRaises(ValueError):
                rv.render(d,self.root)

if __name__ == "__main__":
    unittest.main(verbosity=2)

