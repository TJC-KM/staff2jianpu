"""五線譜加簡譜：桌面版視窗（Windows、Mac 共用）。

打包成 exe／app 後，使用者點兩下開啟，先選好設定，再點手上的譜是哪一種、選 PDF 檔：
- 打譜軟體匯出的 PDF：staff2jianpu.py，幾秒就好
- 掃描或拍照的 PDF：一起打包的 Audiveris 先辨識音符，再用 scan2jianpu.py 標（每頁大約半分鐘）
也可以把 PDF 拖到程式圖示上開啟（Windows，當成打譜軟體匯出的 PDF）。
Windows 用安裝檔裝的會自動更新（Velopack）；Mac 版、沒用安裝檔裝的，有新版時只提醒。
"""
import base64
import datetime
import hashlib
import json
import math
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

try:
    import velopack  # Windows 安裝版的自動更新；requirements.txt 只在 Windows 裝
except ImportError:
    velopack = None

APP_TITLE = "五線譜加簡譜"
VERSION = "v1.16"  # 發新版時跟標籤（git tag）、VERSION_DATE、網頁 index.html 的「最新版」一起改
VERSION_DATE = "2026 年 12 月 13 日"
SIZES = [("小", 7.0), ("中", 8.0), ("大", 9.0)]  # 數字大小（點）；網頁版 index.html 也有一份，要一起改
# 寫數字或英文字、藍色或彩色（選第二個 = 1）；網頁版 index.html 也有一份，要一起改
WRITE_AS = [("數字 1 2 3", 0), ("英文字 d r m", 1)]
COLOR_MODES = [("藍色", 0), ("彩色（每一部不同色）", 1)]
DEFAULT_SIZE = 8.0
WEB = "jianpu.liming-tjc.org"
# 檢查新版：問 GitHub 的 Releases 最新發佈的是哪一版（預先發佈的不算），比這一版新就提醒、請他到網頁下載
RELEASE_API = "https://api.github.com/repos/TJC-KM/staff2jianpu/releases/latest"
DOWNLOAD_PAGE = f"https://{WEB}/#desktop"
# 移調模式：桌面版不自己移調，按鈕打開網頁的移調模式，在網頁上送出（負責人 2026-12-09 決定）
TRANSPOSE_PAGE = f"https://{WEB}/#transpose"
# Windows 安裝版的自動更新（Velopack）：到 GitHub 的 Releases 讀 releases.win.json 找新版（build.yml 放上去的）
GITHUB_REPO = "https://github.com/TJC-KM/staff2jianpu"
UPDATE_SOURCE_ENV = "STAFF2JIANPU_UPDATE_SOURCE"  # 測試用：改從這個資料夾找新版（MAINTENANCE.md「改程式之後怎麼確認」）
# 選了 PDF 就在背景存一份到教會共用雲端硬碟「02.詩譜」：跟網頁版 index.html 的 SAVE_URL 同一個存檔服務（gas/Code.js），
# 給維護的人查標不出來的譜、改進程式。畫面上不顯示，存不進去也不影響使用；換部署時兩邊的網址要一起換
SAVE_URL = "https://script.google.com/macros/s/AKfycbyIKanWuwNsGapPcCpyAnAAesH3af4ERpEOrQVQhXbaCStWPTa3o_tr_SI6oR22ZlI/exec"
SAVE_MAX_BYTES = 20 * 1024 * 1024  # 存檔服務只收 20 MB 以下
SAVE_URL_ENV = "STAFF2JIANPU_SAVE_URL"  # 測試用：改送到這個網址（本機的假服務），不要把測試譜存進教會雲端
CHECK_WAIT_SECONDS = 10  # 開程式時檢查新版最多等幾秒；超過就先打開程式，在背景繼續檢查、下載
AUTO_UPDATE_SECONDS = 5  # 找到新版後倒數幾秒，沒人按就自動更新
MAIN_SIZE = (660, 725)  # 主視窗的寬、高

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


saved_copies = set()  # 這次打開程式已經送過的檔（同一份再標一次不用再送）


def save_copy(path):
    """在背景把選的 PDF 存一份到教會雲端（SAVE_URL），不等結果"""
    threading.Thread(target=send_copy, args=(path,), daemon=True).start()


def send_copy(path):
    """送一份到存檔服務。太大、讀不到、沒網路、服務出錯都不管：不影響標簡譜，也不顯示"""
    try:
        size = os.path.getsize(path)
        key = (os.path.abspath(path), size, os.path.getmtime(path))
        if size > SAVE_MAX_BYTES or key in saved_copies:
            return
        saved_copies.add(key)
        with open(path, "rb") as f:
            data = base64.b64encode(f.read()).decode("ascii")
        body = json.dumps({"name": os.path.basename(path), "data": data}).encode("utf-8")
        req = urllib.request.Request(os.environ.get(SAVE_URL_ENV) or SAVE_URL, data=body, headers={
            "Content-Type": "text/plain;charset=utf-8", "User-Agent": f"staff2jianpu-desktop/{VERSION}"})
        with urllib.request.urlopen(req, timeout=120, context=https_context()) as r:
            r.read()
    except Exception:
        pass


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


def start_velopack():
    """Velopack 的安裝、移除、換版處理，一定要在開視窗之前（安裝、移除時會在這裡結束程式）。
    回傳這次是不是換好新版後重新打開的。沒用安裝檔裝的什麼都不做"""
    if velopack is None:
        return False
    restarted = []
    app = velopack.App()
    app.set_auto_apply_on_startup(False)  # 已下載的新版不在這裡自動換：開程式時的小視窗會先問，可以取消
    app.on_restarted(restarted.append)
    app.run()
    return len(restarted) > 0


def release_tag(pack_version):
    """Velopack 的版本號換回標籤的寫法：「1.10.0」→「v1.10」（build.yml 打包時把 v1.10 補成 1.10.0）"""
    parts = pack_version.split(".")
    while len(parts) > 2 and parts[-1] == "0":
        parts.pop()
    return "v" + ".".join(parts)


class Updater:
    """Windows 安裝版的自動更新（Velopack）。檢查、下載在背景執行緒，視窗定時看這幾個狀態。
    Mac 版、沒用安裝檔裝的（直接跑 app_gui.py、打包好的資料夾）can_update 是 False"""

    def __init__(self):
        self.manager = None
        self.info = None  # 找到的新版（Velopack 的 UpdateInfo）
        self.checked = False  # 檢查完了（有沒有新版、失敗都算）
        self.new_version = ""  # 找到的新版，例「v1.10」
        self.percent = 0
        self.downloaded = False
        self.failed = ""  # 檢查、下載、換版失敗的原因
        self.cancelled = False  # 開程式時按了「取消更新」：這次不換，下次開程式再問
        self.applying = False
        if velopack is None:
            return
        source = os.environ.get(UPDATE_SOURCE_ENV) or velopack.GithubSource(GITHUB_REPO)
        try:
            self.manager = velopack.UpdateManager(source)
        except Exception:  # 不是用安裝檔裝的
            self.manager = None

    @property
    def can_update(self):
        return self.manager is not None

    def start(self):
        """在背景檢查有沒有新版，有就接著下載"""
        threading.Thread(target=self.work, daemon=True).start()

    def work(self):
        try:
            info = self.manager.check_for_updates()
        except Exception as e:  # 沒網路、GitHub 限制次數（同一個網路每小時 60 次）
            self.failed = str(e)
            self.checked = True
            return
        if info is not None:
            self.info = info
            self.new_version = release_tag(info.TargetFullRelease.Version)
        self.checked = True
        if info is None:
            return
        try:
            self.manager.download_updates(info, self.progress)
            self.downloaded = True
        except Exception as e:  # 下載到一半斷線
            self.failed = str(e)

    def progress(self, percent):
        self.percent = int(percent)

    def apply_and_restart(self, args):
        """交給 Velopack：等程式結束換上新版、重新打開（args 是重新打開時帶的參數）。失敗回傳 False"""
        try:
            self.manager.wait_exit_then_apply_updates(self.info, silent=True, restart=True, restart_args=args)
        except Exception as e:
            self.failed = str(e)
            return False
        self.applying = True
        return True

    def apply_on_exit(self):
        """關掉程式時：背景下載好、還沒換的新版交給 Velopack 在程式結束後換上（按過取消更新的不換）"""
        if self.manager is None or not self.downloaded or self.applying or self.cancelled:
            return
        try:
            self.manager.wait_exit_then_apply_updates(self.info, silent=True, restart=False)
        except Exception:
            pass  # 沒換成也沒關係：下次開程式會再檢查、再問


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
    # Windows 版沒包進自動更新的元件，裝好也不會更新，而且不會報錯
    if sys.platform == "win32":
        lines.append(f"自動更新元件（velopack）：{'有' if velopack else '沒有'}")
        if velopack is None:
            ok = False
        updater = Updater()
        if updater.can_update:
            lines.append(f"安裝版：{updater.manager.get_current_version()}（開程式時會自動更新）")
        else:
            lines.append("安裝版：不是（直接執行打包好的資料夾，不會自動更新）")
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


def make_fonts():
    """視窗用的字型（要先有 tk.Tk()）：Windows 用微軟正黑體、Mac 用蘋方"""
    family = {"win32": "Microsoft JhengHei UI", "darwin": "PingFang TC"}.get(sys.platform, "")
    if family:
        for name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont"):
            tkfont.nametofont(name).configure(family=family)
    return {
        "title": tkfont.Font(family=family, size=22, weight="bold"),
        "head": tkfont.Font(family=family, size=15, weight="bold"),
        "card": tkfont.Font(family=family, size=16, weight="bold"),
        "body": tkfont.Font(family=family, size=14),
        "bold": tkfont.Font(family=family, size=14, weight="bold"),
        "small": tkfont.Font(family=family, size=12),
        "badge": tkfont.Font(family=family, size=10, weight="bold"),
        "log": tkfont.Font(family=family, size=11),
    }


class UpdateSplash:
    """開程式時的更新小視窗（借用主視窗，關掉後才放主畫面）：先檢查新版，有新版就倒數幾秒自動更新，
    可以按「取消更新」（這次不換，下次開程式再問）；檢查太久就先打開程式。
    run() 回傳 True 表示要換新版、重新打開，呼叫端接著結束程式"""

    def __init__(self, root, updater, restart_args):
        self.root = root
        self.updater = updater
        self.restart_args = restart_args
        self.stage = "checking"  # checking 檢查中、asking 倒數中、downloading 等下載、applying 換版中、done
        self.started = time.time()
        self.deadline = 0
        self.restarting = False
        self.done = tk.BooleanVar(value=False)
        f = make_fonts()
        self.frame = tk.Frame(root, bg=CARD, padx=28, pady=24)
        self.frame.pack(fill="both", expand=True)
        tk.Label(self.frame, text=APP_TITLE, font=f["title"], bg=CARD, fg=TEXT).pack(anchor="w")
        self.status = tk.Label(self.frame, text="正在檢查有沒有新版…", font=f["body"], bg=CARD, fg=MUTED,
                               justify="left", anchor="w", wraplength=420)
        self.status.pack(anchor="w", fill="x", pady=(12, 0))
        self.bar = ttk.Progressbar(self.frame, mode="indeterminate", maximum=100, length=420)
        self.bar.pack(fill="x", pady=(16, 0))
        self.bar.start(15)
        self.buttons = tk.Frame(self.frame, bg=CARD)
        self.update_now = FlatButton(self.buttons, "現在更新", self.go_download, f["body"])
        self.update_now.pack(side="left")
        FlatButton(self.buttons, "取消更新", self.cancel, f["body"], primary=False).pack(side="left", padx=(10, 0))
        root.title(APP_TITLE)
        root.configure(bg=CARD)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.cancel)  # 按右上角關掉當成「取消更新」
        root.update_idletasks()
        x = (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2
        y = (root.winfo_screenheight() - root.winfo_reqheight()) // 3
        root.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def run(self):
        self.updater.start()
        self.tick()
        self.root.wait_variable(self.done)
        self.frame.destroy()
        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)
        self.root.resizable(True, True)
        # 主視窗放在螢幕中間偏上（小視窗的位置放主視窗，下面會超出螢幕）
        x = (self.root.winfo_screenwidth() - MAIN_SIZE[0]) // 2
        y = (self.root.winfo_screenheight() - MAIN_SIZE[1]) // 3
        self.root.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        return self.restarting

    def tick(self):
        if self.stage == "done":
            return
        u = self.updater
        if self.stage == "checking":
            if u.checked and u.new_version:
                self.ask()
            elif u.checked or time.time() - self.started > CHECK_WAIT_SECONDS:
                # 沒有新版、檢查失敗，或網路太慢（在背景繼續檢查、下載）：先打開程式
                self.finish(False)
                return
        elif self.stage == "asking":
            left = math.ceil(self.deadline - time.time())
            if left <= 0:
                self.go_download()
            else:
                self.update_now.configure(text=f"現在更新（{left}）")
        elif self.stage == "downloading":
            if u.downloaded:
                self.apply()
                return
            if u.failed:
                self.finish(False)
                return
            self.status.configure(text=f"正在下載新版（{u.new_version}）… {u.percent}%")
            self.bar.configure(value=u.percent)
        self.root.after(100, self.tick)

    def ask(self):
        self.stage = "asking"
        self.deadline = time.time() + AUTO_UPDATE_SECONDS
        self.status.configure(text=f"有新版（{self.updater.new_version}），倒數完會自動更新。", fg=TEXT)
        self.update_now.configure(text=f"現在更新（{AUTO_UPDATE_SECONDS}）")
        self.buttons.pack(anchor="e", pady=(20, 0))

    def go_download(self):
        """按了「現在更新」或倒數完：等下載完就換上（下載在找到新版時就開始了）"""
        if self.stage != "asking":
            return
        self.stage = "downloading"
        self.update_now.pack_forget()
        self.bar.stop()
        self.bar.configure(mode="determinate", value=self.updater.percent)

    def cancel(self):
        """按了「取消更新」或關掉小視窗：這次不換，先打開程式。已經開始的下載會下載完，下次換比較快"""
        if self.stage in ("asking", "downloading"):
            self.updater.cancelled = True
            self.finish(False)
        elif self.stage == "checking":
            self.finish(False)

    def apply(self):
        self.stage = "applying"
        self.buttons.pack_forget()
        if not self.updater.apply_and_restart(self.restart_args):
            self.finish(False)  # 換不成就用目前的版本
            return
        self.status.configure(text="正在換成新版，程式會自己重新打開…")
        self.bar.configure(value=100)
        # 留一下讓人看到「會自己重新打開」；Velopack 等程式結束才開始換
        self.root.after(800, self.finish_restart)

    def finish_restart(self):
        self.finish(True)

    def finish(self, restarting):
        self.stage = "done"
        self.restarting = restarting
        self.bar.stop()
        self.done.set(True)


class App:
    def __init__(self, root, first_file=None, updater=None, just_updated=False):
        self.root = root
        self.q = queue.Queue()
        self.scan_lines = []  # 掃描的譜：annotate_scan 的紀錄（背景執行緒寫，做完才交給視窗）
        self.reading_since = None  # 電腦辨識開始的時間，畫面顯示已經等了多久
        self.reading_pages = 0
        self.reading_again = ""  # 正在塗黑或拉平再辨識一次時，顯示的說明（時間多一倍）
        self.reading_name = ""
        self.log_shown = False
        self.busy = False
        root.title(f"{APP_TITLE} {VERSION}")
        root.geometry(f"{MAIN_SIZE[0]}x{MAIN_SIZE[1]}")
        root.minsize(540, 715)  # 再小，最下面的字會被切掉
        root.configure(bg=BG)
        self.fonts = make_fonts()
        f = self.fonts

        frame = tk.Frame(root, bg=BG, padx=24, pady=16)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text=APP_TITLE, font=f["title"], bg=BG, fg=TEXT).pack(anchor="w")
        tk.Label(frame, text="在人聲五線譜的上下方標出簡譜數字。", font=f["body"], bg=BG, fg=MUTED).pack(anchor="w")
        # 視窗最下面寫版本和日期。會自動更新的：背景下載好新版時換成提醒（watch_update）；
        # 不會自動更新的：打開時上網看有沒有新版，有的話換成提醒（show_update）
        self.updater = updater
        self.update_shown = False
        auto = updater is not None and updater.can_update
        if auto and just_updated:
            text = f"剛換成新版：{VERSION_DATE}的版本（{VERSION}）。\n有新版時，開程式會自動更新。"
        elif auto:
            text = f"這是 {VERSION_DATE}的版本（{VERSION}）。\n有新版時，開程式會自動更新。"
        else:
            text = (f"這是 {VERSION_DATE}的版本（{VERSION}），有新版時這裡會提醒。\n"
                    f"標得不對時，先到 {WEB} 看有沒有新版。")
        self.foot = tk.Frame(frame, bg=BG)
        self.foot.pack(side="bottom", fill="x", pady=(8, 0))
        self.version_label = tk.Label(self.foot, text=text, font=f["small"], bg=BG, fg=MUTED, justify="left")
        self.version_label.pack(anchor="w")

        # 第一頁選設定、選譜的種類；第二頁顯示處理中、結果（一個畫面只做一件事）
        self.page_choose = tk.Frame(frame, bg=BG)
        self.page_result = tk.Frame(frame, bg=BG)
        self.build_choose(self.page_choose)
        self.build_result(self.page_result)
        self.show_page(self.page_choose)

        root.after(100, self.poll)
        if not auto:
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

        tk.Label(page, text="② 您手上的譜是哪一種？", font=f["head"], bg=BG, fg=TEXT).pack(anchor="w", pady=(16, 6))
        # 兩個功能分開兩張卡片（負責人決定新功能另做按鈕，不塞進原本的「選擇 PDF 檔」）
        KindCard(page, "打譜軟體匯出的 PDF", "Finale、MuseScore 等匯出的。幾秒就標好",
                 self.choose, f).pack(fill="x")
        KindCard(page, "掃描或拍照的 PDF", "電腦辨識音符再標，每頁大約半分鐘",
                 self.choose_scan, f, badge="試用").pack(fill="x", pady=(8, 0))
        tk.Label(page, text="不確定是哪一種？先選第一個試試，是掃描的譜會提醒您。", font=f["small"],
                 bg=BG, fg=MUTED).pack(anchor="w", pady=(6, 0))

        # 移調模式：只放一個按鈕加說明，按了打開網頁的移調模式
        extra = tk.Frame(page, bg=BG)
        extra.pack(fill="x", pady=(8, 0))
        FlatButton(extra, "打開網頁 ›", self.open_transpose, f["body"], primary=False).pack(side="right", padx=(10, 0))
        left = tk.Frame(extra, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text="移調（試用）", font=f["bold"], bg=BG, fg=TEXT).pack(anchor="w")
        self.extra_hint = tk.Label(left, text="給伴奏、幹部：整份譜升降幾個半音", font=f["small"],
                                   bg=BG, fg=MUTED, justify="left", anchor="w")
        self.extra_hint.pack(anchor="w", fill="x")
        left.bind("<Configure>", self.wrap_extra)

    def wrap_extra(self, event):
        self.extra_hint.configure(wraplength=max(event.width - 4, 120))

    def open_transpose(self):
        webbrowser.open(TRANSPOSE_PAGE)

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

    def read_options(self):
        """視窗上的設定在這裡讀好再交給背景執行緒：背景執行緒不碰 tkinter"""
        return {"size": self.size.get(), "blank": self.blank.get(), "chart": self.chart.get(),
                "letters": self.letters.get() == 1, "colored": self.colored.get() == 1}

    # 打譜軟體匯出的 PDF

    def choose(self):
        path = filedialog.askopenfilename(title="選擇打譜軟體匯出的 PDF", filetypes=[("PDF 檔", "*.pdf")])
        if path:
            self.start(path)

    def start(self, path):
        save_copy(path)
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
        save_copy(path)
        if self.no_audiveris():
            return
        self.clear_log()
        self.set_busy(True, mode="indeterminate")
        self.reading_name = os.path.basename(path)
        options = self.read_options()
        self.reading_again = ""
        self.show_status("準備電腦辨識…", "busy", [(f"〈{self.reading_name}〉", "body")])
        threading.Thread(target=self.scan_work, args=(path, audiveris_path(), options), daemon=True).start()

    def scan_log(self, text):
        self.scan_lines.append(text)
        if text == scan2jianpu.FILL_LOG:
            self.reading_again = "這份譜的音符是灰色小點點印的，電腦正在塗黑再認一次，要多等一些時間。"
        elif text == scan2jianpu.FLAT_LOG:
            self.reading_again = "這份譜的照片有點歪，電腦正在把五線拉平再認一次，要多等一些時間。"
        self.q.put(("log", text))

    def scan_work(self, path, exe, options):
        self.scan_lines = []
        folder = None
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
            folder = tempfile.mkdtemp()
            flat = os.path.join(folder, "flat.pdf")
            try:
                omr = scan2jianpu.run_audiveris(exe, path, self.scan_log, timeout=limit, auto_fill=True,
                                                flat_pdf=flat)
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
            source = flat if os.path.exists(flat) else path  # 照片歪的頁拉平過，標在拉平的譜上
            r = scan2jianpu.annotate_scan(source, marked, omr, size=options["size"],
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
        finally:
            if folder:
                shutil.rmtree(folder, ignore_errors=True)

    def show_reading(self):
        """電腦辨識中：每秒更新已經等了多久"""
        sec = int(time.time() - self.reading_since)
        per_page = "一分鐘" if self.reading_again else "半分鐘"
        rows = [(f"〈{self.reading_name}〉共 {self.reading_pages} 頁，每頁大約{per_page}。", "body")]
        if self.reading_again:
            rows.append((self.reading_again, "muted"))
        rows.append(("辨識完會接著標簡譜，請稍等，不要關掉視窗。", "muted"))
        self.show_status(f"電腦辨識中…已經 {sec // 60} 分 {sec % 60:02d} 秒", "busy", rows)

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
        self.fit_height()

    def watch_update(self):
        """會自動更新的：開程式時檢查太久、先打開了程式，背景下載好新版時，視窗最下面提醒關掉再開。
        用到一半不換版（會中斷正在標的譜），關掉程式時才換（Updater.apply_on_exit）"""
        u = self.updater
        if self.update_shown or u is None or not u.downloaded or u.cancelled or u.applying:
            return
        self.update_shown = True
        f = self.fonts
        self.version_label.pack_forget()
        bar = tk.Frame(self.foot, bg=WARN_BG, padx=12, pady=8, highlightthickness=1, highlightbackground=ORANGE)
        bar.pack(fill="x")
        tk.Label(bar, text=f"新版（{u.new_version}）已經下載好", font=f["bold"], bg=WARN_BG, fg=TEXT).pack(anchor="w")
        tk.Label(bar, text="關掉程式再打開，就是新版", font=f["small"], bg=WARN_BG, fg=TEXT).pack(anchor="w")
        self.fit_height()

    def fit_height(self):
        """提醒比原本那行高：視窗不夠高時拉高，不然「不確定是哪一種？」那行會被擠掉"""
        self.root.update_idletasks()
        need = self.root.winfo_reqheight()
        if self.root.winfo_height() < need:
            self.root.geometry(f"{self.root.winfo_width()}x{need}")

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
        self.watch_update()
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
    just_updated = start_velopack()  # 一定要最先跑：安裝、移除時會在這裡結束
    if len(sys.argv) > 2 and sys.argv[1] == "--check":
        sys.exit(self_check(sys.argv[2]))
    # 拖到圖示上的檔案不管副檔名都收，不是 PDF 的由 annotate() 檢查、跳提示
    first = sys.argv[1] if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]) else None
    root = tk.Tk()
    updater = Updater()
    if updater.can_update and not just_updated:
        restart_args = []
        if first:
            restart_args = [first]  # 換好新版重新打開時，接著標拖進來的那份
        if UpdateSplash(root, updater, restart_args).run():
            root.destroy()
            return
    App(root, first, updater, just_updated)
    root.after(300, show_window, root)
    root.mainloop()
    updater.apply_on_exit()


def show_window(root):
    """視窗拉到最前面。換好新版自己重新打開時，視窗會是縮小在工作列上的（Velopack 用不顯示的方式啟動），
    不拉出來的話，使用者會以為程式沒打開"""
    if root.state() == "iconic":
        root.deiconify()
    root.lift()
    root.focus_force()


if __name__ == "__main__":
    main()
