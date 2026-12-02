"""打包環境的自我檢查（GitHub Actions 用）：確認讀 PDF 的元件裝好、程式跑得起來。

真的譜有著作權，不放進 repo；比對真實結果請用 tests/compare.py（在自己電腦上跑）。"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import staff2jianpu  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    src, out = os.path.join(d, "blank.pdf"), os.path.join(d, "out.pdf")
    doc = staff2jianpu.fitz.open()
    doc.new_page().insert_text((72, 72), "no staff here")
    doc.save(src)
    r = staff2jianpu.annotate(src, out, log=lambda *a: None)
    msg = staff2jianpu.problem_message(r)
    assert r["staves"] == 0 and msg and "找不到五線譜" in msg, r
print("自我檢查通過")
