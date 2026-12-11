"""移調（網頁的「移調」模式）：辨識好的原調 MusicXML → 移調 → Verovio 重新排版 → PDF。
網頁的移調模式只移調（jianpu=False）；jianpu=True 時人聲再寫上簡譜（命令列預設，保留給之後用）。

兩個地方用同一份程式：
- 維護的電腦（scan_queue.py 排程）：用 Python 的 Verovio 排版
- 改譜頁（edit.html 的「做新的譜」）：在瀏覽器裡（Pyodide）跑，排版改用網頁上的 Verovio，畫好的 SVG 再交給這裡
  所以這支程式最上面不 import verovio，要用時才載入（toolkit()）

簡譜數字不重新讀 PDF（Verovio 畫的音符是線條不是字型，staff2jianpu 讀不到）：音高直接看 MusicXML，
位置看 Verovio 的 SVG（每個音的 id 跟 MusicXML 一樣），畫的方法跟 staff2jianpu 一樣（draw_row）。

命令列（測試用，要有 verovio）：
  python transpose2jianpu.py 原調.musicxml --semis -1 -o 降半音.pdf [--no-jianpu]
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from fractions import Fraction

import staff2jianpu as s2j

fitz = s2j.fitz
STEP_SEMI = [0, 2, 4, 5, 7, 9, 11]
RED = ' color="#E00000"'  # 辨識沒把握的音（改譜頁標黃色）；印出來的譜不要紅色
NOTICE = "電腦辨識原譜後自動移調，可能有少數錯音，有疑問請對照原譜"
A4_WIDTH = 595.0
MAX_SEMIS = 6  # 升、降各 1～6 個半音（升 6 跟降 6 是同一個調）


def semi_name(semis):
    """譜上標題的移調名稱：降2個半音、升1個半音（不加空格：改錯音頁的字型空格是全形寬）"""
    return f"{'升' if semis > 0 else '降'}{abs(semis)}個半音"


SEMI_NAME = {n: semi_name(n) for n in range(-MAX_SEMIS, MAX_SEMIS + 1) if n}


def to_text(root):
    return '<?xml version="1.0" encoding="UTF-8"?>' + chr(10) + ET.tostring(root, encoding="unicode")


def toolkit(options):
    """Verovio 讀不了中文路徑底下的字型（桌面版的資料夾叫「五線譜加簡譜」）：先複製到暫存資料夾"""
    import verovio
    data = os.path.join(tempfile.gettempdir(), "verovio-data")
    if not os.path.exists(os.path.join(data, "Leipzig.xml")):
        shutil.copytree(os.path.join(os.path.dirname(verovio.__file__), "data"), data, dirs_exist_ok=True)
    verovio.enableLog(verovio.LOG_OFF)
    tk = verovio.toolkit(False)
    tk.setResourcePath(data)
    tk.setOptions(options)
    return tk


# ---- 移調（每段調號各自挑升降最少的寫法、臨時記號照新調號重算） ----
def read_mxl(path):
    if path.endswith(".musicxml"):  # homr 存的是沒壓縮的
        with open(path, encoding="utf-8") as f:
            return f.read()
    z = zipfile.ZipFile(path)
    root = ET.fromstring(z.read("META-INF/container.xml"))
    return z.read(root.find(".//{*}rootfile").get("full-path")).decode("utf-8")


def target_fifths(fifths, semis):
    """移 semis 個半音後的調號（升記號為正）：每升一個半音調號 +7，同音的調取升降少的（升降各 6 個時取降）"""
    return (fifths + 7 * semis + 6) % 12 - 6


ACC_NAME = {-2: "flat-flat", -1: "flat", 0: "natural", 1: "sharp", 2: "double-sharp"}


def region_interval(key, semis):
    """這一段的調號 key 移 semis 個半音（-6～6），用哪個音程：移完升降記號最少的（一樣多取降記號）。回傳 (新調號, 音名移幾個字母)"""
    if not semis:
        return key, 0
    new = target_fifths(key, semis)
    letters = 4 * (new - key) % 7  # 調號每多一個升記號，音名往上 4 個字母（C→G）
    if 12 * letters - 7 * semis > 42:  # 取最接近 semis 個半音的那個八度（往下移是負的）
        letters -= 7
    return new, letters


def key_alters(fifths):
    """調號裡每個音名（0=C…6=B）升降多少"""
    alters = [0] * 7
    order = [3, 0, 4, 1, 5, 2, 6] if fifths > 0 else [6, 2, 5, 1, 4, 0, 3]  # 升：F C G D A E B；降：B E A D G C F
    for s in order[:abs(fifths)]:
        alters[s] = 1 if fifths > 0 else -1
    return alters


def notes_by_time(m):
    """小節裡的音照拍子先後排（同一拍照檔案順序）：同一個譜表有兩部時，臨時記號要照時間先後算"""
    pos = onset = 0
    timed = []
    for i, el in enumerate(m):
        if el.tag == "backup":
            pos -= int(el.findtext("duration") or 0)
        elif el.tag == "forward":
            pos += int(el.findtext("duration") or 0)
        elif el.tag == "note":
            if el.find("chord") is None:
                onset = pos
                if el.find("grace") is None:
                    pos += int(el.findtext("duration") or 0)
            timed.append((onset, i, el))
    return [el for _, _, el in sorted(timed, key=lambda t: (t[0], t[1]))]


def plain_spelling(midi, step, octave, alter, base):
    """照音程移完是重升、重降（或更多），或不在調號裡的 F♭、C♭、E♯、B♯：換成好讀的同音（E𝄫→D、F♭→E），
    先挑在調號裡的、再挑不用升降的"""
    odd = abs(alter) >= 2 or ((step, alter) in ((3, -1), (0, -1), (2, 1), (6, 1)) and base[step] != alter)
    if not odd:
        return step, octave, alter
    best = None
    for d in (-1, 1):
        j = octave * 7 + step + d
        s2, o2 = j % 7, j // 7
        a2 = midi - (12 * (o2 + 1) + STEP_SEMI[s2])
        if abs(a2) > 1:
            continue
        rank = (a2 != base[s2], abs(a2))
        if best is None or rank < best[0]:
            best = (rank, s2, o2, a2)
    if best is None:
        return step, octave, alter
    return best[1], best[2], best[3]


def transpose_xml(xml, semis):
    """自己移調（不用 Verovio 的）：每段調號各自挑升降最少的寫法（中間轉調的譜，整首用同一個音程會出現 8 個升記號這種調），
    音高照移，臨時記號照新調號重新算。回傳 (新 MusicXML, 用到的新調號)"""
    root = ET.fromstring(xml)
    used = set()
    for part in root.findall("part"):
        key = 0
        new_key, letters = region_interval(0, semis)
        for m in part.findall("measure"):
            for att in m.findall("attributes"):
                k = att.find("key")
                if k is not None and k.findtext("fifths") is not None:
                    key = int(k.findtext("fifths"))
                    new_key, letters = region_interval(key, semis)
                    k.find("fifths").text = str(new_key)
            if m is part.find("measure") and not any(att.find("key") is not None for att in m.findall("attributes")):
                att = m.find("attributes")
                if att is None:
                    att = ET.Element("attributes")
                    m.insert(0, att)
                k = ET.Element("key")
                ET.SubElement(k, "fifths").text = str(new_key)
                pos = 1 if att.find("divisions") is not None else 0
                att.insert(pos, k)
            used.add(new_key)
            state = {}  # (譜表, 音名, 八度) → 這個小節目前的升降
            base = key_alters(new_key)
            for n in notes_by_time(m):
                p = n.find("pitch")
                if p is None:
                    continue
                step = "CDEFGAB".index(p.findtext("step"))
                octave = int(p.findtext("octave"))
                alter = int(float(p.findtext("alter") or 0))
                midi = 12 * (octave + 1) + STEP_SEMI[step] + alter + semis
                idx = octave * 7 + step + letters
                step2, octave2 = idx % 7, idx // 7
                alter2 = midi - (12 * (octave2 + 1) + STEP_SEMI[step2])
                if semis:
                    step2, octave2, alter2 = plain_spelling(midi, step2, octave2, alter2, base)
                p.find("step").text = "CDEFGAB"[step2]
                p.find("octave").text = str(octave2)
                al = p.find("alter")
                if alter2:
                    if al is None:
                        al = ET.Element("alter")
                        p.insert(1, al)
                    al.text = str(alter2)
                elif al is not None:
                    p.remove(al)
                for acc in n.findall("accidental"):
                    n.remove(acc)
                staff = n.findtext("staff") or "1"
                now = state.get((staff, step2, octave2), base[step2])
                tied = any(t.get("type") == "stop" for t in n.findall("tie"))
                if alter2 != now and not tied:
                    acc = ET.Element("accidental")
                    acc.text = ACC_NAME.get(alter2, "natural")
                    after = [i for i, ch in enumerate(n) if ch.tag in ("pitch", "duration", "tie", "voice", "type", "dot")]
                    n.insert(after[-1] + 1 if after else 0, acc)
                if not tied:
                    state[(staff, step2, octave2)] = alter2
    return '<?xml version="1.0" encoding="UTF-8"?>' + chr(10) + ET.tostring(root, encoding="unicode"), used



def flatten_svg(svg):
    """MuPDF 不管裡層 <svg> 的 viewBox、不讀 <style>：裡層換成 <g>、viewBox 搬到外層、線條直接寫 stroke"""
    m = re.search(r'<svg class="definition-scale"([^>]*?) viewBox="([^"]+)"([^>]*)>', svg)
    if not m:
        return svg
    svg = svg[:m.start()] + f'<g class="definition-scale"{m.group(1)}{m.group(3)}>' + svg[m.end():]
    svg = re.sub(r"<svg ", f'<svg viewBox="{m.group(2)}" ', svg, count=1)
    last = svg.rfind("</svg>")
    inner = svg.rfind("</svg>", 0, last)
    svg = svg[:inner] + "</g>" + svg[inner + len("</svg>"):]
    # 換頁、換行位置的記號（placeholder）本來靠 <style> 藏起來，MuPDF 會畫成黑點：拿掉
    svg = re.sub(r'<g [^>]*class="[^"]*placeholder[^"]*"[^>]*>\s*<ellipse[^>]*/>\s*</g>', "", svg)
    return re.sub(r"<(path|rect|ellipse|polygon|polyline)\b(?![^>]*\bstroke=)", r'<\1 stroke="black"', svg)


LAYOUT = {"pageWidth": 2100, "pageHeight": 2970, "pageMarginLeft": 100, "pageMarginRight": 100,
          "pageMarginTop": 230, "pageMarginBottom": 100, "scale": 40, "adjustPageHeight": False,
          "breaks": "auto", "footer": "none", "header": "none"}


JUNK_DIRECTIONS = {"dynamics", "wedge", "pedal", "words", "rehearsal", "coda", "segno", "bracket", "dashes"}
JUNK_NOTATIONS = {"articulations", "ornaments", "technical", "fermata", "arpeggiate", "non-arpeggiate", "dynamics"}


def pad_measures(root):
    """有的聲部少了幾個小節（Audiveris 漏認），Verovio 照順序對小節，後面整段會對不齊、丟音：
    照小節號補上整小節休止。小節號對不起來（不是少幾個而已）就不動"""
    parts = root.findall("part")
    ref = max(parts, key=lambda p: len(p.findall("measure")))
    ref_ms = ref.findall("measure")
    ref_nums = [m.get("number") for m in ref_ms]
    for part in parts:
        ms = part.findall("measure")
        nums = [m.get("number") for m in ms]
        if len(nums) == len(ref_nums):
            continue
        it = iter(ref_nums)
        if not all(n in it for n in nums):  # 不是 ref 的子序列
            continue
        have = set(nums)
        divisions, time = 1, None
        pos = 0
        for rm in ref_ms:
            if rm.get("number") in have:
                m = ms[pos]
                pos += 1
                for att in m.findall("attributes"):
                    divisions = int(att.findtext("divisions") or divisions)
                    t = att.find("time")
                    if t is not None and t.findtext("beats", "").isdigit():
                        time = (int(t.findtext("beats")), int(t.findtext("beat-type")))
                continue
            if time is None:
                continue
            new = ET.Element("measure", number=rm.get("number"))
            note = ET.SubElement(new, "note")
            ET.SubElement(note, "rest", measure="yes")
            ET.SubElement(note, "duration").text = str(divisions * time[0] * 4 // time[1])
            ET.SubElement(note, "voice").text = "1"
            idx = list(part).index(ms[pos]) if pos < len(ms) else len(part)
            part.insert(idx, new)


def walk(m):
    """小節裡每個元素的位置：[(元素, 拍點)]，拍點以 divisions 計；音符是它開始的地方，和弦的音跟第一個音一樣"""
    out, pos, head = [], 0, 0
    for el in m:
        if el.tag == "backup":
            pos -= int(el.findtext("duration") or 0)
        elif el.tag == "forward":
            pos += int(el.findtext("duration") or 0)
        elif el.tag == "note":
            if el.find("chord") is not None:
                out.append((el, head))
                continue
            head = pos
            if el.find("grace") is None:
                pos += int(el.findtext("duration") or 0)
            out.append((el, head))
            continue
        out.append((el, pos))
    return out


REST_TYPES = [(Fraction(6), "whole", 1), (Fraction(4), "whole", 0), (Fraction(3), "half", 1), (Fraction(2), "half", 0),
              (Fraction(3, 2), "quarter", 1), (Fraction(1), "quarter", 0), (Fraction(3, 4), "eighth", 1),
              (Fraction(1, 2), "eighth", 0), (Fraction(1, 4), "16th", 0), (Fraction(1, 8), "32nd", 0)]


def hidden_rests(gap, div, staff, voice):
    """補空用、看不見的休止符（gap 以 divisions 計）；湊不出標準時值回 None"""
    out, left = [], Fraction(gap, div)
    for q, typ, dots in REST_TYPES:
        while left >= q:
            el = ET.Element("note", {"print-object": "no"})
            ET.SubElement(el, "rest")
            ET.SubElement(el, "duration").text = str(int(q * div))
            ET.SubElement(el, "voice").text = voice
            ET.SubElement(el, "type").text = typ
            for _ in range(dots):
                ET.SubElement(el, "dot")
            ET.SubElement(el, "staff").text = str(staff)
            out.append(el)
            left -= q
    return out if left == 0 else None


def fill_before_clefs(root):
    """Verovio 把小節開頭的換譜號畫在前一小節、那個譜表某個聲部最後一個音後面：那個聲部沒排滿，
    譜號就畫到小節中間，後面別的聲部的音看起來像換了譜號（輕聲盼望第 3 小節）。
    前一小節沒排滿的聲部，後面補看不見的休止符（補 forward 沒用）"""
    for part in root.findall("part"):
        ms = part.findall("measure")
        div = 1
        divs = []
        for m in ms:
            for att in m.findall("attributes"):
                div = int(att.findtext("divisions") or div)
            divs.append(div)
        for j in range(1, len(ms)):
            starts = {int(c.get("number") or 1) for el, pos in walk(ms[j]) if el.tag == "attributes" and pos == 0
                      for c in el.findall("clef")}
            if not starts:
                continue
            prev = ms[j - 1]
            ends, lasts, L = {}, {}, 0
            for el, pos in walk(prev):
                if el.tag != "note" or el.find("grace") is not None:
                    continue
                key = (int(el.findtext("staff") or 1), el.findtext("voice") or "1")
                end = pos + int(el.findtext("duration") or 0)
                L = max(L, end)
                ends[key] = max(ends.get(key, 0), end)
                lasts[key] = el
            for (st, vo), end in ends.items():
                if st not in starts or end >= L:
                    continue
                rests = hidden_rests(L - end, divs[j - 1], st, vo)
                if not rests:
                    continue
                at = list(prev).index(lasts[(st, vo)]) + 1
                tail = [el for el in list(prev)[at:] if el.tag in ("note", "backup", "forward", "direction", "attributes")]
                if tail:
                    bk = ET.Element("backup")
                    ET.SubElement(bk, "duration").text = str(L - end)
                    rests.append(bk)
                for x in reversed(rests):
                    prev.insert(at, x)


def ottava_order(root):
    """Verovio 照檔案裡的順序套用 8va，不照拍點（Verovio #4483，6.4.1 還沒修）：開始的記號移到這個譜表
    從那個拍點起、檔案裡第一個音前面；結束的記號移到那個拍點前、檔案裡最後一個音（和弦整個）後面"""
    for m in root.iter("measure"):
        for d in [el for el in m.findall("direction") if el.find("direction-type/octave-shift") is not None]:
            typ = d.find("direction-type/octave-shift").get("type")
            st = d.findtext("staff") or "1"
            items = walk(m)
            pos = next(p for el, p in items if el is d)
            notes = [(el, p) for el, p in items if el.tag == "note" and el.find("chord") is None and
                     el.find("grace") is None and (el.findtext("staff") or "1") == st]
            if typ in ("up", "down"):
                after = [el for el, p in notes if p >= pos]
                if not after:
                    continue
                m.remove(d)
                m.insert(list(m).index(after[0]), d)
            elif typ == "stop":
                before = [el for el, p in notes if p < pos]
                if not before:
                    continue
                m.remove(d)
                kids = list(m)
                at = kids.index(before[-1]) + 1
                while at < len(kids) and kids[at].tag == "note" and kids[at].find("chord") is not None:
                    at += 1
                m.insert(at, d)


def clean(xml):
    """清乾淨版：拿掉力度、踏板、文字、奏法、裝飾音、延長記號（辨識常把歌詞、簡譜數字看成這些），
    整首都沒有音的聲部拿掉。音符、連結線、圓滑線、連音、八度記號留著"""
    root = ET.fromstring(xml)
    for n in root.iter("note"):
        if n.find("chord") is not None:  # 和弦每個音都寫「符槓開始」，Verovio 會讀亂、丟掉後面的音
            for b in n.findall("beam"):
                n.remove(b)
    for part in root.findall("part"):
        # Audiveris 每行開頭都重寫調號、拍號、譜號；重新排版後會出現在行中間，像是轉調：一樣的拿掉
        now = {}
        for m in part.findall("measure"):
            for att in m.findall("attributes"):
                for el in list(att):
                    if el.tag not in ("key", "time", "clef"):
                        continue
                    sig = (el.tag, el.get("number") or "1")
                    val = ET.tostring(el, encoding="unicode").split(">", 1)[1]
                    val = "".join(val.split())
                    if now.get(sig) == val:
                        att.remove(el)
                    else:
                        now[sig] = val
                if not len(att):
                    m.remove(att)
    fill_before_clefs(root)
    ottava_order(root)
    for m in root.iter("measure"):
        for d in list(m.findall("direction")):
            kinds = {ch.tag for dt in d.findall("direction-type") for ch in dt}
            if kinds and kinds <= JUNK_DIRECTIONS:
                m.remove(d)
        for n in m.findall("note"):
            for nt in list(n.findall("notations")):
                for ch in list(nt):
                    if ch.tag in JUNK_NOTATIONS:
                        nt.remove(ch)
                if not len(nt):
                    n.remove(nt)
    for att in root.iter("attributes"):
        for sd in list(att.findall("staff-details")):  # Verovio 不認得「這行隱藏」，改用下面 prepare 的自動隱藏空白譜表
            att.remove(sd)
    pad_measures(root)
    plist = root.find("part-list")
    for part in list(root.findall("part")):
        if not any(n.find("pitch") is not None for n in part.iter("note")):
            root.remove(part)
            for sp in list(plist.findall("score-part")):
                if sp.get("id") == part.get("id"):
                    plist.remove(sp)
    return '<?xml version="1.0" encoding="UTF-8"?>' + chr(10) + ET.tostring(root, encoding="unicode")




# ---- 排版（Python 的 Verovio；瀏覽器用網頁上的 Verovio，選項一樣） ----
def render_options():
    """第二次載入（打開「整行沒有音的譜表不畫」之後）的選項；改譜頁的「做新的譜」也用這一份"""
    return dict(LAYOUT, condense="auto", condenseFirstPage=True, systemDivider="none",
                svgAdditionalAttribute=["staff@n"])


def first_options():
    """第一次載入（只為了拿 MEI）的選項"""
    return dict(LAYOUT)


def score_for_render(xml, semis):
    """原調的 MusicXML → 要排版的 MusicXML：拿掉紅色、移調（臨時記號照新調號重算）、清乾淨、每個音加 id"""
    xml = transpose_xml(xml.replace(RED, ""), semis)[0]  # 不移調也走一次：homr 的音沒寫臨時記號，照調號重算才畫得出來
    root = ET.fromstring(clean(xml))
    k = 0
    for el in root.iter("note"):
        k += 1
        el.set("id", f"n{k}")
    return to_text(root)


def optimize_mei(mei):
    return re.sub(r"<scoreDef ", '<scoreDef optimize="true" ', mei, count=1)


def render_svgs(xml):
    """score_for_render() 的結果 → 每頁的 SVG（讀不進來回傳空的）"""
    tk = toolkit(first_options())
    if not tk.loadData(xml):
        return []
    mei = optimize_mei(tk.getMEI())
    tk = toolkit(render_options())
    if not tk.loadData(mei):
        return []
    return [tk.renderToSVG(i) for i in range(1, tk.getPageCount() + 1)]


# ---- 簡譜：每個音的資料（看 MusicXML） ----
def clef_name(clef):
    sign, line = clef.findtext("sign"), clef.findtext("line")
    if sign == "F":
        return "bass"
    if sign == "G" and (clef.findtext("clef-octave-change") or "0").strip() == "-1":
        return "treble8"
    return "treble"


def tonic_of(fifths):
    return s2j.MAJOR_BY_SHARPS[fifths] if fifths >= 0 else s2j.MAJOR_BY_FLATS[-fifths]


def vocal_parts(root):
    """要寫簡譜的聲部（第幾個 part）：只有一條譜表的（鋼琴、管風琴是兩條一組），跟 scan2jianpu.vocal_staves() 一樣"""
    out = set()
    for pi, part in enumerate(root.findall("part")):
        staves = max([int(s.text) for s in part.iter("staves") if (s.text or "").strip().isdigit()] + [1])
        if staves == 1:
            out.add(pi)
    return out


def note_table(root):
    """回傳 (音 {id: 資料}, MEI 的 staff n → (第幾個 part, 譜表), 每小節的調號 [fifths])。
    資料：part、譜表、聲部、音名（0=C…6=B）、升降、八度、第幾小節、調號、譜號、連結線接過來的、要寫在上方還是下方"""
    notes = {}
    mei_staff = {}
    n = 0
    vocal = vocal_parts(root)
    keys = []
    for pi, part in enumerate(root.findall("part")):
        staves = max([int(s.text) for s in part.iter("staves") if (s.text or "").strip().isdigit()] + [1])
        for s in range(1, staves + 1):
            n += 1
            mei_staff[str(n)] = (pi, s)
        fifths = 0
        clefs = {}
        for i, m in enumerate(part.findall("measure")):
            groups = defaultdict(list)  # (譜表, 聲部) → [[和弦的音]]
            for el in m:
                if el.tag == "attributes":
                    k = el.find("key/fifths")
                    if k is not None and (k.text or "").strip().lstrip("-").isdigit():
                        fifths = int(k.text)
                    for c in el.findall("clef"):
                        clefs[int(c.get("number") or 1)] = clef_name(c)
                    continue
                if el.tag != "note" or el.find("pitch") is None or el.find("grace") is not None:
                    continue
                staff = int(el.findtext("staff") or 1)
                voice = (el.findtext("voice") or "1").strip()
                p = el.find("pitch")
                info = dict(part=pi, staff=staff, voice=voice, letter="CDEFGAB".index(p.findtext("step")),
                            alter=int(float(p.findtext("alter") or 0)), octave=int(p.findtext("octave")),
                            measure=i, fifths=fifths, clef=clefs.get(staff, "treble"),
                            tie_cont=any(t.get("type") == "stop" for t in el.findall("tie")), sides=[])
                if el.get("id"):
                    notes[el.get("id")] = info
                g = groups[(staff, voice)]
                if el.find("chord") is not None and g:
                    g[-1].append(info)
                else:
                    g.append([info])
            if pi == min(vocal or {0}):
                keys.append(fifths)
            if pi in vocal:
                set_sides(groups)
    return notes, mei_staff, keys


def set_sides(groups):
    """同一條譜表、同一小節：兩部分開寫（兩個聲部）→ 第一個聲部寫上方、其他寫下方；
    一部寫成和弦（兩部共用符桿）→ 最高的音寫上方、最低的寫下方，單音是兩部同音，上下都寫。跟 staff2jianpu.assign_voices() 一樣"""
    by_staff = defaultdict(list)
    for (staff, voice), chords in groups.items():
        by_staff[staff].append((voice, chords))
    for staff, voices in by_staff.items():
        voices.sort(key=lambda v: (not v[0].isdigit(), int(v[0]) if v[0].isdigit() else 0, v[0]))
        if len(voices) >= 2:
            for k, (_, chords) in enumerate(voices):
                side = "up" if k == 0 else "down"
                for ch in chords:
                    pick = max if side == "up" else min
                    pick(ch, key=height)["sides"].append(side)
            continue
        chords = voices[0][1]
        chordal = any(len(ch) >= 2 for ch in chords)
        for ch in chords:
            if len(ch) >= 2:
                max(ch, key=height)["sides"].append("up")
                min(ch, key=height)["sides"].append("down")
            elif chordal:
                ch[0]["sides"] += ["up", "down"]
            else:
                ch[0]["sides"].append("up")


def height(info):
    return info["octave"] * 7 + info["letter"]


def jianpu_of(info):
    """(級數, 相對調號的升降, 音階位置 step, 主音字母)：跟 staff2jianpu.jianpu() 算法一樣，只是音高直接從 MusicXML 來"""
    tonic = tonic_of(info["fifths"])
    tl = s2j.LETTERS.index(tonic[0])
    key = key_alters(info["fifths"])
    degree = (info["letter"] - tl) % 7 + 1
    rel = info["alter"] - key[info["letter"]]
    return degree, rel, height(info), tl


# ---- 簡譜：每個音畫在哪裡（看 Verovio 的 SVG） ----
SVG = "{http://www.w3.org/2000/svg}"
XLINK = "{http://www.w3.org/1999/xlink}href"
HEAD_WIDTH = {"E0A0": 2.0, "E0A1": 2.0, "E0A2": 1.688}  # 符頭寬（線距）；其他（實心、空心）1.18


def classes(el):
    return (el.get("class") or "").split()


def translate(text):
    m = re.search(r"translate\(\s*([-\d.]+)[ ,]+([-\d.]+)", text or "")
    return (float(m.group(1)), float(m.group(2))) if m else (0.0, 0.0)


def svg_layout(svg):
    """一頁 SVG → (viewBox 寬, 行 [[譜表 {n, top, bottom, x0, x1, notes: [(id, x0, x1, y)]}]])，座標已加上頁邊的位移"""
    root = ET.fromstring(svg)
    width = None
    for el in root.iter(SVG + "svg"):
        if "definition-scale" in classes(el):
            width = float(el.get("viewBox").split()[2])
    if width is None:
        width = float(root.get("viewBox", "0 0 21000 29700").split()[2])
    dx = dy = 0.0
    for el in root.iter(SVG + "g"):
        if "page-margin" in classes(el):
            dx, dy = translate(el.get("transform"))
            break
    systems = []
    for sysg in root.iter(SVG + "g"):
        if "system" not in classes(sysg):
            continue
        staves = {}
        for stg in sysg.iter(SVG + "g"):
            if "staff" not in classes(stg) or stg.get("data-n") is None:
                continue
            ys, xs = [], []
            for path in stg.findall(SVG + "path"):
                m = re.match(r"M\s*([-\d.]+)\s+([-\d.]+)\s+L\s*([-\d.]+)\s+([-\d.]+)", path.get("d") or "")
                if m and abs(float(m.group(2)) - float(m.group(4))) < 0.5:
                    ys.append(float(m.group(2)))
                    xs += [float(m.group(1)), float(m.group(3))]
            if len(ys) < 5:
                continue
            st = staves.setdefault(stg.get("data-n"), dict(n=stg.get("data-n"), top=min(ys) + dy, bottom=max(ys) + dy,
                                                          x0=min(xs) + dx, x1=max(xs) + dx, notes=[]))
            st["x0"] = min(st["x0"], min(xs) + dx)
            st["x1"] = max(st["x1"], max(xs) + dx)
            sp = (st["bottom"] - st["top"]) / 4
            for ng in stg.iter(SVG + "g"):
                if "note" not in classes(ng) or not ng.get("id"):
                    continue
                use = next((u for h in ng.iter(SVG + "g") if "notehead" in classes(h) for u in h.iter(SVG + "use")), None)
                if use is None:
                    continue
                x, y = translate(use.get("transform"))
                if use.get("x") is not None:
                    x, y = float(use.get("x")), float(use.get("y"))
                glyph = (use.get(XLINK) or use.get("href") or "#E0A4").lstrip("#")[:4]
                w = HEAD_WIDTH.get(glyph, 1.18) * sp
                st["notes"].append((ng.get("id"), x + dx, x + dx + w, y + dy))
        if staves:
            systems.append(sorted(staves.values(), key=lambda s: s["top"]))
    systems.sort(key=lambda sy: sy[0]["top"])
    return width, systems


# ---- 簡譜：畫上去 ----
def write_jianpu(doc, first_page, svgs, xml, size=8.0, letters=False, colored=False, blank_key_change=True, log=print):
    """在 doc 的第 first_page 頁起（每頁對應 svgs 的一頁）寫簡譜。回傳 (數字個數, 轉調 [(小節號, 舊調, 新調)])"""
    root = ET.fromstring(xml)
    notes, mei_staff, keys = note_table(root)
    vocal = vocal_parts(root)
    if not vocal:
        log("沒有人聲（只有一條譜表的聲部）：只移調，不寫簡譜")
        return 0, []
    blank = set()
    changes = []
    for i in range(1, len(keys)):
        if keys[i] != keys[i - 1]:
            changes.append((i + 1, tonic_of(keys[i - 1]), tonic_of(keys[i])))
            if blank_key_change:
                blank |= {i - 1, i}
    pages = []  # [(頁, [(Staff, [(Note, info, side)])])]
    for k, svg in enumerate(svgs):
        page = doc[first_page + k]
        width, systems = svg_layout(svg)
        z = page.rect.width / width
        work = []
        for si, system in enumerate(systems):
            role = 0
            for idx, sd in enumerate(system):
                pi, staff = mei_staff.get(sd["n"], (None, None))
                if pi not in vocal:
                    continue
                st = s2j.Staff(top=sd["top"] * z, bottom=sd["bottom"] * z, sp=(sd["bottom"] - sd["top"]) / 4 * z,
                               x0=sd["x0"] * z, x1=sd["x1"] * z, sys=si, idx=idx, role=role, vocal=True)
                role += 1
                items = []
                for nid, x0, x1, y in sorted(sd["notes"], key=lambda t: t[1]):
                    info = notes.get(nid)
                    if info is None or info["part"] != pi:
                        continue
                    n = s2j.Note(x0=x0 * z, x1=x1 * z, y=y * z, kind="head")
                    n.tie_cont = info["tie_cont"]
                    st.clefs.append((n.x0, info["clef"]))
                    for side in info["sides"]:
                        items.append((n, info, side))
                if not st.clefs:
                    st.clefs = [(st.x0, "treble")]
                work.append((st, items))
        pages.append((page, work))

    entries = [(s2j.part_of(st, side), jianpu_of(info)[2], jianpu_of(info)[3])
               for _, work in pages for st, items in work for _, info, side in items]
    if not entries:
        return 0, changes
    refs = s2j.best_ref_octaves(entries)
    total = 0
    for page, work in pages:
        if not work:
            continue
        ink = s2j.InkMap(page)
        shape = page.new_shape()
        by_order = s2j.order_color_systems([st for st, _ in work])
        for st, items in work:
            rows = {"up": [], "down": []}
            for n, info, side in items:
                if n.tie_cont or info["measure"] in blank:
                    continue  # 連結線後面的音、轉調前後的小節不寫（跟 staff2jianpu 一樣）
                deg, rel, step, tl = jianpu_of(info)
                part = s2j.part_of(st, side)
                octv = s2j.jp_octave(step, tl, refs[part])
                rows[side].append((n, s2j.mark_text(deg, letters), rel, octv, s2j.line_color(st, part, colored, by_order)))
            for side, row in rows.items():
                s2j.draw_row(shape, ink, st, side, row, size)
                total += len(row)
        shape.commit()
    for at, k0, k1 in changes:
        log(f"轉調：第 {at} 小節 {s2j.KEY_NAMES.get(k0, k0)} 大調 → {s2j.KEY_NAMES.get(k1, k1)} 大調"
            + ("，前後兩小節留白" if blank_key_change else ""))
    return total, changes


JH = r"C:/Windows/Fonts/msjh.ttc"  # 微軟正黑體；沒有（瀏覽器裡）就用 PyMuPDF 內建的


def label(doc, title, note=NOTICE, warn=None):
    """每頁上面加字：第一頁曲名（大）＋說明（＋紅字 warn），其他頁曲名＋頁數"""
    n = len(doc)
    jh = os.path.exists(JH)
    font = fitz.Font(fontfile=JH) if jh else fitz.Font("china-t")
    kw = {"fontname": "jh", "fontfile": JH} if jh else {"fontname": "china-t"}
    for i, page in enumerate(doc):
        w = page.rect.width
        if i == 0:
            page.insert_text((w / 2 - font.text_length(title, 16) / 2, 34), title, fontsize=16, **kw)
            page.insert_text((w / 2 - font.text_length(note, 8) / 2, 50), note, fontsize=8, color=(0.35, 0.35, 0.35), **kw)
            if warn:
                page.insert_text((w / 2 - font.text_length(warn, 8) / 2, 61), warn, fontsize=8, color=(0.8, 0, 0), **kw)
        else:
            head = f"{title}　{i + 1}／{n}"
            page.insert_text((w - 40 - font.text_length(head, 9), 30), head, fontsize=9, color=(0.35, 0.35, 0.35), **kw)
    if jh:
        doc.subset_fonts()  # 只留用到的字，不然整套字型 20 MB 都放進去


def svg_page(svg):
    """一頁 SVG → 一頁 PDF，縮成 A4 寬（Verovio 畫出來是 840 點寬，印的時候縮小，數字會變小）"""
    page = fitz.open(stream=flatten_svg(svg).encode("utf-8"), filetype="svg")
    src = fitz.open("pdf", page.convert_to_pdf())
    r = src[0].rect
    out = fitz.open()
    dst = out.new_page(width=A4_WIDTH, height=r.height * A4_WIDTH / r.width)
    dst.show_pdf_page(dst.rect, src, 0)
    return out


def build_pdf(pieces, title, size=8.0, letters=False, colored=False, blank_key_change=True, chart=None, log=print,
              jianpu=True, warn=None):
    """pieces：[(score_for_render() 的結果, 每頁 SVG)]（一份譜辨識出好幾首時一首一個）→ PDF 的 bytes 和摘要。
    jianpu=False：只移調、重新排好，人聲不寫簡譜（網頁的「移調」模式；數字大小、顏色、對照圖這些設定用不到）。
    warn：第一頁說明下面加一行紅字（例如哪幾頁認不出來）"""
    doc = fitz.open()
    total = 0
    changes = []
    for xml, svgs in pieces:
        first = len(doc)
        for svg in svgs:
            doc.insert_pdf(svg_page(svg))
        if jianpu:
            got, ch = write_jianpu(doc, first, svgs, xml, size, letters, colored, blank_key_change, log)
            total += got
            changes += ch
    if not len(doc):
        return None, dict(numbers=0, pages=0, key_changes=[], chart=None)
    label(doc, title, warn=warn)
    chart_added = s2j.add_chart(doc[0], chart, log) if chart and jianpu else None
    data = doc.tobytes(garbage=3, deflate=True)
    log(f"完成：{len(doc)} 頁、{total} 個數字" if jianpu else f"完成：{len(doc)} 頁")
    return data, dict(numbers=total, pages=len(doc), chart=chart_added,
                      key_changes=[dict(at=a, from_key=s2j.KEY_NAMES.get(k0, k0), to_key=s2j.KEY_NAMES.get(k1, k1))
                                   for a, k0, k1 in changes])


def make(xmls, semis, title, **kw):
    """原調的 MusicXML（一首一個）→ 移 semis 個半音、重新排好（jianpu=True 時人聲再寫簡譜）的 PDF bytes 和摘要（要有 Python 的 Verovio）"""
    pieces = []
    for xml in xmls:
        prepared = score_for_render(xml, semis)
        svgs = render_svgs(prepared)
        if svgs:
            pieces.append((prepared, svgs))
    return build_pdf(pieces, f"{title}（{SEMI_NAME[semis]}）" if semis else title, **kw)


def main():
    ap = argparse.ArgumentParser(description="原調的 MusicXML → 移調、寫好簡譜的 PDF")
    ap.add_argument("xml", nargs="+")
    ap.add_argument("--semis", type=int, default=-1, choices=[n for n in range(-MAX_SEMIS, MAX_SEMIS + 1) if n],
                    help="移幾個半音（降為負，-6～6），預設 -1")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--title")
    ap.add_argument("--size", type=float, default=8.0)
    ap.add_argument("--letters", action="store_true")
    ap.add_argument("--color", action="store_true")
    ap.add_argument("--chart")
    ap.add_argument("--keep-key-change", action="store_true")
    ap.add_argument("--no-jianpu", action="store_true", help="只移調，人聲不寫簡譜")
    a = ap.parse_args()
    xmls = [read_mxl(p) for p in a.xml]
    title = a.title or re.sub(r"(-原調)?\.(musicxml|mxl|xml)$", "", os.path.basename(a.xml[0]))
    data, summary = make(xmls, a.semis, title, size=a.size, letters=a.letters, colored=a.color,
                         blank_key_change=not a.keep_key_change, chart=a.chart, jianpu=not a.no_jianpu)
    if data is None:
        print("畫不出來")
        return 1
    with open(a.out, "wb") as f:
        f.write(data)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
