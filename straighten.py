"""把拍歪、紙不平的譜拉平：五線拉成水平、小節線拉成垂直，給 Audiveris 再認一次用（scan2jianpu.py、omr_merge.py 的退路）。

不靠 Audiveris 找到的五線（照片歪的時候它常常整行沒找到），自己從圖上量：
1. 只留細的橫線（五線），把頁面切成一條一條直的，比對隔壁兩條的五線差多少高度，得到很多「這裡斜多少」
2. 用一個平滑的曲面配這些斜度（紙是慢慢彎的），沒有五線的地方也推得出來
3. 沿著斜度走，算出拉平後每一點原本在哪裡，重新取樣
小節線、符桿（細的直線）用一樣的方法量左右歪多少。
"""
import numpy as np

from staff2jianpu import fitz

WORK = 1275  # 量斜度用的圖寬（A4 約 150 dpi）：五線間距約 10 點、線粗約 2 點
THIN = 4  # 上下（直線是左右）連續的黑點不超過這麼多才算細線
STEP = 40  # 切成這麼寬一條來比
REACH = 2  # 跟隔幾條的比（80 點）：太近量不準，太遠五線已經差太多
SHIFT = 5  # 80 點裡最多差幾點（約 6%、3.5 度）
OUT_WIDTH = 2600  # 拉平後的圖寬上限（A4 約 300 dpi）
FEW = 300  # 五線量到的點不到這麼多就當成不歪：封面、空白頁（樂譜頁 600 以上）；小節線、符桿少，減半（樂譜頁 230 以上）
TILT = 0.015  # 五線最斜的地方超過這麼多才拉平：平放掃描的 0～0.01，1.5% 起連結線開始看錯
LEAN = 0.035  # 小節線歪這麼多也要：書翻開來拍的左右兩邊 0.04～0.08，一行譜會被拆成人聲、鋼琴兩行；平放掃描的 0～0.027


def page_pixels(page, width, gray):
    """頁面照看到的方向畫成 width 寬的圖：灰階 (高, 寬)，彩色 (高, 寬, 3)"""
    zoom = width / page.rect.width
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY if gray else fitz.csRGB, alpha=False)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.stride)
    if gray:
        return a[:, :pix.w]
    return a[:, :pix.w * 3].reshape(pix.h, pix.w, 3)


def box_mean(a, ry, rx):
    """每一點附近（上下 ry、左右 rx）的平均"""
    h, w = a.shape
    total = np.pad(np.cumsum(np.cumsum(a, axis=0, dtype=np.float64), axis=1), ((1, 0), (1, 0)))
    y0, y1 = np.clip(np.arange(h) - ry, 0, h), np.clip(np.arange(h) + ry + 1, 0, h)
    x0, x1 = np.clip(np.arange(w) - rx, 0, w), np.clip(np.arange(w) + rx + 1, 0, w)
    s = total[y1][:, x1] - total[y0][:, x1] - total[y1][:, x0] + total[y0][:, x0]
    return s / ((y1 - y0)[:, None] * (x1 - x0)[None, :])


def thin_lines(ink):
    """只留細的橫線：上下連續的黑點不超過 THIN，左右又連成一段"""
    h, w = ink.shape
    padded = np.zeros((h + 2, w), dtype=np.int8)
    padded[1:-1] = ink
    change = np.diff(padded, axis=0)  # 1 是一段黑點的開頭、-1 是結尾的下一點
    cols, starts = np.nonzero(change.T == 1)
    ends = np.nonzero(change.T == -1)[1]
    keep = ends - starts <= THIN
    marks = np.zeros((h + 1, w), dtype=np.int32)
    np.add.at(marks, (starts[keep], cols[keep]), 1)
    np.add.at(marks, (ends[keep], cols[keep]), -1)
    thin = np.cumsum(marks, axis=0)[:h] > 0
    near = thin.copy()  # 斜的線會跨到隔壁列，上下各一點也算連著
    near[1:] |= thin[:-1]
    near[:-1] |= thin[1:]
    return thin & (box_mean(near, 0, 10) > 0.75)


def smooth(a, sigma):
    """沿著最後一維做高斯平滑"""
    r = int(3 * sigma)
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    out = np.empty(a.shape)
    for i, row in enumerate(a):
        out[i] = np.convolve(row, k, mode="same")
    return out


def measure(lines):
    """量斜度：[(x, y, 斜度, 份量)]，x、y 是點，斜度是往右一點、往下幾點"""
    h, w = lines.shape
    n = w // STEP
    rows = lines[:, :n * STEP].reshape(h, n, STEP).mean(axis=2).T  # (第幾條, 高度)
    rows = smooth(rows, 0.8)
    a, b = rows[:-REACH], rows[REACH:]
    shifts = np.arange(-SHIFT - 1, SHIFT + 2)
    score = []
    power_a = smooth(a * a, 25)
    for d in shifts:
        moved = np.roll(b, -d, axis=1)
        score.append(smooth(a * moved, 25) / (np.sqrt(power_a * smooth(moved * moved, 25)) + 1e-9))
    score = np.array(score)  # (位移, 第幾條, 高度)
    out = []
    for j in range(a.shape[0]):
        for y in range(10, h - 10, 20):
            energy = power_a[j, y]
            if energy < 1e-3:
                continue
            s = score[:, j, y]
            k = int(np.argmax(s[1:-1])) + 1
            if s[k] < 0.6:
                continue
            bend = s[k - 1] - 2 * s[k] + s[k + 1]
            d = shifts[k] + (0.5 * (s[k - 1] - s[k + 1]) / bend if bend < 0 else 0)
            out.append(((j + REACH / 2 + 0.5) * STEP, y + d / 2, d / (REACH * STEP), energy * s[k] ** 2))
    return np.array(out).reshape(-1, 4)


class Slope:
    """斜度的曲面：x 的 nx 次、y 的 ny 次多項式，用量到的斜度配（離譜的自動降低份量）"""

    def __init__(self, points, w, h, nx, ny, few):
        self.w, self.h, self.nx, self.ny, self.few = w, h, nx, ny, few
        self.points = points
        self.coef = np.zeros((nx + 1) * (ny + 1))
        self.spread = 1.0  # 量到的斜度跟曲面差多少（中位數）
        if len(points) < few:
            return
        x, y, slope, weight = points.T
        base = self.basis(x, y)
        weight = np.minimum(weight, np.percentile(weight, 80))
        ridge = np.diag([0.0] + [1e-3 * weight.sum()] * (base.shape[1] - 1))
        use = weight.copy()
        for _ in range(15):
            self.coef = np.linalg.solve(base.T @ (base * use[:, None]) + ridge, base.T @ (slope * use))
            off = np.abs(slope - base @ self.coef)
            self.spread = float(np.median(off))
            use = weight / (1 + (off / max(2 * self.spread, 1e-3)) ** 2)

    def basis(self, x, y):
        u, v = np.asarray(x) / self.w * 2 - 1, np.asarray(y) / self.h * 2 - 1
        return np.stack([u ** i * v ** j for j in range(self.ny + 1) for i in range(self.nx + 1)], axis=-1)

    def at(self, x, y):
        # 頁面邊上沒量到的地方不往外推
        return self.basis(np.clip(x, 0.03 * self.w, 0.97 * self.w), np.clip(y, 0.03 * self.h, 0.97 * self.h)) @ self.coef

    def worst(self):
        """有五線的地方最斜多少（照份量取 95%）"""
        if len(self.points) < self.few:
            return 0.0
        x, y, _, weight = self.points.T
        size = np.abs(self.at(x, y))
        order = np.argsort(size)
        total = np.cumsum(weight[order])
        return float(size[order][np.searchsorted(total, 0.95 * total[-1])])

    def curves(self, starts, along):
        """從中間出發、沿著斜度往兩邊走：starts 是在中間的位置，along 是要知道的那些點（從小到大）；
        回傳 (len(along), len(starts)) 的位置"""
        out = np.empty((len(along), len(starts)))
        mid = int(np.argmin(np.abs(along - self.w / 2)))
        out[mid] = starts
        for path in (range(mid + 1, len(along)), range(mid - 1, -1, -1)):
            now = np.array(starts, dtype=float)
            prev = mid
            for k in path:
                step = along[k] - along[prev]
                half = now + step / 2 * self.at(np.full(len(now), along[prev]), now)
                now = now + step * self.at(np.full(len(now), (along[prev] + along[k]) / 2), half)
                out[k] = now
                prev = k
        return out


def page_slopes(page):
    """(五線的斜度, 直線的斜度)"""
    gray = page_pixels(page, WORK, True).astype(np.float64)
    ink = gray < box_mean(gray, 15, 15) - 14
    h, w = ink.shape
    flat = Slope(measure(thin_lines(ink)), w, h, 4, 2, FEW)
    upright = Slope(measure(thin_lines(ink.T)), h, w, 1, 1, FEW // 2)  # 轉 90 度：斜度是往下一點、往右幾點
    return flat, upright


def crooked(slopes):
    """page_slopes() 的結果要不要拉平"""
    flat, upright = slopes
    return flat.worst() >= TILT or upright.worst() >= LEAN


def stretch(grid, ys, xs, h, w):
    """粗格子（每一格的 ys、xs）放大到 h × w（直的、橫的各做一次直線內插）"""
    rows = np.empty((len(ys), w))
    for i in range(len(ys)):
        rows[i] = np.interp(np.arange(w), xs, grid[i])
    k = np.clip(np.searchsorted(ys, np.arange(h), side="right") - 1, 0, len(ys) - 2)
    t = ((np.arange(h) - ys[k]) / (ys[k + 1] - ys[k]))[:, None]
    return rows[k] * (1 - t) + rows[k + 1] * t


def flat_pixels(page, slopes):
    """拉平後的彩色圖 (高, 寬, 3)；超出原本頁面的地方是白的"""
    flat, upright = slopes
    width = OUT_WIDTH
    sizes = [im[2] for im in page.get_images()]
    if sizes:
        width = min(max(max(sizes), WORK * 2 - 70), OUT_WIDTH)  # 原圖比較小也用 A4 300 dpi，Audiveris 才認得清楚
    src = page_pixels(page, width, False)
    h, w = src.shape[:2]
    scale = w / flat.w
    xs = np.linspace(0, flat.w, 41)
    ys = np.linspace(0, flat.h, 61)
    down = flat.curves(ys, xs).T  # (ys, xs)：拉平後在 (x, y) 的點，原本的高度
    side = upright.curves(xs, ys)  # (ys, xs)：拉平後在 (x, y) 的點，原本的左右位置
    level = np.empty_like(down)
    for i in range(len(ys)):
        level[i] = np.interp(side[i], xs, down[i])
    sy = stretch(level * scale, ys * scale, xs * scale, h, w)
    sx = stretch(side * scale, ys * scale, xs * scale, h, w)
    inside = (sx >= 0) & (sx <= w - 1) & (sy >= 0) & (sy <= h - 1)
    x0, y0 = np.clip(sx, 0, w - 2).astype(np.int32), np.clip(sy, 0, h - 2).astype(np.int32)
    fx = np.clip(sx - x0, 0, 1).astype(np.float32)
    fy = np.clip(sy - y0, 0, 1).astype(np.float32)
    out = np.full_like(src, 255)
    for c in range(3):
        p = src[:, :, c].astype(np.float32)
        top = p[y0, x0] * (1 - fx) + p[y0, x0 + 1] * fx
        low = p[y0 + 1, x0] * (1 - fx) + p[y0 + 1, x0 + 1] * fx
        out[:, :, c] = np.where(inside, top * (1 - fy) + low * fy + 0.5, 255)
    return out


def put_flat_page(doc, i, slopes):
    """doc 第 i 頁（從 0 算）換成拉平的，大小跟原本看到的一樣"""
    page = doc[i]
    size = fitz.Rect(page.rect)
    a = flat_pixels(page, slopes)
    pix = fitz.Pixmap(fitz.csRGB, a.shape[1], a.shape[0], a.tobytes(), False)
    new = doc.new_page(i, width=size.width, height=size.height)
    new.insert_image(new.rect, stream=pix.tobytes("jpeg", jpg_quality=88))
    doc.delete_page(i + 1)


def tilted_pages(pdf):
    """pdf 裡拍歪、紙不平的頁：{第幾頁（從 0 算）: 斜度}"""
    out = {}
    with fitz.open(pdf) as doc:
        for i, page in enumerate(doc):
            slopes = page_slopes(page)
            if crooked(slopes):
                out[i] = slopes
    return out


def flatten(pdf, dst, tilted):
    """整份 pdf 存到 dst，tilted（tilted_pages() 的結果）那幾頁換成拉平的。
    直接在原檔上換頁，不把其他頁抄到新檔：有些 PDF 裡面有點壞，看得到、抄不過去"""
    with fitz.open(pdf) as doc:
        for i in sorted(tilted):
            put_flat_page(doc, i, tilted[i])
            again = page_slopes(doc[i])
            if crooked(again):  # 彎得厲害的一次拉不平，再拉一次
                put_flat_page(doc, i, again)
        doc.save(dst, garbage=3)


def only_pages(pdf, pages, dst):
    """pdf 裡只留 pages 這幾頁（從 0 算），存到 dst"""
    with fitz.open(pdf) as doc:
        doc.select(sorted(pages))
        doc.save(dst, garbage=3)


def swap_pages(pdf, flat, pages, dst):
    """pdf 的 pages 這幾頁（從 0 算）換成 flat（flatten() 做的）同一頁，存到 dst"""
    with fitz.open(pdf) as doc, fitz.open(flat) as other:
        for i in sorted(pages):
            doc.insert_pdf(other, from_page=i, to_page=i, start_at=i)
            doc.delete_page(i + 1)
        doc.save(dst, garbage=3)


def page_list(pages):
    """[0, 1, 2, 5] → 「1～3、6」（頁碼從 1 算）"""
    parts = []
    for i in sorted(pages):
        if parts and parts[-1][1] == i - 1:
            parts[-1][1] = i
        else:
            parts.append([i, i])
    words = []
    for a, b in parts:
        words.append(str(a + 1) if a == b else f"{a + 1}～{b + 1}" if b > a + 1 else f"{a + 1}、{b + 1}")
    return "、".join(words)
