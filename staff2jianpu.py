"""在五線譜 PDF 的人聲譜表上下方標註簡譜數字。

只適用於「向量 PDF」：打譜軟體直接輸出的 PDF（音符是字型符號，有精確座標）。
支援的音樂字型：
- Finale 舊版 Maestro 字型
- Sibelius 的 Opus 字型，和沒有偏一碼的 Maestro（Sonata 相容的原碼）
- SMuFL 標準字型：MuseScore 3 以後（MScore、Leland）、Dorico（Bravura）、新版 Finale（Finale Maestro）
- MuseScore 2 的 MScore 舊字型（整份用上面幾種都認不出符頭時才用）
掃描檔（圖片）沒有這些資訊，不支援。

用法：
    python staff2jianpu.py 輸入.pdf [-o 輸出.pdf] [--size 8] [--no-dots] [--vocal 1,2]
                           [--keep-key-change] [--chart solfege-chart.png] [--debug]

規則：
- 人聲譜表：譜表大小不一時取小的那組（Finale 合唱譜慣例）；一樣大時取下方有中文歌詞的譜表
  （判斷錯可以用 --vocal 指定每一行的第幾個譜表，例如 --vocal 1,2）
  大小不同但同一行裡沒有大小不同的譜表（總譜接分譜），或找不到中文歌詞時，改看譜表左邊的名稱（S.、Alto…），
  再不行看英文歌詞；有歌詞的譜表跟它同一個括弧裡的譜表也算人聲
- 頁首兩行的小節號往回跳 = 下一首（總譜後面接分譜）：換曲的地方不算轉調、連結線不接過去
- 同一行譜上有兩個聲部時：上聲部（女高／男高）數字寫在譜表上方，下聲部（女低／男低）寫在下方
- 只有一條旋律（齊唱）時只寫在上方
- 被連結線連起來的第二個音不寫數字（包括跨行的連結線）
- 「1」= 調號的大調主音；八度由每個聲部（女高、女低、男高、男低）各自決定，挑需要加點最少的那個八度
- 轉調：新調的第一個小節和它前一個小節都不標，留給人手寫（--keep-key-change 可以照標）
"""
import argparse
import sys
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field

try:
    import pymupdf as fitz  # PyMuPDF 1.24 以後的名稱
except ImportError:
    import fitz
import numpy as np


# ---- 音樂字型對照 ----
@dataclass(frozen=True)
class GlyphSet:
    name: str
    noteheads: dict
    accidentals: dict
    clefs: dict
    rests: dict  # 字元 → 休止符中心相對於字元基準線的位移（線距倍數，往下為正）


# Finale 舊版 Maestro：PDF 抽出的字元對應偏了一碼，所以長這樣
MAESTRO = GlyphSet(
    "Finale Maestro",
    noteheads={"œ": "filled", "˙": "half", "ϖ": "whole"},
    accidentals={"α": -1, "∀": 1, "µ": 0, "μ": 0},
    clefs={"%": "treble", ">": "bass", "Υ": "treble8"},  # Υ = 高音譜號下八度（推測，尚未遇到）
    rests={"‰": 0, "Œ": 0, "Ó": 0, "≈": 0, "”": 0, "∑": 0},
)
# SMuFL 國際標準（私用區碼位）
SMUFL = GlyphSet(
    "SMuFL",
    noteheads={"": "filled", "": "half", "": "whole", "": "whole"},
    accidentals={"": -1, "": 0, "": 1, "": 2, "": -2},
    clefs={"": "treble", "": "treble8", "": "bass",
           "": "treble", "": "bass"},  # 後兩個是譜中換譜號用的小譜號
    rests={"": 1, "": 0, "": 0, "": 0, "": 0, "": 0},
)


# MuseScore 2 的 MScore 字型：也在私用區，但碼位不是 SMuFL（MuseScore 3 起才改成 SMuFL）
MSCORE2 = GlyphSet(
    "MuseScore 2 舊字型",
    noteheads={"": "filled", "": "half", "": "whole"},
    accidentals={"": -1, "": 0, "": 1, "": 2},
    clefs={"": "treble", "": "treble8", "": "bass"},
    rests={"": 1, "": 0, "": 0, "": 0, "": 0, "": 0},
)
MSCORE2_CHARS = set(MSCORE2.noteheads) | set(MSCORE2.clefs) | set(MSCORE2.rests) | set(MSCORE2.accidentals)
# Sonata 相容字型照原本的字元碼抽出：Sibelius 的 Opus，和沒有偏一碼的 Finale Maestro（例如 MaestroWide）
SONATA = GlyphSet(
    "Sonata 相容（Opus、Maestro）",
    noteheads={"œ": "filled", "˙": "half", "w": "whole"},
    accidentals={"b": -1, "n": 0, "#": 1},
    clefs={"&": "treble", "?": "bass", "V": "treble8"},  # V = 高音譜號下八度（推測，尚未遇到）
    rests=dict(MAESTRO.rests),
)
SONATA_FONTS = ("Opus", "OpusStd")  # Sibelius 的音樂字型（OpusText、OpusSpecial 不是音符）


def glyph_set(font, text, mode=frozenset()):
    """mode 是整份譜的讀法（見 reading_mode）：原本讀得到的譜都是空的，走的路跟以前一樣。"""
    if "Text" in font:  # MScoreText、BravuraText：表情記號、速度記號用的文字字型
        return None
    if "mscore2" in mode and "MScore" in font and any(c in MSCORE2_CHARS for c in text):
        return MSCORE2
    if any(0xE000 <= ord(c) <= 0xF8FF for c in text):
        return SMUFL
    if "Maestro" in font:
        if "maestro_plain" in mode:
            return SONATA
        return MAESTRO
    if font.split("+")[-1] in SONATA_FONTS:
        return SONATA
    return None


def reading_mode(pages):
    """整份譜要不要換讀法。只在原本的讀法讀不到東西時才換，原本讀得到的譜回傳空集合。
    - mscore2：整份都認不出符頭 → 試 MuseScore 2 的舊字型
    - maestro_plain：Maestro 字型裡只有原碼的譜號（& ?），沒有偏一碼的譜號（% >）和臨時記號（α ∀ µ）"""
    mode = set()
    if not any(has_noteheads(p["raw"]) for p in pages):
        mode.add("mscore2")
    plain = shifted = False
    for p in pages:
        for b in p["raw"]["blocks"]:
            for l in b.get("lines", []):
                for s in l["spans"]:
                    if "Maestro" in s["font"] and "Text" not in s["font"]:
                        cs = {ch["c"] for ch in s["chars"]}
                        plain = plain or bool(cs & {"&", "?"})
                        shifted = shifted or bool(cs & {"%", ">", "α", "∀", "µ", "μ"})
    if plain and not shifted:
        mode.add("maestro_plain")
    return frozenset(mode)


def notehead_ratio(pages, mode):
    """符頭字型大小是線距的幾倍。一般是 4 倍；整份都沒有 4 倍左右的符頭時（例如 iPad 版 MuseScore 的 3.8 倍），
    改用這份譜自己的大小。"""
    ratios = []
    for p in pages:
        if not p["staves"]:
            continue
        for b in p["raw"]["blocks"]:
            for l in b.get("lines", []):
                for s in l["spans"]:
                    text = "".join(ch["c"] for ch in s["chars"])
                    gs = glyph_set(s["font"], text, mode)
                    if not gs:
                        continue
                    for ch in s["chars"]:
                        if ch["c"] not in gs.noteheads:
                            continue
                        oy = ch["origin"][1]
                        st = min(p["staves"], key=lambda S: abs(S.mid - oy))
                        if abs(s["size"] - 4 * st.sp) <= 0.6:
                            return 4.0
                        if st.top - 6 * st.sp < oy < st.bottom + 6 * st.sp:
                            ratios.append(s["size"] / st.sp)
    if not ratios:
        return 4.0
    ratios.sort()
    return ratios[len(ratios) // 2]


LETTERS = "CDEFGAB"
SHARP_ORDER = "FCGDAEB"
FLAT_ORDER = "BEADGCF"
MAJOR_BY_SHARPS = ["C", "G", "D", "A", "E", "B", "F#", "C#"]
MAJOR_BY_FLATS = ["C", "F", "Bb", "Eb", "Ab", "Db", "Gb", "Cb"]
KEY_NAMES = {"C": "C", "G": "G", "D": "D", "A": "A", "E": "E", "B": "B", "F#": "升F", "C#": "升C",
             "F": "F", "Bb": "降B", "Eb": "降E", "Ab": "降A", "Db": "降D", "Gb": "降G", "Cb": "降C"}

COLORS = {  # 女高 紅、女低 藍、男高 綠、男低 褐
    "S": (0.86, 0.10, 0.12),
    "A": (0.08, 0.36, 0.86),
    "T": (0.00, 0.55, 0.25),
    "B": (0.62, 0.32, 0.00),
}
ORDER_COLORS = [COLORS[p] for p in "SATB"]  # 分不出是哪一部的行：由上到下紅、藍、綠、褐
BLUE = (0.12, 0.31, 0.62)  # 藍色（預設）：每一部都用這個偏深的藍（#1F4F9E）
PART_NAMES = {"S": "女高", "A": "女低", "T": "男高", "B": "男低"}
SOLFEGE = {1: "d", 2: "r", 3: "m", 4: "f", 5: "s", 6: "l", 7: "t"}  # 寫英文字時，1～7 換成唱名的第一個字母


def mark_text(deg, letters):
    """要寫的字：數字 1～7，或英文字 d r m f s l t。"""
    return SOLFEGE[deg] if letters else deg


def line_color(st, part, colored, by_order):
    """彩色：每一部不同顏色（COLORS）；藍色：都用同一個藍（BLUE）。
    by_order 裡的行（order_color_systems()）不照聲部，照這條是這一行第幾條人聲上色（ORDER_COLORS）。"""
    if not colored:
        return BLUE
    if st.sys in by_order:
        return ORDER_COLORS[st.role % len(ORDER_COLORS)]
    return COLORS[part]


@dataclass
class Staff:
    top: float
    bottom: float
    sp: float  # 線距
    x0: float
    x1: float
    clefs: list = field(default_factory=list)  # [(x, clef)]
    keys: list = field(default_factory=list)  # [(x, {letter: alter}, tonic)]
    barlines: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    accs: list = field(default_factory=list)  # [(x0, x1, y, alter)]
    rests: list = field(default_factory=list)  # [(x, 休止符中心 y)]
    sys: int = 0  # 這頁第幾行（系統）
    idx: int = 0  # 這一行裡第幾個譜表（含鋼琴）
    role: int = 0  # 這一行裡第幾個人聲譜表（0 = 女聲／齊唱，1 = 男聲）
    lyrics: bool = False
    vocal: bool = False
    part: str = ""  # 依譜表名稱認出的聲部（S／A／T／B）；空的就照譜號判斷
    start_arcs: list = field(default_factory=list)
    end_arcs: list = field(default_factory=list)

    @property
    def mid(self):
        return (self.top + self.bottom) / 2


@dataclass
class Note:
    x0: float
    x1: float
    y: float
    kind: str
    stems: list = field(default_factory=list)  # [Stem]
    alter_shown: int | None = None
    tie_cont: bool = False  # 被連結線連過來的音（不寫數字）

    @property
    def cx(self):
        return (self.x0 + self.x1) / 2


@dataclass
class Stem:
    x: float
    y1: float
    y2: float
    notes: list = field(default_factory=list)

    @property
    def direction(self):
        ys = [n.y for n in self.notes]
        return "up" if (min(ys) - self.y1) > (self.y2 - max(ys)) else "down"


# ---- 頁面上的圖形 ----
def find_staves(drawings):
    """五條等距、等長的橫線 = 一個譜表。
    同一條線可能被切成好幾段（MuseScore 每小節畫一段），先把同一高度的線段合併。"""
    rows = defaultdict(list)
    for d in drawings:
        for it in d["items"]:
            if it[0] == "l":
                a, b = it[1], it[2]
                if abs(a.y - b.y) < 0.05 and abs(a.x - b.x) > 3:
                    rows[round((a.y + b.y) / 2, 1)].append((min(a.x, b.x), max(a.x, b.x)))
    lines = []
    for y, segs in rows.items():
        # 括弧在最上、最下一條線的左端畫一小段勾，沒有跟線連在一起的短段（不到 20）不算
        runs = []
        for s0, s1 in sorted(segs):
            if runs and s0 - runs[-1][1] <= 1.5:
                runs[-1][1] = max(runs[-1][1], s1)
                runs[-1][2].append((s0, s1))
            else:
                runs.append([s0, s1, [(s0, s1)]])
        segs = [s for r0, r1, parts in runs if r1 - r0 >= 20 for s in parts]
        if not segs:
            continue
        x0, x1 = min(s[0] for s in segs), max(s[1] for s in segs)
        covered = sum(s1 - s0 for s0, s1 in segs)
        if x1 - x0 > 60 and covered > 0.8 * (x1 - x0):  # 加線、符槓不會連成一整條
            lines.append((y, x0, x1))
    lines.sort()
    used, staves = set(), []
    for i, (y, x0, x1) in enumerate(lines):
        if i in used:
            continue
        for j in range(i + 1, len(lines)):
            g = lines[j][0] - y
            if g < 1.5:
                continue
            if g > 8:
                break
            if abs(lines[j][1] - x0) >= 3 or abs(lines[j][2] - x1) >= 3:
                continue
            pick = [i, j]
            for k in (2, 3, 4):
                # 座標有捨入誤差（線距 3.2、3.3 交錯），每找到一條就重算線距
                g = (lines[pick[-1]][0] - y) / (k - 1)
                near = [t for t in range(j + 1, len(lines))
                        if t not in used and abs(lines[t][0] - (y + k * g)) < 0.3
                        and abs(lines[t][1] - x0) < 3 and abs(lines[t][2] - x1) < 3]
                if not near:
                    break
                pick.append(min(near, key=lambda t: abs(lines[t][0] - (y + k * g))))
            if len(pick) == 5:
                used.update(pick)
                bottom = lines[pick[4]][0]
                staves.append(Staff(y, bottom, (bottom - y) / 4, x0, x1))
                break
    return sorted(staves, key=lambda s: s.top)


def invisible(d):
    """看不見的圖形（填色、框線的透明度都是 0），例如 iPad 匯出的 PDF 每頁有一個透明的外框，左邊會被當成括弧。"""
    t = d.get("type") or ""
    fill_off = "f" not in t or d.get("fill_opacity") == 0
    stroke_off = "s" not in t or d.get("stroke_opacity") == 0
    return fill_off and stroke_off


def vertical_lines(drawings):
    out = []
    for d in drawings:
        for it in d["items"]:
            if it[0] == "l":
                a, b = it[1], it[2]
                if abs(a.x - b.x) < 0.1 and abs(a.y - b.y) > 2:
                    out.append((a.x, min(a.y, b.y), max(a.y, b.y), d.get("width") or 0))
    return out


def curves(drawings):
    """所有含曲線的圖形（連結線、圓滑線），回傳 (rect, 最左點, 最右點)。"""
    out = []
    for d in drawings:
        pts = []
        has_curve = False
        for it in d["items"]:
            if it[0] == "c":
                has_curve = True
            pts += [q for q in it[1:] if isinstance(q, fitz.Point)]
        if has_curve and pts:
            left = min(pts, key=lambda q: q.x)
            right = max(pts, key=lambda q: q.x)
            out.append((d["rect"], left, right))
    return out


def group_systems(staves, vlines):
    """左邊有一條直線把上下譜表連起來 = 同一行（系統）。"""
    systems = []
    for st in staves:
        if systems:
            prev = systems[-1][-1]
            if any(abs(x - st.x0) < 3 and y1 <= prev.bottom + 1 and y2 >= st.top - 1
                   for x, y1, y2, _ in vlines):
                systems[-1].append(st)
                continue
        systems.append([st])
    for si, sys_staves in enumerate(systems):
        for i, st in enumerate(sys_staves):
            st.sys, st.idx = si, i
    return systems


def system_barlines(sys_staves, vlines):
    """只有鋼琴的行沒有讀音符：用從第一個譜表頂端貫穿到最後一個譜表底端的直線當小節線。
    只有一個譜表的行分不出符桿和小節線，不算。"""
    if len(sys_staves) < 2:
        return []
    first, last = sys_staves[0], sys_staves[-1]
    return sorted({round(x, 1) for x, y1, y2, w in vlines
                   if y1 <= first.top + 0.6 and y2 >= last.bottom - 0.6 and first.x0 + 1 < x < first.x1 + 1})


def is_lyric_char(c, font):
    o = ord(c)
    return 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or ("Lyric" in font and c.isalpha())


def text_chars(raw):
    """非音樂字型的文字：[(x, y, 字, 字型, 大小)]"""
    out = []
    for b in raw["blocks"]:
        for l in b.get("lines", []):
            for s in l["spans"]:
                if glyph_set(s["font"], "".join(ch["c"] for ch in s["chars"])) or "Maestro" in s["font"] or "MScore" in s["font"]:
                    continue
                for ch in s["chars"]:
                    out.append((ch["origin"][0], ch["origin"][1], ch["c"], s["font"], s["size"]))
    return out


def drop_running_text(pages):
    """頁尾每頁都印的字（例如「中區大專福音市集」）不是歌詞：最後一個譜表下面、兩頁以上在同一高度印一樣的字
    （頁碼數字不算）就拿掉。"""
    per_page = []
    for p in pages:
        lines = defaultdict(list)
        if p["staves"]:
            last = max(st.bottom for st in p["staves"])
            for ch in p["chars"]:
                if ch[1] > last:
                    lines[round(ch[1])].append(ch)
        keyed = {}
        for y, chs in lines.items():
            text = "".join(c for x, _, c, f, size in sorted(chs) if not (c.isdigit() or c.isspace()))
            if text:
                keyed[(y, text)] = chs
        per_page.append(keyed)
    count = Counter(k for keyed in per_page for k in keyed)
    for p, keyed in zip(pages, per_page):
        drop = {id(ch) for k, chs in keyed.items() if count[k] >= 2 for ch in chs}
        if drop:
            p["chars"] = [ch for ch in p["chars"] if id(ch) not in drop]


def mark_lyrics(systems, chars):
    for sys_staves in systems:
        for i, st in enumerate(sys_staves):
            lo = st.bottom + 0.5 * st.sp
            hi = st.bottom + 10 * st.sp
            if i + 1 < len(sys_staves):
                hi = min(hi, sys_staves[i + 1].top)
            n = sum(1 for x, y, c, f, _ in chars
                    if lo < y < hi and st.x0 <= x <= st.x1 and is_lyric_char(c, f))
            st.lyrics = n >= 2


def printed_measure_number(first_staff, chars):
    """行首上方印的小節號碼（MuseScore 2 印得比較大，到 3 倍線距）。"""
    st = first_staff
    digits = sorted((x, c, size) for x, y, c, f, size in chars
                    if c.isdigit() and st.x0 - 6 * st.sp <= x <= st.x0 + 6 * st.sp
                    and st.top - 6 * st.sp <= y <= st.top + 0.5 and size < 3 * st.sp)
    if not digits:
        return None
    num = digits[0][1]
    for (xa, _, size), (xb, c, _) in zip(digits, digits[1:]):
        # 數字之間的距離：一般大小看線距；大字（2.5 倍線距以上）的字寬比較寬，改看字的大小
        gap = 1.2 * st.sp if size < 2.5 * st.sp else 0.7 * size
        if xb - xa > gap:
            break
        num += c
    return int(num)


# ---- 讀一個人聲譜表上的符號 ----
def attached(x, y1, y2, n, tol=0.7):
    return (abs(x - n.x0) < tol or abs(x - n.x1) < tol) and y1 - 1.3 <= n.y <= y2 + 1.3


def stem_tolerance(pages, mode, ratio):
    """符桿離符頭邊緣多遠還算接在一起。一般在 0.7 以內；Sibelius 有一半的符桿離 1.5，
    認不出來會被當成小節線。整份譜有三成以上的直線落在 0.7～2.5 之間，才放寬到涵蓋它們（看前 5 頁）。"""
    dists = []
    sampled = 0
    for p in pages:
        if not p["staves"]:
            continue
        sampled += 1
        if sampled > 5:
            break
        heads = []
        for b in p["raw"]["blocks"]:
            for l in b.get("lines", []):
                for s in l["spans"]:
                    gs = glyph_set(s["font"], "".join(ch["c"] for ch in s["chars"]), mode)
                    if not gs:
                        continue
                    for ch in s["chars"]:
                        if ch["c"] in gs.noteheads:
                            st = min(p["staves"], key=lambda S: abs(S.mid - ch["origin"][1]))
                            if abs(s["size"] - ratio * st.sp) <= 0.6:
                                heads.append((ch["bbox"][0], ch["bbox"][2], ch["origin"][1]))
        lines = sorted(p["vlines"])
        xs = [v[0] for v in lines]
        for x0, x1, y in heads:
            for x, y1, y2, w in lines[bisect_left(xs, x0 - 3):bisect_right(xs, x1 + 3)]:
                if y1 - 1.3 <= y <= y2 + 1.3:
                    d = min(abs(x - x0), abs(x - x1))
                    if d < 3:
                        dists.append(d)
    far = sorted(d for d in dists if 0.7 <= d < 2.5)
    if not dists or len(far) < 0.3 * len(dists):
        return 0.7
    return min(far[int(0.9 * (len(far) - 1))] + 0.3, 2.5)


def has_noteheads(raw):
    """這頁有沒有認得的符頭（不管在哪個譜表、大小）。"""
    for b in raw["blocks"]:
        for l in b.get("lines", []):
            for s in l["spans"]:
                text = "".join(ch["c"] for ch in s["chars"])
                gs = glyph_set(s["font"], text)
                if gs and any(c in gs.noteheads for c in text):
                    return True
    return False


def stem_owner(page_staves, st, x0, x1, y, vlines, tol):
    """加線上的符頭（離最近的譜表 0.75 線距以上），符桿伸過另一個譜表的中線，就算那個譜表的音。
    例：兩行譜靠得近時，鋼琴右手很高的音離上面的男聲譜表比較近，但符桿往下伸進鋼琴譜表。"""
    if st.top - 0.75 * st.sp <= y <= st.bottom + 0.75 * st.sp:
        return st
    n = Note(x0, x1, y, "")
    for x, y1, y2, _ in vlines:
        if y1 <= st.top and y2 >= st.bottom:
            continue  # 貫穿整個譜表的是小節線
        if not attached(x, y1, y2, n, tol):
            continue
        for other in page_staves:
            if other is not st and y1 < other.mid < y2:
                return other
    return st


def moved_heads(page_staves, raw, vlines, mode, tol):
    """不照「離哪個譜表最近」分的符頭（見 stem_owner）：[(x0, y, 改算的譜表)]，一般的譜是空的。"""
    out = []
    for b in raw["blocks"]:
        for l in b.get("lines", []):
            for s in l["spans"]:
                gs = glyph_set(s["font"], "".join(ch["c"] for ch in s["chars"]), mode)
                if not gs:
                    continue
                for ch in s["chars"]:
                    if ch["c"] not in gs.noteheads:
                        continue
                    oy = ch["origin"][1]
                    x0, x1 = ch["bbox"][0], ch["bbox"][2]
                    st = min(page_staves, key=lambda S: abs(S.mid - oy))
                    owner = stem_owner(page_staves, st, x0, x1, oy, vlines, tol)
                    if owner is not st:
                        out.append((x0, oy, owner))
    return out


def follow_moved(moved, st, is_acc, x0, x1, y):
    """改算過的符頭用改算的譜表。它前面的臨時記號也要跟著搬，
    不然留在原本的譜表找不到音，會被當成調號（假轉調）。"""
    for nx0, ny, owner in moved:
        if abs(ny - y) >= 0.5:
            continue
        if is_acc and x0 + 1 < nx0 <= x1 + 9:
            return owner
        if not is_acc and abs(nx0 - x0) < 0.1:
            return owner
    return st


def collect(page_staves, vocal, raw, vlines, curve_list, fonts_seen, mode=frozenset(), ratio=4.0, tol=0.7):
    """mode、ratio、tol：整份譜的讀法、符頭大小、符桿離符頭多遠還算接著（見 reading_mode、notehead_ratio、
    stem_tolerance）。"""
    moved = moved_heads(page_staves, raw, vlines, mode, tol)
    for b in raw["blocks"]:
        for l in b.get("lines", []):
            for s in l["spans"]:
                gs = glyph_set(s["font"], "".join(ch["c"] for ch in s["chars"]), mode)
                if not gs:
                    continue
                for ch in s["chars"]:
                    c = ch["c"]
                    ox, oy = ch["origin"]
                    x0, x1 = ch["bbox"][0], ch["bbox"][2]
                    st = min(page_staves, key=lambda S: abs(S.mid - oy))  # 離哪個譜表最近（含鋼琴）
                    if moved and (c in gs.noteheads or c in gs.accidentals):
                        st = follow_moved(moved, st, c in gs.accidentals, x0, x1, oy)
                    if not st.vocal or not (st.top - 6 * st.sp < oy < st.bottom + 6 * st.sp):
                        continue
                    full = abs(s["size"] - ratio * st.sp) <= 0.6  # 一般大小；裝飾音比較小，不算
                    if c in gs.noteheads and full:
                        st.notes.append(Note(x0, x1, oy, gs.noteheads[c]))
                        fonts_seen.add(gs.name)
                    elif c in gs.clefs and 2.2 * st.sp <= s["size"] <= 4 * st.sp + 0.6:
                        st.clefs.append((x0, gs.clefs[c]))
                    elif c in gs.rests and full:
                        st.rests.append((x0, oy + gs.rests[c] * st.sp))
                    elif c in gs.accidentals and full:
                        st.accs.append((x0, x1, oy, gs.accidentals[c]))

    key_accs_of, taken_of = {}, {}  # 每個譜表：當調號的升降記號、算給音符的臨時記號
    for st in vocal:
        # 兩個聲部同音時 Finale 會在同一位置畫兩次符頭（各圖層一次），合併成一個
        uniq = {}
        for n in st.notes:
            uniq.setdefault((round(n.x0, 1), round(n.y, 1)), n)
        st.notes = list(uniq.values())
        # 符桿 = 接在符頭邊緣的直線；小節線 = 貫穿整個譜表、沒接符頭的直線（不看線寬，各軟體不同）
        barlines = []
        by_x = sorted(st.notes, key=lambda n: n.x0)
        xs = [n.x0 for n in by_x]
        lo_y, hi_y = st.top - 6 * st.sp - 2, st.bottom + 6 * st.sp + 2
        for x, y1, y2, _ in vlines:
            if y2 < lo_y or y1 > hi_y:
                continue  # 別的譜表的線
            # 只看符頭左緣在 x 附近（符桿在符頭左右兩側，符頭寬不超過 12）的音
            near = by_x[bisect_left(xs, x - 12):bisect_right(xs, x + tol)]
            touching = [n for n in near if attached(x, y1, y2, n, tol)]
            if touching:
                s = Stem(x, y1, y2, touching)
                for n in touching:
                    n.stems.append(s)
            elif not touching and y1 <= st.top + 0.6 and y2 >= st.bottom - 0.6 \
                    and st.x0 + 1 < x < st.x1 + 1:
                barlines.append(x)
        st.barlines = sorted(set(round(x, 1) for x in barlines))
        # 臨時記號 vs 調號
        key_accs = []
        taken = []
        for ax0, ax1, ay, alt in st.accs:
            target = [n for n in st.notes if abs(n.y - ay) < 0.5 and ax0 + 1 < n.x0 <= ax1 + 9]
            if target:
                n = min(target, key=lambda n: n.x0)
                n.alter_shown = alt
                taken.append((ax0, alt, n))
            else:
                key_accs.append((ax0, alt))
        key_accs_of[id(st)] = key_accs
        taken_of[id(st)] = taken
        st.clefs.sort()
        mark_ties(st, curve_list)
    restore_line_start_keys(vocal, key_accs_of, taken_of)
    for st in vocal:
        key_accs = sorted(key_accs_of[id(st)])
        clusters = []
        for x, alt in key_accs:
            if clusters and x - clusters[-1][-1][0] < 1.8 * st.sp:
                clusters[-1].append((x, alt))
            else:
                clusters.append([(x, alt)])
        for c in clusters:
            key, tonic = key_from_cluster([a for _, a in c])
            st.keys.append((c[0][0], key, tonic))


def restore_line_start_keys(vocal, key_accs_of, taken_of):
    """行首的調號後面緊接著同一個音高的音（例如 F 大調一開頭就是降 B），調號會被當成那個音的臨時記號，
    這個譜表就少了調號。同一行別的人聲譜表在同一個位置有一樣的升降記號時，把它還給調號。"""
    for st in vocal:
        if not st.notes:
            continue
        first_x = min(n.x0 for n in st.notes)
        for ax0, alt, n in taken_of[id(st)]:
            if n.x0 - first_x > 0.5:
                continue  # 不是這一行的第一個音
            others = [o for o in vocal if o is not st and o.sys == st.sys]
            if any(abs(x - ax0) < 0.5 and a == alt for o in others for x, a in key_accs_of[id(o)]):
                n.alter_shown = None
                key_accs_of[id(st)].append((ax0, alt))


def ends_at(r, n, gap):
    """弧線右端落在音符 n 上：Finale 畫到符頭左邊為止，MuseScore 會蓋到符頭上。"""
    return n.x0 - gap <= r.x1 <= n.x1 + 1 and n.x0 >= r.x0


def starts_at(r, n, gap):
    """弧線左端從音符 n 出發。"""
    return n.x0 - 1 <= r.x0 <= n.x1 + gap


def mark_ties(st, curve_list):
    """連結線：從 A 音右緣畫到同一線／間的下一個 B 音左緣，兩端一樣高。B 標成 tie_cont。

    換行時一條弧線會拆成兩半（行尾一半、下一行開頭一半），這裡先記下來
    （st.end_arcs / st.start_arcs），等算出音高後由 match_line_break_ties() 配對：
    兩端同音才算連結線，不同音是圓滑線。"""
    st.start_arcs, st.end_arcs = [], []
    if not st.notes:
        return
    first_x = min(n.x0 for n in st.notes)
    last_x = max(n.x1 for n in st.notes)
    gap = 2 * st.sp  # 弧線兩端跟符頭之間可能空一小段（附點、二分音符）
    for r, left, right in curve_list:
        if r.height > 3 * st.sp or abs(left.y - right.y) > 0.8:
            continue  # 太高或兩端不一樣高 → 圓滑線（長的連結線也會比較高，最高看過 2.2 線距）
        if r.y1 < st.top - 4 * st.sp or r.y0 > st.bottom + 4 * st.sp:
            continue
        if r.x0 < first_x - 0.5:  # 行首的半條弧線
            ends = [n for n in st.notes
                    if ends_at(r, n, gap) and abs(right.y - n.y) < 2.6 * st.sp]
            if ends:
                b = min(ends, key=lambda n: abs(right.y - n.y))
                st.start_arcs.append(("above" if right.y < b.y else "below", b))
            continue
        if r.x1 > last_x + gap:  # 行尾的半條弧線
            starts = [n for n in st.notes
                      if starts_at(r, n, gap) and abs(left.y - n.y) < 2.6 * st.sp]
            if starts:
                a = min(starts, key=lambda n: abs(left.y - n.y))
                st.end_arcs.append(("above" if left.y < a.y else "below", a))
            continue
        # 同一行裡的弧線：用端點高度比對（長的連結線拱得高，中心會離符頭太遠）
        ends = [n for n in st.notes
                if ends_at(r, n, gap) and abs(right.y - n.y) < 1.2 * st.sp]
        for b in ends:
            starts = [a for a in st.notes
                      if abs(a.y - b.y) < 0.3 and a.x0 < b.x0 and starts_at(r, a, gap)]
            if starts:
                b.tie_cont = True


def match_line_break_ties(prev, cur, info):
    """上一行行尾的半條弧線配這一行行首的半條：同一側、兩端同音 → 連結線。"""
    for side, b in cur.start_arcs:
        pb = info[id(b)]
        for side2, a in prev.end_arcs:
            pa = info[id(a)]
            if side == side2 and pa[3] == pb[3]:  # 同一個音高位置（被連過去的音不會再寫臨時記號）
                b.tie_cont = True
                break


def key_from_cluster(accs):
    flats = sum(1 for a in accs if a == -1)
    sharps = sum(1 for a in accs if a == 1)
    key = {L: 0 for L in LETTERS}
    if flats and not sharps:
        for L in FLAT_ORDER[:flats]:
            key[L] = -1
        tonic = MAJOR_BY_FLATS[flats]
    elif sharps and not flats:
        for L in SHARP_ORDER[:sharps]:
            key[L] = 1
        tonic = MAJOR_BY_SHARPS[sharps]
    else:
        tonic = "C"  # 只有還原記號 = 轉回 C 大調
    return key, tonic


def staff_step(staff, y):
    """距離最下面一線幾個「半線距」（線、間各算一步）。"""
    return round((staff.bottom - y) / (staff.sp / 2))


CLEF_BOTTOM = {"treble": 2 + 7 * 4, "treble8": 2 + 7 * 3, "bass": 4 + 7 * 2}  # E4 / E3 / G2
NO_KEY = (0, {L: 0 for L in LETTERS}, "C")


def at(xs_items, x, default):
    cur = default
    for item in xs_items:
        if item[0] <= x:
            cur = item
        else:
            break
    return cur


def all_measures(st):
    """[(x0, x1, 第一個音或休止符的 x)]：小節線之間的每一段；沒有音符和休止符的段，第三項是 None
    （多小節休止、行尾提醒調號那一段）。"""
    bars = [st.x0] + [b for b in st.barlines if b > st.x0 + 1] + [st.x1 + 1]
    out = []
    for a, b in zip(bars, bars[1:]):
        xs = [n.x0 for n in st.notes if a <= n.x0 < b] + [rx for rx, _ in st.rests if a <= rx < b]
        out.append((a, b, min(xs) if xs else None))
    return out


def measures(st):
    """[(x0, x1, 第一個音或休止符的 x)]：只算有音符或休止符的小節（行尾提醒調號那一段不算）。"""
    return [m for m in all_measures(st) if m[2] is not None]


def music_digits(raw):
    """音樂字型裡的數字（拍號、多小節休止的小節數）：[(左, 右, 基準線 y, 數字)]。SMuFL 的數字在私用區。"""
    out = []
    for b in raw["blocks"]:
        for l in b.get("lines", []):
            for s in l["spans"]:
                font = s["font"]
                if "Text" in font:
                    continue
                if not (glyph_set(font, "".join(ch["c"] for ch in s["chars"]))
                        or any(k in font for k in ("Maestro", "MScore", "Opus"))):
                    continue
                for ch in s["chars"]:
                    o = ord(ch["c"])
                    if 0xE080 <= o <= 0xE089:
                        out.append((ch["bbox"][0], ch["bbox"][2], ch["origin"][1], str(o - 0xE080)))
                    elif ch["c"].isdigit():
                        out.append((ch["bbox"][0], ch["bbox"][2], ch["origin"][1], ch["c"]))
    return out


def multirest_count(st, a, b, digits):
    """沒有音符的一段是不是多小節休止（譜表上方印「3」「16」）：是就回傳幾小節，不是回傳 0。
    拍號的數字在譜表裡面，不算。"""
    ds = sorted((x0, c) for x0, x1, y, c in digits
                if a < x0 and x1 < b and st.top - 4 * st.sp <= y < st.top)
    if not ds:
        return 0
    return int("".join(c for _, c in ds))


# ---- 聲部 ----
def unison_in_layered(st, stems, n, d, gx, bar_x):
    """兩部分開寫的小節裡，只有一根符桿的單音是「兩部同音」還是「只有一部在唱」？

    - 另一部在這之前唱過：中間有一個置中的休止符（兩部一起休息）→ 之後合回來，是同音；
      沒有 → 另一部還在拉長音，只算這一部
    - 另一部在這之前都沒唱：另一部那一側有休止符 → 另一部在休息，只算這一部；沒有 → 同音"""
    mid = st.mid
    opp = "down" if d == "up" else "up"
    if any(s.direction == opp and abs(gx(s.notes) - n.cx) < 3 for s in stems):
        return False  # 同一時間另一部有自己的音
    before = [gx(s.notes) for s in stems if s.direction == opp and gx(s.notes) < n.cx - 3]
    if before:
        last = max(before)
        return any(last < rx < n.x0 and abs(ry - mid) < 0.6 * st.sp for rx, ry in st.rests)
    # 休止符可能跟音符在同一個位置，所以範圍到音符中間再往右一點
    opp_side_rest = any(
        bar_x < rx < n.cx + 3 and ((ry > mid + 0.6 * st.sp) if opp == "down" else (ry < mid - 0.6 * st.sp))
        for rx, ry in st.rests)
    return not opp_side_rest


def assign_voices(st):
    """回傳 [(note, 'up'|'down')]：up = 寫在上方（S/T），down = 寫在下方（A/B）。"""
    bars = [st.x0] + st.barlines + [st.x1 + 1]
    result = []
    for m in range(len(bars) - 1):
        notes = [n for n in st.notes if bars[m] <= n.x0 < bars[m + 1]]
        if not notes:
            continue
        stems = {id(s): s for n in notes for s in n.stems}.values()

        def gx(g):
            return sum(n.cx for n in g) / len(g)

        layered = any(len(n.stems) >= 2 for n in notes)
        for s1 in stems:
            for s2 in stems:
                if s1 is not s2 and s1.direction == "up" and s2.direction == "down" \
                        and abs(gx(s1.notes) - gx(s2.notes)) < 3:
                    layered = True
        chordal = any(len({round(n.y, 1) for n in s.notes}) >= 2 for s in stems)

        done = set()
        for s in stems:
            ns = sorted({id(n): n for n in s.notes}.values(), key=lambda n: n.y)
            if len({round(n.y, 1) for n in ns}) >= 2:
                # 同一時間另一個方向還有符桿 → 這個和弦只屬於一個聲部（分部）
                # 否則就是兩部共用符桿：最上面 = 上聲部、最下面 = 下聲部
                # （同一小節可能前面分開寫、後面合用符桿，不能整小節一起判斷）
                split = any(s2 is not s and s2.direction != s.direction
                            and abs(gx(s2.notes) - gx(s.notes)) < 3 for s2 in stems)
                if split and s.direction == "up":
                    result.append((ns[0], "up"))
                elif split:
                    result.append((ns[-1], "down"))
                else:
                    result.append((ns[0], "up"))
                    result.append((ns[-1], "down"))
                done.update(id(n) for n in ns)
        # 沒有符桿的全音符疊在一起 → 上面的是上聲部、下面的是下聲部
        bare = sorted((n for n in notes if not n.stems), key=lambda n: n.cx)
        for n in bare:
            if id(n) in done:
                continue
            stack = sorted((k for k in bare if abs(k.cx - n.cx) < 3), key=lambda k: k.y)
            if len({round(k.y, 1) for k in stack}) >= 2:
                result += [(stack[0], "up"), (stack[-1], "down")]
                done.update(id(k) for k in stack)
        for n in notes:
            if id(n) in done:
                continue
            done.add(id(n))
            dirs = {s.direction for s in n.stems if len({round(k.y, 1) for k in s.notes}) == 1}
            if len(n.stems) >= 2 or dirs == {"up", "down"}:
                result += [(n, "up"), (n, "down")]
            elif layered:
                if dirs in ({"up"}, {"down"}):
                    d = next(iter(dirs))
                    if unison_in_layered(st, stems, n, d, gx, bars[m]):
                        result += [(n, "up"), (n, "down")]
                    else:
                        result.append((n, d))
                else:  # 全音符：看同時有沒有別的音
                    others = [k for k in notes if k is not n and abs(k.cx - n.cx) < 3]
                    if not others:
                        result += [(n, "up"), (n, "down")]
                    elif all(k.y > n.y for k in others):
                        result.append((n, "up"))
                    else:
                        result.append((n, "down"))
            elif chordal:
                # 和弦式寫法裡的單音 = 兩部同音
                others = [k for k in notes if k is not n and abs(k.cx - n.cx) < 3]
                if not others:
                    result += [(n, "up"), (n, "down")]
                elif all(k.y > n.y for k in others):
                    result.append((n, "up"))
                else:
                    result.append((n, "down"))
            else:
                result.append((n, "up"))
    return result


def jianpu(st, n, measure_acc):
    """回傳 (clef, 級數, 相對調號的升降, 音階位置 step, 主音字母 index)。八度之後再決定。"""
    clef = at(st.clefs, n.x0, (0, "treble"))[1]
    _, key, tonic = at(st.keys, n.x0, NO_KEY)
    step = staff_step(st, n.y) + CLEF_BOTTOM[clef]
    letter = LETTERS[step % 7]
    if n.alter_shown is not None:
        measure_acc[step] = n.alter_shown
    alter = measure_acc.get(step, key[letter])
    tonic_letter = LETTERS.index(tonic[0])
    degree = (LETTERS.index(letter) - tonic_letter) % 7 + 1
    rel = alter - key[letter]  # 相對於調號的升降
    return clef, degree, rel, step, tonic_letter


def part_of(st, side):
    """高音譜表：上方 = 女高、下方 = 女低；低音譜表（或高音譜號下八度）：上方 = 男高、下方 = 男低。
    譜表名稱寫明是哪一部（S.、Alto…）的，照名稱。"""
    if st.part:
        return st.part
    clef = st.clefs[-1][1] if st.clefs else "treble"
    upper, lower = ("T", "B") if clef in ("bass", "treble8") else ("S", "A")
    return upper if side == "up" else lower


def order_color_systems(vocal_staves):
    """一頁裡，有兩條以上人聲被當成同一部的行號（例如二部、三部每部一條、都是高音譜號，又沒寫聲部名稱）。
    彩色時這些行改成照第幾條人聲上色（line_color()），不然全部同一個顏色。"""
    parts = defaultdict(list)
    for st in vocal_staves:
        parts[st.sys].append(part_of(st, "up"))
    return {sys_no for sys_no, ps in parts.items() if len(ps) != len(set(ps))}


def jp_octave(step, tonic_letter, ref_oct):
    return (step - (tonic_letter + 7 * ref_oct)) // 7


def best_ref_octaves(entries):
    """每個聲部各自挑一個「中音區」，讓需要加點的音最少。entries: [(聲部, step, tonic_letter)]"""
    refs = {}
    for part in {e[0] for e in entries}:
        es = [e for e in entries if e[0] == part]
        refs[part] = min(range(1, 7), key=lambda r: (
            sum(1 for _, s, t in es if jp_octave(s, t, r) != 0),
            sum(1 for _, s, t in es if jp_octave(s, t, r) < 0)))  # 平手時少用低音點
    return refs


# ---- 畫數字 ----
class InkMap:
    def __init__(self, page, zoom=4):
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY, alpha=False)
        self.a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w) < 160
        self.z = zoom

    def ink(self, r):
        z = self.z
        x0, y0 = max(int(r[0] * z), 0), max(int(r[1] * z), 0)
        x1, y1 = int(r[2] * z) + 1, int(r[3] * z) + 1
        return int(self.a[y0:y1, x0:x1].sum())

    def mark(self, r):
        z = self.z
        self.a[int(r[1] * z):int(r[3] * z) + 1, int(r[0] * z):int(r[2] * z) + 1] = True


FONT = "hebo"  # Helvetica-Bold


def layout(size, deg, rel, octv):
    digit = str(deg)  # deg 是數字 1～7，或英文字 d r m f s l t（mark_text）
    w = fitz.get_text_length(digit, FONT, size)
    cap = size * 0.72
    dot_r = size * 0.075
    acc = {1: "#", -1: "b", 2: "x", -2: "bb"}.get(rel, "")
    acc_size = size * 0.7
    acc_w = fitz.get_text_length(acc, FONT, acc_size) if acc else 0
    return digit, w, cap, dot_r, abs(octv) * dot_r * 2.8, acc, acc_size, acc_w


GAP = 1.6  # 數字（或夾在數字和譜表中間的高低音點）跟五線譜、符頭的距離


def inner_dots(side, octv):
    """夾在數字和譜表中間的點數：寫在上方的低音點、寫在下方的高音點。"""
    return max(-octv, 0) if side == "up" else max(octv, 0)


def own_base(st, n, side, size, octv):
    """不碰到譜表和自己符頭時，數字最靠近譜表的基準線（字的底部）。"""
    digit, w, cap, dot_r, dot_room, *_ = layout(size, 1, 0, inner_dots(side, octv))
    if side == "up":
        return min(st.top, n.y - st.sp / 2) - GAP - dot_room
    return max(st.bottom, n.y + st.sp / 2) + GAP + dot_room + cap


def number_rect(n, size, deg, rel, octv, base):
    digit, w, cap, dot_r, dot_room, acc, acc_size, acc_w = layout(size, deg, rel, octv)
    x = n.cx - w / 2
    top = base - cap - (dot_room if octv > 0 else 0)
    bot = base + (dot_room if octv < 0 else 0)
    return (x - acc_w + 0.35, top - 0.25, x + w - 0.35, bot + 0.25)


def free_base(ink, st, n, side, size, deg, rel, octv):
    """這個數字自己最靠近譜表、又不碰到任何東西（符頭、符桿、符槓、連結線…）的基準線。
    往外找到 2.5 線距都沒有空位就回傳 None（再遠就會跑到歌詞另一邊，看起來像別的聲部）。"""
    sign = -1 if side == "up" else 1
    b0 = own_base(st, n, side, size, octv)
    k = 0
    while 0.25 * k <= st.sp * 2.5:
        b = b0 + sign * 0.25 * k
        if ink.ink(number_rect(n, size, deg, rel, octv, b)) == 0:
            return b
        k += 1
    return None


def draw_one(shape, n, size, deg, rel, octv, color, base):
    digit, w, cap, dot_r, dot_room, acc, acc_size, acc_w = layout(size, deg, rel, octv)
    x = n.cx - w / 2
    shape.insert_text((x, base), digit, fontname=FONT, fontsize=size, color=color)
    if acc:
        shape.insert_text((x - acc_w, base - cap * 0.45), acc, fontname=FONT, fontsize=acc_size, color=color)
    for i in range(abs(octv)):
        if octv > 0:
            cy = base - cap - dot_r * 1.7 - i * dot_r * 2.6
        else:
            cy = base + dot_r * 1.9 + i * dot_r * 2.6
        shape.draw_circle((n.cx, cy), dot_r)
        shape.finish(color=color, fill=color, width=0)


def draw_row(shape, ink, st, side, items, size):
    """畫一個譜表上方（或下方）的一排數字。items: [(note, 要寫的字, 升降, 八度, 顏色)]

    shape = page.new_shape()：整頁畫完才一次寫進 PDF（每個數字各自呼叫 page.insert_text()
    會每次重新整理整頁內容，數字一多就很慢）。

    對齊的做法：
    1. 先算每個數字自己需要離譜表多遠才不會碰到東西（符頭、符桿、符槓、連結線、加線…）
    2. 需要的距離差不到 2 線距的連成一段，整段對齊在其中最遠的位置
    3. 整段放不下（會碰到歌詞、表情記號等）→ 改用 1 線距分段再試
    4. 還是放不下的數字才各自找位置，必要時縮小"""
    sign = -1 if side == "up" else 1
    items = sorted(items, key=lambda it: it[0].cx)
    need = {}
    for it in items:
        n, d, r, o, _ = it
        b = free_base(ink, st, n, side, size, d, r, o)
        need[id(it)] = b if b is not None else own_base(st, n, side, size, o)

    def group(seq, tol):
        out = []
        for it in seq:
            b = need[id(it)]
            if out and max(out[-1][2], b) - min(out[-1][1], b) <= tol + 0.01:
                run, lo, hi = out[-1]
                out[-1] = (run + [it], min(lo, b), max(hi, b))
            else:
                out.append(([it], b, b))
        # 上方取最高（y 最小）、下方取最低
        return [(run, lo if side == "up" else hi) for run, lo, hi in out]

    def fit(run, base0):
        """整段一起往外移（最多 1 線距），找每個數字都不碰到東西、也不互相重疊的位置。"""
        k = 0
        while 0.25 * k <= st.sp:
            base = base0 + sign * 0.25 * k
            rects = [number_rect(n, size, d, r, o, base) for n, d, r, o, _ in run]
            if all(ink.ink(rc) == 0 for rc in rects) and all(p[2] <= q[0] for p, q in zip(rects, rects[1:])):
                return base, rects
            k += 1
        return None

    def place(run, base, rects):
        for (n, d, r, o, color), rc in zip(run, rects):
            draw_one(shape, n, size, d, r, o, color, base)
            ink.mark(rc)

    def alone(it):
        """自己找位置：從最靠近譜表的地方往外找空位（最多 2.5 線距），找不到就縮小字再找，
        再不行取碰最少的。"""
        n, d, r, o, color = it
        best = None
        for sz in (size, size * 0.82):
            b0 = own_base(st, n, side, sz, o)
            k = 0
            while 0.25 * k <= st.sp * 2.5:
                b = b0 + sign * 0.25 * k
                rc = number_rect(n, sz, d, r, o, b)
                cost = ink.ink(rc) * 4 + 0.25 * k
                if best is None or cost < best[0]:
                    best = (cost, sz, b, rc)
                if ink.ink(rc) == 0:
                    break
                k += 1
            if ink.ink(best[3]) == 0:
                break
        _, sz, b, rc = best
        draw_one(shape, n, sz, d, r, o, color, b)
        ink.mark(rc)

    for run, b0 in group(items, 2 * st.sp):
        got = fit(run, b0)
        if got:
            place(run, *got)
            continue
        for sub, b1 in group(run, st.sp):
            got = fit(sub, b1)
            if got:
                place(sub, *got)
            else:
                for it in sub:
                    alone(it)


# ---- 主流程 ----
def choose_vocal(pages, vocal_override):
    """決定哪些譜表是人聲。回傳說明文字。"""
    all_staves = [st for p in pages for sys_staves in p["systems"] for st in sys_staves]
    if not all_staves:
        return "找不到譜表"
    if vocal_override:
        for st in all_staves:
            st.vocal = (st.idx + 1) in vocal_override
        return f"依指定：每一行的第 {'、'.join(map(str, sorted(vocal_override)))} 個譜表"
    sps = sorted(st.sp for st in all_staves)
    if sps[-1] - sps[0] > 0.25:  # 合唱譜表縮小（Finale 慣例）
        # 同一行裡沒有大小不同的譜表（例如總譜後面接分譜），大小看不出人聲：譜表有寫名稱就照名稱
        mixed = any(max(st.sp for st in s) - min(st.sp for st in s) > 0.25
                    for p in pages for s in p["systems"])
        desc = None if mixed else vocal_by_names(pages)
        if desc:
            return desc
        for st in all_staves:
            st.vocal = st.sp < sps[0] + 0.15
        return f"依譜表大小：線距 {sps[0]:.2f} 的譜表（鋼琴 {sps[-1]:.2f}）"
    # 一樣大：同樣譜表數的行裡，曾經在下方出現歌詞的位置就是人聲
    with_lyrics = {(len(sys_staves), st.idx)
                   for p in pages for sys_staves in p["systems"] for st in sys_staves if st.lyrics}
    for p in pages:
        for sys_staves in p["systems"]:
            for st in sys_staves:
                st.vocal = (len(sys_staves), st.idx) in with_lyrics
    bracket = BRACKET_NOTE if add_bracketed(pages) else ""
    sizes = sorted({n for n, _ in with_lyrics})
    desc = "；".join(f"{n} 個譜表的行取第 {'、'.join(str(i + 1) for c, i in sorted(with_lyrics) if c == n)} 個"
                    for n in sizes)
    if desc:
        return f"依歌詞位置：{desc}{bracket}"
    # 沒有中文歌詞（例如英文譜）：照譜表名稱，再不行看英文歌詞
    return vocal_by_names(pages) or vocal_by_latin_lyrics(pages) or "找不到有歌詞的譜表"


def latin_band(sys_staves, i, st, chars):
    """譜表下方（跟中文歌詞同一個範圍）的英文字母：[(x, 字, (字型, 大小))]"""
    lo = st.bottom + 0.5 * st.sp
    hi = st.bottom + 10 * st.sp
    if i + 1 < len(sys_staves):
        hi = min(hi, sys_staves[i + 1].top)
    return [(x, c, (f, round(size, 1))) for x, y, c, f, size in chars
            if lo < y < hi and st.x0 <= x <= st.x1 and c.isascii() and c.isalpha()]


def vocal_by_latin_lyrics(pages):
    """英文歌詞：譜表下方最常用的那種字（字型＋大小）當歌詞，T.B. Unison 這類提示、註腳的字比較小，不算。
    同一種字有三個字以上的譜表算有歌詞，跟中文歌詞一樣依「這一行有幾個譜表、第幾個」套用到整份。
    找不到就回傳 None、什麼都不改。"""
    styles = Counter()
    for p in pages:
        for sys_staves in p["systems"]:
            for i, st in enumerate(sys_staves):
                styles.update(style for _, _, style in latin_band(sys_staves, i, st, p["chars"]))
    if not styles:
        return None
    top = styles.most_common(1)[0][1]
    if top < 40:  # 只有零星幾個字，不像歌詞
        return None
    lyric_styles = {k for k, v in styles.items() if v >= 0.3 * top}
    with_lyrics = set()
    for p in pages:
        for sys_staves in p["systems"]:
            for i, st in enumerate(sys_staves):
                xs = sorted(x for x, _, style in latin_band(sys_staves, i, st, p["chars"]) if style in lyric_styles)
                words = sum(1 for k in range(len(xs)) if k == 0 or xs[k] - xs[k - 1] > 1.2 * st.sp)
                if words >= 3:
                    with_lyrics.add((len(sys_staves), st.idx))
    if not with_lyrics:
        return None
    for p in pages:
        for sys_staves in p["systems"]:
            for st in sys_staves:
                st.vocal = (len(sys_staves), st.idx) in with_lyrics
    bracket = BRACKET_NOTE if add_bracketed(pages) else ""
    sizes = sorted({n for n, _ in with_lyrics})
    desc = "；".join(f"{n} 個譜表的行取第 {'、'.join(str(i + 1) for c, i in sorted(with_lyrics) if c == n)} 個"
                    for n in sizes)
    return f"依英文歌詞位置：{desc}{bracket}"


BRACKET_NOTE = "（加上跟它在同一個括弧裡的譜表）"


def add_bracketed(pages):
    """有歌詞的譜表在括弧（合唱譜表左邊的粗直線）裡時，同一個括弧裡的譜表都算人聲
    （例如男聲譜表跟女聲共用歌詞、自己下面沒有字）。只會多加、不會拿掉；回傳加了幾個。"""
    added = 0
    for p in pages:
        for sys_staves in p["systems"]:
            x0, sp = sys_staves[0].x0, sys_staves[0].sp
            for x, y1, y2, w in p["vlines"]:
                if not (x0 - 4 * sp < x < x0 - 1.5):  # 行首那條線在 x0 上，不是括弧
                    continue
                inside = [st for st in sys_staves if y1 <= st.top + 1 and st.bottom - 1 <= y2]
                if len(inside) >= 2 and any(st.vocal for st in inside):
                    for st in inside:
                        if not st.vocal:
                            st.vocal = True
                            added += 1
    return added


# 譜表左邊的名稱 → 聲部；空字串 = 是人聲，但看不出哪一部（照譜號判斷）
VOICE_NAMES = {
    "s": "S", "sop": "S", "soprano": "S", "女高": "S",
    "a": "A", "alt": "A", "alto": "A", "女低": "A",
    "t": "T", "ten": "T", "tenor": "T", "男高": "T",
    "b": "B", "bass": "B", "男低": "B",
    "sa": "", "tb": "", "satb": "", "choir": "", "chorus": "", "voice": "", "children": "",
    "女聲": "", "男聲": "", "合唱": "", "齊唱": "", "詩班": "",
}


def staff_name(st, chars):
    """譜表左邊印的名稱，轉小寫、去掉空白、句點、數字（「S.」→ s、「Tenor 1」→ tenor）。"""
    name = "".join(c for x, y, c, f, size in sorted(chars, key=lambda ch: (round(ch[1]), ch[0]))
                   if x < st.x0 - 0.5 and st.top - st.sp <= y <= st.bottom + 1.5 * st.sp)
    return "".join(c for c in name if not (c.isspace() or c == "." or c.isdigit())).lower()


def vocal_by_names(pages):
    """有寫人聲名稱（S.、Alto、女高…）的譜表當人聲，其他不是。一個都沒有就回傳 None、什麼都不改。"""
    named = []
    for p in pages:
        for sys_staves in p["systems"]:
            for st in sys_staves:
                name = staff_name(st, p["chars"])
                if name in VOICE_NAMES:
                    named.append((st, VOICE_NAMES[name]))
    if not named:
        return None
    for p in pages:
        for sys_staves in p["systems"]:
            for st in sys_staves:
                st.vocal = False
    for st, part in named:
        st.vocal = True
        st.part = part
    parts = sorted({part for _, part in named}, key=lambda x: "SATB".find(x))
    return "依譜表名稱：" + "、".join(PART_NAMES.get(x, "人聲") for x in parts)


SCORE_PDF_ONLY = "只能用打譜軟體（Finale、MuseScore 等）直接匯出的 PDF；掃描或拍照的譜沒辦法。"


def open_pdf(path):
    """打開 PDF；不是 PDF、壞掉、有密碼時回傳 (None, 給使用者看的原因)。
    網頁版 index.html 選檔時也先檢查一次開頭（不用先下載讀譜程式），訊息要一起改。"""
    try:
        with open(path, "rb") as f:
            head = f.read(1024)
    except OSError as e:
        return None, f"打不開這個檔案：{e.strerror or e}"
    if b"%PDF" not in head:
        if head[:3] == b"\xff\xd8\xff" or head[:8] == b"\x89PNG\r\n\x1a\n" or head[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1"):
            return None, "\n".join(["這是照片或圖片，不是 PDF。", SCORE_PDF_ONLY])
        return None, "\n".join(["這個檔案不是 PDF。", "請選打譜軟體（Finale、MuseScore 等）匯出的 PDF 檔（檔名結尾是 .pdf）。"])
    broken = "\n".join(["這個 PDF 壞掉了，打不開。", "請重新匯出或重新下載一次。"])
    try:
        doc = fitz.open(path)
    except Exception:
        return None, broken
    if doc.needs_pass:
        return None, "\n".join(["這個 PDF 有設密碼，打不開。", "請匯出一份沒有密碼的 PDF。"])
    if doc.page_count == 0:  # 下載到一半的檔案修復後常常一頁都沒有
        return None, broken
    return doc, None


CHART_MARGIN = 14  # 對照圖離紙張邊緣（點，約 5 公釐）；太靠邊印表機印不到
CHART_PAD = 4      # 對照圖跟譜上原有文字、線條的距離（點）


def chart_spot(page, ratio):
    """第一頁左上角放得下對照圖（寬:高 = ratio）的最大位置；放不下回傳 None。
    先找最大的尺寸，同樣大小時越上面、越左邊越好。"""
    zoom = 2
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY, alpha=False)
    ink = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w) < 230
    total = np.zeros((pix.h + 1, pix.w + 1), dtype=np.int32)
    total[1:, 1:] = ink.cumsum(0).cumsum(1)

    pw, ph = page.rect.width, page.rect.height
    max_w = min(pw * 0.42, 260)
    min_w = 120
    xs = np.arange(CHART_MARGIN, CHART_MARGIN + 40, 2.0)
    w = max_w
    while w >= min_w:
        h = w / ratio
        ys = np.arange(CHART_MARGIN, ph * 0.3 - h, 2.0)
        if len(ys):
            x0 = np.clip(((xs - CHART_PAD) * zoom).astype(int), 0, pix.w)
            x1 = np.clip(((xs + w + CHART_PAD) * zoom).astype(int), 0, pix.w)
            y0 = np.clip(((ys - CHART_PAD) * zoom).astype(int), 0, pix.h)
            y1 = np.clip(((ys + h + CHART_PAD) * zoom).astype(int), 0, pix.h)
            count = (total[np.ix_(y1, x1)] - total[np.ix_(y0, x1)]
                     - total[np.ix_(y1, x0)] + total[np.ix_(y0, x0)])
            free = np.argwhere(count == 0)
            if len(free):
                yi, xi = free[0]  # argwhere 依列排序：最上面那一列的最左邊
                return fitz.Rect(xs[xi], ys[yi], xs[xi] + w, ys[yi] + h)
        w -= 4
    return None


def add_chart(page, chart_path, log=print):
    """在第一頁左上角的空白處放升降記號對照圖（solfege-chart.png）；放不下回傳 False，不硬放。"""
    img = fitz.Pixmap(chart_path)
    spot = chart_spot(page, img.width / img.height)
    if spot is None:
        log("升降記號對照圖：第一頁左上角沒有空位，沒有加")
        return False
    page.insert_image(spot, filename=chart_path)
    log(f"升降記號對照圖：第一頁 x={spot.x0:.0f} y={spot.y0:.0f} 寬 {spot.width:.0f} 點")
    return True


def annotate(pdf_in, pdf_out, size=8.0, no_dots=False, vocal_override=None,
             blank_key_change=True, chart=None, letters=False, colored=False,
             debug=False, log=print, progress=None):
    """主功能：讀 pdf_in、標上簡譜、存到 pdf_out。回傳摘要（給網頁或視窗程式顯示用）。
    檔案有問題（不是 PDF、壞掉、有密碼）時不存檔，原因放在回傳的 problem。

    letters：寫英文字 d r m f s l t（預設寫數字 1～7）；colored：每一部不同顏色（預設都用藍色）。

    chart：升降記號對照圖的 PNG 路徑，有給就放在第一頁左上角（回傳的 chart 是有沒有放上去）。
    log(文字)：一行訊息；progress(0～1, 文字)：進度（網頁、視窗程式顯示用，可省略）。"""
    def prog(frac, text):
        if progress:
            progress(frac, text)

    doc, problem = open_pdf(pdf_in)
    if problem:
        log(problem)
        return dict(numbers=0, vocal="", fonts=[], staves=0, images=0, pages=0, blank_key_change=blank_key_change,
                    key_changes=[], problem=problem)
    pages = []
    image_pages = 0
    for i, page in enumerate(doc):
        prog(0.5 * i / len(doc), f"讀譜：第 {i + 1}／{len(doc)} 頁")
        image_pages += bool(page.get_images())
        drawings = [d for d in page.get_drawings() if not invisible(d)]
        raw = page.get_text("rawdict")
        staves = find_staves(drawings)
        vlines = vertical_lines(drawings)
        systems = group_systems(staves, vlines)
        chars = text_chars(raw)
        pages.append(dict(page=page, drawings=drawings, raw=raw, staves=staves,
                          vlines=vlines, systems=systems, chars=chars, mdigits=music_digits(raw)))
    drop_running_text(pages)
    for p in pages:
        mark_lyrics(p["systems"], p["chars"])
    vocal_desc = choose_vocal(pages, vocal_override)
    log(f"人聲譜表：{vocal_desc}")

    fonts_seen = set()
    mode = reading_mode(pages)
    ratio = notehead_ratio(pages, mode)
    tol = stem_tolerance(pages, mode, ratio)
    if debug:
        log(f"讀法：{'、'.join(sorted(mode)) or '一般'}，符頭大小 = 線距 × {ratio:.2f}，符桿距離 {tol:.1f} 以內")
    for p in pages:
        for sys_staves in p["systems"]:
            role = 0
            for st in sys_staves:
                if st.vocal:
                    st.role = role
                    role += 1
        p["vocal"] = [st for st in p["staves"] if st.vocal]
        if p["vocal"]:
            collect(p["staves"], p["vocal"], p["raw"], p["vlines"], curves(p["drawings"]), fonts_seen, mode, ratio, tol)
    log(f"音樂字型：{'、'.join(sorted(fonts_seen)) or '沒有讀到音符'}")

    # 第一輪：算每個音的級數
    entries = []
    all_info = {}
    for pno, p in enumerate(pages, 1):
        p["work"] = []
        for st in p["vocal"]:
            pairs = assign_voices(st)
            info = {}
            for a, b, _ in measures(st):
                acc = {}  # 臨時記號到小節線為止
                for n in sorted((n for n in st.notes if a <= n.x0 < b), key=lambda n: n.x0):
                    info[id(n)] = jianpu(st, n, acc)
            for n, side in pairs:
                if id(n) in info:
                    entries.append((part_of(st, side), info[id(n)][3], info[id(n)][4]))
            all_info.update(info)
            p["work"].append((st, pairs, info))
            if debug:
                keys = [(round(x), t) for x, _, t in st.keys]
                log(f"p{pno} 行{st.sys + 1} 譜表{st.idx + 1} y={st.top:.1f} 譜號={[c for _, c in st.clefs][:2]} "
                    f"調號={keys} 小節線={len(st.barlines)} 音符={len(st.notes)} 標記={len(pairs)}")

    # 小節編號與轉調
    seq = []  # 全曲人聲小節：(頁, 行, x0, x1, 主音, 小節號)
    starts = set()  # 新的一首（例如總譜後面接分譜）從 seq 的第幾個小節開始
    number = 1
    last_printed = None
    for pi, p in enumerate(pages):
        page_first = len(seq)
        for si, sys_staves in enumerate(p["systems"]):
            printed = printed_measure_number(sys_staves[0], p["chars"])
            if printed is not None:
                if last_printed is not None and printed < last_printed and si < 2:
                    # 頁首兩行的小節號往回跳 = 下一首。沒印第 1 小節時往回推到第 1 小節，最多推到這頁開頭
                    begin = max(page_first, len(seq) - (printed - 1))
                    starts.add(begin)
                    seq[begin:] = [m[:5] + (k + 1,) for k, m in enumerate(seq[begin:])]
                number = printed
                last_printed = printed
            ref = next((st for st in sys_staves if st.vocal), None)
            if ref is None:  # 只有鋼琴的行：用貫穿整行的小節線數小節
                bars = [sys_staves[0].x0] + system_barlines(sys_staves, p["vlines"]) + [sys_staves[0].x1]
                number += sum(1 for a, b in zip(bars, bars[1:]) if b - a > 4 * sys_staves[0].sp) or 1
                continue
            for a, b, first in all_measures(ref):
                if first is None:  # 多小節休止照印的數字算；行尾提醒調號那一段不算
                    number += multirest_count(ref, a, b, p["mdigits"])
                    continue
                tonic = at(ref.keys, first, NO_KEY)[2]
                seq.append((pi, ref.sys, a, b, tonic, number))
                number += 1
    piece_lines = {seq[b][:2] for b in starts if b < len(seq)}  # 新的一首從哪一頁、哪一行開始

    # 換行的連結線：每一行跟上一行同位置的人聲譜表配對（不接到下一首）
    prev_line = {}
    for pi, p in enumerate(pages):
        for sys_id in sorted({st.sys for st in p["vocal"]}):
            if (pi, sys_id) in piece_lines:
                prev_line = {}
            line = {st.role: st for st in p["vocal"] if st.sys == sys_id}
            for role, st in line.items():
                if role in prev_line:
                    match_line_break_ties(prev_line[role], st, all_info)
            prev_line = line

    def sung_notes(m):
        """這個小節裡要寫數字的音有幾個（全是休止符 = 0，留白也不用補）。"""
        pi, sy, a, b = m[:4]
        return sum(1 for st, pairs, _ in pages[pi]["work"] if st.sys == sy
                   for n, _ in pairs if a <= n.x0 < b and not n.tie_cont)

    blank = defaultdict(list)  # (頁, 行) → [(x0, x1)]
    blanks_report = []  # (前一小節號, 轉調小節號, 舊調, 新調, 頁, 這兩小節要寫的音數)
    for i in range(1, len(seq)):
        prev, cur = seq[i - 1], seq[i]
        if i in starts:
            continue  # 換到下一首，調號不同不是轉調
        if prev[4] != cur[4]:
            blanks_report.append((prev[5], cur[5], prev[4], cur[4], cur[0] + 1,
                                  sung_notes(prev) + sung_notes(cur)))
            if blank_key_change:
                for m in (prev, cur):
                    blank[(m[0], m[1])].append((m[2], m[3]))
    for m_prev, m_cur, k0, k1, pno, count in blanks_report:
        action = "留白" if blank_key_change else "照標（--keep-key-change）"
        rest = "（人聲都在休息，不用補）" if blank_key_change and count == 0 else ""
        log(f"轉調：第 {m_cur} 小節（第 {pno} 頁）{KEY_NAMES.get(k0, k0)} 大調 → {KEY_NAMES.get(k1, k1)} 大調，"
            f"第 {m_prev}、{m_cur} 小節{action}{rest}")

    refs = best_ref_octaves(entries)
    for part in "SATB":
        if part in refs:
            first_key = seq[0][4] if seq else "C"
            log(f"{PART_NAMES[part]}：不加點的 1 = {KEY_NAMES.get(first_key, first_key)}{refs[part]}（中央 C = C4）")

    # 第二輪：畫上去
    total = 0
    for pi, p in enumerate(pages):
        prog(0.5 + 0.5 * pi / len(pages), f"寫簡譜：第 {pi + 1}／{len(pages)} 頁")
        if not p["work"]:
            continue
        ink = InkMap(p["page"])
        shape = p["page"].new_shape()
        by_order = order_color_systems(p["vocal"])
        for st, pairs, info in p["work"]:
            ranges = blank.get((pi, st.sys), [])
            rows = {"up": [], "down": []}
            for n, side in pairs:
                if n.tie_cont or id(n) not in info:
                    continue  # 連結線後面的音不寫（跟手寫標註一樣）
                if any(a <= n.x0 < b for a, b in ranges):
                    continue  # 轉調前後的小節留白
                _, deg, rel, step, tl = info[id(n)]
                part = part_of(st, side)
                octv = 0 if no_dots else jp_octave(step, tl, refs[part])
                rows[side].append((n, mark_text(deg, letters), rel, octv, line_color(st, part, colored, by_order)))
            for side, items in rows.items():
                draw_row(shape, ink, st, side, items, size)
                total += len(items)
        shape.commit()
    chart_added = add_chart(doc[0], chart, log) if chart else None  # 簡譜寫好再放，才不會蓋到數字
    doc.save(pdf_out, garbage=3, deflate=True)
    prog(1.0, "完成")
    log(f"完成：{total} 個數字 → {pdf_out}")
    return dict(numbers=total, vocal=vocal_desc, fonts=sorted(fonts_seen), chart=chart_added,
                staves=sum(len(p["staves"]) for p in pages), images=image_pages, pages=len(pages),
                blank_key_change=blank_key_change,
                key_changes=[dict(before=a, at=b, page=pg, notes=cnt,
                                  from_key=KEY_NAMES.get(k0, k0), to_key=KEY_NAMES.get(k1, k1))
                             for a, b, k0, k1, pg, cnt in blanks_report])


def problem_message(result):
    """標不出數字時，給使用者看的原因（沒問題回傳 None）。"""
    if result.get("problem"):
        return result["problem"]
    if result["staves"] == 0:
        if result.get("images"):
            return "\n".join(["這份 PDF 是掃描或拍照的譜（整頁是圖片），沒有音符資料，沒辦法標。",
                              "請找原始的打譜檔（Finale、MuseScore 等）重新匯出 PDF。"])
        return "\n".join(["這個 PDF 裡找不到五線譜。", SCORE_PDF_ONLY])
    if not result["fonts"]:  # 找到譜表、沒有認得的音樂字型：掃描的譜，或還不支援的打譜軟體
        return "\n".join(["找到五線譜，但讀不到音符。",
                          "可能是掃描的譜，或是用了還不支援的打譜軟體字型，請把譜傳給維護的人看看。"])
    if result["numbers"] == 0:
        return "讀到音符，但沒有標出任何數字，請把這份譜傳給維護的人看看。"
    return None


def main():
    ap = argparse.ArgumentParser(description="在五線譜 PDF 的人聲部分標上簡譜數字")
    ap.add_argument("pdf")
    ap.add_argument("-o", "--out")
    ap.add_argument("--size", type=float, default=8.0, help="數字大小（點），預設 8")
    ap.add_argument("--no-dots", action="store_true", help="不畫八度點（像手寫標註那樣只寫數字）")
    ap.add_argument("--vocal", help="指定每一行第幾個譜表是人聲，例如 1,2（自動判斷錯時用）")
    ap.add_argument("--keep-key-change", action="store_true", help="轉調前後的小節也照標（預設留白）")
    ap.add_argument("--chart", help="第一頁左上角放升降記號對照圖，例如 --chart solfege-chart.png")
    ap.add_argument("--letters", action="store_true", help="寫英文字 d r m f s l t（預設寫數字）")
    ap.add_argument("--color", action="store_true", help="每一部不同顏色（預設都用藍色）")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    vocal = {int(v) for v in args.vocal.split(",")} if args.vocal else None
    out = args.out or args.pdf.rsplit(".", 1)[0] + "-簡譜.pdf"
    r = annotate(args.pdf, out, size=args.size, no_dots=args.no_dots, vocal_override=vocal,
                 blank_key_change=not args.keep_key_change, chart=args.chart,
                 letters=args.letters, colored=args.color, debug=args.debug)
    msg = problem_message(r)
    if msg and not r.get("problem"):  # problem 在 annotate 裡已經印過
        print(msg)
    return 1 if msg else 0


if __name__ == "__main__":
    sys.exit(main())
