"""掃描的譜加簡譜（試作）：用 Audiveris 認出掃描譜上的音符，把簡譜數字標在原本的掃描頁上。

跟 staff2jianpu.py 分開：讀打譜軟體 PDF 的路完全不動，只借用它算簡譜、擺數字的函式。
Audiveris 是 Java 程式，只能在電腦上跑（網頁版不行），目前是維護的人用的命令列工具。

用法：
  python scan2jianpu.py 掃描的譜.pdf                跑 Audiveris（每頁約 20 秒）再標，結果存成「原檔名-簡譜.pdf」
  python scan2jianpu.py 掃描的譜.pdf --omr 譜.omr   已經有 Audiveris 的結果（.omr）就直接用
  --audiveris 路徑   Audiveris.exe 在哪（也可以設環境變數 AUDIVERIS）
  --vocal 1          每一行第幾個譜表是人聲（自動判斷錯時用，可以寫 1,2）
  --keep-key-change  轉調前後的小節也照標（預設留白）
  --chart solfege-chart.png  第一頁左上角放升降記號對照圖

只用 Audiveris 認出的「符頭位置和高低」，不用它算的節奏（節奏常算不起來，匯出的 MusicXML 會漏音）。
跑完會在結果旁邊留一份「原檔名-辨識.omr」：認錯的音可以用 Audiveris 打開修正、存檔，再用 --omr 重標。
"""
import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter

import numpy as np

import straighten
from staff2jianpu import (KEY_NAMES, NO_KEY, PART_NAMES, InkMap, Note, Staff, Stem, assign_voices,
                          at, best_ref_octaves, chart_spot, draw_row, fitz, jianpu, jp_octave, key_from_cluster,
                          line_color, mark_text, match_line_break_ties, measures, order_color_systems, part_of)

LOW_GRADE = 0.6  # Audiveris 的把握（ctx-grade）低於這個的符頭，圈起來請人核對
# 認到的符頭有這麼多是灰色網點（裡面夾白點），桌面版就自動塗黑再認一次、命令列提醒可以加 --fill。
# 網點譜最低的 Magical Kingdom 量到 0.43；印得清楚的 look-at-the-world 量到 0.36（用塗黑的結果男高會差一個八度）
DOTTED_SHARE = 0.4
NEW_HEAD_GRADE = 0.5  # 塗黑後才認到的符頭，形狀的把握（grade）要這麼多才用：拍號的數字會被當成 0.2～0.48 的空心符頭
DOT_EDGE = 0.5  # 形狀的把握不夠、原圖那裡黑白交界又佔這麼多以上（細的灰色網點）的符頭還是用：網點的音 0.7～0.85，數字、譜號、升降記號 0.34 以下
NEW_CLEF_CTX = 0.9  # 塗黑後才認到的譜號，把握（ctx-grade）要這麼多才用：真的譜號 0.93 以上，認錯的 0.55～0.76
FILL_GAIN = 0.01  # 塗黑後有把握的符頭要多這個比例才用：只多一點點的是 Audiveris 每次認法不同，換了不一定比較好
FILL_LOG = "把音符的網點塗黑，再辨識一次（每頁約 20 秒）…"  # 桌面版看到這行就改說「每頁大約一分鐘」
FLAT_LOG = "照片歪的頁把五線拉平，再辨識一次（每頁約 20 秒）…"  # 桌面版看到這行也改說「每頁大約一分鐘」
FLAT_KEEP = 0.97  # 拉平後有把握的符頭少到這個比例以下，就是變差
FLAT_MORE = 1.1  # 分行跟原本一樣時，有把握的數字（移調看符頭）要多到這個比例才換：多一點點的（到 1.07）常是誤標
CANCEL_GAP = 2.5  # 行頭調號離譜號超過這麼多線距、中間又有直的筆畫，就是先印了還原記號（真的轉調）：平常 0～2，印了 3 個還原記號 3.5
# 調號第一個記號的位置（Audiveris 的 pitch，0 是中間那條線、往上是負的）：(是不是低音譜號, 升 1／降 -1)
FIRST_ALTER = {(False, 1): -4, (False, -1): 0, (True, 1): -2, (True, -1): 2}
BLANK_RUN = 2  # 連續幾行以內整行沒讀到調號、前後行又是同一個調，就當成沒讀到，照前後行（不當成轉回 C 大調）
BASS_BELOW = 5.0  # 低音譜號的下緣比最上面那條線低這麼多線距（最下面那條線是 4）、又沒把握：是高音譜號的下半截認錯
KEY_FROM = 2.8  # 沒認到高音、低音譜號時，行頭調號從五線開頭往右這麼多線距開始找（一般譜號的寬度）
RING = (1.0, 0.5, 0.0)  # 圈沒把握的音：橘色
NOTICE = "掃描辨識的簡譜，可能有錯，請對照五線譜確認；橘色圈、橘色框起來的地方最沒把握。"
NOTICE_CLEAN = "掃描辨識的簡譜，可能有錯，請對照五線譜確認。"
ALTER = {"SHARP": 1, "FLAT": -1, "NATURAL": 0, "DOUBLE_SHARP": 2, "DOUBLE_FLAT": -2}
AUDIVERIS_PLACES = [r"C:\Program Files\Audiveris\Audiveris.exe",
                    os.path.expanduser(r"~\AppData\Local\Programs\Audiveris\Audiveris.exe"),
                    "/Applications/Audiveris.app/Contents/MacOS/Audiveris"]


def find_audiveris(given):
    for path in [given, os.environ.get("AUDIVERIS")] + AUDIVERIS_PLACES:
        if path and os.path.isfile(path):
            return path
    return None


def fit_a4(pdf, dst):
    """頁面太大或太小（例如 1700 點寬的掃描檔）Audiveris 會整頁放棄：縮放成 A4 寬存到 dst，大小正常的照抄"""
    with fitz.open(pdf) as doc:
        if all(300 <= page.rect.width <= 1000 for page in doc):
            shutil.copyfile(pdf, dst)
            return
        with fitz.open() as fixed:
            for i, page in enumerate(doc):
                page.remove_rotation()  # show_pdf_page 不管「顯示時轉 90 度」的設定，先轉正
                q = fixed.new_page(width=595, height=page.rect.height * 595 / page.rect.width)
                q.show_pdf_page(q.rect, doc, i)
            fixed.save(dst)


def run_audiveris(exe, pdf, log, timeout=None, fill=False, hint=None, auto_fill=False, flat_pdf=None):
    """跑 Audiveris，回傳 .omr 的內容（bytes）。檔名先換成英文，避免 Java 讀中文路徑出問題。
    頁面先縮放成 A4 寬再給它（fit_a4）；.omr 的座標是照頁面比例換回原檔的，不受影響。
    fill：符頭是灰色網點印的，Audiveris 會當成空心音符或整個漏掉。勾了就把網點塗黑再認一次，
    有把握的符頭多 FILL_GAIN 以上才用塗黑的結果。
    auto_fill：沒勾 fill 時，認到的符頭有 DOTTED_SHARE 以上是網點，就自動塗黑再認一次（桌面版用），其他譜照原本只認一次。
    兩個都沒有時照原本只認一次，網點印的譜用 log 說 hint（給 None 就不說）。
    flat_pdf：照片拍歪的頁拉平再認一次，比較好才換（straighten_pages）。有換的話，換過的整份譜存在這個路徑，
    🚨 標簡譜要用這一份（座標是照它算的），沒有換就沒有這個檔、用原本的 pdf。給 None 就不拉平。
    timeout（秒）：每次跑 Audiveris 超過就停掉，丟出 subprocess.TimeoutExpired（排程處理用，命令列不限時間）；
    塗黑、拉平那次超過時間就用第一次的結果"""
    tmp = tempfile.mkdtemp()
    try:
        src = os.path.join(tmp, "score.pdf")
        fit_a4(pdf, src)
        log("Audiveris 辨識中（每頁約 20 秒）…")
        omr = audiveris_once(exe, src, timeout)
        if flat_pdf:
            try:
                omr = straighten_pages(exe, pdf, omr, log, timeout, flat_pdf)
            except Exception as e:  # 拉平只是退路，出什麼錯都不能害原本讀得出來的譜失敗
                log(f"拉平的時候出錯，用原本的結果：{e!r}")
                if os.path.exists(flat_pdf):
                    os.remove(flat_pdf)
            if os.path.exists(flat_pdf):
                fit_a4(flat_pdf, src)
        if omr is None:
            return None
        if not fill:
            if not (auto_fill or hint) or dotted_share(src, omr) < DOTTED_SHARE:
                return omr
            if not auto_fill:
                log(hint)
                return omr
        log(FILL_LOG)
        filled = os.path.join(tmp, "filled", "score.pdf")
        fill_dots(src, filled)
        try:
            again = audiveris_once(exe, filled, timeout)
        except subprocess.TimeoutExpired:
            log("塗黑後辨識太久，用第一次的結果")
            return omr
        if again is None or sure_heads(again) <= sure_heads(omr) * (1 + FILL_GAIN):
            log("塗黑後沒有認到比較多音，用第一次的結果")
            return omr
        log("塗黑後認到的音比較多，用塗黑後的結果")
        return merge_filled(omr, again, src)
    finally:
        remove_temp(tmp)


def straighten_pages(exe, pdf, omr, log, timeout, flat_pdf):
    """照片拍歪、紙不平的頁把五線拉平再認一次：歪的時候 Audiveris 會把一行譜拆成好幾段（鋼琴被當成人聲、
    譜號和調號讀不到），五線也會被看成連結線、少標數字。一頁一頁比（flat_change），真的變好才換，
    跟原本差不多的不換；平放掃描的譜不會走到這裡。回傳 .omr；有換就把換過的整份譜存到 flat_pdf。omr 是 None（整份認不出來）也會試"""
    tilted = straighten.tilted_pages(pdf)
    if not tilted:
        return omr
    log(FLAT_LOG)
    tmp = tempfile.mkdtemp()
    try:
        whole = os.path.join(tmp, "whole.pdf")
        straighten.flatten(pdf, whole, tilted)
        with fitz.open(whole) as doc:
            count = doc.page_count
        pages = sorted(tilted) if omr else list(range(count))
        part = os.path.join(tmp, "part.pdf")
        straighten.only_pages(whole, pages, part)
        src = os.path.join(tmp, "flat", "score.pdf")
        os.makedirs(os.path.dirname(src))
        fit_a4(part, src)
        try:
            again = audiveris_once(exe, src, timeout)
        except subprocess.TimeoutExpired:
            log("拉平後辨識太久，用原本的結果")
            return omr
        if again is None:
            return omr
        if omr is None:
            shutil.copyfile(whole, flat_pdf)
            used = sorted(tilted)
        else:
            before, after = page_shapes(omr), page_shapes(again)
            swap = {}  # 原本第幾頁 → 拉平後的 .omr 第幾頁
            same = []  # 分行跟原本差不多的頁：再比標出來的數字
            for k, i in enumerate(pages):
                change = flat_change(before.get(i), after.get(k))
                if change >= 0:
                    swap[i] = k
                if change == 0:
                    same.append(i)
            if same:
                trial = os.path.join(tmp, "trial.pdf")
                straighten.swap_pages(pdf, whole, swap, trial)
                old = sure_numbers(pdf, omr, tmp)
                new = sure_numbers(trial, replace_sheets(omr, again, swap), tmp)
                for i in same:
                    if new[i] < old[i] * FLAT_MORE:
                        del swap[i]
            if not swap:
                log("拉平後沒有比較好，用原本的結果")
                return omr
            straighten.swap_pages(pdf, whole, swap, flat_pdf)
            again = replace_sheets(omr, again, swap)
            used = sorted(swap)
            again, kept = keep_clefs(omr, again, used)
            if kept:
                log(f"第 {straighten.page_list(kept)} 頁拉平後有譜號沒認到，照拉平前讀到的補上，請核對")
        log(f"提醒：第 {straighten.page_list(used)} 頁的照片有點歪，已經先把五線拉平，再標在拉平的頁面上")
        return again
    finally:
        remove_temp(tmp)


def page_shapes(omr):
    """.omr 每一頁認成什麼樣子：{第幾頁（從 0 算）: (幾行, 幾條譜表, 有把握的符頭幾個)}"""
    z = zipfile.ZipFile(io.BytesIO(omr))
    out = {}
    for name in z.namelist():
        m = re.match(r"sheet#(\d+)/sheet#\d+\.xml$", name)
        if not m:
            continue
        root = ET.fromstring(z.read(name))
        sure = 0
        for h in root.iter("head"):
            if float(h.get("ctx-grade") or h.get("grade") or 1) >= LOW_GRADE:
                sure += 1
        staves = sum(1 for s in root.iter("staff") if s.find("lines") is not None)
        out[int(m.group(1)) - 1] = (sum(1 for _ in root.iter("system")), staves, sure)
    return out


def flat_change(old, new):
    """拉平後這一頁（page_shapes 的一項）跟原本比：1 變好、0 差不多、-1 變差。
    變好是譜表變多、或平均一行幾條譜表變多（歪的時候一行會拆成好幾行）。只有符頭變多不算，會多出假的符頭"""
    if new is None or not new[2]:
        return -1
    if old is None:
        return 1
    if new[1] < old[1] or new[1] * old[0] < old[1] * new[0] or new[2] < old[2] * FLAT_KEEP:
        return -1
    if new[1] > old[1] or new[1] * old[0] > old[1] * new[0]:
        return 1
    return 0


def sure_numbers(pdf, omr, folder):
    """照 .omr 標一次，看每頁有把握的數字有幾個：{第幾頁（從 0 算）: 數字減掉橘色圈、橘色框}"""
    r = annotate_scan(pdf, os.path.join(folder, "count.pdf"), omr, log=lambda text: None)
    return r["sure"]


def replace_sheets(first, again, swap):
    """first 這份 .omr 裡，第 i 頁換成 again 的第 k 頁（swap：{i: k}，都從 0 算）"""
    old, new = zipfile.ZipFile(io.BytesIO(first)), zipfile.ZipFile(io.BytesIO(again))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for item in old.infolist():
            m = re.match(r"sheet#(\d+)/", item.filename)
            if not m or int(m.group(1)) - 1 not in swap:
                out.writestr(item, old.read(item.filename))
        for i, k in swap.items():
            for name in new.namelist():
                if name.startswith(f"sheet#{k + 1}/"):
                    out.writestr(name.replace(f"sheet#{k + 1}", f"sheet#{i + 1}"), new.read(name))
    return buf.getvalue()


def keep_clefs(first, again, pages):
    """換成拉平的頁（pages，從 0 算），有音的譜表第一個音前面沒認到譜號、拉平前同一條譜表有認到的，照拉平前的補上
    （拉平後常常沒認到低音譜號，照其他行猜成高音譜號，整行的數字都錯）。first 是拉平前的 .omr，again 是換過頁的。
    回傳 (補過的 .omr, 有補的頁)"""
    old_zip, new_zip = zipfile.ZipFile(io.BytesIO(first)), zipfile.ZipFile(io.BytesIO(again))
    fixed = {}
    for i in pages:
        name = f"sheet#{i + 1}/sheet#{i + 1}.xml"
        if name not in old_zip.namelist() or name not in new_zip.namelist():
            continue
        data = keep_page_clefs(old_zip.read(name), new_zip.read(name))
        if data is not None:
            fixed[name] = data
    if not fixed:
        return again, []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for item in new_zip.infolist():
            out.writestr(item, fixed.get(item.filename) or new_zip.read(item.filename))
    return buf.getvalue(), [i for i in pages if f"sheet#{i + 1}/sheet#{i + 1}.xml" in fixed]


def pixel_sheet(xml):
    """Sheet，座標不換成 PDF 的點，直接用 Audiveris 圖上的像素"""
    sheet = Sheet(xml, fitz.Rect(0, 0, 1, 1))
    sheet.sx = sheet.sy = 1.0
    return sheet


def keep_page_clefs(old_xml, new_xml):
    """keep_clefs 的一頁：回傳補過的 XML，沒有要補的回傳 None。
    同一條譜表：最上面、最下面那條線的高度都差不到 1 個線距。拉平前的譜號放在拉平後的同一個左右位置、
    跟五線同樣的相對高度，要在這條譜表左邊 2 個線距以內、第一個音的前面"""
    if b"<picture" not in old_xml or b"<picture" not in new_xml:
        return None
    old, new = pixel_sheet(old_xml), pixel_sheet(new_xml)
    old_width = float(old.root.find("picture").get("width"))
    width = float(new.root.find("picture").get("width"))
    read = []  # 拉平前第一個音前面讀到的譜號：(最上面那條線, 最下面那條線, 譜號)，位置都除以圖寬
    for el in old.root.iter("staff"):
        if el.find("lines") is None:
            continue
        clefs, _ = staff_clefs(old, el)
        if lead_clef(clefs, el, old) is None:
            continue
        top, bottom = staff_lines(old, el)
        for c in old.of("clef", el.get("id")):
            if bounds(c)[0] == clefs[0][0]:
                read.append((top / old_width, bottom / old_width, c))
                break
    page = FilledPage(new.root, width)
    for el in new.root.iter("staff"):
        heads = new.of("head", el.get("id"))
        if el.find("lines") is None or not el.get("left") or not heads:
            continue
        if lead_clef(staff_clefs(new, el)[0], el, new) is not None:
            continue
        top, bottom = staff_lines(new, el)
        sp = (bottom - top) / 4
        first = min(bounds(h)[0] for h in heads)
        for old_top, old_bottom, c in read:
            if abs(old_top * width - top) >= sp or abs(old_bottom * width - bottom) >= sp:
                continue
            x, y, w, h = (v / old_width for v in bounds(c))
            if not float(el.get("left")) - 2 * sp <= x * width < first:
                continue
            page.put(dict(x=x, y=top / width + y - old_top, w=w, h=h, xml=ET.tostring(c)))
            break
    if not page.changed:
        return None
    fix_references(new.root, set(), {}, page.next_id - 1)
    return ET.tostring(new.root, encoding="utf-8", xml_declaration=True)


def audiveris_once(exe, src, timeout):
    """Audiveris 認一次 src（檔名要是 score.pdf），.omr 存在同一個資料夾；認不出來回傳 None"""
    folder = os.path.dirname(src)
    # Audiveris.exe 是主控台程式：排程用 pythonw 跑時沒有主控台，不加這個會跳出黑色視窗
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run([exe, "-batch", "-transcribe", "-save", "-output", folder, "--", src],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=timeout,
                   creationflags=no_window)
    omr = os.path.join(folder, "score.omr")
    if not os.path.exists(omr):
        return None
    with open(omr, "rb") as f:
        return f.read()


def omr_items(omr, tag="head"):
    """.omr 裡每一頁的符頭（或 tag 指定的東西，例如 clef）：[(第幾頁（從 0 算）, 圖寬, 元素)]"""
    z = zipfile.ZipFile(io.BytesIO(omr))
    out = []
    for name in z.namelist():
        m = re.match(r"sheet#(\d+)/sheet#\d+\.xml$", name)
        if not m:
            continue
        root = ET.fromstring(z.read(name))
        picture = root.find(".//picture")
        if picture is None:
            continue
        for el in root.iter(tag):
            if el.find("bounds") is not None:
                out.append((int(m.group(1)) - 1, float(picture.get("width")), el))
    out.sort(key=lambda item: item[0])
    return out


def sure_heads(omr):
    """Audiveris 有把握（不用圈起來）的符頭有幾個"""
    count = 0
    for _, _, h in omr_items(omr):
        if float(h.get("ctx-grade") or h.get("grade") or 1) >= LOW_GRADE:
            count += 1
    return count


def merge_filled(first, again, pdf=None):
    """塗黑後的 .omr 跟第一次的比對，回傳改過的塗黑結果：
    - 塗黑後才認到、Audiveris 又沒把握的符頭拿掉（拍號數字的圈圈會被當成空心符頭，形狀的把握很低）；
      形狀的把握不夠、但原圖（pdf，給 None 就不看）那裡是細的灰色網點的留著
    - 同一顆符頭兩次認的高低不同，用形狀的把握（grade）比較高的那次
    - 塗黑後貼在第一次的符頭旁邊、高低不同又沒把握的拿掉（第一次那顆塗黑後也認到了，這顆多半是臨時記號、
      符桿的一段被當成符頭）
    - 第一次認到的全音符，塗黑後附近沒有符頭的補回去（全音符塗黑後反而常認不到）
    - 譜號用第一次認的（低音譜號塗黑後常認不到）：塗黑後才有的譜號，Audiveris 很有把握才留"""
    old = {}
    for pi, width, h in omr_items(first):
        x, y, w, hh = bounds(h)
        whole = (h.get("shape") or "").startswith("WHOLE")
        old.setdefault(pi, {"heads": [], "clefs": []})["heads"].append(
            dict(x=x / width, y=y / width, w=w / width, h=hh / width, cx=(x + w / 2) / width, cy=(y + hh / 2) / width,
                 pitch=h.get("pitch"), shape=h.get("shape"), grade=float(h.get("grade") or 1),
                 ctx=float(h.get("ctx-grade") or h.get("grade") or 1), xml=ET.tostring(h) if whole else None))
    for pi, width, c in omr_items(first, "clef"):
        x, y, w, hh = bounds(c)
        old.setdefault(pi, {"heads": [], "clefs": []})["clefs"].append(
            dict(x=x / width, y=y / width, w=w / width, h=hh / width, xml=ET.tostring(c)))
    doc = fitz.open(pdf) if pdf else None
    src = zipfile.ZipFile(io.BytesIO(again))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for item in src.infolist():
            data = src.read(item.filename)
            m = re.match(r"sheet#(\d+)/sheet#\d+\.xml$", item.filename)
            if m:
                pi = int(m.group(1)) - 1
                ink = page_ink(doc[pi]) if doc is not None and pi < doc.page_count else None
                data = merge_page(data, old.get(pi, {"heads": [], "clefs": []}), ink)
            out.writestr(item, data)
    if doc is not None:
        doc.close()
    return buf.getvalue()


def merge_page(xml, old, ink=None):
    """一頁的 XML 照 merge_filled 的規則改。old：第一次的符頭（heads）、譜號（clefs），位置、大小都除以圖寬；
    ink：原圖這一頁（page_ink()），None 就不看原圖"""
    root = ET.fromstring(xml)
    picture = root.find(".//picture")
    if picture is None:
        return xml
    width = float(picture.get("width"))
    page = FilledPage(root, width)
    removed, renamed = merge_clefs(root, width, page, old["clefs"])  # 拿掉的 id（符頭的下面再加）、換成第一次的譜號
    heads = []  # 塗黑後的符頭，位置、大小都除以圖寬
    for inters in root.iter("inters"):
        for h in inters.findall("head"):
            x, y, w, hh = bounds(h)
            heads.append(dict(inters=inters, el=h, cx=(x + w / 2) / width, cy=(y + hh / 2) / width,
                              w=w / width, h=hh / width, pitch=h.get("pitch")))
    for f in heads:
        h = f["el"]
        grade = float(h.get("grade") or 1)
        around = [o for o in old["heads"] if abs(f["cx"] - o["cx"]) < f["h"] and abs(f["cy"] - o["cy"]) < f["h"]]
        others = [g for g in heads if g is not f and g["el"].get("id") not in removed]
        if not around:
            drop = float(h.get("ctx-grade") or grade) < LOW_GRADE or (
                grade < NEW_HEAD_GRADE and not dotted_head(ink, width, h))
        else:
            drop = grade < NEW_HEAD_GRADE and all(
                o["pitch"] != f["pitch"] and any(g["pitch"] == o["pitch"] and same_spot(g, o) for g in others)
                for o in around)
        if drop:
            f["inters"].remove(h)
            removed.add(h.get("id"))
            page.changed = True
            continue
        # 同一顆：位置差不到半個符頭，而且兩邊附近都只有這一顆（和弦裡挨在一起的音不換）
        same = [o for o in around if same_spot(f, o)]
        if len(same) != 1:
            continue
        o = same[0]
        if [g for g in others if same_spot(g, o)]:
            continue
        if o["pitch"] == f["pitch"] or o["grade"] <= grade or o["ctx"] < LOW_GRADE:
            continue
        h.set("pitch", o["pitch"])
        h.set("shape", o["shape"])
        h.set("grade", f"{o['grade']:.3f}")
        h.set("ctx-grade", f"{o['ctx']:.3f}")
        box = h.find("bounds")
        for key in ("x", "y", "w", "h"):
            box.set(key, str(round(o[key] * width)))
        page.changed = True
    kept = [g for g in heads if g["el"].get("id") not in removed]
    for o in old["heads"]:
        if o["xml"] is not None and not any(same_spot(g, o) for g in kept):
            page.put(o)
    if not page.changed:
        return xml
    fix_references(root, removed, renamed, page.next_id - 1)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def fix_references(root, removed, renamed, last_id):
    """拿掉、換掉的東西，頁面上其他記著它編號的地方跟著改，Audiveris 打開合併後的 .omr 才不會出錯：
    關聯連到拿掉的就刪、連到換掉的改成新的；譜表的符頭清單（notes）、行頭和小節的譜號（clef、clefs）也一樣。
    last_id：補進來的東西用到的最大編號，Audiveris 之後從這裡往下編"""
    for relations in root.iter("relations"):
        for r in relations.findall("relation"):
            for end in ("source", "target"):
                if r.get(end) in renamed:
                    r.set(end, renamed[r.get(end)])
            if r.get("source") in removed or r.get("target") in removed:
                relations.remove(r)
    parent = {child: el for el in root.iter() for child in el}
    for el in list(root.iter()):
        text = (el.text or "").strip()
        if el.tag not in ("notes", "clef", "clefs") or len(el) or not re.fullmatch(r"\d+( \d+)*", text):
            continue
        ids = []
        for i in text.split():
            if i in renamed:
                ids.append(renamed[i])
            elif i not in removed:
                ids.append(i)
        if ids:
            el.text = " ".join(ids)
        else:
            parent[el].remove(el)
    sheet = root if root.get("last-persistent-id") else root.find(".//*[@last-persistent-id]")
    if sheet is not None and int(sheet.get("last-persistent-id")) < last_id:
        sheet.set("last-persistent-id", str(last_id))


def same_spot(f, o):
    """塗黑後的符頭 f 跟第一次的 o 是同一顆：左右差不到寬的六成、上下差不到高的八成"""
    return abs(f["cx"] - o["cx"]) < 0.6 * max(f["w"], o["w"]) and abs(f["cy"] - o["cy"]) < 0.8 * f["h"]


class FilledPage:
    """塗黑後的一頁：第一次認的東西（符頭、譜號）照位置找它在哪條譜表、放進來（塗黑後譜表的編號可能不同）"""

    def __init__(self, root, width):
        self.width = width
        self.changed = False
        self.staves = []  # (所在的 inters, 譜表 id, 左, 右, 最上面那條線, 最下面那條線)，都除以圖寬
        self.notes = {}  # 譜表 id → 這條譜表的符頭清單（notes），補回的符頭要加進去
        for system in root.iter("system"):
            inters = system.find("sig/inters")
            if inters is None:
                continue
            for st in system.iter("staff"):
                lines = st.find("lines")
                if lines is None or not st.get("left"):
                    continue
                ys = [sum(float(p.get("y")) for p in ln.findall("point")) / len(ln.findall("point"))
                      for ln in lines.findall("line")]
                self.staves.append((inters, st.get("id"), float(st.get("left")) / width,
                                    float(st.get("right")) / width, ys[0] / width, ys[-1] / width))
                if st.find("notes") is not None:
                    self.notes[st.get("id")] = st.find("notes")
        self.next_id = max([int(el.get("id")) for el in root.iter() if (el.get("id") or "").isdigit()] + [0]) + 1

    def staff_of(self, o):
        """o 在哪條譜表：(inters, 譜表 id)，找不到是 None。
        加線上的音會在五線外面，上下各放寬一個譜表高，找最近的那條"""
        cx, cy = o["x"] + o["w"] / 2, o["y"] + o["h"] / 2
        best, gap = None, None
        for inters, sid, left, right, top, bottom in self.staves:
            if not left - o["w"] <= cx <= right:
                continue
            away = max(top - cy, cy - bottom, 0)
            if away <= bottom - top and (gap is None or away < gap):
                best, gap = (inters, sid), away
        return best

    def put(self, o):
        """把 o 放進它所在的譜表，回傳新的編號；找不到譜表回傳 None"""
        spot = self.staff_of(o)
        if spot is None:
            return None
        el = ET.fromstring(o["xml"])
        el.tail = None
        el.set("staff", spot[1])
        new_id = str(self.next_id)
        el.set("id", new_id)
        self.next_id += 1
        box = el.find("bounds")
        for key in ("x", "y", "w", "h"):
            box.set(key, str(round(o[key] * self.width)))
        spot[0].append(el)
        notes = self.notes.get(spot[1])
        if el.tag == "head" and notes is not None:
            notes.text = ((notes.text or "").strip() + " " + new_id).strip()
        self.changed = True
        return new_id


def merge_clefs(root, width, page, old):
    """merge_page 的譜號部分：第一次的譜號放進塗黑後的頁面，塗黑後跟它重疊的譜號拿掉；
    塗黑後才有的譜號，ctx 低於 NEW_CLEF_CTX 也拿掉。
    回傳 (拿掉的譜號 id, {拿掉的 id: 蓋在它上面、第一次那個譜號的新 id})"""
    placed = [o for o in old if page.staff_of(o)]
    removed = set()
    covered = {}  # 拿掉的譜號 id → 蓋在它上面的是 placed 的第幾個
    for inters in root.iter("inters"):
        for c in inters.findall("clef"):
            x, y, w, h = (v / width for v in bounds(c))
            hit = [o for o in placed
                   if x < o["x"] + o["w"] and o["x"] < x + w and y < o["y"] + o["h"] and o["y"] < y + h]
            if hit or float(c.get("ctx-grade") or c.get("grade") or 0) < NEW_CLEF_CTX:
                inters.remove(c)
                removed.add(c.get("id"))
                if hit:
                    covered[c.get("id")] = placed.index(hit[0])
                page.changed = True
    new_ids = [page.put(o) for o in placed]
    renamed = {}
    for clef_id, n in covered.items():
        renamed[clef_id] = new_ids[n]
    return removed, renamed


def dotted_share(pdf, omr, limit=400):
    """認到的符頭有幾成是網點：符頭裡面（縮成七成的橢圓）有四成到九成是墨。
    實心的符頭九成以上是墨，空心的（二分音符）四成以下。符頭很多時平均抽 400 個量"""
    heads = omr_items(omr)
    if not heads:
        return 0
    step = max(1, len(heads) // limit)
    doc = fitz.open(pdf)
    dotted = measured = 0
    page_no, ink = None, None
    for pi, width, h in heads[::step]:
        if pi >= doc.page_count:
            continue
        if pi != page_no:
            ink = page_ink(doc[pi])
            page_no = pi
        looks = head_look(ink, ink.shape[1] / width, h)
        if looks is None:
            continue
        measured += 1
        if 0.4 <= looks[0] < 0.9:
            dotted += 1
    doc.close()
    return dotted / measured if measured else 0


def page_ink(page):
    """一頁畫成 A4 寬 300 dpi 的黑白圖（暗於 128 的算黑）：True 是墨"""
    page.remove_rotation()
    zoom = 2480 / page.rect.width
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w) < 128


def head_look(ink, scale, h):
    """符頭中間（縮成七成的橢圓）在原圖的樣子：(墨佔幾成, 黑白交界佔幾成)。符頭太小、超出圖外回傳 None。
    scale：原圖的寬是 .omr 圖寬的幾倍。交界是左邊或上面那格跟它不同色的格子：細的網點黑白一直換，
    數字、譜號、實心符頭這種整塊黑的只有邊上有"""
    x, y, w, hh = bounds(h)
    cx, cy = (x + w / 2) * scale, (y + hh / 2) * scale
    rx, ry = w * scale * 0.35, hh * scale * 0.35
    x0, x1, y0, y1 = int(cx - rx), int(cx + rx) + 1, int(cy - ry), int(cy + ry) + 1
    if rx < 2 or ry < 2 or x0 < 1 or y0 < 1 or x1 > ink.shape[1] or y1 > ink.shape[0]:
        return None
    yy, xx = np.mgrid[y0:y1, x0:x1]
    inside = ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2 <= 1
    here = ink[y0:y1, x0:x1]
    edge = (here != ink[y0:y1, x0 - 1:x1 - 1]) | (here != ink[y0 - 1:y1 - 1, x0:x1])
    return here[inside].mean(), edge[inside].mean()


def dotted_head(ink, width, h):
    """原圖這個符頭是細的灰色網點：墨佔四到九成、黑白交界佔 DOT_EDGE 以上。ink 是 None（沒給原圖）算不是。
    width：.omr 的圖寬"""
    if ink is None:
        return False
    looks = head_look(ink, ink.shape[1] / width, h)
    return looks is not None and 0.4 <= looks[0] < 0.9 and looks[1] >= DOT_EDGE


def fill_dots(pdf, out):
    """每頁畫成 A4 寬 300 dpi 的黑白圖，網點裡的白點補成黑的，存成 out。
    周圍 5×5 格子有七成以上是黑的白點才補：網點的小白點會補上；全音符中間、拍號數字裡的洞，
    周圍白的比較多，留著；線條的邊緣也不會變粗"""
    os.makedirs(os.path.dirname(out), exist_ok=True)
    src = fitz.open(pdf)
    dst = fitz.open()
    for page in src:
        page.remove_rotation()
        zoom = 2480 / page.rect.width
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
        ink = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w) < 128
        solid = ink | (mean5(ink) >= 0.7)
        img = np.where(solid, 0, 255).astype(np.uint8)
        q = dst.new_page(width=595, height=page.rect.height * 595 / page.rect.width)
        q.insert_image(q.rect, pixmap=fitz.Pixmap(fitz.csGRAY, pix.w, pix.h, img.tobytes(), False))
    dst.save(out, deflate=True)
    dst.close()
    src.close()


def mean5(mask):
    """每一點周圍 5×5 格子裡黑的佔幾成"""
    p = np.pad(mask.astype(np.float32), 2, mode="edge")
    total = np.pad(p.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    return (total[5:, 5:] - total[:-5, 5:] - total[5:, :-5] + total[:-5, :-5]) / 25


def remove_temp(folder):
    """刪掉辨識用的暫存資料夾。防毒軟體在掃剛寫好的檔案（Audiveris 的 .log）時會鎖住一下，
    刪不掉（WinError 32）就等一秒再試；試 5 次還不行就留著，不影響辨識結果"""
    for _ in range(5):
        try:
            shutil.rmtree(folder)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(1)


def user_notes(lines):
    """annotate_scan 的紀錄裡，要請使用者核對、自己手寫的那幾行（排程處理、桌面版共用）"""
    keep = []
    for text in lines:
        if text.startswith(("轉調：", "提醒：")) or "請核對" in text or "認不出" in text:
            keep.append(text)
        elif "橘色" in text:
            keep.append(short_places(text))
    return keep


def short_places(text):
    """「沒把握的音：3 個：第 7 小節（第 1 頁）、第 7 小節（第 1 頁）、第 9 小節（第 2 頁）」
    → 「沒把握的音：3 個：第 1 頁第 7 小節；第 2 頁第 9 小節」（同一小節好幾個音只寫一次）"""
    head, sep, places = text.rpartition("個：")
    if not sep:
        return text
    pages = {}
    for bar, page in re.findall(r"第 (\d+) 小節（第 (\d+) 頁）", places):
        bars = pages.setdefault(int(page), [])
        if int(bar) not in bars:
            bars.append(int(bar))
    if not pages:
        return text
    parts = []
    for page in sorted(pages):
        parts.append(f"第 {page} 頁第 " + "、".join(str(b) for b in sorted(pages[page])) + " 小節")
    return head + sep + "；".join(parts)


def bounds(el):
    b = el.find("bounds")
    return float(b.get("x")), float(b.get("y")), float(b.get("w")), float(b.get("h"))


def clef_name(el):
    shape = el.get("shape") or ""
    if "8VB" in shape:
        return "treble8"
    if shape.startswith("F_CLEF"):
        return "bass"
    return "treble"


class Sheet:
    """Audiveris 一頁的結果，座標換成 PDF 的點。"""

    def __init__(self, xml, page_rect):
        self.root = ET.fromstring(xml)
        pic = self.root.find("picture")
        self.sx = page_rect.width / float(pic.get("width"))
        self.sy = page_rect.height / float(pic.get("height"))
        self.inter = {}
        for tag in ("head", "alter", "key-alter", "clef", "stem", "rest", "slur", "time-whole", "time-pair"):
            for el in self.root.iter(tag):
                if el.get("id") and el.find("bounds") is not None:
                    self.inter[el.get("id")] = (tag, el)
        self.rel = []  # (關聯種類, 來源 id, 目標 id, 元素)
        for r in self.root.iter("relation"):
            kind = r[0] if len(r) else None
            if kind is not None:
                self.rel.append((kind.tag, r.get("source"), r.get("target"), kind))

    def of(self, tag, staff_id):
        return [el for t, el in self.inter.values() if t == tag and el.get("staff") == staff_id]

    def measures(self, system):
        """這一行的小節 [(左, 右)]（PDF 點）。Audiveris 會把行尾的小空段（提醒調號、小節線後面）也算一格，
        整行所有譜表在那一格都沒有音符、休止符的不算小節。"""
        ids = {s.get("id") for s in system.iter("staff") if s.find("lines") is not None}
        xs = [bounds(el)[0] + bounds(el)[2] / 2 for t, el in self.inter.values()
              if t in ("head", "rest") and el.get("staff") in ids]
        out = []
        for s in system.findall("stack"):
            left, right = float(s.get("left")), float(s.get("right"))
            if any(left <= x < right for x in xs):
                out.append((left * self.sx, right * self.sx))
        return out


def staff_lines(sheet, staff_el):
    """五線最上、最下一條的高度（點）。"""
    lines = staff_el.find("lines").findall("line")
    ys = [sum(float(p.get("y")) for p in ln.findall("point")) / len(ln.findall("point")) for ln in lines]
    return ys[0] * sheet.sy, ys[-1] * sheet.sy


CLEF_NAMES = {"treble": "高音譜號", "bass": "低音譜號", "treble8": "高音譜號（低八度）"}


def staff_clefs(sheet, staff_el):
    """這條譜表的譜號 [(x, 譜號)]，回傳第二個值是去掉了幾個 Audiveris 多半認錯的譜號：
    - 低音譜號的上緣比最上面那條線低 1.4 個線距以上、Audiveris 又沒把握（低於 0.8）：真的低音譜號貼著最上面那條線，
      這種多半是把高音譜號認錯
    - 低音譜號的下緣超出最下面那條線 1 個線距以上（BASS_BELOW）、又沒把握：真的低音譜號不會伸到最下面那條線外面，
      這種是把高音譜號的下半截認成低音（上緣在正常範圍，上一條擋不到）
    - 第一個音前面有兩個以上譜號：只留 Audiveris 最有把握的那個（另一個多半是拍號、調號認錯）"""
    top, bottom = staff_lines(sheet, staff_el)
    sp = (bottom - top) / 4
    sid = staff_el.get("id")
    first = min([bounds(h)[0] for h in sheet.of("head", sid)] + [float("inf")])
    kept, lead = [], []
    found = sheet.of("clef", sid)
    for c in found:
        x, y, w, h = bounds(c)
        name = clef_name(c)
        grade = float(c.get("ctx-grade") or c.get("grade") or 0)
        if name == "bass" and grade < 0.8 and ((y * sheet.sy - top) / sp > 1.4
                                               or ((y + h) * sheet.sy - top) / sp > BASS_BELOW):
            continue
        item = (x * sheet.sx, name, grade)
        if x < first:
            lead.append(item)
        else:
            kept.append(item)
    if lead:
        kept.append(max(lead, key=lambda it: it[2]))
    clefs = sorted((x, name) for x, name, _ in kept)
    return clefs, len(found) - len(clefs)


def lead_clef(clefs, staff_el, sheet):
    """第一個音前面的譜號，沒有就是 None（整行沒有音的譜表看第一個譜號）"""
    heads = [bounds(h)[0] * sheet.sx for h in sheet.of("head", staff_el.get("id"))]
    if not clefs or (heads and clefs[0][0] >= min(heads)):
        return None
    return clefs[0][1]


def vocal_runs(sheet, override, piano_below):
    """同一頁上下連在一起、中間沒有鋼琴的人聲譜表：{staff id: (這一串幾條, 第幾條)}。
    Audiveris 偶爾把一行拆成好幾行（照片上緣彎掉，女聲、男聲各認成一行），這時候要照整串的位置才知道是第幾條人聲"""
    runs, cur = [], []
    for system in sheet.root.iter("system"):
        chosen, _ = vocal_staves(sheet, system, override, piano_below)
        ids = {s.get("id") for _, s in chosen}
        for part in part_staves(system):
            for s in part:
                if s.get("id") in ids:
                    cur.append(s.get("id"))
                elif cur:
                    runs.append(cur)
                    cur = []
    if cur:
        runs.append(cur)
    return {sid: (len(run), i) for run in runs for i, sid in enumerate(run)}


def usual_clefs(sheets, override, piano_below):
    """整份譜每一行同一個位置的人聲譜表（{(這行有幾條人聲, 第幾條): 譜號}），一半以上的行讀到同一個譜號才算"""
    seen = {}
    for sheet in sheets.values():
        for system in sheet.root.iter("system"):
            chosen, _ = vocal_staves(sheet, system, override, piano_below)
            for role, (_, el) in enumerate(chosen):
                clef = lead_clef(staff_clefs(sheet, el)[0], el, sheet)
                if clef:
                    seen.setdefault((len(chosen), role), []).append(clef)
    usual = {}
    for spot, clefs in seen.items():
        best = max(set(clefs), key=clefs.count)
        if clefs.count(best) * 2 > len(clefs):
            usual[spot] = best
    return usual


def staff_keys(sheet, staff_el):
    """這條譜表的調號 [(x, 調號, 主音)]：同一群（間隔不到 3 線距）的升降記號數一數；只有還原記號 = 轉回 C 大調。
    第一個音之後、碰到符頭或符桿（差 0.3 線距以內）的那一群不算：真的調號不會貼著音符，
    多半是 Audiveris 把符桿的一小段認成還原記號"""
    top, bottom = staff_lines(sheet, staff_el)
    sp = (bottom - top) / 4
    sid = staff_el.get("id")
    first = min([bounds(h)[0] * sheet.sx for h in sheet.of("head", sid)] + [float("inf")])
    heads = []  # 符頭、符桿的左右（點），左右各放寬 0.3 線距
    for el in sheet.of("head", sid) + sheet.of("stem", sid):
        x, y, w, hh = bounds(el)
        heads.append((x * sheet.sx - 0.3 * sp, (x + w) * sheet.sx + 0.3 * sp))
    groups = []  # [左, 最後一個的左邊, 升降, 右]
    for k in sorted(sheet.of("key-alter", sid), key=lambda el: (bounds(el)[0], el.get("shape"))):
        x, y, w, hh = bounds(k)
        a = ALTER.get(k.get("shape"), 0)
        left, right = x * sheet.sx, (x + w) * sheet.sx
        if groups and left - groups[-1][1] < 3 * sp:
            groups[-1][1] = left
            groups[-1][2].append(a)
            groups[-1][3] = right
        else:
            groups.append([left, left, [a], right])
    keys = []
    for g in groups:
        if g[0] > first and any(x0 < g[3] and x1 > g[0] for x0, x1 in heads):
            continue
        keys.append((g[0],) + key_from_cluster(g[2]))
    return keys


def start_key(sheet, staff_el, limit=float("inf")):
    """行頭的調號（第一個音符、休止符之前，也在第一小節結束之前 limit 的那一群），沒有就是 C 大調。
    回傳 (x, 調號, 主音)，x 是 None 表示沒有。"""
    sid = staff_el.get("id")
    xs = [bounds(el)[0] * sheet.sx for t in ("head", "rest") for el in sheet.of(t, sid)]
    first = min(xs + [limit])
    before = [k for k in staff_keys(sheet, staff_el) if k[0] < first]
    return before[-1] if before else (None,) + NO_KEY[1:]


def has_courtesy_key(sheet, staff_el):
    """行尾最後一個音符、休止符之後還有調號（換調前印的提醒調號）。"""
    sid = staff_el.get("id")
    xs = [bounds(el)[0] * sheet.sx for t in ("head", "rest") for el in sheet.of(t, sid)]
    return bool(xs) and any(k[0] > max(xs) for k in staff_keys(sheet, staff_el))


def cancel_before_key(sheet, staff_el, limit, ink):
    """行頭調號前面印了還原記號：換成升降記號比較少的調時，先把舊調號還原再印新的。Audiveris 認不到這種還原記號，
    只認得後面的新調號，看起來像漏認了幾個升降記號。認法：新調號從標準的第一個位置開始（升記號在 Fa、降記號在 Si，
    漏認的調號不會這樣開始），離譜號比平常遠（CANCEL_GAP），中間有直的筆畫"""
    x, key, tonic = start_key(sheet, staff_el, limit)
    size = key_size(key)
    if x is None or size == 0 or ink is None:
        return False
    sid = staff_el.get("id")
    top, bottom = staff_lines(sheet, staff_el)
    sp = (bottom - top) / 4
    first = [k for k in sheet.of("key-alter", sid) if abs(bounds(k)[0] * sheet.sx - x) < 0.01]
    clefs = [c for c in sheet.of("clef", sid) if bounds(c)[0] * sheet.sx < x]
    if not first or not clefs:
        return False
    clef = max(clefs, key=lambda c: bounds(c)[0])
    shape = clef.get("shape") or ""
    if not shape.startswith(("G_CLEF", "F_CLEF")):
        return False
    side = 1 if size > 0 else -1
    if round(float(first[0].get("pitch") or 99)) != FIRST_ALTER[(clef_name(clef) == "bass", side)]:
        return False
    cx, cy, cw, ch = bounds(clef)
    clef_right = (cx + cw) * sheet.sx
    if x - clef_right < CANCEL_GAP * sp:
        return False
    return has_upright(ink, clef_right + 0.2 * sp, x - 0.2 * sp, top - 0.5 * sp, bottom + 0.5 * sp, 1.8 * sp)


def key_marks(sheet, staff_el, ink):
    """行頭譜號和第一個音之間有沒有直的筆畫（升降記號的直線）：Audiveris 整行沒讀到調號時，看譜上是不是真的有印。
    從高音、低音譜號裡最右邊那個的右邊開始看；沒有這兩種譜號（剪貼的譜常把譜號、調號認成把握很低的 C 譜號），
    從五線開頭往右 KEY_FROM 個線距（一般譜號的寬度）開始看。拍號的範圍不算。沒有音符就當成看不到"""
    sid = staff_el.get("id")
    xs = [bounds(el)[0] * sheet.sx for t in ("head", "rest") for el in sheet.of(t, sid)]
    if not xs:
        return False
    first = min(xs)
    top, bottom = staff_lines(sheet, staff_el)
    sp = (bottom - top) / 4
    clefs = [c for c in sheet.of("clef", sid) if bounds(c)[0] * sheet.sx < first
             and (c.get("shape") or "").startswith(("G_CLEF", "F_CLEF"))]
    if clefs:
        cx, _, cw, _ = bounds(max(clefs, key=lambda c: bounds(c)[0]))
        start = (cx + cw) * sheet.sx + 0.2 * sp
    else:
        left = min(float(p.get("x")) for p in staff_el.find("lines").find("line").findall("point")) * sheet.sx
        start = left + KEY_FROM * sp
    spans = [[start, first - 0.3 * sp]]
    for tag in ("time-whole", "time-pair"):
        for t in sheet.of(tag, sid):
            tx, _, tw, _ = bounds(t)
            a, b = tx * sheet.sx - 0.2 * sp, (tx + tw) * sheet.sx + 0.2 * sp
            spans = [part for s0, s1 in spans for part in ([s0, min(s1, a)], [max(s0, b), s1])]
    return any(has_upright(ink, s0, s1, top - 1.5 * sp, bottom + 0.5 * sp, 1.8 * sp)
               for s0, s1 in spans if s1 - s0 > 0.5 * sp)


def has_upright(ink, x0, x1, y0, y1, length):
    """這個範圍（點）裡有沒有直的筆畫：同一直行連續 length 點以上都是墨"""
    z = ink.z
    a = ink.a[max(int(y0 * z), 0):int(y1 * z) + 1, max(int(x0 * z), 0):int(x1 * z) + 1]
    need = int(length * z)
    if a.shape[0] < need or a.shape[1] == 0:
        return False
    run = np.zeros(a.shape[1], dtype=int)
    best = 0
    for row in a:
        run = np.where(row, run + 1, 0)
        best = max(best, int(run.max()))
    return best >= need


def key_name(tonic):
    return KEY_NAMES.get(tonic, tonic) + " 大調"


def key_size(key):
    """調號有幾個升降記號，降記號算負的。"""
    return sum(key.values())


def fits(read, key):
    """這條譜表讀到的調號 read，是不是 key 漏認了幾個升降記號（或一模一樣）。"""
    r, k = key_size(read), key_size(key)
    if r == 0 or k == 0:
        return r == k
    return r * k > 0 and abs(r) <= abs(k)


def line_key(sheet, staves, limit, prev_key, prev_courtesy, cancelled=()):
    """這一行行頭的調 (調號, 主音)，和要寫進紀錄的話（沒有就 None）。
    Audiveris 每條譜表各自認調號，常漏認幾個升降記號、甚至整條漏掉，很少憑空多認，所以整行一起看：
    至少兩條譜表讀到的調裡，升降記號最多的那個；讀得比它少的譜表當成漏認，也算支持它。
    跟上一行不同時，要上一行結尾有提醒調號，或這一行至少一半的譜表支持、
    而且升降記號比上一行多（或從升換成降），才當成轉調。
    升降記號比上一行少的，有一條譜表行頭調號前面印了還原記號（cancelled：這種譜表讀到的主音）也當成轉調。"""
    count = {}
    for x, key, tonic in (start_key(sheet, s, limit) for s in staves):
        if x is None:
            continue
        if tonic not in count:
            count[tonic] = [0, key]
        count[tonic][0] += 1
    if count:
        twice = [t for t in count if count[t][0] >= 2]
        if not twice:
            twice = list(count)
        tonic = max(twice, key=lambda t: (abs(key_size(count[t][1])), count[t][0]))
        key = count[tonic][1]
        agree = sum(n for n, read in count.values() if fits(read, key))
    else:
        tonic, key, agree = NO_KEY[2], NO_KEY[1], len(staves)
    if prev_key is None:
        return (key, tonic), None
    if tonic == prev_key[1] or prev_key[1] in count:
        return prev_key, None
    if prev_courtesy:
        return (key, tonic), None
    if not fits(key, prev_key[0]) and agree >= min(2, len(staves)) and agree * 2 >= len(staves):
        return (key, tonic), (f"上一行結尾沒讀到提醒調號，但這一行有 {agree} 條譜表讀到 {key_name(tonic)}，"
                              f"當成轉調，請核對")
    if tonic in cancelled:
        return (key, tonic), f"行頭的 {key_name(tonic)}調號前面印了還原記號，當成轉調，請核對"
    return prev_key, (f"行頭調號認成 {key_name(tonic)}，上一行結尾沒有提醒調號，"
                      f"照上一行的 {key_name(prev_key[1])}，請核對")


def set_line_key(line, key, limit):
    """這一行人聲的行頭調號改成 key（行中間換的調照留），回傳改了的 [(譜表, 原本讀到的主音)]"""
    changed = []
    for st in line:
        first = min([n.x0 for n in st.notes] + [x for x, _ in st.rests] + [st.x1, limit])
        head = [k for k in st.keys if k[0] < first]
        read = head[-1][2] if head else NO_KEY[2]
        if read == key[1]:
            continue
        st.keys = [(st.x0,) + key] + [k for k in st.keys if k[0] >= first]
        changed.append((st, read))
    return changed


def build_staff(sheet, staff_el, bars, sys_no, idx):
    """把 Audiveris 的一條譜表做成 staff2jianpu 的 Staff（符頭、符桿、臨時記號、調號、譜號、休止符）。
    bars：這一行的小節 [(左, 右)]，已換成 PDF 點。"""
    sx, sy = sheet.sx, sheet.sy
    top, bottom = staff_lines(sheet, staff_el)
    sp = (bottom - top) / 4
    sid = staff_el.get("id")
    st = Staff(top=top, bottom=bottom, sp=sp, x0=float(staff_el.get("left")) * sx,
               x1=float(staff_el.get("right")) * sx, sys=sys_no, idx=idx)
    st.barlines = [left for left, _ in bars[1:]]
    st.end_x = bars[-1][1] if bars else st.x1
    st.clefs, st.clefs_dropped = staff_clefs(sheet, staff_el)
    st.lead_clef = lead_clef(st.clefs, staff_el, sheet)

    st.keys = staff_keys(sheet, staff_el)

    for r in sheet.of("rest", sid):
        x, y, w, h = bounds(r)
        st.rests.append(((x + w / 2) * sx, (y + h / 2) * sy))

    notes = {}
    for h in sheet.of("head", sid):
        x, y, w, hh = bounds(h)
        pitch = float(h.get("pitch"))
        n = Note(x0=x * sx, x1=(x + w) * sx, y=top + (pitch + 4) * sp / 2, kind=h.get("shape"))
        n.grade = float(h.get("ctx-grade") or h.get("grade") or 1)
        n.pitch = pitch
        n.real_y = (y + hh / 2) * sy
        notes[h.get("id")] = n
    st.notes = sorted(notes.values(), key=lambda n: n.x0)
    # 行首譜號、調號、拍號的右緣：換行連結線的後半條從這裡之後才開始
    first = st.notes[0].x0 if st.notes else st.x1
    st.lead = max([(bounds(el)[0] + bounds(el)[2]) * sx for t in ("clef", "key-alter", "time-whole", "time-pair")
                   for el in sheet.of(t, sid) if bounds(el)[0] * sx < first] + [st.x0])
    # Audiveris 記的五線位置跟掃描圖會差 1 點左右，以符頭的實際位置為準整條譜表一起移
    if st.notes:
        deltas = sorted(n.real_y - n.y for n in st.notes)
        d = deltas[len(deltas) // 2]
        st.top += d
        st.bottom += d
        for n in st.notes:
            n.y += d

    stems = {}
    for kind, src, dst, _ in sheet.rel:
        if kind == "head-stem" and src in notes and dst in sheet.inter:
            if dst not in stems:
                x, y, w, h = bounds(sheet.inter[dst][1])
                stems[dst] = Stem(x=(x + w / 2) * sx, y1=y * sy, y2=(y + h) * sy)
            stems[dst].notes.append(notes[src])
            notes[src].stems.append(stems[dst])
        elif kind == "alter-head" and dst in notes and src in sheet.inter:
            notes[dst].alter_shown = ALTER.get(sheet.inter[src][1].get("shape"))

    # 換行的連結線：Audiveris 只連到一個音的半條圓滑線，先記下來，算出音高再配對。
    # 同一行裡的連結線不用 Audiveris 的（常連錯音），改用 mark_ties() 看掃描圖
    ends = {}
    for kind, src, dst, el in sheet.rel:
        if kind == "slur-head" and dst in notes:
            ends.setdefault(src, {})[el.get("side")] = notes[dst]
    for slur_id, sides in ends.items():
        side = "above" if sheet.inter.get(slur_id, (None, ET.Element("x")))[1].get("above") == "true" else "below"
        left, right = sides.get("LEFT"), sides.get("RIGHT")
        if left and not right:
            st.end_arcs.append((side, left))
        elif right and not left:
            st.start_arcs.append((side, right))
    return st


def arc_cover(ink, st, y, x0, x1, side, span):
    """離符頭中心 y 往 side（above／below）0.45～1.7 線距（弧線長的放寬到 2.4）、橫的 x0～x1（點）這一塊，
    去掉五線、符槓這些長橫線之後，有幾成的直行有墨跡（弧線）。span：整條弧線大約多長。"""
    zz, sp = ink.z, st.sp
    reach = 1.7 + 0.7 * min(max((span / sp - 6) / 10, 0), 1)
    lo, hi = (y + 0.45 * sp, y + reach * sp) if side == "below" else (y - reach * sp, y - 0.45 * sp)
    r0, r1 = int(lo * zz), int(hi * zz) + 1
    c_start, c_end = int(x0 * zz), int(x1 * zz)
    if c_end - c_start < 2:
        return 0.0
    # 掃描的五線有點歪，每 4 線距一段，各用左右 6 線距的範圍找哪幾列是長橫線
    step = max(int(4 * sp * zz), 8)
    half = int(6 * sp * zz)
    hits = []
    for c0 in range(c_start, c_end, step):
        c1 = min(c0 + step, c_end)
        mid = (c0 + c1) // 2
        fill = ink.a[r0 - 1:r1 + 1, max(mid - half, 0):mid + half].mean(axis=1)
        line = fill >= 0.5
        near = np.zeros_like(line)
        near[1:] |= line[:-1]
        near[:-1] |= line[1:]
        drop = (line | (near & (fill >= 0.25)))[1:-1]
        band = ink.a[r0:r1, c0:c1].copy()
        band[drop] = False
        hits.append(band.any(axis=0))
    return float(np.concatenate(hits).mean())


def time_groups(st):
    """符頭照時間先後分組（同一個時間點的和弦音同一組）。差兩度的和弦兩個符頭會左右錯開，
    符桿在同一個位置的也算同一組。"""
    groups = []
    for n in sorted(st.notes, key=lambda n: n.x0):
        if groups and (n.x0 - groups[-1][0].x0 < 0.6 * st.sp or same_stem_x(n, groups[-1], st.sp)):
            groups[-1].append(n)
        else:
            groups.append([n])
    return groups


def same_stem_x(n, group, sp):
    return any(abs(a.x - b.x) < 0.3 * sp for k in group for a in k.stems for b in n.stems)


def mark_ties(st, ink):
    """同一行裡的連結線：相鄰兩個時間點、同一個音高的兩個符頭，中間上方或下方有弧線 → 後面那個不寫數字。
    Audiveris 認的圓滑線常連錯音、也會把一小段五線當成連結線，所以直接看掃描圖。"""
    sp = st.sp
    groups = time_groups(st)
    for g1, g2 in zip(groups, groups[1:]):
        for a in g1:
            b = next((n for n in g2 if n.pitch == a.pitch and n.alter_shown is None), None)
            if b is None:
                continue
            x0, x1 = a.x1 + 0.15 * sp, b.x0 - 0.15 * sp
            if max(arc_cover(ink, st, a.real_y, x0, x1, side, b.x0 - a.x1) for side in ("above", "below")) >= 0.6:
                b.tie_cont = True


def mark_line_break_arcs(st, ink):
    """換行的連結線 Audiveris 常漏認，看掃描圖補：行尾最後一個音到最後一條小節線之間、
    行首（譜號、調號、拍號之後）到第一個音之間有半條弧線。兩邊都要有、同一側、同音高才算（match_line_break_ties）。"""
    groups = time_groups(st)
    if not groups:
        return
    sp = st.sp
    have = {(side, id(n)) for side, n in st.end_arcs + st.start_arcs}
    for a in groups[-1]:
        x0, x1 = a.x1 + 0.15 * sp, st.end_x - 0.15 * sp
        if x1 - x0 < sp:
            continue
        for side in ("above", "below"):
            if (side, id(a)) not in have and arc_cover(ink, st, a.real_y, x0, x1, side, 2 * (x1 - x0)) >= 0.6:
                st.end_arcs.append((side, a))
    for b in groups[0]:
        x0, x1 = st.lead + 0.2 * sp, b.x0 - 0.15 * sp
        if x1 - x0 < 0.8 * sp:
            continue
        for side in ("above", "below"):
            if (side, id(b)) not in have and arc_cover(ink, st, b.real_y, x0, x1, side, 2 * (x1 - x0)) >= 0.6:
                st.start_arcs.append((side, b))


def fix_voices(st, pairs):
    """補 assign_voices 在掃描譜上分錯的兩種情形：
    1. 沒有符桿的音（全音符）跟同一時間、比它高的音都分到上聲部 → 它是下聲部
       （assign_voices 在一小節裡沒有上下兩種符桿時全部當上聲部）
    2. 當成兩部同音的音，同一時間另一部已經有自己的音（差兩度、符頭左右錯開時會這樣）→ 只算一部"""
    sides = {}
    for n, side in pairs:
        sides.setdefault(id(n), set()).add(side)
    group_of = {id(n): g for g in time_groups(st) for n in g}
    out = []
    for n, side in pairs:
        others = [k for k in group_of[id(n)] if k is not n]
        if not n.stems and sides[id(n)] == {"up"}:
            if any(sides.get(id(k)) == {"up"} and k.y < n.y for k in others):
                side = "down"
        elif sides[id(n)] == {"up", "down"}:
            taken = {next(iter(sides[id(k)])) for k in others if len(sides.get(id(k), ())) == 1}
            if len(taken) == 1 and side in taken:
                continue
        out.append((n, side))
    return out


def lonely_heads(st):
    """兩部寫在同一行時，Audiveris 常漏認和弦裡的一個音：前後都是和弦、中間只夾一兩個單音的，
    或和弦跟行頭、行尾之間只有一個單音的，回傳這些單音，圈起來請人核對。"""
    groups = time_groups(st)
    out = []
    i = 0
    while i < len(groups):
        if len(groups[i]) >= 2:
            i += 1
            continue
        j = i
        while j < len(groups) and len(groups[j]) == 1:
            j += 1
        chord_before, chord_after = i > 0, j < len(groups)
        run = j - i
        if (chord_before and chord_after and run <= 2) or (run == 1 and (chord_before or chord_after)):
            out += [g[0] for g in groups[i:j]]
        i = j
    return out


def bar_number(seq, pi, sys_no, x):
    return next((m[5] for m in seq if m[0] == pi and m[1] == sys_no and m[2] <= x < m[3]), "?")


def part_staves(system):
    """每個聲部的譜表 [[staff 元素]]（鋼琴是兩條一組）。"""
    parts = [[s for s in part.findall("staff") if s.find("lines") is not None] for part in system.findall("part")]
    return [p for p in parts if p]


def piano_at_bottom(sheets):
    """整份譜有沒有哪一行最下面是兩條一組的鋼琴（管風琴）。"""
    return any(len(part_staves(system)[-1]) >= 2 for sheet in sheets.values()
               for system in sheet.root.iter("system") if part_staves(system))


def brace_over_bottom(system, staves):
    """Audiveris 認到大括號框住這一行最下面 3 條以上的譜表（例如鋼琴上面多一條旋律），卻沒把鋼琴合成兩條一組"""
    ids = [s.get("id") for s in staves]
    for group in system.iter("part-group"):
        first = group.get("first-staff")
        if group.get("symbol") == "brace" and group.get("last-staff") == ids[-1] and first in ids:
            if len(ids) - ids.index(first) >= 3:
                return True
    return False


def upside_down(sheet, upper, lower):
    """上面那條是低音譜號、下面那條是高音譜號：鋼琴不會這樣排"""
    up = lead_clef(staff_clefs(sheet, upper)[0], upper, sheet)
    down = lead_clef(staff_clefs(sheet, lower)[0], lower, sheet)
    return up == "bass" and down == "treble"


def vocal_staves(sheet, system, override, piano_below):
    """人聲譜表 [(第幾條, staff 元素)]：只有一條譜表的聲部（鋼琴是兩條一組）。override = 每一行第幾個譜表（從 1 起算）。
    這一行全是單條、又有 3 條以上時，有兩條退路把最下面兩條當鋼琴：
    - 整份別的行最下面是鋼琴（Audiveris 偶爾漏認某一行鋼琴的大括號，兩條拆成兩個聲部）
    - 大括號框住最下面 3 條以上（Audiveris 認到了大括號，卻沒把鋼琴合成一組）
    用到退路、最下面兩條卻是低音譜號在上、高音譜號在下（男聲下面接鋼琴右手，鋼琴左手那條沒認到）：只把最下面一條當鋼琴。
    回傳第二個值是用到哪條退路："別行"、"大括號"、"少一條"，沒用到是空字串。"""
    parts = part_staves(system)
    staves = [s for p in parts for s in p]
    if override:
        return [(i, s) for i, s in enumerate(staves) if i + 1 in override], ""
    if len(staves) >= 3 and all(len(p) == 1 for p in parts):
        if piano_below or brace_over_bottom(system, staves):
            if upside_down(sheet, staves[-2], staves[-1]):
                return list(enumerate(staves[:-1])), "少一條"
            return list(enumerate(staves[:-2])), "別行" if piano_below else "大括號"
    singles = {id(p[0]) for p in parts if len(p) == 1}
    return [(i, s) for i, s in enumerate(staves) if id(s) in singles], ""


def page_zoom(page):
    """頁面不是一般大小（寬 300～1000 點以外，例如 1700 點寬的大圖）時，數字、線條跟著放大的倍數。"""
    if 300 <= page.rect.width <= 1000:
        return 1
    return page.rect.width / 595


def add_notice(page, text):
    """第一頁上方的灰色提醒"""
    zoom = page_zoom(page)
    page.insert_text((36 * zoom, 22 * zoom), text, fontname="china-t", fontsize=9 * zoom, color=(0.45, 0.45, 0.45))


def add_chart(page, chart_path, log=print):
    """第一頁左上角的空白處放升降記號對照圖，放不下回傳 False（不硬放）。
    位置用打譜軟體 PDF 那套找：先空出灰字提醒的位置，大張的頁面縮成 A4 寬來找，再放大回去"""
    zoom = page_zoom(page)
    probe = fitz.open()
    small = probe.new_page(width=page.rect.width / zoom, height=page.rect.height / zoom)
    small.insert_image(small.rect, pixmap=page.get_pixmap(matrix=fitz.Matrix(2 / zoom, 2 / zoom), colorspace=fitz.csGRAY))
    small.insert_text((36, 22), NOTICE, fontname="china-t", fontsize=9)
    img = fitz.Pixmap(chart_path)
    spot = chart_spot(small, img.width / img.height)
    probe.close()
    if spot is None:
        log("升降記號對照圖：第一頁左上角沒有空位，沒有加上")
        return False
    page.insert_image(fitz.Rect(spot.x0 * zoom, spot.y0 * zoom, spot.x1 * zoom, spot.y1 * zoom), filename=chart_path)
    log("升降記號對照圖：放在第一頁左上角")
    return True


def draw_marks(doc, marks):
    """要核對的地方畫上橘色圈、橘色框"""
    shapes = {}
    for pi, mark, width in marks:
        if pi not in shapes:
            shapes[pi] = doc[pi].new_shape()
        shape = shapes[pi]
        if mark[0] == "circle":
            shape.draw_circle(mark[1], mark[2])
        else:
            shape.draw_rect(mark[1])
        shape.finish(color=RING, width=width)
    for shape in shapes.values():
        shape.commit()


def annotate_scan(pdf_in, pdf_out, omr_bytes, size=8.0, vocal_override=None, blank_key_change=True,
                  log=print, debug=False, pdf_clean=None, chart=None, letters=False, colored=False):
    """標簡譜存到 pdf_out（要核對的地方有橘色圈、橘色框）；有給 pdf_clean 就另存一份沒有橘色記號的。
    chart：升降記號對照圖的 PNG 路徑，有給就放在第一頁左上角（兩份都放；回傳的 chart 是有沒有放上去）
    letters：寫英文字 d r m f s l t（預設寫數字 1～7）；colored：每一部不同顏色（預設都用藍色）"""
    doc = fitz.open(pdf_in)
    for page in doc:
        # 影印機常把橫的圖存成「顯示時轉 90 度」：先轉正，數字、圈、框才會寫在看到的位置（沒轉的頁面不變）
        page.remove_rotation()
    z = zipfile.ZipFile(__import__("io").BytesIO(omr_bytes))
    pages = []  # 每頁：{"page", "vocal": [Staff], "systems": [[Staff]], "work"}
    prev_key = None  # 上一行（有人聲的）結尾的 (調號, 主音)
    prev_courtesy = False  # 上一行行尾有沒有提醒調號
    intro_key = None  # 第一條人聲之前（前奏）那幾行的調
    blank_run = None  # 整行沒讀到調號、先當成轉回 C 大調的那幾行：{"before": 原本的調, "rows", "notes": 還沒寫的紀錄}
    sheets = {}
    for pi, page in enumerate(doc):
        name = f"sheet#{pi + 1}/sheet#{pi + 1}.xml"
        data = z.read(name) if name in z.namelist() else b""
        if b"<picture" in data:
            sheets[pi] = Sheet(data, page.rect)
        else:
            log(f"第 {pi + 1} 頁：Audiveris 認不出樂譜，這頁沒有標")
    piano_below = piano_at_bottom(sheets)
    usual = usual_clefs(sheets, vocal_override, piano_below)
    brace_lines = []  # 用「大括號」退路的行在第幾頁（整份常常每行都是，最後只寫一句）
    for pi, page in enumerate(doc):
        p = {"page": page, "vocal": [], "work": [], "systems": []}
        pages.append(p)
        if pi not in sheets:
            continue
        sheet = sheets[pi]
        ink = None
        runs = vocal_runs(sheet, vocal_override, piano_below)
        for sys_no, system in enumerate(sheet.root.iter("system")):
            bars = sheet.measures(system)
            line = []
            chosen, fallback = vocal_staves(sheet, system, vocal_override, piano_below)
            if fallback == "別行":
                log(f"第 {pi + 1} 頁第 {sys_no + 1} 行：沒認到鋼琴的大括號，照其他行把最下面兩條當鋼琴，請核對")
            elif fallback == "少一條":
                log(f"第 {pi + 1} 頁第 {sys_no + 1} 行：鋼琴只認到一條（最下面那條），上面那條低音譜號當人聲，請核對")
            elif fallback == "大括號":
                brace_lines.append(pi + 1)
            for role, (idx, s) in enumerate(chosen):
                st = build_staff(sheet, s, bars, sys_no, idx)
                # 第一個音前面沒有譜號（沒認到、或認錯被去掉）：照其他行同一個位置的譜號，都沒有才用高音譜號
                if not st.notes:
                    pass
                elif st.lead_clef is None:
                    # 這一行是被拆開的一段（同一串人聲比這一行多）：照整串的位置，其他行沒有這種排法再照這一行的位置
                    spot = runs.get(s.get("id"), (0, 0))
                    guess = usual.get(spot) if spot[0] > len(chosen) else None
                    if guess is None:
                        guess = usual.get((len(chosen), role), "treble")
                    if guess != "treble":
                        st.clefs.insert(0, (st.x0, guess))
                    if guess != "treble" or st.clefs_dropped:
                        log(f"第 {pi + 1} 頁第 {sys_no + 1} 行第 {role + 1} 條人聲：譜號沒認到或認錯，"
                            f"照其他行用{CLEF_NAMES[guess]}，請核對")
                elif st.clefs_dropped:
                    log(f"第 {pi + 1} 頁第 {sys_no + 1} 行第 {role + 1} 條人聲：有譜號像是認錯，"
                        f"沒有採用，用{CLEF_NAMES[st.lead_clef]}，請核對")
                if ink is None:
                    ink = InkMap(page)
                mark_ties(st, ink)
                mark_line_break_arcs(st, ink)
                st.vocal = True
                st.role = role
                line.append(st)
            every = [s for part in part_staves(system) for s in part]
            limit = bars[0][1] if bars else float("inf")
            where = f"第 {pi + 1} 頁第 {sys_no + 1} 行"
            if not any(sheet.of(t, s.get("id")) for s in every for t in ("head", "rest")):
                # 整行沒有音符、休止符（頁尾的版權文字框被當成譜表）：不看調號，上一行的調和提醒調號照留
                p["vocal"] += line
                p["systems"].append((line, bars))
                continue
            if ink is None:
                ink = InkMap(page)
            cancelled = [start_key(sheet, s, limit)[2] for s in every if cancel_before_key(sheet, s, limit, ink)]
            blank = all(start_key(sheet, s, limit)[0] is None for s in every)
            if blank_run and not blank:
                key, note = line_key(sheet, every, limit, blank_run["before"], prev_courtesy, cancelled)
                if key[1] == blank_run["before"][1] and note is None:
                    # 前後都是同一個調：中間那幾行是 Audiveris 沒讀到調號，不是轉回 C 大調
                    for run_where, run_line, run_limit in blank_run["rows"]:
                        set_line_key(run_line, key, run_limit)
                        if run_line:
                            log(f"{run_where}：整行沒讀到調號，前後行都是 {key_name(key[1])}，照前後行，請核對")
                    prev_key = key
                else:
                    for msg in blank_run["notes"]:
                        log(msg)
                    key, note = line_key(sheet, every, limit, prev_key, prev_courtesy, cancelled)
                blank_run = None
            else:
                key, note = line_key(sheet, every, limit, prev_key, prev_courtesy, cancelled)
            # 整行每條有音符的譜表，行頭都看得到升降記號：譜上有印調號，只是 Audiveris 沒讀到
            marked = blank and all(key_marks(sheet, s, ink) for s in every if sheet.of("head", s.get("id")))
            if blank_run:
                blank_run["rows"].append((where, line, limit))
                blank_run["marked"] = blank_run["marked"] and marked
            elif line and blank and key[1] == NO_KEY[2] and not prev_courtesy:
                # 整行沒讀到調號被當成轉回 C 大調：先記著，下一行讀到原本的調就改回來（BLANK_RUN）
                if prev_key is not None and prev_key[1] != NO_KEY[2] and note:
                    blank_run = {"before": prev_key, "rows": [(where, line, limit)], "notes": [f"{where}：{note}"],
                                 "marked": marked}
                    note = None
                elif prev_key is None and intro_key is not None and intro_key[1] != NO_KEY[2]:
                    blank_run = {"before": intro_key, "rows": [(where, line, limit)], "notes": [], "marked": marked}
            if note and line:  # 沒有人聲的行（鋼琴、前奏）不標數字，調號的紀錄不寫
                log(f"{where}：{note}")
            for st, read in set_line_key(line, key, limit):
                if debug:
                    log(f"p{pi + 1} 行{sys_no + 1} 譜表{st.idx + 1} 行頭調號 {read} → 照整行 {key[1]}")
            prev_courtesy = any(has_courtesy_key(sheet, s) for s in every)
            if line:
                prev_key = at(line[0].keys, line[0].x1, NO_KEY)[1:]
            elif prev_key is None:
                intro_key = key
            if blank_run and ((len(blank_run["rows"]) > BLANK_RUN and not blank_run["marked"])
                              or prev_key[1] != NO_KEY[2]):
                # 太多行都沒讀到調號（每一行行頭都看得到升降記號的不算）、或行中間又換了調：當成真的轉回 C 大調
                for msg in blank_run["notes"]:
                    log(msg)
                blank_run = None
            p["vocal"] += line
            p["systems"].append((line, bars))
            if debug:
                for st in line:
                    log(f"p{pi + 1} 行{sys_no + 1} 譜表{st.idx + 1} 譜號={[c for _, c in st.clefs]} "
                        f"調號={[(round(x), t) for x, _, t in st.keys]} 小節={len(bars)} 符頭={len(st.notes)}")
    if blank_run:
        for msg in blank_run["notes"]:
            log(msg)
    if brace_lines:
        where = "、".join(str(pg) for pg in sorted(set(brace_lines)))
        log(f"大括號框住 3 條以上的譜表，最下面兩條當成鋼琴、沒有標：{len(brace_lines)} 行（第 {where} 頁），請核對")
    vocal_count = sum(len(p["vocal"]) for p in pages)
    log(f"人聲譜表：{vocal_count} 條" + ("（依 --vocal 指定）" if vocal_override else "（只有一條譜表的聲部）"))

    # 第一輪：算每個音的級數
    entries, all_info = [], {}
    for p in pages:
        for st in p["vocal"]:
            pairs = fix_voices(st, assign_voices(st))
            info = {}
            for a, b, _ in measures(st):
                acc = {}
                for n in sorted((n for n in st.notes if a <= n.x0 < b), key=lambda n: n.x0):
                    info[id(n)] = jianpu(st, n, acc)
            for n, side in pairs:
                if id(n) in info:
                    entries.append((part_of(st, side), info[id(n)][3], info[id(n)][4]))
            all_info.update(info)
            p["work"].append((st, pairs, info))

    # 換行的連結線
    prev_line = {}
    for p in pages:
        for line, _ in p["systems"]:
            if not line:
                continue
            cur = {st.role: st for st in line}
            for role, st in cur.items():
                if role in prev_line:
                    match_line_break_ties(prev_line[role], st, all_info)
            prev_line = cur

    # 小節編號（照順序數，只有鋼琴的行也算）與轉調
    seq = []  # (頁, 行, x0, x1, 主音, 小節號)
    number = 1
    for pi, p in enumerate(pages):
        for line, bars in p["systems"]:
            if not line:
                number += len(bars)
                continue
            ref = line[0]
            for a, b in bars:
                xs = [n.x0 for n in ref.notes if a <= n.x0 < b] + [rx for rx, _ in ref.rests if a <= rx < b]
                x = min(xs) if xs else (a + b) / 2  # 人聲沒有音、也沒認出休止符：取小節中間（調號在小節開頭）
                seq.append((pi, ref.sys, a, b, at(ref.keys, x, NO_KEY)[2], number))
                number += 1

    def sung(m):
        pi, sy, a, b = m[:4]
        return sum(1 for st, pairs, _ in pages[pi]["work"] if st.sys == sy
                   for n, _ in pairs if a <= n.x0 < b and not n.tie_cont)

    blank = {}
    for prev, cur in zip(seq, seq[1:]):
        if prev[4] != cur[4]:
            count = sung(prev) + sung(cur)
            action = "留白" if blank_key_change else "照標"
            rest = "（人聲都在休息，不用補）" if blank_key_change and count == 0 else ""
            log(f"轉調：第 {cur[5]} 小節（第 {cur[0] + 1} 頁）{KEY_NAMES.get(prev[4], prev[4])} 大調 → "
                f"{KEY_NAMES.get(cur[4], cur[4])} 大調，第 {prev[5]}、{cur[5]} 小節{action}{rest}")
            if blank_key_change:
                for m in (prev, cur):
                    blank.setdefault((m[0], m[1]), []).append((m[2], m[3]))

    refs = best_ref_octaves(entries)
    first_key = seq[0][4] if seq else "C"
    for part in "SATB":
        if part in refs:
            log(f"{PART_NAMES[part]}：不加點的 1 = {KEY_NAMES.get(first_key, first_key)}{refs[part]}（中央 C = C4）")

    # 第二輪：畫上去，要核對的地方用橘色圈、橘色框標出來
    total = 0
    sure = Counter()  # 每頁的數字減掉橘色圈、橘色框（straighten_pages 比較用）
    flags = {"low": [], "chord": [], "voice": [], "empty": []}
    marks = []  # (頁, 圈或框, 線寬)：數字都畫好、存完列印用的那份才畫上去
    for pi, p in enumerate(pages):
        if not p["work"]:
            continue
        ink = InkMap(p["page"])
        shape = p["page"].new_shape()
        zoom = page_zoom(p["page"])
        by_order = order_color_systems(p["vocal"])
        for st, pairs, info in p["work"]:
            ranges = blank.get((pi, st.sys), [])
            rows = {"up": [], "down": []}
            drawn = set()
            for n, side in pairs:
                if n.tie_cont or id(n) not in info:
                    continue
                if any(a <= n.x0 < b for a, b in ranges):
                    continue
                _, deg, rel, step, tl = info[id(n)]
                part = part_of(st, side)
                octv = jp_octave(step, tl, refs[part])
                rows[side].append((n, mark_text(deg, letters), rel, octv, line_color(st, part, colored, by_order)))
                drawn.add(id(n))
            for side, items in rows.items():
                draw_row(shape, ink, st, side, items, size * zoom)
                total += len(items)
                sure[pi] += len(items)

            # 橘色圈：Audiveris 沒把握的音、和弦可能少讀到一個音、讀到了卻分不出是哪一部的音
            placed = {id(n) for n, _ in pairs}
            lonely = {id(n) for n in lonely_heads(st)}
            for n in st.notes:
                if id(n) in drawn and n.grade < LOW_GRADE:
                    reason = "low"
                elif id(n) in drawn and id(n) in lonely:
                    reason = "chord"
                elif id(n) not in placed and not n.tie_cont and not any(a <= n.x0 < b for a, b in ranges):
                    reason = "voice"
                else:
                    continue
                flags[reason].append((pi + 1, bar_number(seq, pi, st.sys, n.x0)))
                marks.append((pi, ("circle", (n.cx, n.real_y), st.sp * 0.95), 0.7 * zoom))

            # 橘色框：整個小節沒讀到音符也沒讀到休止符，多半是漏認
            for m in seq:
                if m[0] != pi or m[1] != st.sys:
                    continue
                a, b = m[2], m[3]
                if any(a <= n.x0 < b for n in st.notes) or any(a <= x < b for x, _ in st.rests):
                    continue
                flags["empty"].append((pi + 1, m[5]))
                box = fitz.Rect(a + 0.4 * st.sp, st.top - 0.8 * st.sp, b - 0.4 * st.sp, st.bottom + 0.8 * st.sp)
                marks.append((pi, ("rect", box), 0.9 * zoom))
        shape.commit()

    chart_added = add_chart(doc[0], chart, log) if chart else None  # 數字寫好再放，才不會蓋到數字

    # 列印用的一份：只有數字，沒有橘色記號，給人印出來自己手寫補上
    if pdf_clean:
        clean = fitz.open("pdf", doc.tobytes())
        if total:
            add_notice(clean[0], NOTICE_CLEAN)
        clean.save(pdf_clean, garbage=3, deflate=True)
        clean.close()
    draw_marks(doc, marks)
    for pi, _, _ in marks:
        sure[pi] -= 1
    if total:
        add_notice(doc[0], NOTICE)
    doc.save(pdf_out, garbage=3, deflate=True)
    titles = {"low": "沒把握的音（橘色圈）",
              "chord": "和弦可能少讀到一個音（橘色圈）",
              "voice": "讀到了但分不出是哪一部、沒標數字的音（橘色圈）",
              "empty": "整個小節什麼都沒讀到、可能漏了音符（橘色框）"}
    for reason, where in flags.items():
        if where:
            log(f"{titles[reason]}：{len(where)} 個：" + "、".join(f"第 {b} 小節（第 {pg} 頁）" for pg, b in where))
    log(f"完成：{total} 個數字 → {pdf_out}")
    return dict(numbers=total, sure=sure, vocal=vocal_count, chart=chart_added, **{k: len(v) for k, v in flags.items()})


def main():
    ap = argparse.ArgumentParser(description="掃描的譜加簡譜（試作，需要 Audiveris）")
    ap.add_argument("pdf")
    ap.add_argument("-o", "--out")
    ap.add_argument("--omr", help="已經有的 Audiveris 結果（.omr），有給就不再跑 Audiveris")
    ap.add_argument("--audiveris", help="Audiveris.exe 的路徑")
    ap.add_argument("--size", type=float, default=8.0, help="數字大小（點），預設 8")
    ap.add_argument("--vocal", help="每一行第幾個譜表是人聲，例如 1,2（自動判斷錯時用）")
    ap.add_argument("--keep-key-change", action="store_true", help="轉調前後的小節也照標（預設留白）")
    ap.add_argument("--chart", help="第一頁左上角放升降記號對照圖，例如 --chart solfege-chart.png")
    ap.add_argument("--letters", action="store_true", help="寫英文字 d r m f s l t（預設寫數字）")
    ap.add_argument("--color", action="store_true", help="每一部不同顏色（預設都用藍色）")
    ap.add_argument("--fill", action="store_true",
                    help="音符是灰色網點印的：塗黑再辨識一次（時間多一倍），認到比較多才用")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    base = args.pdf.rsplit(".", 1)[0]
    out = args.out or base + "-簡譜.pdf"
    if args.omr:
        with open(args.omr, "rb") as f:
            omr = f.read()
    else:
        exe = find_audiveris(args.audiveris)
        if not exe:
            print("找不到 Audiveris：請安裝（https://github.com/Audiveris/audiveris/releases），"
                  "或用 --audiveris、環境變數 AUDIVERIS 指定 Audiveris.exe 的位置")
            return 1
        flat = base + "-拉平.pdf"
        if os.path.exists(flat):
            os.remove(flat)  # 上次留下的，不然會以為這次也有拉平
        omr = run_audiveris(exe, args.pdf, print, fill=args.fill, flat_pdf=flat,
                            hint="提醒：這份譜的音符是灰色網點印的，可能漏認很多音，可以加 --fill 再跑一次（時間多一倍）")
        if omr is None:
            print("Audiveris 沒有產生結果，可能這份 PDF 認不出樂譜")
            return 1
        with open(base + "-辨識.omr", "wb") as f:
            f.write(omr)
        if os.path.exists(flat):
            print(f"拉平過的譜：{flat}（之後要用 --omr 重標，譜要給這一份）")
            args.pdf = flat
    vocal = {int(v) for v in args.vocal.split(",")} if args.vocal else None
    clean = out.rsplit(".", 1)[0] + "-列印用.pdf"
    r = annotate_scan(args.pdf, out, omr, size=args.size, vocal_override=vocal,
                      blank_key_change=not args.keep_key_change, debug=args.debug, pdf_clean=clean, chart=args.chart,
                      letters=args.letters, colored=args.color)
    if r["numbers"]:
        print(f"列印用（沒有橘色記號）：{clean}")
    return 0 if r["numbers"] else 1


if __name__ == "__main__":
    sys.exit(main())
