"""產生人工校對用的檔案到 _test/校對/：掃描的譜只取 tests/cases.json 的核對頁，電子檔附上要看的三件事。
用法：python tests/make_review.py（要先有辨識檔，見 tests/run_omr.py；沒有的會自己跑 Audiveris）"""
import json
import os
import shutil
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import scan2jianpu  # noqa: E402
import staff2jianpu  # noqa: E402

fitz = staff2jianpu.fitz
T = os.path.join(ROOT, "_test")
OUT = os.path.join(T, "校對")
AUDIVERIS = scan2jianpu.find_audiveris(None)

cases = json.load(open(os.path.join(ROOT, "tests", "cases.json"), encoding="utf-8"))["個案"]
expected = json.load(open(os.path.join(ROOT, "tests", "expected.json"), encoding="utf-8"))
os.makedirs(os.path.join(OUT, "掃描"), exist_ok=True)
os.makedirs(os.path.join(OUT, "電子檔"), exist_ok=True)

notes = ["電子檔每份看三件事（訊息是程式標的時候寫的），再翻一兩頁看數字合不合理：",
         "1. 人聲：選的譜表對不對（鋼琴、樂器不該標）",
         "2. 轉調：小節對不對、有沒有漏",
         "3. 不加點的 1：每一部是不是這個音（決定高低音點）",
         "標好的譜在「電子檔」資料夾，每一部不同顏色。", ""]
for c in cases:
    name = c["檔名"]
    base = os.path.splitext(name)[0]
    src = os.path.join(T, "原稿", name)
    if c["種類"] == "電子檔":
        shutil.copy(os.path.join(T, "標準結果", name), os.path.join(OUT, "電子檔", name))
        notes.append(f"【{base}】")
        for m in expected[name]["訊息"]:
            if m.startswith(("人聲譜表", "轉調", "女", "男", "人聲")) or "不加點的 1" in m:
                notes.append("  " + m)
        notes.append("")
    elif c["種類"] == "掃描":
        omr_path = os.path.join(T, "辨識檔", base + "-辨識.omr")
        if not os.path.exists(omr_path):
            print(f"{base}：沒有辨識檔，跑 Audiveris")
            data = scan2jianpu.run_audiveris(AUDIVERIS, src, print, timeout=1800)
            with open(omr_path, "wb") as f:
                f.write(data)
        full = os.path.join(OUT, "掃描", base + "-全部.pdf")
        scan2jianpu.annotate_scan(src, full, open(omr_path, "rb").read(), log=lambda *a: None)
        pages = c["核對頁"]
        doc = fitz.open(full)
        part = fitz.open()
        for p in pages:
            part.insert_pdf(doc, from_page=p - 1, to_page=p - 1)
        label = "、".join(str(p) for p in pages)
        part.save(os.path.join(OUT, "掃描", f"{base}（第{label}頁）.pdf"), deflate=True)
        doc.close()
        os.remove(full)
        print(f"{base}：第 {label} 頁")
with open(os.path.join(OUT, "電子檔要看的.txt"), "w", encoding="utf-8-sig") as f:
    f.write("\r\n".join(notes))
print("完成")
