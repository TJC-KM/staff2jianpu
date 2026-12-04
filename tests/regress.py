"""回歸測試：改完 staff2jianpu.py 之後跑，確認每一份測試譜標出來的結果跟上次認可的一樣。

用法：
  python tests/regress.py            全部重標一次，跟 tests/expected.json 比
  python tests/regress.py 感謝 祢曾說  只跑檔名含這些字的
  python tests/regress.py --update   確認這次的改變是對的之後，把現在的結果存成新的標準

測試譜放在 _test/原稿/（有著作權，不進 git）：從教會共用雲端「02.詩譜」資料夾複製過來，檔名不要改。
tests/expected.json 只記數字個數、訊息和指紋，不含譜的內容，所以可以放進 repo。
--update 時也會把標好的譜存到 _test/標準結果/，之後結果不同時可以列出差在哪幾個數字（只有這台電腦有）。
"""
import hashlib
import json
import os
import sys
import tempfile
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import staff2jianpu  # noqa: E402
from compare import signature  # noqa: E402

TEST_DIR = os.path.join(ROOT, "_test", "原稿")
REF_DIR = os.path.join(ROOT, "_test", "標準結果")
EXPECTED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "expected.json")


def kind_of(r):
    """結果分類，跟 problem_message() 的判斷順序一樣。"""
    if r.get("problem"):
        return "檔案有問題"
    if r["staves"] == 0:
        if r.get("images"):
            return "掃描的譜"
        return "找不到五線譜"
    if not r["fonts"]:
        return "讀不到音符"
    if r["numbers"] == 0:
        return "沒標出數字"
    return "標得出來"


def run_one(src, out):
    """標一份譜，回傳要比對的摘要。"""
    lines = []
    # 用彩色標：signature() 靠顏色分出標上去的字（藍色、英文字的位置判斷都一樣）
    r = staff2jianpu.annotate(src, out, colored=True, log=lambda *a: lines.append(" ".join(str(x) for x in a)))
    result = {"結果": kind_of(r), "數字": r["numbers"], "訊息": [ln.split(" → ")[0] for ln in lines]}
    if os.path.exists(out):
        text, dots = signature(out)
        data = repr(sorted(text.items())) + repr(sorted(dots.items()))
        result["點"] = sum(dots.values())
        result["指紋"] = hashlib.sha256(data.encode("utf-8")).hexdigest()[:16]
    return result


def show_detail(ref_pdf, new_pdf):
    """跟這台電腦存的標準結果逐個比，列出前幾個不同的數字。"""
    (t0, d0), (t1, d1) = signature(ref_pdf), signature(new_pdf)
    for label, a, b in (("數字", t0, t1), ("點", d0, d1)):
        for k in list((a - b).elements())[:5]:
            print(f"      只在標準結果：{label} 第 {k[0]} 頁 x={k[1]} y={k[2]}" + (f"「{k[3]}」" if label == "數字" else ""))
        for k in list((b - a).elements())[:5]:
            print(f"      只在這次結果：{label} 第 {k[0]} 頁 x={k[1]} y={k[2]}" + (f"「{k[3]}」" if label == "數字" else ""))


def main():
    args = sys.argv[1:]
    update = "--update" in args
    picks = [a for a in args if a != "--update"]
    if os.path.exists(EXPECTED):
        with open(EXPECTED, encoding="utf-8") as f:
            expected = json.load(f)
    else:
        expected = {}
    if os.path.isdir(TEST_DIR):
        files = sorted(f for f in os.listdir(TEST_DIR) if f.lower().endswith(".pdf"))
    else:
        files = []
    names = sorted(set(files) | set(expected))
    if picks:
        names = [n for n in names if any(p in n for p in picks)]

    counts = {"相同": 0, "不同": 0, "新的": 0, "缺檔": 0}
    kinds = {}
    started = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        for name in names:
            src = os.path.join(TEST_DIR, name)
            if not os.path.exists(src):
                counts["缺檔"] += 1
                print(f"缺檔  {name}：_test/原稿/ 裡沒有這份，從共用雲端「02.詩譜」複製過來")
                continue
            out = os.path.join(tmp, "out.pdf")
            if os.path.exists(out):
                os.remove(out)
            t0 = time.time()
            now = run_one(src, out)
            sec = time.time() - t0
            kinds[now["結果"]] = kinds.get(now["結果"], 0) + 1
            before = expected.get(name)
            if before is None:
                state = "新的"
            elif before == now:
                state = "相同"
            else:
                state = "不同"
            counts[state] += 1
            print(f"{state}  {name}：{now['結果']}，{now['數字']} 個數字（{sec:.0f} 秒）")
            if state == "不同":
                for key in ("結果", "數字", "點", "指紋"):
                    if before.get(key) != now.get(key):
                        print(f"    {key}：{before.get(key)} → {now.get(key)}")
                old_msgs, new_msgs = before.get("訊息", []), now["訊息"]
                for ln in old_msgs:
                    if ln not in new_msgs:
                        print(f"    少了訊息：{ln}")
                for ln in new_msgs:
                    if ln not in old_msgs:
                        print(f"    多了訊息：{ln}")
                ref_pdf = os.path.join(REF_DIR, name)
                if before.get("指紋") != now.get("指紋") and os.path.exists(ref_pdf) and os.path.exists(out):
                    show_detail(ref_pdf, out)
            if update:
                expected[name] = now
                os.makedirs(REF_DIR, exist_ok=True)
                ref_pdf = os.path.join(REF_DIR, name)
                if os.path.exists(out):
                    os.replace(out, ref_pdf)
                elif os.path.exists(ref_pdf):
                    os.remove(ref_pdf)

    print()
    print("這次的結果：" + "、".join(f"{k} {v} 份" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])))
    print("跟標準比：" + "、".join(f"{k} {v} 份" for k, v in counts.items() if v)
          + f"（共 {time.time() - started:.0f} 秒）")
    if update:
        with open(EXPECTED, "w", encoding="utf-8", newline="\n") as f:
            json.dump(expected, f, ensure_ascii=False, indent=1, sort_keys=True)
            f.write("\n")
        print("已把這次的結果存成新的標準（tests/expected.json）")
        return 0
    if counts["不同"] or counts["新的"]:
        print("有不同或新的譜：確認改變是對的，再跑 python tests/regress.py --update")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
