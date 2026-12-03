"""改程式或換套件版本之後，確認標出來的結果沒變。

用法：python tests/compare.py [--values] [--size 8] 原譜.pdf 之前的結果.pdf [原譜2.pdf 之前的結果2.pdf …]
會用現在的程式重標一次，逐一比對每個數字（位置、字、顏色、大小）和每個高低音點。

--values：只比「哪個音標了什麼」（數字、升降、高低音點、顏色），不比位置和大小。
          改排版（字的大小、跟譜表的距離、對齊）時用，確認音高沒有跟著改到。
--size：重標時用的數字大小（跟之前的結果比 --values 時，可以用不同大小）
"""
import os
import sys
import tempfile
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import staff2jianpu  # noqa: E402

fitz = staff2jianpu.fitz


def signature(path):
    doc = fitz.open(path)
    text, dots = Counter(), Counter()
    for i, page in enumerate(doc):
        for b in page.get_text("rawdict")["blocks"]:
            for line in b.get("lines", []):
                for s in line["spans"]:
                    if "Helvetica" in s["font"] and s["color"] != 0:
                        for c in s["chars"]:
                            if c["c"].strip():
                                text[(i + 1, round(c["origin"][0], 1), round(c["origin"][1], 1),
                                      c["c"], s["color"], round(s["size"], 1))] += 1
        for d in page.get_drawings():
            if d.get("fill") and d["fill"] != (0, 0, 0) and len(d["items"]) >= 4:
                r = d["rect"]
                dots[(i + 1, round(r.x0, 1), round(r.y0, 1), tuple(round(v, 2) for v in d["fill"]))] += 1
    return text, dots


def values(path):
    """每個音標了什麼：{(頁, 顏色, 種類): [(音符中心 x, y, 字)]}，升降記號跟高低音點也算進去。"""
    doc = fitz.open(path)
    out = {}
    for i, page in enumerate(doc):
        for b in page.get_text("rawdict")["blocks"]:
            for line in b.get("lines", []):
                for s in line["spans"]:
                    if "Helvetica" in s["font"] and s["color"] != 0:
                        for c in s["chars"]:
                            ch = c["c"]
                            y = c["origin"][1]
                            if ch.isdigit():  # 數字置中在音符上
                                cx = c["origin"][0] + fitz.get_text_length(ch, "hebo", s["size"]) / 2
                                out.setdefault((i + 1, s["color"], "數字"), []).append((cx, y, ch))
                            elif ch.strip():  # 升降記號在數字左邊：記右緣
                                out.setdefault((i + 1, s["color"], "升降"), []).append((c["bbox"][2], y, ch))
        for d in page.get_drawings():
            if d.get("fill") and d["fill"] != (0, 0, 0) and len(d["items"]) >= 4:
                r = d["rect"]
                key = (i + 1, tuple(round(v, 2) for v in d["fill"]), "點")
                out.setdefault(key, []).append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2, "•"))
    return out


def same_values(a, b, log):
    """一對一配對：同一個字、x 幾乎一樣（升降記號會隨字的大小移一點）、y 差不到 25 點（同一行譜）。"""
    ok = True
    for key in sorted(set(a) | set(b), key=str):
        tol = 2.5 if key[2] == "升降" else 0.3
        left = list(b.get(key, []))
        missing = []
        for xa, ya, ca in a.get(key, []):
            m = next((j for j, (xb, yb, cb) in enumerate(left)
                      if cb == ca and abs(xa - xb) <= tol and abs(ya - yb) < 25), None)
            if m is None:
                missing.append((xa, ya, ca))
            else:
                left.pop(m)
        if missing or left:
            ok = False
            log(f"  不同：{key} 之前有、現在沒有 {len(missing)} 個；現在多出 {len(left)} 個")
            for xa, ya, ca in missing[:3]:
                log(f"    之前：x={xa:.1f} y={ya:.1f}「{ca}」")
            for xb, yb, cb in left[:3]:
                log(f"    現在：x={xb:.1f} y={yb:.1f}「{cb}」")
    return ok


def main():
    args = sys.argv[1:]
    only_values = "--values" in args
    args = [a for a in args if a != "--values"]
    size = 8.0
    if "--size" in args:
        i = args.index("--size")
        size = float(args[i + 1])
        del args[i:i + 2]
    if not args or len(args) % 2:
        sys.exit(__doc__)
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        for src, ref in zip(args[::2], args[1::2]):
            new = os.path.join(tmp, "new.pdf")
            staff2jianpu.annotate(src, new, size=size, colored=True, log=lambda *a: None)
            if only_values:
                a, b = values(ref), values(new)
                same = same_values(a, b, print)
                ok &= same
                print(f"{os.path.basename(src)}：數字 {sum(len(v) for k, v in a.items() if k[2] == '數字')} → "
                      f"{sum(len(v) for k, v in b.items() if k[2] == '數字')}，"
                      f"{'標的內容相同' if same else '標的內容不同！'}")
                continue
            (t0, d0), (t1, d1) = signature(ref), signature(new)
            same = t0 == t1 and d0 == d1
            ok &= same
            print(f"{os.path.basename(src)}：數字 {sum(t0.values())} → {sum(t1.values())}，"
                  f"點 {sum(d0.values())} → {sum(d1.values())}，{'相同' if same else '不同！'}")
            if not same:
                for label, a, b in (("數字", t0, t1), ("點", d0, d1)):
                    for k in list((a - b).elements())[:10]:
                        print(f"  只在之前的結果：{label} {k}")
                    for k in list((b - a).elements())[:10]:
                        print(f"  只在現在的結果：{label} {k}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
