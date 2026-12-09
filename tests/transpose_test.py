"""移調的檢查：升、降 1～6 個半音，每個調號都換對、每個音剛好移對半音數、沒有重升重降。

  .venv/Scripts/python -X utf8 tests/transpose_test.py

_test/移調試驗/MusicXML/Audiveris/ 有原調譜（有著作權，不進 git）時，每一份都換一次檢查。
"""
import glob
import os
import sys
import xml.etree.ElementTree as ET

repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, repo)
import transpose2jianpu as T  # noqa: E402

fails = []


def check(cond, what):
    print(("  OK  " if cond else "  XX  ") + what)
    if not cond:
        fails.append(what)


print("每個調號（-7～7）× 升降 1～6 個半音")
bad = []
for key in range(-7, 8):
    base = T.key_alters(key)
    for s in range(-T.MAX_SEMIS, T.MAX_SEMIS + 1):
        if not s:
            continue
        new_key, letters = T.region_interval(key, s)
        if new_key != T.target_fifths(key, s) or abs(new_key) > 6:
            bad.append(f"調號 {key} 移 {s}：新調號 {new_key}")
        new_base = T.key_alters(new_key)
        for step in range(7):
            midi = 12 * 5 + T.STEP_SEMI[step] + base[step] + s
            idx = 4 * 7 + step + letters
            step2, octave2 = idx % 7, idx // 7
            if midi - (12 * (octave2 + 1) + T.STEP_SEMI[step2]) != new_base[step2]:
                bad.append(f"調號 {key} 移 {s}：音名 {'CDEFGAB'[step]} 移完不在新調號裡")
check(not bad, f"調號挑升降最少的、調內的音移完都在新調號裡（{len(bad)} 個錯）")
for b in bad[:10]:
    print("      " + b)
check(T.region_interval(0, -1) == (5, -1) and T.region_interval(0, 1) == (-5, 1),
      "C 大調降 1 個半音是 B 大調、升 1 個半音是降 D 大調")
check(T.region_interval(0, 6)[0] == -6 and T.region_interval(0, -6)[0] == -6, "升、降 6 個半音一樣多時寫成降記號的（降 G 大調）")
check(T.SEMI_NAME[-2] == "降2個半音" and T.SEMI_NAME[3] == "升3個半音" and len(T.SEMI_NAME) == 12, "譜上標題的名稱")


def pitches(xml):
    out = []
    for p in ET.fromstring(xml).iter("pitch"):
        step = "CDEFGAB".index(p.findtext("step"))
        alter = int(float(p.findtext("alter") or 0))
        out.append((12 * (int(p.findtext("octave")) + 1) + T.STEP_SEMI[step] + alter, alter))
    return out


files = sorted(glob.glob(os.path.join(repo, "_test", "移調試驗", "MusicXML", "Audiveris", "*-原調.musicxml")))
print(f"真的譜（{len(files)} 份）")
if files:
    notes = wrong = odd = 0
    for f in files:
        xml = T.read_mxl(f)
        before = pitches(T.transpose_xml(xml, 0)[0])
        for s in range(-T.MAX_SEMIS, T.MAX_SEMIS + 1):
            if not s:
                continue
            after = pitches(T.transpose_xml(xml, s)[0])
            if len(after) != len(before):
                wrong += 1
                continue
            for (m0, _), (m1, a1) in zip(before, after):
                notes += 1
                if m1 - m0 != s:
                    wrong += 1
                if abs(a1) > 1:
                    odd += 1
    check(wrong == 0, f"{notes} 個音都剛好移對半音數（錯 {wrong} 個）")
    check(odd == 0, f"沒有重升、重降（{odd} 個）")
else:
    print("  （沒有 _test 的譜，跳過）")

print()
print("全部通過" if not fails else f"有 {len(fails)} 項沒通過")
sys.exit(1 if fails else 0)
