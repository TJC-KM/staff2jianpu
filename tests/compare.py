"""改程式或換套件版本之後，確認標出來的結果沒變。

用法：python tests/compare.py 原譜.pdf 之前的結果.pdf [原譜2.pdf 之前的結果2.pdf …]
會用現在的程式重標一次，逐一比對每個數字（位置、字、顏色、大小）和每個高低音點。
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


def main():
    args = sys.argv[1:]
    if not args or len(args) % 2:
        sys.exit(__doc__)
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        for src, ref in zip(args[::2], args[1::2]):
            new = os.path.join(tmp, "new.pdf")
            staff2jianpu.annotate(src, new, log=lambda *a: None)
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
