"""產生 LINE 預覽卡片用的圖 og.png（1200×630）。

用法（Windows，要有微軟正黑體）：python tools/og_image.py
改了圖要換網址才會生效：LINE 會記住第一次抓到的預覽，測試時網址後面加 ?v=2。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from staff2jianpu import COLORS, fitz  # noqa: E402

W, H = 1200, 630
FONT = r"C:\Windows\Fonts\msjhbd.ttc"  # 微軟正黑體 粗體
OUT = os.path.join(os.path.dirname(__file__), "..", "og.png")

doc = fitz.open()
page = doc.new_page(width=W, height=H)
page.draw_rect(page.rect, color=None, fill=(1, 0.992, 0.969))
page.insert_font(fontname="jh", fontfile=FONT)
page.insert_text((80, 165), "五線譜加簡譜", fontname="jh", fontsize=92, color=(0.1, 0.1, 0.1))
page.insert_text((84, 232), "PDF 五線譜自動標上彩色簡譜數字", fontname="jh", fontsize=40, color=(0.33, 0.33, 0.33))

# 五線譜：線距 20，最上面一條線 = F5
x0, x1, top, gap = 80, 1120, 370, 20
for k in range(5):
    page.draw_line((x0, top + k * gap), (x1, top + k * gap), color=(0.15, 0.15, 0.15), width=2.5)
for x in (x0, x1):
    page.draw_line((x, top), (x, top + 4 * gap), color=(0.15, 0.15, 0.15), width=3)


def y_of(step):
    """step：從 E4（最下面一條線）往上數的音級。"""
    return top + 4 * gap - step * gap / 2


# (x, 上聲部音級, 簡譜, 高低點, 下聲部音級, 簡譜, 高低點)；1 = C
notes = [(190, 0, "3", 0, -2, "1", 0), (320, 2, "5", 0, 0, "3", 0), (450, 5, "1", 1, 2, "5", 0),
         (580, 4, "7", 0, 2, "5", 0), (710, 3, "6", 0, 1, "4", 0), (840, 2, "5", 0, 0, "3", 0),
         (970, 5, "1", 1, 0, "3", 0)]
size = 46
for x, s_up, d_up, o_up, s_dn, d_dn, o_dn in notes:
    for step in (s_up, s_dn):
        y = y_of(step)
        if step <= -2:  # 加線
            page.draw_line((x - 24, y), (x + 24, y), color=(0.15, 0.15, 0.15), width=2.5)
        page.draw_oval(fitz.Rect(x - 15, y - 10.5, x + 15, y + 10.5), color=(0.1, 0.1, 0.1), fill=None, width=4)
    w = fitz.get_text_length(d_up, "hebo", size)
    page.insert_text((x - w / 2, top - 22), d_up, fontname="hebo", fontsize=size, color=COLORS["S"])
    if o_up:
        page.draw_circle((x, top - 22 - size * 0.72 - 9), 4.5, color=None, fill=COLORS["S"])
    w = fitz.get_text_length(d_dn, "hebo", size)
    page.insert_text((x - w / 2, top + 4 * gap + 34 + size * 0.72), d_dn, fontname="hebo", fontsize=size,
                     color=COLORS["A"])

page.get_pixmap(alpha=False).save(OUT)
print("存好了：", os.path.abspath(OUT))
