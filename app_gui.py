"""五線譜加簡譜：桌面版視窗（Windows、Mac 共用）。

打包成 exe／app 後，使用者點兩下開啟，按「選擇 PDF 檔」就好。
也可以把 PDF 拖到程式圖示上開啟（Windows）。
"""
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox

import staff2jianpu

APP_TITLE = "五線譜加簡譜"
VERSION = "v1.1"  # 發新版時跟標籤（git tag）一起改
SIZES = [("小", 7.0), ("中", 8.0), ("大", 9.0)]  # 數字大小（點）；網頁版 index.html 也有一份，要一起改
DEFAULT_SIZE = 8.0


def chart_file():
    """升降記號對照圖：打包後在 PyInstaller 解開的資料夾裡，沒打包時在程式旁邊"""
    here = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "solfege-chart.png")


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


class App:
    def __init__(self, root, first_file=None):
        self.root = root
        self.q = queue.Queue()
        self.result_file = None
        root.title(f"{APP_TITLE} {VERSION}")
        root.geometry("640x680")
        root.minsize(480, 420)

        family = {"win32": "Microsoft JhengHei UI", "darwin": "PingFang TC"}.get(sys.platform, "")
        if family:
            for name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont"):
                tkfont.nametofont(name).configure(family=family)
        big = tkfont.Font(family=family, size=18)
        mid = tkfont.Font(family=family, size=14)

        frame = tk.Frame(root, padx=24, pady=18)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text=APP_TITLE, font=tkfont.Font(family=family, size=22, weight="bold")).pack(anchor="w")
        tk.Label(frame, text="選一個打譜軟體匯出的 PDF，\n在人聲的五線譜上下標出彩色簡譜數字。",
                 font=mid, justify="left", fg="#444").pack(anchor="w", pady=(4, 14))

        self.btn = tk.Button(frame, text="選擇 PDF 檔", font=big, bg="#1a5fd0", fg="white",
                             activebackground="#164fb0", activeforeground="white",
                             relief="flat", padx=20, pady=10, command=self.choose)
        self.btn.pack(fill="x")

        self.size = tk.DoubleVar(value=DEFAULT_SIZE)
        row_size = tk.Frame(frame)
        row_size.pack(anchor="w", pady=(12, 0))
        tk.Label(row_size, text="數字大小：", font=mid).pack(side="left")
        for label, value in SIZES:
            tk.Radiobutton(row_size, text=label, value=value, variable=self.size, font=mid).pack(side="left")
        self.blank = tk.BooleanVar(value=True)
        tk.Checkbutton(frame, text="轉調的小節和前一小節留白（自己手寫）", variable=self.blank,
                       font=mid).pack(anchor="w")
        self.chart = tk.BooleanVar(value=False)
        tk.Checkbutton(frame, text="第一頁左上角附上升降記號對照圖", variable=self.chart,
                       font=mid).pack(anchor="w")

        self.status = tk.Label(frame, text="", font=mid, justify="left", anchor="w")
        self.status.pack(fill="x", pady=(14, 4))
        frame.bind("<Configure>", lambda e: self.status.configure(wraplength=max(e.width - 2 * 24 - 10, 200)))

        # 按鈕放在詳細紀錄上面，視窗小的時候也不會被擠出畫面
        row = tk.Frame(frame)
        row.pack(fill="x", pady=(4, 10))
        self.open_btn = tk.Button(row, text="打開結果", font=mid, state="disabled", padx=14, pady=6,
                                  command=lambda: open_path(self.result_file))
        self.open_btn.pack(side="left")
        self.folder_btn = tk.Button(row, text="打開所在資料夾", font=mid, state="disabled", padx=14, pady=6,
                                    command=lambda: open_path(os.path.dirname(self.result_file)))
        self.folder_btn.pack(side="left", padx=(10, 0))

        tk.Label(frame, text="詳細紀錄", font=tkfont.Font(family=family, size=11), fg="#777").pack(anchor="w")
        self.log = tk.Text(frame, height=6, font=tkfont.Font(family=family, size=11),
                           relief="flat", bg="#f4f4f4", fg="#555", wrap="word", state="disabled")
        self.log.pack(fill="both", expand=True)

        root.after(100, self.poll)
        if first_file:
            root.after(300, lambda: self.start(first_file))

    def choose(self):
        path = filedialog.askopenfilename(title="選擇五線譜 PDF", filetypes=[("PDF 檔", "*.pdf")])
        if path:
            self.start(path)

    def write_log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def start(self, path):
        self.btn.configure(state="disabled")
        self.open_btn.configure(state="disabled")
        self.folder_btn.configure(state="disabled")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.status.configure(text=f"處理中：{os.path.basename(path)}", fg="black")
        out = output_path(path)
        # 視窗上的設定在這裡讀好再交出去：背景執行緒不碰 tkinter
        options = {"size": self.size.get(), "blank": self.blank.get(), "chart": self.chart.get()}
        threading.Thread(target=self.work, args=(path, out, options), daemon=True).start()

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
                log=lambda t: self.q.put(("log", t)),
                progress=lambda f, t: self.q.put(("progress", f"{t}（{int(f * 100)}%）")))
            result["chart_missing"] = chart_missing
            self.q.put(("done", (path, out, result)))
        except Exception as e:  # 壞掉的 PDF、加密的 PDF、檔案被別的程式開著…
            self.q.put(("error", f"{type(e).__name__}: {e}"))

    def poll(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "log":
                    self.write_log(data)
                elif kind == "progress":
                    self.status.configure(text=data)
                elif kind == "done":
                    self.finish(*data)
                elif kind == "error":
                    self.btn.configure(state="normal")
                    self.status.configure(text="沒有成功", fg="#c00")
                    messagebox.showerror(APP_TITLE, "處理失敗，請把這份譜傳給維護的人看看。\n\n"
                                         f"（給維護的人看的訊息：{data}）")
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def finish(self, path, out, result):
        self.btn.configure(state="normal")
        problem = staff2jianpu.problem_message(result)
        if problem and result.get("chart") is True:
            # 標不出數字（掃描的譜等），但對照圖放上去了：照樣留檔，不跳提示框
            named = output_path(path, "-對照圖")
            os.replace(out, named)
            self.result_file = named
            lines = ["完成！已經在第一頁左上角加上升降記號對照圖。", f"存成：{os.path.basename(named)}",
                     "", "簡譜數字沒有標：", problem]
            self.status.configure(text="\n".join(lines), fg="#0a7a2f")
            self.open_btn.configure(state="normal")
            self.folder_btn.configure(state="normal")
            return
        if problem:
            try:
                os.remove(out)  # 沒標出東西的檔案不留
            except OSError:
                pass
            if result.get("chart") is False:
                problem += "\n（第一頁左上角也沒有空位放升降記號對照圖。）"
            self.status.configure(text="沒有標出簡譜", fg="#c00")
            messagebox.showwarning(APP_TITLE, problem)
            return
        self.result_file = out
        lines = [f"完成！標了 {result['numbers']} 個數字。", f"存成：{os.path.basename(out)}"]
        hand = [k for k in result["key_changes"] if k["notes"] > 0]  # 兩小節都是休止符的不用補
        if hand and result["blank_key_change"]:
            lines.append("轉調留白、要自己手寫：")
            lines += [f"　第 {k['before']}–{k['at']} 小節（第 {k['page']} 頁）" for k in hand]
        if result["chart_missing"]:
            lines.append("找不到升降記號對照圖的檔案，這次沒有加上。請重新下載程式。")
        elif result.get("chart") is False:
            lines.append("第一頁左上角沒有空位，沒有加上升降記號對照圖。")
        self.status.configure(text="\n".join(lines), fg="#0a7a2f")
        self.open_btn.configure(state="normal")
        self.folder_btn.configure(state="normal")


def main():
    # 拖到圖示上的檔案不管副檔名都收，不是 PDF 的由 annotate() 檢查、跳提示
    first = sys.argv[1] if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]) else None
    root = tk.Tk()
    App(root, first)
    root.mainloop()


if __name__ == "__main__":
    main()
