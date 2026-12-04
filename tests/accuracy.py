"""成績單：重大改版時跑，看掃描辨識標得準不準。

用法：
  python tests/accuracy.py            跑 tests/cases.json 裡全部的個案
  python tests/accuracy.py 感謝 祢曾說  只跑檔名含這些字的

- 電子檔：電子檔標好的結果當答案，跟「假掃描」（電子檔轉成圖片）的辨識結果逐個數字比
- 掃描的譜、讀不到音符的電子檔：還沒有答案，先列電腦自己沒把握的比例（橘色圈、橘色框）
要先有 Audiveris 的辨識檔（_test/辨識檔/、_test/假掃描/），沒有的跳過：用 tests/run_omr.py 產生（每頁約 20 秒）。
"""
import json
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import scan2jianpu  # noqa: E402
import staff2jianpu  # noqa: E402

fitz = staff2jianpu.fitz
T = os.path.join(ROOT, "_test")
RING = scan2jianpu.RING


def same_color(a, b):
    """兩個顏色（0xRRGGBB）幾乎一樣：數字的顏色跟高低音點的顏色換算時可能差 1"""
    for shift in (16, 8, 0):
        if abs(((a >> shift) & 255) - ((b >> shift) & 255)) > 3:
            return False
    return True


def numbers_on(path):
    """每頁標上去的數字 {頁: [(x, y, 顏色, 標籤)]}。標籤 = 升降 + 數字 + 高音點 ' + 低音點 ,"""
    doc = fitz.open(path)
    pages = {}
    for pi, page in enumerate(doc):
        digits, accs, dots = [], [], []
        for b in page.get_text("rawdict")["blocks"]:
            for line in b.get("lines", []):
                for s in line["spans"]:
                    if "Helvetica" not in s["font"] or s["color"] == 0:
                        continue
                    for c in s["chars"]:
                        ch = c["c"]
                        if ch.isdigit():
                            cx = c["origin"][0] + fitz.get_text_length(ch, "hebo", s["size"]) / 2
                            digits.append((cx, c["origin"][1], s["color"], ch))
                        elif ch.strip():
                            accs.append((c["bbox"][2], c["origin"][1], s["color"], ch))
        for d in page.get_drawings():
            fill = d.get("fill")
            r = d["rect"]
            if not fill or r.width > 3.5 or r.height > 3.5:
                continue
            rgb = (round(fill[0] * 255), round(fill[1] * 255), round(fill[2] * 255))
            dots.append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2, (rgb[0] << 16) | (rgb[1] << 8) | rgb[2]))
        rows = []
        for x, y, color, ch in digits:
            acc = ""
            for xr, ya, ca, a in accs:
                if ca == color and x - 9 < xr < x and abs(ya - y) < 5:
                    acc += a
            up = 0
            down = 0
            for xd, yd, cd in dots:
                if abs(xd - x) < 1.5 and same_color(cd, color):
                    if y - 16 < yd < y - 4:
                        up += 1
                    elif y < yd < y + 9:
                        down += 1
            rows.append((x, y, color, acc + ch + "'" * up + "," * down))
        pages[pi + 1] = rows
    doc.close()
    return pages


def orange_marks(path):
    """每頁的橘色圈、橘色框 {頁: [(種類, 方框)]}"""
    doc = fitz.open(path)
    marks = {}
    for pi, page in enumerate(doc):
        for d in page.get_drawings():
            c = d.get("color")
            if not c or d.get("fill"):
                continue
            if max(abs(c[i] - RING[i]) for i in range(3)) > 0.05:
                continue
            kind = "框" if all(it[0] in ("l", "re") for it in d["items"]) else "圈"
            marks.setdefault(pi + 1, []).append((kind, fitz.Rect(d["rect"])))
    doc.close()
    return marks


def flagged(x, y, marks):
    """這個位置的數字有沒有被橘色圈、橘色框提醒（圈畫在符頭上，數字在譜表下面）"""
    for kind, r in marks:
        if kind == "圈" and abs((r.x0 + r.x1) / 2 - x) < 5 and 0 < y - (r.y0 + r.y1) / 2 < 60:
            return True
        if kind == "框" and r.x0 - 2 < x < r.x1 + 2 and r.y1 - 5 < y < r.y1 + 45:
            return True
    return False


def grade(answer_pdf, full_pdf, scan_pdf):
    """逐個數字比，回傳 (各類個數, 例子)。full_pdf：轉調前後也照標的答案，用來認出「數字對但不該標」"""
    answer, full = numbers_on(answer_pdf), numbers_on(full_pdf)
    scan, marks = numbers_on(scan_pdf), orange_marks(scan_pdf)
    keys = ["應標", "標對", "有圈留空", "漏標", "標錯沒圈", "標錯有圈", "多標數字對", "多標", "多標在別行"]
    tally = {k: 0 for k in keys}
    examples = {}
    for pg in sorted(set(answer) | set(scan)):
        a = answer.get(pg, [])
        b = scan.get(pg, [])
        ms = marks.get(pg, [])
        tally["應標"] += len(a)
        pairs = []
        for i, (xa, ya, ca, la) in enumerate(a):
            for j, (xb, yb, cb, lb) in enumerate(b):
                if abs(xa - xb) <= 3 and abs(ya - yb) <= 15:
                    pairs.append((ca != cb, la != lb, abs(xa - xb) + abs(ya - yb), i, j))
        pairs.sort()
        used_a = {}
        used_b = set()
        for _, _, _, i, j in pairs:
            if i not in used_a and j not in used_b:
                used_a[i] = j
                used_b.add(j)
        for i, (xa, ya, ca, la) in enumerate(a):
            warned = flagged(xa, ya, ms)
            if i in used_a:
                lb = b[used_a[i]][3]
                if la == lb:
                    kind = "標對"
                else:
                    kind = "標錯有圈" if warned else "標錯沒圈"
                    examples.setdefault(kind, []).append(f"第 {pg} 頁 x={xa:.0f} y={ya:.0f} 應該 {la}、標了 {lb}")
            else:
                kind = "有圈留空" if warned else "漏標"
                if kind == "漏標":
                    examples.setdefault(kind, []).append(f"第 {pg} 頁 x={xa:.0f} y={ya:.0f} 應該 {la}")
            tally[kind] += 1
        for j, (xb, yb, cb, lb) in enumerate(b):
            if j in used_b:
                continue
            same_row = [(xa, la) for xa, ya, ca, la in a if abs(ya - yb) <= 15]
            left = [(xa, la) for xa, la in same_row if xa < xb]
            in_full = any(abs(xf - xb) <= 3 and abs(yf - yb) <= 15 and lf == lb for xf, yf, cf, lf in full.get(pg, []))
            if in_full or (left and max(left)[1] == lb):
                kind = "多標數字對"
            elif same_row:
                kind = "多標"
            else:
                kind = "多標在別行"
            tally[kind] += 1
            examples.setdefault(kind, []).append(f"第 {pg} 頁 x={xb:.0f} y={yb:.0f} 標了 {lb}")
    return tally, examples


def rates(t):
    """標對率、要手寫的比例、每 100 個數字的錯誤數（多標數字對比較輕，不算錯）"""
    printed = t["標對"] + t["標錯沒圈"] + t["標錯有圈"] + t["多標數字對"] + t["多標"] + t["多標在別行"]
    wrong = t["標錯沒圈"] + t["標錯有圈"] + t["多標"] + t["多標在別行"]
    right = t["標對"] / t["應標"] if t["應標"] else 0
    blank = (t["有圈留空"] + t["漏標"]) / t["應標"] if t["應標"] else 0
    per100 = wrong * 100 / printed if printed else 0
    return right, blank, per100


def scan_stats(src, omr, out):
    """沒有答案的譜：標出來的數字、橘色圈框、認不出的頁"""
    lines = []
    with open(omr, "rb") as f:
        data = f.read()
    r = scan2jianpu.annotate_scan(src, out, data, log=lambda *a: lines.append(" ".join(str(x) for x in a)))
    skipped = sum(1 for ln in lines if "Audiveris 認不出樂譜" in ln)
    check = sum(1 for ln in lines if "請核對" in ln)
    doc = fitz.open(src)
    pages = len(doc)
    doc.close()
    return {"頁": pages, "認不出的頁": skipped, "數字": r["numbers"], "沒把握": r["low"], "和弦少音": r["chord"],
            "分不出部": r["voice"], "空小節框": r["empty"], "請核對": check}


def main():
    picks = sys.argv[1:]
    cases = json.load(open(os.path.join(ROOT, "tests", "cases.json"), encoding="utf-8"))["個案"]
    if picks:
        cases = [c for c in cases if any(p in c["檔名"] for p in picks)]
    tmp = tempfile.mkdtemp()
    total = None
    print("【電子檔：假掃描跟電子檔比】")
    for n, c in enumerate(cases):
        if c["種類"] != "電子檔" or not c.get("假掃描"):
            continue
        name = c["檔名"]
        base = os.path.splitext(name)[0]
        fake = os.path.join(T, "假掃描", name)
        omr = os.path.join(T, "假掃描", base + "-辨識.omr")
        if not os.path.exists(omr):
            print(f"  跳過 {base}：還沒有假掃描的辨識檔")
            continue
        answer = os.path.join(tmp, f"a{n}.pdf")
        full = os.path.join(tmp, f"f{n}.pdf")
        scan = os.path.join(tmp, f"s{n}.pdf")
        src = os.path.join(T, "原稿", name)
        staff2jianpu.annotate(src, answer, colored=True, log=lambda *a: None)
        staff2jianpu.annotate(src, full, colored=True, blank_key_change=False, log=lambda *a: None)
        with open(omr, "rb") as f:
            scan2jianpu.annotate_scan(fake, scan, f.read(), colored=True, log=lambda *a: None)
        t, ex = grade(answer, full, scan)
        if total is None:
            total = {k: 0 for k in t}
        for k in t:
            total[k] += t[k]
        right, blank, per100 = rates(t)
        print(f"  {base}：應標 {t['應標']}，標對 {right:.1%}，要手寫 {blank:.1%}，每 100 個數字錯 {per100:.1f} 個")
        print("    " + "、".join(f"{k} {v}" for k, v in t.items() if k != "應標" and v))
        for k in ("標錯沒圈", "多標在別行", "多標", "漏標"):
            for e in ex.get(k, [])[:3]:
                print(f"      {k}：{e}")
    if total:
        right, blank, per100 = rates(total)
        print(f"  合計：應標 {total['應標']}，標對 {right:.1%}，要手寫 {blank:.1%}，每 100 個數字錯 {per100:.1f} 個")
        print("    " + "、".join(f"{k} {v}" for k, v in total.items() if k != "應標" and v))

    print()
    print("【掃描的譜、讀不到音符的電子檔：還沒有答案，先看電腦自己沒把握的比例】")
    for n, c in enumerate(cases):
        if c["種類"] not in ("掃描", "讀不到"):
            continue
        name = c["檔名"]
        base = os.path.splitext(name)[0]
        omr = os.path.join(T, "辨識檔", base + "-辨識.omr")
        if not os.path.exists(omr):
            print(f"  跳過 {base}：還沒有辨識檔")
            continue
        s = scan_stats(os.path.join(T, "原稿", name), omr, os.path.join(tmp, f"x{n}.pdf"))
        sure = (s["數字"] - s["沒把握"] - s["和弦少音"]) / s["數字"] if s["數字"] else 0
        print(f"  {base}（{c['種類']}）：{s['頁']} 頁，認不出 {s['認不出的頁']} 頁，數字 {s['數字']}，"
              f"有把握 {sure:.0%}；橘圈 沒把握 {s['沒把握']}、和弦少音 {s['和弦少音']}、分不出部 {s['分不出部']}；"
              f"橘框 {s['空小節框']}；請核對 {s['請核對']} 處")


if __name__ == "__main__":
    main()
