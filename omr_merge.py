"""兩個辨識程式合用（網頁的「移調」模式用；從 _test/移調試驗/dual.py 搬來）。

Audiveris 的譜當底（排版、拍號、調號照它），homr 那一頁的行數、每行譜表數、每行小節數都跟 Audiveris 一樣，
就把那一頁的音換成 homr 的；兩個讀得不一樣的小節，音標成紅色（改譜頁顯示成黃色，印出來的譜不畫紅色）。
合好之後再跑自動檢查（auto_check）：女聲寫到男聲那行搬回去、誤認的三連音改回來、補漏看的換拍號、反覆記號補到每個聲部，
拍數不對的小節也標紅。

  recognize(pdf, audiveris, homr_python, log) → 原調的 MusicXML（一首一個）
homr 另外裝在 .venv-homr（見 MAINTENANCE.md「移調模式」），用 homr_pages.py 一頁一頁認；沒裝就只用 Audiveris。
"""
import copy
import glob
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from fractions import Fraction

import straighten
from scan2jianpu import FLAT_LOG, FLAT_MORE, fit_a4, flat_change, page_shapes, remove_temp
from transpose2jianpu import STEP_SEMI, fitz, key_alters, read_mxl, to_text

RED = "#E00000"
HERE = os.path.dirname(os.path.abspath(__file__))


# ---- 配對（照順序、不交叉） ----
def align(n_a, n_b, score):
    """照順序配對、不交叉：a 的第 i 個配 b 的第 j 個，分數加起來最大，分數 0 的不配。score 是 n_a × n_b 的表。回傳 [(i, j)]"""
    dp = [[0] * (n_b + 1) for _ in range(n_a + 1)]
    for i in range(1, n_a + 1):
        for j in range(1, n_b + 1):
            dp[i][j] = max(dp[i - 1][j], dp[i][j - 1], dp[i - 1][j - 1] + score[i - 1][j - 1])
    pairs = []
    i, j = n_a, n_b
    while i and j:
        s = score[i - 1][j - 1]
        if s > 0 and dp[i][j] == dp[i - 1][j - 1] + s:
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif dp[i][j] == dp[i - 1][j]:
            i -= 1
        else:
            j -= 1
    return pairs[::-1]


def overlap(a, b):
    """兩堆音高有幾個一樣（不看順序）"""
    ca, cb = Counter(a), Counter(b)
    return sum(min(n, cb[k]) for k, n in ca.items())


def octave_shift(a, b):
    """b 整堆移幾個半音（0、-12、+12）跟 a 最像。譜號下面的小 8 看漏或多看，整個譜表會差八度"""
    best, shift = overlap(a, b), 0
    for s in (-12, 12):
        n = overlap(a, [m + s for m in b])
        if n > best * 1.5 and n > 3:
            best, shift = n, s
    return shift


def overlap8(a, b):
    """配對用的相似度：整堆差八度也算像"""
    return overlap(a, [m + octave_shift(a, b) for m in b])


def midi_of(p):
    step = "CDEFGAB".index(p.findtext("step"))
    return 12 * (int(p.findtext("octave")) + 1) + STEP_SEMI[step] + int(float(p.findtext("alter") or 0))


# ---- 讀譜：每個小節在哪一頁哪一行、每個譜表的音 ----
def where(part):
    """每個小節在第幾頁第幾行（照這個聲部的 <print>）"""
    out = []
    page = sysno = 0
    for i, m in enumerate(part.findall("measure")):
        pr = m.find("print")
        if i and pr is not None:
            if pr.get("new-page") == "yes":
                page, sysno = page + 1, 0
            elif pr.get("new-system") == "yes":
                sysno += 1
        out.append((page, sysno))
    return out


class Group:
    """一個拍點上的一個音或和弦（或休止符）"""

    def __init__(self, onset, staff, voice, el, div, seq):
        self.onset = onset
        self.staff = staff
        self.voice = voice
        self.notes = [el]
        self.grace = el.find("grace") is not None
        self.dur = Fraction(int(el.findtext("duration") or 0), div)
        self.seq = seq

    def pitches(self):
        return [midi_of(p) for el in self.notes for p in el.findall("pitch")]


def groups(m, div):
    """小節裡的音照拍點分組。onset、dur 以四分音符計"""
    out = []
    pos = Fraction(0)
    for seq, el in enumerate(m):
        if el.tag == "backup":
            pos -= Fraction(int(el.findtext("duration") or 0), div)
        elif el.tag == "forward":
            pos += Fraction(int(el.findtext("duration") or 0), div)
        elif el.tag == "note":
            if el.find("chord") is not None and out:
                out[-1].notes.append(el)
                continue
            g = Group(pos, int(el.findtext("staff") or 1), el.findtext("voice") or "1", el, div, seq)
            out.append(g)
            if not g.grace:
                pos += g.dur
    return out


def clef_states(score, pi, i, m, div, staves):
    """記這個小節開頭（含開頭的換譜號）和結尾，每個譜表是什麼譜號 (sign, line)"""
    now = score.clef_now.setdefault(pi, {})
    pos = Fraction(0)
    for el in m:
        if el.tag == "backup":
            pos -= Fraction(int(el.findtext("duration") or 0), div)
        elif el.tag == "forward":
            pos += Fraction(int(el.findtext("duration") or 0), div)
        elif el.tag == "note":
            if el.find("chord") is None and el.find("grace") is None:
                pos += Fraction(int(el.findtext("duration") or 0), div)
        elif el.tag == "attributes":
            for c in el.findall("clef"):
                n = int(c.get("number") or 1)
                now[n] = (c.findtext("sign"), c.findtext("line"))
                if pos <= 0:
                    score.clef_start[(pi, n, i)] = now[n]
    for n in range(1, staves + 1):
        score.clef_start.setdefault((pi, n, i), now.get(n))
        score.clef_end[(pi, n, i)] = now.get(n)


class Score:
    def __init__(self, root):
        self.root = root
        self.clef_now, self.clef_start, self.clef_end = {}, {}, {}
        self.parts = root.findall("part")
        first = where(self.parts[0])
        self.where = []
        for pi, part in enumerate(self.parts):
            own = pi and any(pr.get("new-system") == "yes" or pr.get("new-page") == "yes" for pr in part.iter("print"))
            self.where.append(where(part) if own else first)
        self.systems = defaultdict(lambda: {"staves": set(), "measures": defaultdict(list)})  # (頁, 行) →
        self.div = {}  # (聲部, 小節) → divisions
        self.groups = {}  # (聲部, 小節) → [Group]
        self.staves = []
        self.time = {}  # (聲部, 小節) → 拍號說的小節長度（四分音符計），沒拍號是 None
        for pi, part in enumerate(self.parts):
            staves, div, time = 1, 1, None
            shown = defaultdict(lambda: True)
            for i, m in enumerate(part.findall("measure")):
                for att in m.findall("attributes"):
                    div = int(att.findtext("divisions") or div)
                    t = att.find("time")
                    if t is not None and (t.findtext("beats") or "").isdigit() and (t.findtext("beat-type") or "").isdigit():
                        time = Fraction(4 * int(t.findtext("beats")), int(t.findtext("beat-type")))
                    staves = int(att.findtext("staves") or staves)
                    for sd in att.findall("staff-details"):
                        nums = [int(sd.get("number"))] if sd.get("number") else range(1, staves + 1)
                        for n in nums:
                            shown[n] = sd.get("print-object") != "no"
                w = self.where[pi][min(i, len(self.where[pi]) - 1)]
                sysd = self.systems[w]
                sysd["measures"][pi].append(i)
                for n in range(1, staves + 1):
                    if shown[n]:
                        sysd["staves"].add((pi, n))
                self.div[(pi, i)] = div
                self.time[(pi, i)] = time
                self.groups[(pi, i)] = groups(m, div)
                clef_states(self, pi, i, m, div, staves)
            self.staves.append(staves)

    def pitches(self, pi, staff, i):
        """這個譜表這個小節的音高（裝飾音不算；兩部同音只算一個）"""
        seen = set()
        for g in self.groups[(pi, i)]:
            if g.staff != staff or g.grace:
                continue
            for p in g.pitches():
                seen.add((g.onset, p))
        return Counter(p for _, p in seen)

    def length(self, pi, staff, i):
        """這個譜表這個小節有多長（四分音符計），沒有音回 None"""
        ends = [g.onset + g.dur for g in self.groups[(pi, i)] if g.staff == staff and not g.grace]
        return max(ends) if ends else None

    def usual_length(self):
        """沒拍號時當標準的小節長度：最常見的長度"""
        c = Counter(self.length(pi, n, i) for (pi, i) in self.groups for n in range(1, self.staves[pi] + 1))
        c.pop(None, None)
        return c.most_common(1)[0][0] if c else None

    def pages(self):
        return sorted({pg for pg, _ in self.systems})

    def page_systems(self, pg):
        return [self.systems[(p, s)] for p, s in sorted(self.systems) if p == pg]

    def page_pitches(self, pg):
        out = []
        for sysd in self.page_systems(pg):
            for pi, n in sorted(sysd["staves"]):
                for i in sysd["measures"][pi]:
                    out += list(self.pitches(pi, n, i).elements())
        return out


def same_shape(a, pa, h, ph):
    """這一頁兩邊的行數一樣：回傳每行的 (A 行, H 行, [(A 譜表, H 譜表)])，這一行譜表數或小節數不一樣的配對是 None。
    行數不一樣（homr 把一行拆開之類）回 None"""
    sa, sh = a.page_systems(pa), h.page_systems(ph)
    if len(sa) != len(sh):
        return None
    out = []
    for x, y in zip(sa, sh):
        ka, kh = sorted(x["staves"]), sorted(y["staves"])
        pairs = list(zip(ka, kh))
        if len(ka) != len(kh) or any(len(x["measures"][s[0]]) != len(y["measures"][t[0]]) for s, t in pairs):
            pairs = None
        out.append((x, y, pairs))
    return out


# ---- 改寫小節 ----
NOTE_ORDER = ["grace", "chord", "pitch", "unpitched", "rest", "duration", "tie", "instrument", "voice", "type", "dot",
              "accidental", "time-modification", "stem", "notehead", "notehead-text", "staff", "beam", "notations",
              "lyric", "play", "listen"]


def tidy_note(el, dur, voice, staff, D):
    """時值換成新的 divisions、聲部和譜表重編，子元素照 MusicXML 的順序排"""
    for tag, val in (("duration", dur), ("voice", voice), ("staff", staff)):
        for old in el.findall(tag):
            el.remove(old)
        if tag == "duration" and el.find("grace") is not None:
            continue
        if val is not None:
            new = ET.Element(tag)
            new.text = str(int(val * D)) if tag == "duration" else str(val)
            el.append(new)
    p = el.find("pitch")
    if p is not None:  # homr 寫成 step、octave、alter，照規定排成 step、alter、octave
        kids = sorted(list(p), key=lambda c: ["step", "alter", "octave"].index(c.tag) if c.tag in ("step", "alter", "octave") else 9)
        for c in list(p):
            p.remove(c)
        p.extend(kids)
    for nt in el.findall("notations"):
        if not len(nt):
            el.remove(nt)
    kids = sorted(list(el), key=lambda c: NOTE_ORDER.index(c.tag) if c.tag in NOTE_ORDER else len(NOTE_ORDER))
    for c in list(el):
        el.remove(c)
    el.extend(kids)


def rebuild(m, by_staff, D, multi):
    """把小節的音換成 by_staff = {譜表: [Group]}，時值用 D divisions。其他東西（屬性、表情記號）照原本的拍點放回去，
    右邊的小節線放最後"""
    others = []  # (拍點, 元素)
    t = Fraction(0)
    for el in m:
        if el.tag == "backup":
            t -= Fraction(int(el.findtext("duration") or 0), D)
        elif el.tag == "forward":
            t += Fraction(int(el.findtext("duration") or 0), D)
        elif el.tag == "note":
            if el.find("chord") is None and el.find("grace") is None:
                t += Fraction(int(el.findtext("duration") or 0), D)
        else:
            others.append((t, el))
    for el in list(m):
        m.remove(el)
    tail = [el for _, el in others if el.tag == "barline" and el.get("location") == "right"]
    later = [(t, el) for t, el in others if t > 0 and el not in tail]
    for t, el in others:
        if t <= 0 and el not in tail:
            m.append(el)
    pos = Fraction(0)

    def move(to):
        nonlocal pos
        if to == pos:
            return
        el = ET.SubElement(m, "forward" if to > pos else "backup")
        ET.SubElement(el, "duration").text = str(int(abs(to - pos) * D))
        pos = to

    for staff in sorted(by_staff):
        voices = defaultdict(list)
        for g in by_staff[staff]:
            voices[g.voice].append(g)
        for vi, v in enumerate(sorted(voices, key=lambda v: min(g.seq for g in voices[v]))):
            move(Fraction(0))
            vnum = (staff - 1) * 4 + vi + 1
            for g in sorted(voices[v], key=lambda g: (g.onset, g.seq)):
                move(g.onset)
                for el in g.notes:
                    tidy_note(el, None if g.grace else g.dur, vnum, staff if multi else None, D)
                    m.append(el)
                if not g.grace:
                    pos += g.dur
    for t, el in later:
        move(t)
        m.append(el)
    for el in tail:
        m.append(el)


def scale_part(part, D):
    """整個聲部的 divisions 改成 D、時值跟著換"""
    div = 1
    for m in part.findall("measure"):
        for att in m.findall("attributes"):
            d = att.find("divisions")
            if d is not None:
                div = int(d.text)
                d.text = str(D)
        f = Fraction(D, div)
        for el in m:
            if el.tag in ("note", "backup", "forward"):
                d = el.find("duration")
                if d is not None:
                    d.text = str(int(Fraction(int(d.text)) * f))
            elif el.tag == "direction" and el.find("offset") is not None:
                el.find("offset").text = str(int(Fraction(int(el.find("offset").text)) * f))


def move_lyrics(old, new):
    """Audiveris 的歌詞搬到 homr 同一拍的音上。回傳 (搬了幾個, 掉了幾個)"""
    lyr = defaultdict(list)
    for g in old:
        ly = [l for el in g.notes for l in el.findall("lyric")]
        if ly and not lyr[g.onset]:
            lyr[g.onset] = ly
    moved = lost = 0
    for onset, ly in lyr.items():
        target = [g for g in new if g.onset == onset and not g.grace and g.notes[0].find("pitch") is not None]
        if target:
            el = target[0].notes[0]
            for l in ly:
                el.append(copy.deepcopy(l))
            moved += 1
        else:
            lost += 1
    return moved, lost


def paint(groups_, staff):
    for g in groups_:
        if g.staff == staff:
            for el in g.notes:
                if el.find("pitch") is not None:
                    el.set("color", RED)


# ---- 合起來 ----
def set_clef(m, n, clef, multi):
    """小節開頭把譜表 n 的譜號設成 clef = (sign, line)"""
    att = m.find("attributes")
    if att is None or list(m).index(att) > len(m.findall("print")):
        att = ET.Element("attributes")
        m.insert(len(m.findall("print")), att)
    for c in att.findall("clef"):
        if int(c.get("number") or 1) == n:
            att.remove(c)
    c = ET.Element("clef", {"number": str(n)} if multi else {})
    ET.SubElement(c, "sign").text = clef[0]
    if clef[1]:
        ET.SubElement(c, "line").text = clef[1]
    order = ["divisions", "key", "time", "staves", "part-symbol", "instruments", "clef"]
    at = sum(1 for ch in att if ch.tag in order)
    att.insert(at, c)


def fix_clefs(s, k, pi, part, clefs):
    """換成 homr 的譜表，譜號也照 homr 的（Audiveris 偶爾把高音譜號看成中音譜號，homr 的音配 Audiveris 的譜號會畫錯位置）；
    後面回到 Audiveris 的小節，再把譜號換回 Audiveris 的。小節中間換譜號的，從下一小節開始換"""
    multi = s.staves[pi] > 1
    shown = {}
    for i, m in enumerate(part.findall("measure")):
        for n in range(1, s.staves[pi] + 1):
            rep = clefs.get((k, pi, i), {})
            if n in rep:
                want = rep[n] or s.clef_start.get((pi, n, i))
                for att in m.findall("attributes"):
                    for c in att.findall("clef"):
                        if int(c.get("number") or 1) == n:
                            att.remove(c)
                    if not len(att):
                        m.remove(att)
                end = want
            else:
                want = s.clef_start.get((pi, n, i))
                end = s.clef_end.get((pi, n, i))
            if want and shown.get(n) != want:
                set_clef(m, n, want, multi)
            shown[n] = end


def add_time(s):
    """Audiveris 整首都沒讀到拍號：照最常見的小節長度補一個（6 拍的看音落在哪裡，決定是 12/8 還是 6/4）"""
    if s.root.find(".//time") is not None:
        return
    L = s.usual_length()
    on_half = on_int = 0
    for gs in s.groups.values():
        for g in gs:
            t = g.onset % 3
            on_half += t == Fraction(3, 2)
            on_int += t in (1, 2)
    compound = on_half > on_int
    sig = {Fraction(6): ("12", "8") if compound else ("6", "4"), Fraction(3): ("6", "8") if compound else ("3", "4"),
           Fraction(4): ("4", "4"), Fraction(2): ("2", "4"), Fraction(3, 2): ("3", "8")}.get(L)
    if not sig:
        return
    for part in s.parts:
        m = part.find("measure")
        att = m.find("attributes")
        if att is None:
            att = ET.Element("attributes")
            m.insert(len(m.findall("print")), att)
        t = ET.Element("time")
        ET.SubElement(t, "beats").text = sig[0]
        ET.SubElement(t, "beat-type").text = sig[1]
        at = sum(1 for ch in att if ch.tag in ("divisions", "key"))
        att.insert(at, t)


ACC_ALTER = {"sharp": 1, "flat": -1, "natural": 0, "double-sharp": 2, "sharp-sharp": 2, "flat-flat": -2}


def mid_line(sign, line):
    """譜號 (sign, line) 的第三線是哪個音（音名序號：八度×7＋音名）"""
    ref = {"G": 4 * 7 + 4, "F": 3 * 7 + 3, "C": 4 * 7 + 0}[sign]
    return ref + (3 - int(line)) * 2


def no_c_clefs(root):
    """鋼琴（兩個譜表以上的聲部）不會用中音、次中音譜號：是看錯的，換成高音譜號，音跟著搬，畫出來的位置跟原譜一樣"""
    for part in root.findall("part"):
        if not any(int(st.text) > 1 for st in part.iter("staves")):
            continue
        delta = {}  # 譜表 → 音名要往上搬幾格
        fifths = 0
        for m in part.findall("measure"):
            carried = {}
            for el in m:
                if el.tag == "attributes":
                    if el.findtext("key/fifths") is not None:
                        fifths = int(el.findtext("key/fifths"))
                    for c in el.findall("clef"):
                        n = int(c.get("number") or 1)
                        if c.findtext("sign") == "C":
                            delta[n] = mid_line("G", 2) - mid_line("C", c.findtext("line") or 3)
                            c.find("sign").text = "G"
                            if c.find("line") is None:
                                ET.SubElement(c, "line")
                            c.find("line").text = "2"
                        else:
                            delta[n] = 0
                elif el.tag == "note" and el.find("pitch") is not None:
                    n = int(el.findtext("staff") or 1)
                    if not delta.get(n):
                        continue
                    p = el.find("pitch")
                    idx = int(p.findtext("octave")) * 7 + "CDEFGAB".index(p.findtext("step")) + delta[n]
                    step, octave = idx % 7, idx // 7
                    acc = el.findtext("accidental")
                    if acc in ACC_ALTER:
                        alter = ACC_ALTER[acc]
                        carried[(n, step, octave)] = alter
                    else:
                        alter = carried.get((n, step, octave), key_alters(fifths)[step])
                    p.find("step").text = "CDEFGAB"[step]
                    p.find("octave").text = str(octave)
                    al = p.find("alter")
                    if alter and al is None:
                        al = ET.Element("alter")
                        p.insert(1, al)
                    if alter:
                        al.text = str(alter)
                    elif al is not None:
                        p.remove(al)


def plain_clefs(root):
    """譜號下面（上面）的小 8 拿掉，音照譜上畫的位置算（Audiveris 常把印刷的雜點看成小 8，homr 不看小 8）。
    這樣兩個引擎的音都是「譜上畫在哪」，換來換去畫出來的位置才跟原譜一樣"""
    for part in root.findall("part"):
        oc = {}
        for m in part.findall("measure"):
            for el in m:
                if el.tag == "attributes":
                    for clef in el.findall("clef"):
                        n = int(clef.get("number") or 1)
                        co = clef.find("clef-octave-change")
                        oc[n] = int(co.text) if co is not None else 0
                        if co is not None:
                            clef.remove(co)
                elif el.tag == "note" and el.find("pitch") is not None:
                    c = oc.get(int(el.findtext("staff") or 1), 0)
                    if c:
                        o = el.find("pitch/octave")
                        o.text = str(int(o.text) - c)


def close_ottava(root):
    """Audiveris 的八度記號（8va 線）常常只有開始、沒有結束，畫出來後面整首都高八度：到那一行的行尾還沒結束就補一個結束"""
    for part in root.findall("part"):
        active = {}  # 譜表 → (開始的元素, 那一小節)
        ms = part.findall("measure")
        for i, m in enumerate(ms):
            pr = m.find("print")
            if i and pr is not None and (pr.get("new-system") == "yes" or pr.get("new-page") == "yes"):
                for n, (os_, _) in list(active.items()):
                    d = ET.SubElement(ms[i - 1], "direction")
                    ET.SubElement(ET.SubElement(d, "direction-type"), "octave-shift",
                                  {"type": "stop", "number": os_.get("number") or "1", "size": os_.get("size") or "8"})
                    if n != 1 or part.find("measure/attributes/staves") is not None:
                        ET.SubElement(d, "staff").text = str(n)
                active.clear()
            for d in m.findall("direction"):
                for os_ in d.iter("octave-shift"):
                    n = int(d.findtext("staff") or 1)
                    if os_.get("type") in ("up", "down"):
                        active[n] = (os_, i)
                    else:
                        active.pop(n, None)


def ottava(score):
    """{(聲部, 譜表, 小節)}：在八度記號（8va 線）底下的小節。Audiveris 的音是實際音高、homr 是畫的位置，這些小節不換"""
    out = set()
    for pi, part in enumerate(score.parts):
        active = {}
        for i, m in enumerate(part.findall("measure")):
            for n, on in active.items():
                if on:
                    out.add((pi, n, i))
            for d in m.findall("direction"):
                for os_ in d.iter("octave-shift"):
                    n = int(d.findtext("staff") or 1)
                    out.add((pi, n, i))
                    active[n] = os_.get("type") in ("up", "down")
    return out


# ---- 自動檢查（2026-12-09）：人工校對盟約的祝福找到的錯，做成自動改、自動標 ----
def is_rest(g):
    return all(el.find("rest") is not None for el in g.notes)


def bar_voices(gs):
    """{(譜表, 聲部): [Group]}，照拍點排；裝飾音也在裡面（時值 0）"""
    out = defaultdict(list)
    for g in gs:
        out[(g.staff, g.voice)].append(g)
    for v in out.values():
        v.sort(key=lambda g: (g.onset, g.seq))
    return out


def voice_end(v):
    real = [g for g in v if not g.grace]
    return real[-1].onset + real[-1].dur if real else None


def whole_rest(L, D):
    el = ET.Element("note")
    ET.SubElement(el, "rest", {"measure": "yes"})
    ET.SubElement(el, "duration").text = str(int(L * D))
    ET.SubElement(el, "voice").text = "1"
    return Group(Fraction(0), 1, "1", el, D, 0)


def clef_changes(m, D):
    """小節裡的換譜號：[(拍點, attributes, clef)]"""
    out = []
    pos = Fraction(0)
    for el in m:
        if el.tag in ("backup", "forward"):
            d = Fraction(int(el.findtext("duration") or 0), D)
            pos += d if el.tag == "forward" else -d
        elif el.tag == "note":
            if el.find("chord") is None and el.find("grace") is None:
                pos += Fraction(int(el.findtext("duration") or 0), D)
        elif el.tag == "attributes":
            for c in el.findall("clef"):
                out.append((pos, el, c))
    return out


def drop_clef(m, att, c):
    att.remove(c)
    if not len(att):
        m.remove(att)


def has_notes(s, pi, i):
    return any(not g.grace and not is_rest(g) for g in s.groups.get((pi, i), []))


def usual_clef(s, pi, bars):
    """這幾個小節開頭最常見的譜號"""
    c = Counter(s.clef_start.get((pi, 1, i)) for i in bars)
    c.pop(None, None)
    return c.most_common(1)[0][0] if c else None


def median_pitch(s, pi, bars):
    ps = sorted(p for i in bars for p in s.pitches(pi, 1, i).elements())
    return ps[len(ps) // 2] if ps else None


def fix_swapped(s, D, L0, k, red, stats):
    """只有一行人聲的地方，Audiveris 常把女聲寫到下面男聲那行、換成上面那行的譜號：
    上面那行這小節只有休止符、下面那行換成上面的譜號又有音，就把音搬上去，下面改成整小節休止。
    第一小節兩行譜號一樣的（下面那行一開始就是女聲，輕聲盼望）：改看兩部都在唱的小節裡各行平常用什麼譜號，
    音域也要比較像上面那行才搬"""
    for pi in range(len(s.parts) - 1):
        if s.staves[pi] != 1 or s.staves[pi + 1] != 1:
            continue
        ma, mb = s.parts[pi].findall("measure"), s.parts[pi + 1].findall("measure")
        n = min(len(ma), len(mb))
        up, low = s.clef_start.get((pi, 1, 0)), s.clef_start.get((pi + 1, 1, 0))
        by_range = False
        if not up or not low or up == low:
            if sum(1 for q in range(len(s.parts)) if s.staves[q] == 1) != 2:
                continue  # 只看兩行人聲的譜：四部合唱的男高音也用高音譜號，女高音獨唱會被搬到男高音那行（look-at-the-world）
            both = [i for i in range(n) if has_notes(s, pi, i) and has_notes(s, pi + 1, i)]
            if len(both) < 8:  # 兩部一起唱的小節太少，看不出各行平常是誰（盟約的祝福-掃描只有 2 小節，是辨識把譜表對錯行）
                continue
            up, low = usual_clef(s, pi, both), usual_clef(s, pi + 1, both)
            if not up or not low or up == low:
                continue
            mid_up, mid_low = median_pitch(s, pi, both), median_pitch(s, pi + 1, both)
            by_range = True
        cand = [i for i in range(n) if s.clef_start.get((pi + 1, 1, i)) == up and s.clef_start.get((pi, 1, i)) == up
                and all(is_rest(g) for g in s.groups[(pi, i)]) and not all(is_rest(g) for g in s.groups[(pi + 1, i)])]
        if by_range:
            # 音域整段一起看（連續的小節，中間兩行都休息的小節不打斷）：一小節一小節看，旋律低一點的小節會留在下面，一段拆成兩行
            runs, run = [], []
            for i in range(n):
                if i in cand:
                    run.append(i)
                elif has_notes(s, pi, i) or has_notes(s, pi + 1, i):
                    runs.append(run)
                    run = []
            runs.append(run)
            keep = set()
            for run in runs:
                mid = median_pitch(s, pi + 1, run) if run else None
                if mid is not None and abs(mid - mid_up) < abs(mid - mid_low):
                    keep |= set(run)
            cand = [i for i in cand if i in keep]
        moved = set()
        for i in cand:
            ga, gb = s.groups[(pi, i)], s.groups[(pi + 1, i)]
            new = []
            for g in gb:
                g2 = copy.copy(g)
                g2.notes = [copy.deepcopy(el) for el in g.notes]
                new.append(g2)
            L = s.time.get((pi + 1, i)) or L0 or max(voice_end(v) or 0 for v in bar_voices(gb).values())
            rebuild(ma[i], {1: new}, D, False)
            rebuild(mb[i], {1: [whole_rest(L, D)]}, D, False)
            for pos, att, c in clef_changes(mb[i], D):
                if (c.findtext("sign"), c.findtext("line")) == up:
                    drop_clef(mb[i], att, c)
            if (k, pi + 1, 1, i) in red:
                red.discard((k, pi + 1, 1, i))
                red.add((k, pi, 1, i))
            moved.add(i)
        if not moved:
            continue
        stats["swapped"] += len(moved)
        # 搬走那段前一小節最後換的譜號（後面沒有音了）也拿掉，再拿掉跟目前一樣、多餘的換譜號
        for i in sorted(moved):
            if i - 1 >= 0 and i - 1 not in moved:
                pitched = [g.onset + g.dur for g in s.groups[(pi + 1, i - 1)] if not g.grace and not is_rest(g)]
                last = max(pitched) if pitched else Fraction(0)
                for pos, att, c in clef_changes(mb[i - 1], D):
                    if pos > 0 and pos >= last and (c.findtext("sign"), c.findtext("line")) == up:
                        drop_clef(mb[i - 1], att, c)
        # 下面那行在第一次自己唱之前都沒有音了：開頭就用它平常的譜號
        own = [i for i in range(len(mb)) if i not in moved and has_notes(s, pi + 1, i)]
        if by_range and own and not any(has_notes(s, pi + 1, i) for i in range(own[0]) if i not in moved):
            set_clef(mb[0], 1, low, False)
        now = None
        for m in mb:
            for pos, att, c in clef_changes(m, D):
                cl = (c.findtext("sign"), c.findtext("line"))
                if cl == now:
                    drop_clef(m, att, c)
                now = cl


def is_triplet(el):
    return el.findtext("time-modification/actual-notes") == "3" and el.findtext("time-modification/normal-notes") == "2"


def untriplet(g):
    for el in g.notes:
        for tm in el.findall("time-modification"):
            el.remove(tm)
        for nt in el.findall("notations"):
            for tp in nt.findall("tuplet"):
                nt.remove(tp)


def fix_triplets(s, D, L0, stats):
    """誤認的三連音（Audiveris 常把 12/8 拍裡三個八分音符看成三連音）：這個聲部本來排不滿一小節，
    三連音改回一般音符、從頭一個接一個排，剛好一小節，才改"""
    for pi, part in enumerate(s.parts):
        for i, m in enumerate(part.findall("measure")):
            L = s.time.get((pi, i)) or L0
            if not L:
                continue
            gs = s.groups[(pi, i)]
            changed = False
            for v in bar_voices(gs).values():
                tri = [g for g in v if not g.grace and any(is_triplet(el) for el in g.notes)]
                real = [g for g in v if not g.grace]
                if not tri:
                    continue
                if all(a.onset + a.dur == b.onset for a, b in zip(real, real[1:])) and voice_end(v) == L:
                    continue
                new = [g.dur * Fraction(3, 2) if g in tri else g.dur for g in v]
                if any((d * D).denominator != 1 for d in new) or real[0].onset + sum(new) != L:
                    continue
                t = real[0].onset
                for g, d in zip(v, new):
                    g.onset, g.dur = t, d
                    t += d
                for g in tri:
                    untriplet(g)
                changed = True
                stats["triplets"] += 1
            if changed:
                by_staff = defaultdict(list)
                for g in gs:
                    by_staff[g.staff].append(g)
                rebuild(m, by_staff, D, s.staves[pi] > 1)


def rest_only(v):
    return all(is_rest(g) or g.grace for g in v)


def bar_ends(s, i):
    """這一小節每個有音的聲部在哪裡結束：{(聲部, 譜表, 聲部號): 拍點}"""
    ends = {}
    for pi in range(len(s.parts)):
        for (st, vo), v in bar_voices(s.groups.get((pi, i), [])).items():
            if not rest_only(v):
                ends[(pi, st, vo)] = voice_end(v)
    return ends


def pickup_like(ends, L):
    """每個有音的聲部都一樣長、又不是一小節（弱起小節、Audiveris 漏看換拍號）"""
    return len(set(ends.values())) == 1 and next(iter(ends.values())) != L


def fix_stray_rests(s, D, L0, stats):
    """只有休止符、加起來又不是一小節的聲部（Audiveris 多讀、或讀錯長度的休止符）：
    同一行有一個聲部從頭到尾排滿，就拿掉；這一行只剩休止符，就改成一個整小節休止"""
    for i in range(max(len(p.findall("measure")) for p in s.parts)):
        ends = bar_ends(s, i)
        for pi, part in enumerate(s.parts):
            ms = part.findall("measure")
            L = s.time.get((pi, i)) or L0
            if i >= len(ms) or not L or pickup_like(ends, L):
                continue
            gs = s.groups[(pi, i)]
            vs = bar_voices(gs)
            full = {st for (st, vo), v in vs.items() if not rest_only(v) and v[0].onset == 0 and voice_end(v) == L and
                    all(a.onset + a.dur == b.onset for a, b in zip(v, v[1:]) if not a.grace and not b.grace)}
            notes = {st for (st, vo), v in vs.items() if not rest_only(v)}
            by_staff = defaultdict(list)
            changed = False
            for (st, vo), v in vs.items():
                bad = rest_only(v) and voice_end(v) is not None and (voice_end(v) != L or v[0].onset != 0)
                if not bad or (st in notes and st not in full):  # 這一行的音也不完整：休止符可能是在補空，留著
                    by_staff[st] += v
                    continue
                changed = True
                stats["rests"] += 1
            if not changed:
                continue
            for st in sorted({st for st, _ in vs}):
                if not by_staff[st]:
                    g = whole_rest(L, D)
                    g.staff = st
                    by_staff[st] = [g]
            rebuild(ms[i], by_staff, D, s.staves[pi] > 1)


def odd_bars(s, L0, k):
    """拍數不對的譜表，標出 {(第幾首, 聲部, 譜表, 小節)}：有聲部超過一小節、整行最長的聲部不到一小節、
    或沒有一個聲部從頭排到尾。只有一段的聲部（中間分兩部的幾個音）常常是對的，不標；弱起小節不標"""
    out = set()
    for i in range(max(len(p.findall("measure")) for p in s.parts)):
        ends = bar_ends(s, i)
        for pi in range(len(s.parts)):
            L = s.time.get((pi, i)) or L0
            if not L or pickup_like(ends, L):
                continue
            staves = defaultdict(list)
            for (st, vo), v in bar_voices(s.groups.get((pi, i), [])).items():
                if not rest_only(v) and voice_end(v) is not None:
                    staves[st].append(v)
            for st, vs in staves.items():
                es = [voice_end(v) for v in vs]
                full = any(v[0].onset == 0 and voice_end(v) == L for v in vs)
                if max(es) != L or not full:
                    out.add((k, pi, st, i))
    return out


def time_el(L):
    t = ET.Element("time")
    ET.SubElement(t, "beats").text = str(int(L))
    ET.SubElement(t, "beat-type").text = "4"
    return t


def put_time(m, t):
    """這小節的拍號換成 t（沒有就加）"""
    att = m.find("attributes")
    if att is None:
        att = ET.Element("attributes")
        m.insert(len(m.findall("print")), att)
    old = att.find("time")
    if old is not None:
        att.remove(old)
    at = sum(1 for ch in att if ch.tag in ("divisions", "key"))
    att.insert(at, copy.deepcopy(t))


def fix_time_changes(s, L0, stats):
    """兩個以上有音的聲部都一樣長、又比拍號說的長（Audiveris 漏看換拍號），或這小節自己的拍號跟內容對不上：
    照內容改成 ?/4，後面照新的走；下一小節回到原本的長度才換回去。
    第一、最後一小節（弱起）、比拍號短的（可能是反覆的半小節）、只有一個聲部有音的（多半是時值讀錯）不動"""
    n = max(len(p.findall("measure")) for p in s.parts)
    for pi, part in enumerate(s.parts):
        ms = part.findall("measure")
        cur_el, cur = None, L0
        undo = None  # 上一小節改了拍號：原本的拍號
        for i, m in enumerate(ms):
            att = m.find("attributes")
            own = att is not None and att.find("time") is not None
            if own:
                cur_el, cur = att.find("time"), s.time.get((pi, i)) or cur
            ends = bar_ends(s, i)
            mine = [e for (p_, st, vo), e in ends.items() if p_ == pi and e is not None]
            if undo is not None:
                old_el, old = undo
                undo = None
                if not own and mine and max(mine) == old != cur:
                    put_time(m, old_el)
                    cur_el, cur = old_el, old
                    continue
            if i == 0 or i >= n - 1 or len(ends) < 2:
                continue
            vals = set(ends.values())
            if len(vals) != 1 or None in vals:
                continue
            X = next(iter(vals))
            if X.denominator != 1 or not 2 <= X <= 7 or X == cur or not (X > cur or own):
                continue
            undo = (cur_el, cur) if cur_el is not None else None
            put_time(m, time_el(X))
            cur_el, cur = m.find("attributes").find("time"), X
            stats["times"] += 1


def repeat_marks(part):
    """這個聲部的反覆記號：(開始反覆的小節, 結束反覆的小節, {結尾號: [(第一小節, 最後小節, 結束方式)]})，小節用序號"""
    fwd, back, endings, open_ = set(), set(), defaultdict(list), {}
    for i, m in enumerate(part.findall("measure")):
        for bl in m.findall("barline"):
            r = bl.find("repeat")
            if r is not None:
                (fwd if r.get("direction") == "forward" else back).add(i)
            e = bl.find("ending")
            if e is None or not e.get("number"):
                continue
            num, typ = e.get("number"), e.get("type")
            if typ == "start":
                open_[num] = i
            elif typ in ("stop", "discontinue"):
                endings[num].append((open_.pop(num, i), i, typ))
    for num, i in open_.items():
        endings[num].append((i, i, "discontinue"))
    return fwd, back, endings


def merge_endings(spans):
    """同一個結尾號、各聲部讀到的範圍：重疊或接在一起的併成一段，有一個聲部是 stop（後面接反覆）就算 stop"""
    out = []
    for a, b, typ in sorted(spans):
        if out and a <= out[-1][1] + 1:
            a0, b0, t0 = out[-1]
            out[-1] = (a0, max(b0, b), "stop" if "stop" in (t0, typ) else typ)
        else:
            out.append((a, b, typ))
    return out


def sync_repeats(root):
    """反覆記號、第一第二結尾常常只有幾個聲部讀到（Audiveris 一個譜表一個譜表認），範圍也不一樣；
    Verovio 只看第一個聲部，整個不畫。MuseScore 是整行共用一條小節線，這裡照樣：各聲部讀到的合起來，
    補到每個聲部。原本就一致的聲部不動。回傳改了幾個聲部"""
    parts = root.findall("part")
    marks = [repeat_marks(p) for p in parts]
    fwd = set().union(*(f for f, _, _ in marks))
    back = set().union(*(b for _, b, _ in marks))
    spans = defaultdict(list)
    for _, _, ends in marks:
        for num, sp in ends.items():
            spans[num] += sp
    # 結尾括號只補跟反覆記號搭得上的：第 1 結尾最後一小節要反覆回去、第 2 以後的前一小節要反覆回去。
    # 搭不上的（漸強線、8va 線常被看成結尾括號，祢曾說）不抄到別的聲部，原本在哪個聲部就留在哪裡
    good = {}
    for num, sp in spans.items():
        ok = [(a, b, typ) for a, b, typ in merge_endings(sp) if (b in back if num == "1" else a - 1 in back)]
        if ok:
            good[num] = ok
    changed = 0
    for part, (f, b, e) in zip(parts, marks):
        ends = {num: list(sp) for num, sp in good.items()}
        for num, sp in e.items():
            for a, b2, typ in sp:
                if not any(a0 <= a and b2 <= b0 for a0, b0, _ in good.get(num, [])):
                    ends.setdefault(num, []).append((a, b2, typ))
        if (f, b, {num: sorted(sp) for num, sp in e.items()}) == (fwd, back, {num: sorted(sp) for num, sp in ends.items()}):
            continue
        changed += 1
        ms = part.findall("measure")
        for m in ms:
            for bl in m.findall("barline"):
                if bl.find("repeat") is not None or bl.find("ending") is not None:
                    m.remove(bl)
        left, right = defaultdict(list), defaultdict(list)
        for i in fwd:
            left[i].append(("repeat", "forward"))
        for i in back:
            right[i].append(("repeat", "backward"))
        for num, sp in ends.items():
            for a, b2, typ in sp:
                left[a].append(("ending", num, "start"))
                right[b2].append(("ending", num, typ))
        for i in sorted(set(left) | set(right)):
            if i >= len(ms):
                continue
            m = ms[i]
            for loc, items in (("left", left.get(i)), ("right", right.get(i))):
                if not items:
                    continue
                bl = ET.Element("barline", {"location": loc})
                rep = [x for x in items if x[0] == "repeat"]
                if rep:
                    ET.SubElement(bl, "bar-style").text = "heavy-light" if loc == "left" else "light-heavy"
                for x in items:
                    if x[0] == "ending":
                        e_ = ET.SubElement(bl, "ending", {"number": x[1], "type": x[2]})
                        if x[2] == "start":
                            e_.text = x[1] + "."
                for x in rep:
                    ET.SubElement(bl, "repeat", {"direction": x[1]})
                if loc == "left":
                    at = 0
                    while at < len(m) and m[at].tag in ("print", "attributes"):
                        at += 1
                    m.insert(at, bl)
                else:
                    m.append(bl)
    return changed


def auto_check(root, D, k, red, stats):
    """合好之後：女聲搬回女聲那行、三連音改回來、多的休止符拿掉、漏看的換拍號補上、反覆記號補到每個聲部，
    再標出拍數還是不對的小節"""
    s = Score(root)
    L0 = s.usual_length()
    fix_swapped(s, D, L0, k, red, stats)
    fix_triplets(Score(root), D, L0, stats)
    fix_stray_rests(Score(root), D, L0, stats)
    fix_time_changes(Score(root), L0, stats)
    stats["repeats"] += sync_repeats(root)
    return odd_bars(Score(root), L0, k)


def drop_same_keys(root):
    """調號整理（音高照舊，畫出來的臨時記號由排版補）：
    跟前面一樣的調號拿掉（原譜換行、換頁時重印的調號，Audiveris 當成換調，畫出來會在行中間多一個調號）；
    換調不到兩小節又換回原本的調，是把臨時記號看成調號，兩個都拿掉（開頭沒寫調號當 C 大調）"""
    for part in root.findall("part"):
        changes = [(-1, [], ("0", "major"))]  # [(小節序號, [(attributes, key)], 調)]
        cur = ("0", "major")
        for i, m in enumerate(part.findall("measure")):
            here = []
            for att in m.findall("attributes"):
                for k in att.findall("key"):
                    here.append((att, k))
            if not here:
                continue
            sigs = {(k.findtext("fifths"), k.findtext("mode") or "major") for _, k in here}
            if len(sigs) != 1:
                cur = None
                continue
            sig = sigs.pop()
            if sig == cur and i > 0:
                for att, k in here:
                    att.remove(k)
                continue
            changes.append((i, here, sig))
            cur = sig
        for j in range(1, len(changes) - 1):
            (i0, _, s0), (i1, h1, s1), (i2, h2, s2) = changes[j - 1], changes[j], changes[j + 1]
            if s2 == s0 and i2 - i1 <= 2 and all(k in list(att) for att, k in h1 + h2):
                for att, k in h1 + h2:
                    att.remove(k)


def combine(a_roots, h_roots, sets=None):
    """回傳 (合好的 Audiveris roots, 紅色小節 {(第幾首, 聲部, 譜表, 小節)}, 統計)。
    紅色＝兩個引擎讀的音不一樣、或拍數加起來不是一小節；sets 給 dict 的話，分開放進 pitch、odd"""
    for r in a_roots:
        plain_clefs(r)
        no_c_clefs(r)
        close_ottava(r)
        drop_same_keys(r)
    A = [Score(r) for r in a_roots]
    H = [Score(r) for r in h_roots]
    ott = [ottava(s) for s in A]
    a_pages = [(k, pg) for k, s in enumerate(A) for pg in s.pages()]
    h_pages = [(k, pg) for k, s in enumerate(H) for pg in s.pages()]
    pa = [A[k].page_pitches(pg) for k, pg in a_pages]
    ph = [H[k].page_pitches(pg) for k, pg in h_pages]
    page_map = align(len(a_pages), len(h_pages), [[overlap8(x, y) for y in ph] for x in pa])
    divs = [d for s in A + H for d in s.div.values()]
    D = 1
    for d in divs:
        D = D * d // math.gcd(D, d)
    stats = Counter(pages=len(a_pages), systems=sum(len(s.systems) for s in A))
    red = set()
    odd = set()
    replace = defaultdict(dict)  # (第幾首, 聲部, 小節) → {譜表: [Group]}
    clefs = defaultdict(dict)  # (第幾首, 聲部, 小節) → {譜表: homr 在這小節開頭的譜號}
    for ia, ih in page_map:
        (ka, pga), (kh, pgh) = a_pages[ia], h_pages[ih]
        a, h = A[ka], H[kh]
        shape = same_shape(a, pga, h, pgh)
        if shape is None:
            mark_loose(a, a.page_systems(pga), h, h.page_systems(pgh), ka, red)
            stats["split_pages"] += 1
            continue
        for x, y, pairs in shape:
            if pairs is None:
                mark_loose(a, [x], h, [y], ka, red)
                stats["kept_systems"] += 1
                continue
            # 節奏把關：這一行 homr「每個譜表一樣長」的小節比 Audiveris 少，就留 Audiveris
            # （試過照 Audiveris 的拍號比，但 Audiveris 常漏看換拍號，反而把 homr 對的行換掉）
            a_c = h_c = 0
            for k in range(len(x["measures"][pairs[0][0][0]])):
                la = {a.length(ap, an, x["measures"][ap][k]) for (ap, an), _ in pairs} - {None}
                lh = {h.length(hp, hn, y["measures"][hp][k]) for _, (hp, hn) in pairs} - {None}
                a_c += len(la) <= 1
                h_c += len(lh) <= 1
            if h_c < a_c:
                mark_loose(a, [x], h, [y], ka, red)
                stats["rhythm_kept"] += 1
                continue
            stats["homr_systems"] += 1
            for (ap, an), (hp, hn) in pairs:
                for ia_, ih_ in zip(x["measures"][ap], y["measures"][hp]):
                    pa_, ph_ = a.pitches(ap, an, ia_), h.pitches(hp, hn, ih_)
                    if pa_ != ph_:
                        red.add((ka, ap, an, ia_))
                    if (ap, an, ia_) in ott[ka]:
                        continue
                    new = [copy.copy(g) for g in h.groups[(hp, ih_)] if g.staff == hn]
                    for g in new:
                        g.notes = [copy.deepcopy(el) for el in g.notes]
                        g.staff = an
                    old = [g for g in a.groups[(ap, ia_)] if g.staff == an]
                    mv, lo = move_lyrics(old, new)
                    stats["lyrics_moved"] += mv
                    stats["lyrics_lost"] += lo
                    replace[(ka, ap, ia_)][an] = new
                    clefs[(ka, ap, ia_)][an] = h.clef_start.get((hp, hn, ih_))
    for k, s in enumerate(A):
        for pi, part in enumerate(s.parts):
            scale_part(part, D)
            for i, m in enumerate(part.findall("measure")):
                rep = replace.get((k, pi, i))
                if not rep:
                    continue
                by_staff = defaultdict(list)
                for g in s.groups[(pi, i)]:
                    if g.staff not in rep:
                        by_staff[g.staff].append(g)
                for st, gs in rep.items():
                    by_staff[st] = gs
                rebuild(m, by_staff, D, s.staves[pi] > 1)
            fix_clefs(s, k, pi, part, clefs)
        add_time(s)
        odd |= auto_check(s.root, D, k, red, stats)
        for k2, pi, st, i in red | odd:
            if k2 == k:
                part = s.parts[pi]
                m = part.findall("measure")[i]
                paint(groups(m, D), st)
    stats["odd"] = len(odd)
    if sets is not None:
        sets["pitch"], sets["odd"] = red, odd
    return a_roots, red | odd, stats


def mark_loose(a, sa, h, sh, ka, red):
    """結構不一樣的行（Audiveris 的音留著）：譜表、小節照音高相似度配對，配到了又不一樣的小節標紅"""
    def staff_rows(s, systems):
        rows = []
        for sysd in systems:
            for pi, n in sorted(sysd["staves"]):
                ms = sysd["measures"][pi]
                rows.append((pi, n, ms, [p for i in ms for p in s.pitches(pi, n, i).elements()]))
        return rows

    ra, rh = staff_rows(a, sa), staff_rows(h, sh)
    pairs = align(len(ra), len(rh), [[overlap8(x[3], y[3]) for y in rh] for x in ra])
    for i, j in pairs:
        ap, an, ams, _ = ra[i]
        hp, hn, hms, _ = rh[j]
        ca = [a.pitches(ap, an, m) for m in ams]
        ch = [h.pitches(hp, hn, m) for m in hms]
        mp = align(len(ca), len(ch), [[overlap(list(x.elements()), list(y.elements())) for y in ch] for x in ca])
        for x, y in mp:
            if ca[x] != ch[y]:
                red.add((ka, ap, an, ams[x]))




# ---- 辨識：PDF → Audiveris、homr 的 MusicXML → 合好的原調 MusicXML ----
HOMR_PLACES = [os.path.join(HERE, ".venv-homr", "Scripts", "python.exe")]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # 排程用 pythonw 跑時沒有主控台，不加會跳出黑色視窗


def find_homr(given=None):
    """homr 那套 Python 的位置：指定的、環境變數 HOMR_PYTHON、這個資料夾的 .venv-homr；都沒有回傳 None"""
    for path in [given, os.environ.get("HOMR_PYTHON")] + HOMR_PLACES:
        if path and os.path.isfile(path):
            return os.path.abspath(path)  # 相對路徑 Windows 開不起來
    return None


def mvt_order(path):
    m = re.search(r"\.mvt(\d+)\.mxl$", path)
    return int(m.group(1)) if m else 0


def audiveris_run(exe, src, timeout):
    """Audiveris 認 src，結果存在同一個資料夾；回傳匯出的 .mxl（認成好幾首就好幾個，照順序），認不出來是空的"""
    folder = os.path.dirname(src)
    subprocess.run([exe, "-batch", "-transcribe", "-export", "-output", folder, "--", src],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=timeout,
                   creationflags=NO_WINDOW)
    return sorted(glob.glob(os.path.join(folder, "*.mxl")), key=mvt_order)


def split_pages(src):
    """src 拆成一頁一個 PDF，每頁放自己的資料夾（Audiveris 的結果照檔名存，放在一起會互相蓋掉）；回傳每頁的路徑"""
    out = []
    with fitz.open(src) as doc:
        for i in range(doc.page_count):
            path = os.path.join(os.path.dirname(src), f"page{i + 1}", "score.pdf")
            os.makedirs(os.path.dirname(path))
            with fitz.open() as one:
                one.insert_pdf(doc, from_page=i, to_page=i)
                one.save(path)
            out.append(path)
    return out


def whole_run(exe, pdf, folder, timeout):
    """Audiveris 認整份，回傳匯出的 MusicXML（有一頁認不出來就整份不匯出，是空的）。
    檔名先換成英文，Java 讀中文路徑會出問題"""
    src = os.path.join(folder, "score.pdf")
    os.makedirs(folder)
    fit_a4(pdf, src)
    return [read_mxl(p) for p in audiveris_run(exe, src, timeout)]


def run_shapes(folder):
    """whole_run 用過的資料夾裡，每一頁認成什麼樣子（page_shapes）；沒有匯出時 .omr 多半還在"""
    omr = os.path.join(folder, "score.omr")
    if not os.path.exists(omr):
        return {}
    with open(omr, "rb") as f:
        return page_shapes(f.read())


def flat_score_better(old, new, old_shapes, new_shapes):
    """拉平後整份有沒有比較好。old、new 是匯出的 MusicXML：先看有沒有匯出、認成幾首（歪的時候會拆成好幾首），
    一樣就一頁一頁比（flat_change），變好的頁要比變差的多，
    一樣多就要整份有把握的符頭多一成以上，不然用原本的"""
    if bool(old) != bool(new):
        return bool(new)
    if len(old) != len(new):
        return len(new) < len(old)
    pages = set(old_shapes) | set(new_shapes)
    change = sum(flat_change(old_shapes.get(i), new_shapes.get(i)) for i in pages)
    if change:
        return change > 0
    return sum(s[2] for s in new_shapes.values()) > sum(s[2] for s in old_shapes.values()) * FLAT_MORE


def flat_run(exe, pdf, first, folder, timeout, log):
    """照片拍歪的頁把五線拉平（存成 folder 裡的 flat.pdf），整份再認一次。first 是原本認的結果（folder 裡的 first）。
    回傳 (要不要改用拉平的, 拉平後匯出的 MusicXML)：整份都匯不出來、但拉平後分行比較好時，後面一頁一頁認要用拉平的"""
    tilted = straighten.tilted_pages(pdf)
    if not tilted:
        return False, []
    log(FLAT_LOG)
    flat = os.path.join(folder, "flat.pdf")
    straighten.flatten(pdf, flat, tilted)
    try:
        again = whole_run(exe, flat, os.path.join(folder, "again"), timeout)
    except subprocess.TimeoutExpired:
        log("拉平後辨識太久，用原本的結果")
        return False, []
    if not flat_score_better(first, again, run_shapes(os.path.join(folder, "first")),
                             run_shapes(os.path.join(folder, "again"))):
        log("拉平後沒有比較好，用原本的結果")
        return False, []
    log(f"第 {straighten.page_list(tilted)} 頁的照片有點歪，用拉平後的結果")
    return True, again


def audiveris_mxl(exe, pdf, timeout=None, log=print, skipped=None, flat_pdf=None):
    """Audiveris 認 pdf，回傳 MusicXML（認成好幾首就好幾個，照順序）。
    flat_pdf：照片拍歪的頁把五線拉平再認一次，比較好才用（flat_score_better）；有用的話，拉平過的整份譜存在這個路徑。
    有一頁認不出來，Audiveris 整份都不匯出：這時改成一頁一頁認，認得出來的頁一頁一首，
    認不出來的頁跳過、頁碼（從 1 算）加進 skipped"""
    tmp = tempfile.mkdtemp()
    try:
        use = pdf
        best = whole_run(exe, pdf, os.path.join(tmp, "first"), timeout)
        if flat_pdf:
            try:
                better, again = flat_run(exe, pdf, best, tmp, timeout, log)
            except Exception as e:  # 拉平只是退路，出什麼錯都不能害原本讀得出來的譜失敗
                log(f"拉平的時候出錯，用原本的結果：{e!r}")
                better = False
            if better:
                use = os.path.join(tmp, "flat.pdf")
                shutil.copyfile(use, flat_pdf)
                best = again
        if best:
            return best
        src = os.path.join(tmp, "score.pdf")
        fit_a4(use, src)
        pages = split_pages(src)
        if len(pages) < 2:
            return []
        log("整份認不出來，改成一頁一頁認")
        out = []
        bad = []
        for i, one in enumerate(pages):
            made = audiveris_run(exe, one, timeout)
            if not made:
                bad.append(i + 1)
            out += [read_mxl(p) for p in made]
        if not out:
            return []
        if bad:
            log("認不出來的頁：第 " + "、".join(str(n) for n in bad) + " 頁")
            if skipped is not None:
                skipped += bad
        return out
    finally:
        remove_temp(tmp)


def homr_mxl(python, pdf, timeout=None, log=print):
    """homr 一頁一頁認（homr_pages.py），回傳每頁的 MusicXML（認不出來的頁跳過）；沒裝或失敗回傳空的"""
    if not python:
        return []
    tmp = tempfile.mkdtemp(prefix="homr-")
    try:
        src = os.path.join(tmp, "in.pdf")
        shutil.copyfile(pdf, src)
        script = os.path.join(HERE, "homr_pages.py")
        try:
            subprocess.run([python, "-X", "utf8", script, src, tmp], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=False, timeout=timeout, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            log("homr 認太久，只用 Audiveris 的結果")
            return []
        pages = sorted(glob.glob(os.path.join(tmp, "page*.musicxml")), key=lambda p: int(re.sub(r"\D", "", os.path.basename(p))))
        return [read_mxl(p) for p in pages]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def recognize(pdf, audiveris, homr_python=None, log=print, timeout=None, skipped=None):
    """PDF → 合好的原調 MusicXML（一首一個，沒把握的小節音是紅色）；Audiveris 認不出來回傳空的。
    skipped（list）：認不出來、跳過的頁碼（從 1 算）加進去"""
    log("Audiveris 辨識中…")
    tmp = tempfile.mkdtemp()
    try:
        flat = os.path.join(tmp, "flat.pdf")
        a = audiveris_mxl(audiveris, pdf, timeout, log, skipped, flat)
        if not a:
            log("Audiveris 認不出樂譜")
            return []
        h = homr_mxl(homr_python, flat if os.path.exists(flat) else pdf, timeout, log)
    finally:
        remove_temp(tmp)
    log(f"Audiveris 認成 {len(a)} 首；homr 認到 {len(h)} 頁" if homr_python else
        f"Audiveris 認成 {len(a)} 首；沒有 homr，只用 Audiveris")
    roots, red, stats = combine([ET.fromstring(x) for x in a], [ET.fromstring(x) for x in h])
    log(f"{stats['systems']} 行裡 {stats['homr_systems']} 行用 homr 的音；沒把握的小節 {len(red)} 個")
    return [to_text(r) for r in roots]


def main():
    import argparse
    ap = argparse.ArgumentParser(description="PDF → 兩個辨識程式合用的原調 MusicXML")
    ap.add_argument("pdf")
    ap.add_argument("-o", "--out", required=True, help="存原調 MusicXML 的資料夾")
    ap.add_argument("--audiveris")
    ap.add_argument("--homr", help="homr 那套 Python 的位置（預設找 .venv-homr）")
    a = ap.parse_args()
    from scan2jianpu import find_audiveris
    exe = find_audiveris(a.audiveris)
    if not exe:
        print("找不到 Audiveris")
        return 1
    skipped = []
    xmls = recognize(a.pdf, exe, find_homr(a.homr), skipped=skipped)
    if skipped:
        print("認不出來、跳過的頁：", skipped)
    os.makedirs(a.out, exist_ok=True)
    base = os.path.splitext(os.path.basename(a.pdf))[0]
    for k, x in enumerate(xmls):
        name = base + (f".{k + 1}" if len(xmls) > 1 else "") + "-原調.musicxml"
        with open(os.path.join(a.out, name), "w", encoding="utf-8") as f:
            f.write(x)
    print(len(xmls), "個檔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
