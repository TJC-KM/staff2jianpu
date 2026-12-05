"""五線譜加簡譜：桌面版視窗（Windows、Mac 共用）。

打包成 exe／app 後，使用者點兩下開啟，先選好設定，再點手上的譜是哪一種、選 PDF 檔：
- 打譜軟體匯出的 PDF：staff2jianpu.py，幾秒就好
- 掃描或拍照的 PDF：一起打包的 Audiveris 先辨識音符，再用 scan2jianpu.py 標（每頁大約半分鐘）
也可以把 PDF 拖到程式圖示上開啟（Windows，當成打譜軟體匯出的 PDF）。
"""
import datetime
import hashlib
import json
import os
import queue
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
import webbrowser
from tkinter import filedialog, font as tkfont, ttk

import scan2jianpu
import staff2jianpu

APP_TITLE = "五線譜加簡譜"
VERSION = "v1.9"  # 發新版時跟標籤（git tag）、VERSION_DATE、網頁 index.html 的「最新版」一起改
VERSION_DATE = "2026 年 12 月 5 日"
SIZES = [("小", 7.0), ("中", 8.0), ("大", 9.0)]  # 數字大小（點）；網頁版 index.html 也有一份，要一起改
# 寫數字或英文字、藍色或彩色（選第二個 = 1）；網頁版 index.html 也有一份，要一起改
WRITE_AS = [("數字 1 2 3", 0), ("英文字 d r m", 1)]
COLOR_MODES = [("藍色", 0), ("彩色（每一部不同色）", 1)]
DEFAULT_SIZE = 8.0
FILL_TEXT = "音符是灰色小點點的：塗黑再認一次（時間多一倍）"  # 提醒的訊息也引用這幾個字
WEB = "jianpu.liming-tjc.org"
# 檢查新版：問 GitHub 的 Releases 最新發佈的是哪一版（預先發佈的不算），比這一版新就提醒、請他到網頁下載
RELEASE_API = "https://api.github.com/repos/TJC-KM/staff2jianpu/releases/latest"
DOWNLOAD_PAGE = f"https://{WEB}/#desktop"

# 顏色跟網頁版 index.html 一致
BG = "#fafafa"
CARD = "#ffffff"
TEXT = "#1a1a1a"
MUTED = "#555555"
LINE = "#dddddd"
BLUE = "#1a5fd0"
BLUE_DARK = "#164fb0"
BLUE_SOFT = "#eef4ff"
GREEN = "#0a7a2f"
RED = "#cc0000"
ORANGE = "#d97000"
WARN_BG = "#fff6d6"
TONE = {"busy": TEXT, "ok": GREEN, "bad": RED}


def chart_file():
    """升降記號對照圖：打包後在 PyInstaller 解開的資料夾裡，沒打包時在程式旁邊"""
    here = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "solfege-chart.png")


def audiveris_path():
    """電腦辨識的程式 Audiveris：打包時一起包進去（build.yml：Windows 在 _internal\\Audiveris，
    Mac 在 .app 的 Contents/Helpers），沒打包時（維護的人直接跑 app_gui.py）找環境變數 AUDIVERIS 或預設安裝位置"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        if sys.platform == "darwin":  # Mac 的 _MEIPASS 是 Contents/Frameworks
            exe = os.path.join(os.path.dirname(base), "Helpers", "Audiveris.app", "Contents", "MacOS", "Audiveris")
        else:
            exe = os.path.join(base, "Audiveris", "Audiveris.exe")
        if os.path.isfile(exe):
            return exe
    return scan2jianpu.find_audiveris(None)


def ascii_base():
    """路徑只有英文字的工作資料夾（ProgramData 底下的 Staff2Jianpu），每個 Windows 使用者都能建"""
    base = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "Staff2Jianpu")
    if base.isascii():
        return base
    return None


def ansi_ok(path):
    """路徑能不能用 Windows 的「系統語言編碼」寫出來。Audiveris（Java）的啟動程式只認得這種：
    寫不出來的字（英文 Windows 遇到「五線譜加簡譜」、中文 Windows 遇到簡體字）會說找不到 java.dll"""
    if sys.platform != "win32":
        return True
    import ctypes
    try:
        path.encode("cp%d" % ctypes.windll.kernel32.GetACP())
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def audiveris_needs_copy(exe):
    return exe is not None and not ansi_ok(exe) and ascii_base() is not None


def runnable_audiveris(exe, log=print):
    """Audiveris 的路徑系統編碼寫不出來時，複製一份到 ascii_base() 底下再從那裡執行（只有第一次要複製，約 165 MB）。
    資料夾連結（junction）沒有用：Java 會找回真正的路徑。複製不成功就照原路徑"""
    if not audiveris_needs_copy(exe):
        return exe
    base = ascii_base()
    folder = os.path.dirname(exe)
    source = folder + "|" + VERSION  # 同一個資料夾換成新版，要重新複製
    dest = os.path.join(base, "audiveris-" + hashlib.sha1(source.encode("utf-8")).hexdigest()[:10])
    copied = os.path.join(dest, os.path.basename(exe))
    marker = os.path.join(dest, "copied-from.txt")  # 複製完才寫，複製到一半被關掉的下次重來
    if os.path.isfile(marker):
        return copied
    log(f"第一次讀掃描的譜：把辨識程式複製到 {dest}")
    try:
        if os.path.isdir(dest):
            shutil.rmtree(dest)
        shutil.copytree(folder, dest)
        with open(marker, "w", encoding="utf-8") as f:
            f.write(folder + "\n" + VERSION + "\n")
    except OSError as e:
        log(f"複製辨識程式失敗：{e}")
        return exe
    remove_old_copies(base, dest, folder)
    return copied


def remove_old_copies(base, keep, folder):
    """用不到的複製品刪掉（每份約 165 MB）：同一個資料夾的舊版，和原來的資料夾已經不在的（程式搬家、刪掉了）"""
    for name in os.listdir(base):
        path = os.path.join(base, name)
        marker = os.path.join(path, "copied-from.txt")
        if path == keep or not name.startswith("audiveris-") or not os.path.isfile(marker):
            continue
        try:
            with open(marker, encoding="utf-8") as f:
                source = f.readline().strip()
            if source == folder or not os.path.isdir(source):
                shutil.rmtree(path)
        except OSError:
            pass


def ascii_temp():
    """Audiveris 的命令列也一樣：暫存資料夾（在使用者名稱底下）系統編碼寫不出來時，改用 ascii_base() 底下的 tmp"""
    if ansi_ok(tempfile.gettempdir()):
        return
    base = ascii_base()
    if base is None:
        return
    folder = os.path.join(base, "tmp")
    try:
        os.makedirs(folder, exist_ok=True)
        tempfile.tempdir = folder
    except OSError:
        pass


def output_path(pdf, suffix="-簡譜"):
    """同一個資料夾、檔名加「-簡譜」；已經有同名檔案就加 (2)、(3)…，不覆蓋。"""
    base = os.path.splitext(pdf)[0] + suffix
    out = base + ".pdf"
    k = 2
    while os.path.exists(out):
        out = f"{base} ({k}).pdf"
        k += 1
    return out


def open_path(path):
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.run(["open", path], check=False)
    else:
        subprocess.run(["xdg-open", path], check=False)


def version_numbers(tag):
    """「v1.5」→ (1, 5)；不是這種寫法的回傳 None"""
    parts = tag.strip().lstrip("vV").split(".")
    if not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def https_context():
    """連網的憑證：Mac 打包的程式找不到系統的憑證，用 certifi 帶的那份；Windows 用系統的"""
    if sys.platform == "darwin":
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    return ssl.create_default_context()


def latest_release(timeout=8):
    """GitHub 上最新發佈的版本：("v1.5", "2026 年 12 月 4 日")。連不上、回應看不懂會丟例外"""
    req = urllib.request.Request(RELEASE_API, headers={"Accept": "application/vnd.github+json",
                                                        "User-Agent": f"staff2jianpu-desktop/{VERSION}"})
    with urllib.request.urlopen(req, timeout=timeout, context=https_context()) as r:
        data = json.load(r)
    when = datetime.datetime.strptime(data["published_at"], "%Y-%m-%dT%H:%M:%SZ") + datetime.timedelta(hours=8)
    return data["tag_name"], f"{when.year} 年 {when.month} 月 {when.day} 日"


def newer_release():
    """有比這一版新的就回傳 (版本, 日期)；沒有新版、沒網路、GitHub 沒回應都回傳 None，不打擾使用者"""
    try:
        tag, date = latest_release()
    except Exception:  # 沒網路、逾時、GitHub 限制次數（同一個網路每小時 60 次）、回應格式變了
        return None
    new, mine = version_numbers(tag), version_numbers(VERSION)
    if new is None or mine is None or new <= mine:
        return None
    return tag, date


def scanned_problem(text):
    """打譜軟體那條路讀到掃描的譜：比對 staff2jianpu.problem_message() 的字
    （網頁版 index.html 的 scannedProblem() 也一樣），那邊的字改了要一起改，不然不會建議改用掃描的方式"""
    return "這份 PDF 是掃描或拍照的譜" in text or "可能是掃描的譜" in text


def score_problem_text(problem):
    """staff2jianpu 的訊息網頁版、桌面版共用；桌面版也能標掃描的譜，把「掃描的譜沒辦法」那幾句換掉"""
    if "這份 PDF 是掃描或拍照的譜" in problem:
        return "這份 PDF 是掃描或拍照的譜（整頁是圖片），沒有音符資料，用「打譜軟體匯出的 PDF」沒辦法標。"
    return problem.replace(staff2jianpu.SCORE_PDF_ONLY,
                           "請選打譜軟體（Finale、MuseScore 等）匯出的 PDF，或掃描、拍照存成的 PDF。")


def scan_open_problem(problem):
    """掃描的路打不開檔案時的說明：照片、不是 PDF 的訊息換成掃描譜的說法"""
    if problem.startswith("這是照片或圖片"):
        return "這是照片或圖片，不是 PDF。\n請先用手機的掃描功能、或「列印 → 存成 PDF」，把譜存成 PDF 再選。"
    if problem.startswith("這個檔案不是 PDF"):
        return "這個檔案不是 PDF。\n請選掃描或拍照存成的 PDF 檔（檔名結尾是 .pdf）。"
    return problem


def self_check(report):
    """打包後的自動檢查（build.yml 用 --check 呼叫）：對照圖、Audiveris 有沒有包進去、能不能執行，
    連不連得上網（檢查新版用）。結果寫到 report 檔，都正常回傳 0"""
    lines = []
    ok = True
    chart = chart_file()
    lines.append(f"對照圖：{chart}（{'有' if os.path.exists(chart) else '沒有'}）")
    if not os.path.exists(chart):
        ok = False
    exe = runnable_audiveris(audiveris_path(), lines.append)
    lines.append(f"Audiveris：{exe}")
    if exe is None:
        ok = False
    else:
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            r = subprocess.run([exe, "-help"], capture_output=True, text=True, errors="replace", timeout=300,
                               creationflags=no_window)
            output = (r.stdout or "") + (r.stderr or "")
            lines.append(f"Audiveris -help 結束碼 {r.returncode}，輸出開頭：{output[:300]}")
            if "-batch" not in output:
                ok = False
        except (OSError, subprocess.TimeoutExpired) as e:
            lines.append(f"Audiveris 執行失敗：{e}")
            ok = False
    # 檢查新版要連網：憑證沒包進去時連不上，視窗不會報錯、只是永遠不提醒，所以在這裡擋
    try:
        with urllib.request.urlopen(f"https://{WEB}/", timeout=20, context=https_context()) as r:
            lines.append(f"連網：{WEB} 回應 {r.status}（憑證正常）")
    except Exception as e:
        lines.append(f"連網：{WEB} 連不上：{e}")
        ok = False
    try:
        tag, date = latest_release(timeout=20)
        lines.append(f"GitHub 最新發佈：{tag}（{date}）")
    except Exception as e:  # GitHub 限制次數時也會查不到，不算打包有問題
        lines.append(f"GitHub 最新發佈：查不到（{e}）")
    lines.append("結果：" + ("正常" if ok else "有問題"))
    with open(report, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    if ok:
        return 0
    return 1


class FlatButton(tk.Label):
    """平面按鈕：Mac 的 tk.Button 不能改底色，用 Label 做，兩邊看起來一樣。
    primary：藍底白字；不是的話白底藍字藍框"""

    def __init__(self, parent, text, command, font, primary=True):
        super().__init__(parent, text=text, font=font, padx=16, pady=8, cursor="hand2",
                         highlightthickness=2)
        self.command = command
        self.primary = primary
        self.bind("<Button-1>", self.click)
        self.bind("<Enter>", self.enter)
        self.bind("<Leave>", self.leave)
        self.paint(False)

    def click(self, event):
        self.command()

    def enter(self, event):
        self.paint(True)

    def leave(self, event):
        self.paint(False)

    def paint(self, hover):
        if self.primary and hover:
            bg, fg, border = BLUE_DARK, "white", BLUE_DARK
        elif self.primary:
            bg, fg, border = BLUE, "white", BLUE
        elif hover:
            bg, fg, border = BLUE_SOFT, BLUE, BLUE
        else:
            bg, fg, border = CARD, BLUE, BLUE
        self.configure(bg=bg, fg=fg, highlightbackground=border, highlightcolor=border)


class KindCard(tk.Frame):
    """「您手上的譜是哪一種？」的一個選項：整張卡片都可以點，點了就選檔案"""

    def __init__(self, parent, title, sub, command, fonts, badge=None):
        super().__init__(parent, bg=CARD, padx=14, pady=10, cursor="hand2",
                         highlightthickness=2, highlightbackground=LINE, highlightcolor=LINE)
        self.command = command
        self.go = tk.Label(self, text="選擇 PDF 檔 ›", font=fonts["body"], bg=CARD, fg=BLUE)
        self.go.pack(side="right", padx=(10, 0))
        left = tk.Frame(self, bg=CARD)
        left.pack(side="left", fill="x", expand=True)
        top = tk.Frame(left, bg=CARD)
        top.pack(anchor="w")
        self.title = tk.Label(top, text=title, font=fonts["card"], bg=CARD, fg=TEXT)
        self.title.pack(side="left")
        self.badge = None
        if badge:
            self.badge = tk.Label(top, text=f" {badge} ", font=fonts["badge"], bg=ORANGE, fg="white")
            self.badge.pack(side="left", padx=(8, 0))
        self.sub = tk.Label(left, text=sub, font=fonts["small"], bg=CARD, fg=MUTED, justify="left", anchor="w")
        self.sub.pack(anchor="w", fill="x", pady=(2, 0))
        left.bind("<Configure>", self.wrap)
        self.plain = [self, left, top, self.title, self.sub, self.go]  # 滑過時一起變底色的
        for w in self.plain + [self.badge]:
            if w is not None:
                w.bind("<Button-1>", self.click)
                w.bind("<Enter>", self.enter)
                w.bind("<Leave>", self.leave)

    def wrap(self, event):
        self.sub.configure(wraplength=max(event.width - 4, 120))

    def click(self, event):
        self.command()

    def enter(self, event):
        self.paint(BLUE, BLUE_SOFT)

    def leave(self, event):
        self.paint(LINE, CARD)

    def paint(self, border, bg):
        self.configure(highlightbackground=border, highlightcolor=border)
        for w in self.plain:
            w.configure(bg=bg)


class App:
    def __init__(self, root, first_file=None):
        self.root = root
        self.q = queue.Queue()
        self.scan_lines = []  # 掃描的譜：annotate_scan 的紀錄（背景執行緒寫，做完才交給視窗）
        self.reading_since = None  # 電腦辨識開始的時間，畫面顯示已經等了多久
        self.reading_pages = 0
        self.reading_fill = False  # 勾了塗黑再辨識一次：時間多一倍
        self.reading_name = ""
        self.log_shown = False
        self.busy = False
        root.title(f"{APP_TITLE} {VERSION}")
        root.geometry("660x690")
        root.minsize(560, 675)  # 再窄「塗黑再認一次」那項就要換行，會擠到下面
        root.configure(bg=BG)

        family = {"win32": "Microsoft JhengHei UI", "darwin": "PingFang TC"}.get(sys.platform, "")
        if family:
            for name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont"):
                tkfont.nametofont(name).configure(family=family)
        self.fonts = {
            "title": tkfont.Font(family=family, size=22, weight="bold"),
            "head": tkfont.Font(family=family, size=15, weight="bold"),
            "card": tkfont.Font(family=family, size=16, weight="bold"),
            "body": tkfont.Font(family=family, size=14),
            "bold": tkfont.Font(family=family, size=14, weight="bold"),
            "small": tkfont.Font(family=family, size=12),
            "badge": tkfont.Font(family=family, size=10, weight="bold"),
            "log": tkfont.Font(family=family, size=11),
        }
        f = self.fonts

        frame = tk.Frame(root, bg=BG, padx=24, pady=16)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text=APP_TITLE, font=f["title"], bg=BG, fg=TEXT).pack(anchor="w")
        tk.Label(frame, text="在人聲五線譜的上下方標出簡譜數字。", font=f["body"], bg=BG, fg=MUTED).pack(anchor="w")
        # 視窗最下面寫版本和日期；打開時上網看有沒有新版，有的話換成提醒（show_update）
        self.foot = tk.Frame(frame, bg=BG)
        self.foot.pack(side="bottom", fill="x", pady=(8, 0))
        self.version_label = tk.Label(self.foot, text=f"這是 {VERSION_DATE}的版本（{VERSION}），有新版時這裡會提醒。\n"
                                                      f"標得不對時，先到 {WEB} 看有沒有新版。",
                                      font=f["small"], bg=BG, fg=MUTED, justify="left")
        self.version_label.pack(anchor="w")

        # 第一頁選設定、選譜的種類；第二頁顯示處理中、結果（一個畫面只做一件事）
        self.page_choose = tk.Frame(frame, bg=BG)
        self.page_result = tk.Frame(frame, bg=BG)
        self.build_choose(self.page_choose)
        self.build_result(self.page_result)
        self.show_page(self.page_choose)

        root.after(100, self.poll)
        threading.Thread(target=self.check_update, daemon=True).start()
        if first_file:
            root.after(300, lambda: self.start(first_file))

    # 畫面

    def build_choose(self, page):
        f = self.fonts
        tk.Label(page, text="① 先選好設定", font=f["head"], bg=BG, fg=TEXT).pack(anchor="w", pady=(0, 6))
        box = tk.Frame(page, bg=CARD, padx=14, pady=8, highlightthickness=1, highlightbackground=LINE)
        box.pack(fill="x")
        self.size = tk.DoubleVar(value=DEFAULT_SIZE)
        row_size = tk.Frame(box, bg=CARD)
        row_size.pack(anchor="w")
        tk.Label(row_size, text="數字大小：", font=f["body"], bg=CARD, fg=TEXT).pack(side="left")
        for label, value in SIZES:
            tk.Radiobutton(row_size, text=label, value=value, variable=self.size, font=f["body"],
                           bg=CARD, activebackground=CARD, highlightthickness=0).pack(side="left", padx=(0, 8))
        self.letters = tk.IntVar(value=0)
        self.small_choice(box, "寫成：", WRITE_AS, self.letters)
        self.colored = tk.IntVar(value=0)
        self.small_choice(box, "顏色：", COLOR_MODES, self.colored)
        self.blank = tk.BooleanVar(value=True)
        tk.Checkbutton(box, text="轉調的小節和前一小節留白（自己手寫）", variable=self.blank, font=f["body"],
                       bg=CARD, activebackground=CARD, highlightthickness=0).pack(anchor="w")
        self.chart = tk.BooleanVar(value=False)
        tk.Checkbutton(box, text="第一頁左上角附上升降記號對照圖", variable=self.chart, font=f["body"],
                       bg=CARD, activebackground=CARD, highlightthickness=0).pack(anchor="w")
        self.fill = tk.BooleanVar(value=False)
        self.fill_box = tk.Checkbutton(box, text=FILL_TEXT, variable=self.fill, font=f["body"], justify="left",
                                       bg=CARD, activebackground=CARD, highlightthickness=0)
        self.fill_box.pack(anchor="w")
        box.bind("<Configure>", self.wrap_fill)

        tk.Label(page, text="② 您手上的譜是哪一種？", font=f["head"], bg=BG, fg=TEXT).pack(anchor="w", pady=(16, 6))
        # 兩個功能分開兩張卡片（負責人決定新功能另做按鈕，不塞進原本的「選擇 PDF 檔」）
        KindCard(page, "打譜軟體匯出的 PDF", "Finale、MuseScore 等匯出的。幾秒就標好",
                 self.choose, f).pack(fill="x")
        KindCard(page, "掃描或拍照的 PDF", "電腦辨識音符再標，每頁大約半分鐘",
                 self.choose_scan, f, badge="試用").pack(fill="x", pady=(8, 0))
        tk.Label(page, text="不確定是哪一種？先選第一個試試，是掃描的譜會提醒您。", font=f["small"],
                 bg=BG, fg=MUTED).pack(anchor="w", pady=(6, 0))

    def small_choice(self, box, title, choices, variable):
        """一排小字的單選（寫數字或英文字、藍色或彩色）"""
        f = self.fonts
        row = tk.Frame(box, bg=CARD)
        row.pack(anchor="w")
        tk.Label(row, text=title, font=f["small"], bg=CARD, fg=TEXT).pack(side="left")
        for label, value in choices:
            tk.Radiobutton(row, text=label, value=value, variable=variable, font=f["small"],
                           bg=CARD, activebackground=CARD, highlightthickness=0).pack(side="left", padx=(0, 6))

    def build_result(self, page):
        f = self.fonts
        # 由下往上排：按鈕、詳細紀錄在最下面，結果區佔剩下的空間（視窗小的時候結果區先縮）
        bottom = tk.Frame(page, bg=BG)
        bottom.pack(side="bottom", fill="x")
        self.btn_row = tk.Frame(bottom, bg=BG)
        self.btn_row.pack(fill="x", pady=(4, 0))
        self.again = FlatButton(bottom, "‹ 再標一份", self.back, f["body"], primary=False)
        self.log_toggle = tk.Label(bottom, text="▸ 詳細紀錄", font=f["log"], bg=BG, fg=MUTED, cursor="hand2")
        self.log_toggle.pack(anchor="w", pady=(10, 0))
        self.log_toggle.bind("<Button-1>", self.toggle_log)
        self.log = tk.Text(bottom, height=5, font=f["log"], relief="flat", bg="#f0f0f0", fg=MUTED,
                           wrap="char", state="disabled", padx=8, pady=6)

        self.bar = ttk.Progressbar(page, mode="determinate", maximum=1.0)
        self.result = tk.Text(page, height=6, font=f["body"], relief="flat", bg=BG, fg=TEXT, wrap="char",
                              state="disabled", cursor="arrow", highlightthickness=0, padx=0, pady=4,
                              spacing1=2, spacing3=2)
        self.result.pack(fill="both", expand=True, pady=(4, 0))
        self.result.tag_configure("busy", font=f["head"], foreground=TEXT, spacing3=6)
        self.result.tag_configure("ok", font=f["head"], foreground=GREEN, spacing3=6)
        self.result.tag_configure("bad", font=f["head"], foreground=RED, spacing3=6)
        self.result.tag_configure("body", font=f["body"], foreground=TEXT)
        self.result.tag_configure("file", font=f["bold"], foreground=TEXT)
        self.result.tag_configure("muted", font=f["small"], foreground=MUTED, lmargin1=20, lmargin2=20)
        self.result.tag_configure("item", font=f["body"], foreground=TEXT, lmargin1=8, lmargin2=26)
        self.result.tag_configure("warn", font=f["small"], foreground="#7a4f00", background=WARN_BG)

    def show_page(self, page):
        for p in (self.page_choose, self.page_result):
            if p is not page:
                p.pack_forget()
        page.pack(fill="both", expand=True, pady=(14, 0))

    def back(self):
        self.show_page(self.page_choose)

    def toggle_log(self, event=None):
        self.log_shown = not self.log_shown
        if self.log_shown:
            self.log_toggle.configure(text="▾ 詳細紀錄")
            self.log.pack(fill="x", pady=(2, 0))
        else:
            self.log_toggle.configure(text="▸ 詳細紀錄")
            self.log.pack_forget()

    def write_log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def show_status(self, title, tone, rows=None):
        """結果區：第一行標題（tone：busy 處理中、ok 完成、bad 失敗），rows 每項 (文字, 樣式)，
        樣式：body 一般、file 檔名、muted 灰色小字（檔名下面的說明）、item 條列、warn 黃底提醒"""
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("end", title + "\n", tone)
        if rows:
            for text, tag in rows:
                self.result.insert("end", text + "\n", tag)
        self.result.configure(state="disabled")

    def set_buttons(self, buttons):
        """結果區下面的按鈕，buttons 每項 (文字, 按了做什麼)；第一個是藍底的"""
        for w in self.btn_row.winfo_children():
            w.destroy()
        for i, (label, command) in enumerate(buttons):
            b = FlatButton(self.btn_row, label, command, self.fonts["body"], primary=(i == 0))
            b.pack(side="left", padx=(0, 10))

    def set_busy(self, busy, mode="determinate"):
        """處理中：換到第二頁、顯示進度條，按鈕和「再標一份」先藏起來"""
        self.busy = busy
        if busy:
            self.show_page(self.page_result)
            self.set_buttons([])
            self.again.pack_forget()
            self.bar.configure(mode=mode, value=0)
            self.bar.pack(fill="x", pady=(4, 8), before=self.result)
            if mode == "indeterminate":
                self.bar.start(15)
        else:
            self.bar.stop()
            self.bar.pack_forget()
            self.again.pack(anchor="w", pady=(10, 0), before=self.log_toggle)

    def dialog(self, title, text, buttons, tone="bad"):
        """大字的提示框（系統的提示框字太小），回傳按了第幾個按鈕；按 Esc 或右上角關掉當成最後一個"""
        return Dialog(self, title, text, buttons, tone).choice

    def wrap_fill(self, event):
        """塗黑那一項字比較長，照框的寬度換行，不然左邊的勾勾會被切掉"""
        self.fill_box.configure(wraplength=max(event.width - 60, 150))

    def read_options(self):
        """視窗上的設定在這裡讀好再交給背景執行緒：背景執行緒不碰 tkinter"""
        return {"size": self.size.get(), "blank": self.blank.get(), "chart": self.chart.get(),
                "letters": self.letters.get() == 1, "colored": self.colored.get() == 1, "fill": self.fill.get()}

    # 打譜軟體匯出的 PDF

    def choose(self):
        path = filedialog.askopenfilename(title="選擇打譜軟體匯出的 PDF", filetypes=[("PDF 檔", "*.pdf")])
        if path:
            self.start(path)

    def start(self, path):
        self.clear_log()
        self.set_busy(True)
        self.show_status("處理中…", "busy", [(f"〈{os.path.basename(path)}〉", "body")])
        out = output_path(path)
        threading.Thread(target=self.work, args=(path, out, self.read_options()), daemon=True).start()

    def work(self, path, out, options):
        chart = None
        chart_missing = False
        if options["chart"]:
            chart = chart_file()
            if not os.path.exists(chart):
                chart = None
                chart_missing = True
        try:
            result = staff2jianpu.annotate(
                path, out, size=options["size"], blank_key_change=options["blank"], chart=chart,
                letters=options["letters"], colored=options["colored"],
                log=lambda t: self.q.put(("log", t)),
                progress=lambda f, t: self.q.put(("progress", (f, t))))
            result["chart_missing"] = chart_missing
            self.q.put(("done", (path, out, result)))
        except Exception as e:  # 壞掉的 PDF、加密的 PDF、檔案被別的程式開著…
            self.q.put(("error", f"{type(e).__name__}: {e}"))

    def finish(self, path, out, result):
        self.set_busy(False)
        problem = staff2jianpu.problem_message(result)
        scanned = bool(problem) and scanned_problem(problem)
        if problem and result.get("chart") is True:
            # 標不出數字（掃描的譜等），但對照圖放上去了：照樣留檔，不跳提示框
            named = output_path(path, "-對照圖")
            os.replace(out, named)
            rows = [(f"存成：{os.path.basename(named)}", "body"), ("", "body"),
                    ("簡譜數字沒有標：", "body"), (score_problem_text(problem), "body")]
            buttons = [("打開結果", lambda: open_path(named)),
                       ("打開所在資料夾", lambda: open_path(os.path.dirname(named)))]
            if scanned:
                rows.append(("要標簡譜數字，請按「改用掃描的方式標」。", "warn"))
                buttons.append(("改用掃描的方式標", lambda: self.start_scan(path)))
            self.show_status("已經在第一頁左上角加上升降記號對照圖", "ok", rows)
            self.set_buttons(buttons)
            return
        if problem:
            try:
                os.remove(out)  # 沒標出東西的檔案不留
            except OSError:
                pass
            text = score_problem_text(problem)
            if result.get("chart") is False:
                text += "\n（第一頁左上角也沒有空位放升降記號對照圖。）"
            rows = [(text, "body")]
            if scanned:
                self.show_status("沒有標出簡譜：這是掃描的譜", "bad", rows)
                self.set_buttons([("改用掃描的方式標", lambda: self.start_scan(path))])
                ask = (text + "\n\n要改用「掃描或拍照的 PDF」標嗎？電腦會先辨識音符再標，每頁大約半分鐘；"
                       "辨識可能有錯，標好後要對照五線譜確認。")
                if self.dialog("這是掃描或拍照的譜", ask, ["改用掃描的方式標", "不用了"], tone="busy") == 0:
                    self.start_scan(path)
                return
            self.show_status("沒有標出簡譜", "bad", rows)
            self.dialog("沒有標出簡譜", text, ["知道了"])
            return
        rows = [(f"存成：{os.path.basename(out)}", "body")]
        hand = [k for k in result["key_changes"] if k["notes"] > 0]  # 兩小節都是休止符的不用補
        if hand and result["blank_key_change"]:
            rows.append(("轉調留白、要自己手寫：", "body"))
            rows += [(f"・第 {k['before']}–{k['at']} 小節（第 {k['page']} 頁）", "item") for k in hand]
        if result["chart_missing"]:
            rows.append(("找不到升降記號對照圖的檔案，這次沒有加上。請重新下載程式。", "warn"))
        elif result.get("chart") is False:
            rows.append(("第一頁左上角沒有空位，沒有加上升降記號對照圖。", "warn"))
        self.show_status(f"完成！標了 {result['numbers']} 個數字", "ok", rows)
        self.set_buttons([("打開結果", lambda: open_path(out)),
                          ("打開所在資料夾", lambda: open_path(os.path.dirname(out)))])

    # 掃描或拍照的 PDF

    def choose_scan(self):
        if self.no_audiveris():
            return
        path = filedialog.askopenfilename(title="選擇掃描或拍照的 PDF", filetypes=[("PDF 檔", "*.pdf")])
        if path:
            self.start_scan(path)

    def no_audiveris(self):
        """找不到電腦辨識的程式就說明、回傳 True"""
        if audiveris_path():
            return False
        self.dialog("這一版沒辦法讀掃描的譜",
                    f"找不到電腦辨識的程式（Audiveris）。\n請到 {WEB} 重新下載桌面版，"
                    "或在網頁上選「掃描或拍照的 PDF」送出。", ["知道了"])
        return True

    def start_scan(self, path):
        if self.no_audiveris():
            return
        self.clear_log()
        self.set_busy(True, mode="indeterminate")
        self.reading_name = os.path.basename(path)
        options = self.read_options()
        self.reading_fill = options["fill"]
        self.show_status("準備電腦辨識…", "busy", [(f"〈{self.reading_name}〉", "body")])
        threading.Thread(target=self.scan_work, args=(path, audiveris_path(), options), daemon=True).start()

    def scan_log(self, text):
        self.scan_lines.append(text)
        self.q.put(("log", text))

    def scan_work(self, path, exe, options):
        self.scan_lines = []
        try:
            doc, problem = staff2jianpu.open_pdf(path)
            if doc is None:
                self.q.put(("scan-fail", scan_open_problem(problem)))
                return
            pages = doc.page_count
            doc.close()
            if audiveris_needs_copy(exe):
                self.q.put(("scan-prepare", None))
            exe = runnable_audiveris(exe, self.scan_log)
            ascii_temp()
            self.q.put(("scan-reading", pages))
            started = time.time()
            limit = 120 + 60 * pages
            try:
                omr = scan2jianpu.run_audiveris(exe, path, self.scan_log, timeout=limit, fill=options["fill"],
                                                hint=f"提醒：這份譜的音符是灰色小點點印的，電腦可能漏認很多音。"
                                                     f"可以勾選「{FILL_TEXT}」再轉一次。")
            except subprocess.TimeoutExpired:
                self.q.put(("scan-fail", f"電腦辨識太久（超過 {limit // 60} 分鐘），沒有完成。\n"
                                         "可以把這份譜傳給維護的人看看。"))
                return
            except OSError as e:
                self.q.put(("scan-fail", "電腦辨識的程式沒辦法執行。\n"
                                         f"請到 {WEB} 重新下載桌面版，或在網頁上選「掃描或拍照的 PDF」送出。\n\n"
                                         f"（給維護的人看的訊息：{e}）"))
                return
            if omr is None:
                text = "電腦認不出這份譜。可能不是五線譜，或掃描得太模糊、太斜。"
                if time.time() - started < 8:  # 正常辨識一頁也要十幾秒，太快結束多半是程式根本沒跑起來
                    text += ("\n\n如果每一份掃描的譜都這樣，可能是電腦辨識的程式沒辦法在這台電腦執行，"
                             "請在網頁上選「掃描或拍照的 PDF」送出。")
                self.q.put(("scan-fail", text))
                return
            self.q.put(("scan-marking", None))
            chart = None
            chart_missing = False
            if options["chart"]:
                chart = chart_file()
                if not os.path.exists(chart):
                    chart = None
                    chart_missing = True
            marked = output_path(path, "-簡譜-橘框標記")
            clean = output_path(path, "-簡譜-列印用")
            r = scan2jianpu.annotate_scan(path, marked, omr, size=options["size"],
                                          blank_key_change=options["blank"], log=self.scan_log,
                                          pdf_clean=clean, chart=chart,
                                          letters=options["letters"], colored=options["colored"])
            if not r["numbers"]:
                for p in (marked, clean):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                self.q.put(("scan-fail", "沒有讀到人聲的音符，沒辦法標。\n可以把這份譜傳給維護的人看看。"))
                return
            r["chart_missing"] = chart_missing
            self.q.put(("scan-done", (marked, clean, r, scan2jianpu.user_notes(self.scan_lines))))
        except Exception as e:
            self.q.put(("error", f"{type(e).__name__}: {e}"))

    def show_reading(self):
        """電腦辨識中：每秒更新已經等了多久"""
        sec = int(time.time() - self.reading_since)
        per_page = "一分鐘" if self.reading_fill else "半分鐘"
        self.show_status(f"電腦辨識中…已經 {sec // 60} 分 {sec % 60:02d} 秒", "busy", [
            (f"〈{self.reading_name}〉共 {self.reading_pages} 頁，每頁大約{per_page}。", "body"),
            ("辨識完會接著標簡譜，請稍等，不要關掉視窗。", "muted")])

    def finish_scan(self, marked, clean, r, notes):
        self.set_busy(False)
        marks = r["low"] + r["chord"] + r["voice"] + r["empty"]
        rows = [(os.path.basename(marked), "file")]
        if marks:
            rows.append(("有橘色記號：橘色圈、橘色框起來的地方電腦最沒把握，請對照五線譜確認。", "muted"))
        else:
            rows.append(("核對用。這次電腦沒有特別沒把握的地方，所以沒有橘色記號。", "muted"))
        rows.append((os.path.basename(clean), "file"))
        rows.append(("沒有橘色記號，方便印出來，自己手寫補上、改正。", "muted"))
        if notes:
            rows.append(("要核對、自己手寫的地方：", "body"))
            rows += [("・" + t, "item") for t in notes]
        if r["chart_missing"]:
            rows.append(("找不到升降記號對照圖的檔案，這次沒有加上。請重新下載程式。", "warn"))
        elif r["chart"] is False:
            rows.append(("第一頁左上角沒有空位，沒有加上升降記號對照圖。", "warn"))
        rows.append(("電腦辨識可能有錯，請對照五線譜確認。", "warn"))
        self.show_status(f"完成！標了 {r['numbers']} 個數字，存成兩份：", "ok", rows)
        self.set_buttons([("打開核對用的", lambda: open_path(marked)),
                          ("打開列印用的", lambda: open_path(clean)),
                          ("打開所在資料夾", lambda: open_path(os.path.dirname(marked)))])

    def check_update(self):
        """背景執行緒：上網看有沒有新版（最多等 8 秒，不擋畫面）"""
        found = newer_release()
        if found:
            self.q.put(("update", found))

    def show_update(self, tag, date):
        """視窗最下面換成新版提醒，按「下載新版」打開網頁的電腦版下載區"""
        f = self.fonts
        self.version_label.pack_forget()
        bar = tk.Frame(self.foot, bg=WARN_BG, padx=12, pady=8, highlightthickness=1, highlightbackground=ORANGE)
        bar.pack(fill="x")
        FlatButton(bar, "下載新版", lambda: webbrowser.open(DOWNLOAD_PAGE), f["body"]).pack(side="right")
        tk.Label(bar, text="有新版了，請重新下載", font=f["bold"], bg=WARN_BG, fg=TEXT).pack(anchor="w")
        tk.Label(bar, text=f"最新是 {date}的 {tag}", font=f["small"], bg=WARN_BG, fg=TEXT).pack(anchor="w")

    # 背景執行緒的消息

    def poll(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "log":
                    self.write_log(data)
                elif kind == "progress":
                    fraction, text = data
                    self.bar.configure(value=fraction)
                    self.show_status(f"處理中…（{int(fraction * 100)}%）", "busy", [(text, "body")])
                elif kind == "done":
                    self.finish(*data)
                elif kind == "update":
                    self.show_update(*data)
                elif kind == "scan-prepare":
                    self.show_status("第一次讀掃描的譜，準備辨識程式…", "busy", [
                        (f"〈{self.reading_name}〉", "body"),
                        ("只有第一次要準備，大約要等一分鐘，請不要關掉視窗。", "muted")])
                elif kind == "scan-reading":
                    self.reading_pages = data
                    self.reading_since = time.time()
                    self.show_reading()
                elif kind == "scan-marking":
                    self.reading_since = None
                    self.show_status("標簡譜中…", "busy", [(f"〈{self.reading_name}〉", "body")])
                elif kind == "scan-done":
                    self.reading_since = None
                    self.finish_scan(*data)
                elif kind == "scan-fail":
                    self.reading_since = None
                    self.set_busy(False)
                    self.show_status("沒有標出簡譜", "bad", [(data, "body")])
                    self.dialog("沒有標出簡譜", data, ["知道了"])
                elif kind == "error":
                    self.reading_since = None
                    self.set_busy(False)
                    self.show_status("沒有成功", "bad", [("處理失敗，請把這份譜傳給維護的人看看。", "body")])
                    self.dialog("處理失敗", "請把這份譜傳給維護的人看看。\n\n"
                                f"（給維護的人看的訊息：{data}）", ["知道了"])
        except queue.Empty:
            pass
        if self.reading_since is not None:
            self.show_reading()
        self.root.after(200, self.poll)


def wrapped_lines(text, font, width):
    """文字照字換行（Text 的 wrap="char"）、每行最寬 width 像素時要幾行"""
    lines = 0
    for paragraph in text.split("\n"):
        lines += 1
        used = 0
        for ch in paragraph:
            w = font.measure(ch)
            if used + w > width and used > 0:
                lines += 1
                used = 0
            used += w
    return lines


class Dialog:
    """大字的提示框：標題、說明、一到兩個大按鈕（第一個藍底）"""

    def __init__(self, app, title, text, buttons, tone):
        self.choice = len(buttons) - 1
        f = app.fonts
        root = app.root
        self.win = tk.Toplevel(root)
        self.win.title(APP_TITLE)
        self.win.configure(bg=CARD, padx=26, pady=22)
        self.win.resizable(False, False)
        self.win.transient(root)
        tk.Label(self.win, text=title, font=f["head"], bg=CARD, fg=TONE[tone], justify="left",
                 wraplength=440).pack(anchor="w")
        chars = 440 // f["body"].measure("0")
        body = tk.Text(self.win, width=chars, font=f["body"], bg=CARD, fg=TEXT, wrap="char", relief="flat",
                       borderwidth=0, highlightthickness=0, cursor="arrow")
        body.insert("1.0", text)
        body.configure(height=wrapped_lines(text, f["body"], chars * f["body"].measure("0")), state="disabled")
        body.pack(anchor="w", pady=(10, 18))
        for i, label in enumerate(buttons):
            b = FlatButton(self.win, label, self.picker(i), f["body"], primary=(i == 0))
            b.pack(fill="x", pady=(0, 8))
        self.win.bind("<Escape>", lambda e: self.win.destroy())
        self.win.bind("<Return>", lambda e: self.pick(0))
        self.win.update_idletasks()
        x = root.winfo_rootx() + (root.winfo_width() - self.win.winfo_width()) // 2
        y = root.winfo_rooty() + (root.winfo_height() - self.win.winfo_height()) // 3
        self.win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.win.grab_set()
        self.win.focus_set()
        root.wait_window(self.win)

    def picker(self, i):
        return lambda: self.pick(i)

    def pick(self, i):
        self.choice = i
        self.win.destroy()


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--check":
        sys.exit(self_check(sys.argv[2]))
    # 拖到圖示上的檔案不管副檔名都收，不是 PDF 的由 annotate() 檢查、跳提示
    first = sys.argv[1] if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]) else None
    root = tk.Tk()
    App(root, first)
    root.mainloop()


if __name__ == "__main__":
    main()
