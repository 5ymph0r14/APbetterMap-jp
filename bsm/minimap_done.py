"""从本次定位用的小地图中确认乌咪、挑战图标右下角的完成勾。"""
from functools import lru_cache
import math

import cv2
import numpy as np
from PIL import Image

from .locator import CENTER, RADIUS, normalized
from .poi import CATEGORIES, GAME_ICON_DIR, GAME_ICON_MAX_SIZE, GAME_ICONS, ICONS


KINDS = {"乌咪": "乌咪", "挑战": "挑战", "探索挑战": "挑战"}
INTERVAL = .2
MAX_GAP = 1.2
CONFIRMATIONS = 3
SEARCH = 9  # 标准小地图像素，容纳点位坐标误差和缩放误差
ICON_SCORE = .65
CHECK_SCORE = .76


def _read_icon(kind):
    # 完整素材包有带描边的游戏图标。按张下载的素材只有透明剪影。
    for path in (ICONS / GAME_ICON_DIR / f"{GAME_ICONS[kind]}.png",
                 ICONS / f"{CATEGORIES[kind][0]}.png"):
        try:
            with Image.open(path) as source:
                if source.format != "PNG" or max(source.size) > GAME_ICON_MAX_SIZE:
                    continue
                icon = source.convert("RGBA")
                bounds = icon.getbbox()
                if bounds:
                    return np.asarray(icon.crop(bounds))
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    return None


@lru_cache(maxsize=2)
def icon_templates(kind):
    icon = _read_icon(kind)
    if icon is None:
        return ()
    gray = cv2.cvtColor(icon, cv2.COLOR_RGBA2GRAY).astype(np.float32)
    glyph = (80 + (gray - 80) * (icon[:, :, 3] / 255.)).astype(np.uint8)
    templates = []
    for height in range(14, 39, 2):
        width = max(1, round(height * glyph.shape[1] / glyph.shape[0]))
        if not 6 <= width <= 44:
            continue
        image = cv2.resize(glyph, (width, height), interpolation=cv2.INTER_AREA)
        # 勾可能覆盖图标右下部，这一块不能参与图标本体的匹配。
        mask = np.ones_like(image)
        mask[height // 2:, width // 2:] = 0
        templates.append((image, mask))
    return tuple(templates)


def _peak(crop, template, mask):
    scores = cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED, mask=mask)
    # 纯色区域的归一化相关系数可能无定义。
    scores[~np.isfinite(scores) | (scores > 1.001)] = -1
    _, score, _, (dx, dy) = cv2.minMaxLoc(scores)
    return score, dx, dy


def _find_icon(gray, x, y, kind):
    best, match = ICON_SCORE, None
    for template, mask in icon_templates(kind):
        h, w = template.shape
        left, top = round(x - w / 2) - SEARCH, round(y - h / 2) - SEARCH
        crop = gray[top:top + h + 2 * SEARCH, left:left + w + 2 * SEARCH]
        score, dx, dy = _peak(crop, template, mask)
        if score > best:
            cx, cy = left + dx + w / 2, top + dy + h / 2
            if math.hypot(cx - x, cy - y) <= SEARCH:
                match, best = (cx, cy, h), score
    return match


def _stroke(w, h, thickness, path):
    image = np.zeros(((h + 6) * 4, (w + 6) * 4), np.uint8)
    coords = np.rint((np.array(path) + 3) * 4).astype(np.int32)
    cv2.polylines(image, [coords], False, 255, round(thickness * w * 4))
    image = cv2.resize(image, (w + 6, h + 6), interpolation=cv2.INTER_AREA)
    # 只比较笔画和紧邻的背景，避开图标本体、徽章外圈和地形。
    mask = cv2.dilate((image > 70).astype(np.uint8),
                      cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    return image, mask


@lru_cache(maxsize=1)
def _checks():
    templates = []
    for w in (6, 7, 8, 9, 10, 12, 14):
        h = round(w * .7)
        for thickness in (.19, .32, .43):
            check = _stroke(w, h, thickness, [(0, h * .48), (w * .34, h), (w, 0)])
            slash = _stroke(w, h, thickness, [(0, h), (w, 0)])
            vee = _stroke(w, h, thickness, [(0, 0), (w * .5, w * .54), (w, 0)])
            templates.append((check, slash, vee))
    return tuple(templates)


def _match_check(bright):
    best = None
    for (tick, mask), _, _ in _checks():
        h, w = tick.shape
        # 在 30 × 30 的裁剪中，图标中心为 (6, 6)，勾心在右下方 4～16 像素内。
        left, top = 10 - w // 2, 10 - h // 2
        roi = bright[top:22 + h // 2, left:22 + w // 2]
        score, dx, dy = _peak(roi, tick, mask)
        if score < CHECK_SCORE or (best and score <= best[0]):
            continue
        patch = roi[dy:dy+h, dx:dx+w]
        ink = tick >= 160
        background = patch[(tick < 30) & (mask != 0)].mean()
        mean = patch[ink].mean()
        column = np.arange(w)
        short = patch[ink & (column <= 3 + (w - 6) * .125)].mean()
        long = patch[ink & (column >= 3 + (w - 6) * .75)].mean()
        if mean >= max(130, background + 45) and min(short, long) >= max(mean - 32, background + 33):
            best = score, dx + 10, dy + 10
    if not best:
        return None
    # 单斜线和对称的 V 在缩小后很像勾，必须排除更合理的解释。
    score, x, y = best
    for _, slash, vee in _checks():
        h, w = slash[0].shape
        left, top = x - w // 2, y - h // 2
        roi = bright[max(0, top - 3):top+h+3, max(0, left - 3):left+w+3]
        if _peak(roi, *slash)[0] > score or _peak(roi, *vee)[0] > score - .065:
            return None
    return x, y


def _check_center(frame, cx, cy, height):
    # 将右下角统一到图标高 24 像素的坐标系。
    side = round(height * 1.25)
    x0, y0 = round(cx - height * .25), round(cy - height * .25)
    crop = frame[y0:y0 + side, x0:x0 + side]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    check = _match_check(cv2.resize(gray, (30, 30)))
    if not check:
        # 亮绿色等彩色笔画转灰度可能变暗。只在有足够彩色亮点时复核。
        value = crop.max(axis=2)
        if np.count_nonzero((value > 168) & (value - gray > 35)) > 4:
            check = _match_check(cv2.resize(value, (30, 30)))
    if check:
        return x0 + check[0] * side / 30, y0 + check[1] * side / 30
    return None


def detect(frame, fix, points):
    """把同区域点位投到北向小地图。包括隐藏和已完成的点，避免把勾转给邻居。"""
    if fix.scale <= 0 or not math.isfinite(fix.scale):
        return ()
    nearby = []
    for point in points:
        kind = KINDS.get(point.category)
        dx, dy = (point.x - fix.x) / fix.scale, (point.y - fix.y) / fix.scale
        if kind and math.hypot(dx, dy) <= RADIUS + SEARCH:
            nearby.append((point, kind, CENTER[0] + dx, CENTER[1] + dy))
    if not nearby:
        return ()
    view = normalized(frame)
    gray = cv2.cvtColor(view, cv2.COLOR_BGR2GRAY)
    checked = []
    for point, kind, x, y in nearby:
        if not 26 <= math.dist((x, y), CENTER) <= RADIUS - 20:
            continue
        match = _find_icon(gray, x, y, kind)
        if match is None:
            continue
        cx, cy, height = match
        distance = math.hypot(cx - x, cy - y)
        if any(other != point and name == kind and math.hypot(cx - ox, cy - oy) < distance + 5
               for other, name, ox, oy in nearby):
            continue
        if not 25 <= math.dist((cx, cy), CENTER) <= RADIUS - height * .65:
            continue
        check = _check_center(view, cx, cy, height)
        if check and 22 <= math.dist(check, CENTER) <= RADIUS - 10:
            checked.append((point, check))
    # 两种图标重叠时也不能把同一个勾分给两个点。
    return tuple(p for p, check in checked if not any(
        p != q and math.dist(check, other) < 7 for q, other in checked))


class MinimapDoneMonitor:
    def __init__(self):
        self.reset()

    def reset(self):
        self.context = self.points = self.last_sample = None
        self.counts = {}

    def sample(self, now, frame, fix, points, context):
        if (points is not self.points or context != self.context or self.last_sample is None
                or now - self.last_sample > MAX_GAP):
            self.reset()
            self.context, self.points = context, points
        elif now - self.last_sample < INTERVAL:
            return ()
        self.last_sample = now
        previous, self.counts = self.counts, {}
        hits = detect(frame, fix, points)
        self.counts = {p.id: previous.get(p.id, 0) + 1 for p in hits}
        return tuple(p for p in hits if self.counts[p.id] == CONFIRMATIONS)
