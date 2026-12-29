"""点位分类、检索和可见范围索引。"""
import base64
from collections import defaultdict
from dataclasses import dataclass
import gzip
import heapq
import json
import math
import logging
import re
import zlib

from .mapdata import NATIVE, ROOT, SIZE

FILES = {"xysg": "tc-100000.js", "fls": "tc-101000.js", "xll": "tc-200000.js"}
ICONS = ROOT / "maps" / "poi" / "icons"
GAME_ICON_DIR = "game"
GAME_ICON_MAX_SIZE = 512
GAME_ICONS = {
    "宝箱": "mapnode_firstchest",
    "宝箱刷新候选": "mapnode_box",
    "传送设施": "mapnode_csd",
    "传送点": "mapnode_csd",
    "星脉节点": "mapnode_csd",
    "出生与传送落点": "mapnode_cjcsd",
    "星律": "mapnode_oculus",
    "乌咪": "mapnode_wumi",
    "探索挑战": "mapnode_playable_01",
    "挑战": "mapnode_playable_01",
    "奇波解谜": "mapnode_playable_02",
    "解谜(雷)": "mapnode_playable_02",
    "解谜(风)": "mapnode_playable_02",
    "解谜(水)": "mapnode_playable_02",
    "奇波蛋": "mapnode_kiboegg",
    "奇波蛋刷新候选": "mapnode_kiboegg",
    "建筑修复点": "build_hud_repair",
    "地区首领": "mapnode_boss_02",
    "信件": "mapnode_pamiletter",
    "商店": "mapnode_npcshop_grocery",
    "采集物": "mapnode_picking",
    "闪光调查点": "mapnode_jihuisuo",
}
# 图标、颜色、默认可见、分类标签
GROUPS = (
    ("chest", "#9C5A00", True, "宝箱"),
    ("teleport-star", "#1D5FA6", True, "传送设施 传送点 星脉节点"),
    ("kibo-puzzle", "#6A44A3", True, "奇波解谜 解谜(雷) 解谜(风) 解谜(水)"),
    ("astraxiom", "#9C5A00", True, "星律"),
    ("wumi", "#9C5A00", True, "乌咪"),
    ("boss", "#B3261E", True, "地区首领"),
    ("viewpoint", "#9C5A00", True, "观景点"),
    ("reading", "#9C5A00", True, "阅读物 精装典籍 信件"),
    ("challenge", "#6A44A3", True, "挑战 探索挑战"),
    ("egg", "#A3366B", True, "奇波蛋"),
    ("other-play", "#6A44A3", True, "闪光调查点"),
    ("egg", "#A3366B", False, "装饰蛋 奇波蛋刷新候选"),
    ("kibo", "#A3366B", False, "可捕捉奇波 普通生物 奇波候选出生位置"),
    ("teleport-simple", "#1D5FA6", False, "出生与传送落点"),
    ("sidequest", "#52483D", False, "支线任务 地区委托"),
    ("task-point", "#52483D", False, "任务配置点 NPC"),
    ("repair", "#6A44A3", False, "建筑修复点"),
    ("altar-part", "#6A44A3", False, "元素祭坛"),
    ("chest", "#9C5A00", False, "宝箱刷新候选"),
    ("other-play", "#6A44A3", False, "场景玩法 拍照点 采集物 商店"),
    ("custom", "#217D77", True, "自定义标记"),
)
CATEGORIES = {label: (icon, color, enabled)
              for icon, color, enabled, labels in GROUPS for label in labels.split()}
FALLBACK = ("other-play", "#586577", False)
LANDMARKS = {"boss", "teleport-star", "custom"}
CELL = 256


@dataclass(frozen=True)
class Point:
    id: str
    name: str
    category: str
    x: float
    y: float


def enabled(category, filters):
    return filters.get(category, CATEGORIES.get(category, FALLBACK)[2])


def pin_priority(point):
    """从上到下排列。平移、缩放时保持同一叠放顺序。"""
    return (point.category != "自定义标记",
            CATEGORIES.get(point.category, FALLBACK)[0] not in LANDMARKS,
            point.category, point.id)


def decode(path):
    return decode_text(path.read_text(encoding="utf-8"))


def decode_text(text):
    match = re.search(r'"(H4sI[A-Za-z0-9+/=]+)"', text)
    if not match:
        raise ValueError("无法解析点位文件")
    try:
        return json.loads(gzip.decompress(base64.b64decode(match[1])))
    except (EOFError, zlib.error, RecursionError) as error:
        raise ValueError("点位文件解压失败") from error


def point_entries(payload):
    points = payload.get("points") if isinstance(payload, dict) else None
    if not isinstance(points, list):
        raise ValueError("点位文件缺少有效的 points 列表")
    return points


def valid_point(point):
    if not isinstance(point, dict):
        return False
    location = point.get("map")
    return (type(point.get("id")) in (str, int)
            and isinstance(point.get("categoryLabel"), str)
            and (point.get("displayName") is None or isinstance(point["displayName"], str))
            and isinstance(location, dict)
            and all(type(location.get(key)) in (int, float) and abs(location[key]) <= 1e9
                    for key in ("lng", "lat")))


TELEPORT_LABEL = "传送设施"
TELEPORT_TARGET_LABEL = "出生与传送落点"


def point_category(point):
    """「传送设施」里没有 expandId 的点（无名「传送点」、过图口）不是游戏地图上能解锁的传送点（星脉/简易节点都有 expandId），
    归到默认隐藏的「出生与传送落点」，避免一个传送点旁边又多画一个。"""
    label = point["categoryLabel"]
    raw = point.get("raw")
    # 「新芽山谷」这类区域交界的过图口也没有 expandId，同样不是传送点。
    if label == TELEPORT_LABEL and isinstance(raw, dict) and not raw.get("expandId"):
        return TELEPORT_TARGET_LABEL
    return label


class POIIndex:
    def __init__(self, points):
        self.points = tuple(points)
        self.grid = defaultdict(list)
        for p in self.points:
            self.grid[math.floor(p.x/CELL), math.floor(p.y/CELL)].append(p)
        self.categories = sorted({p.category for p in self.points})
        self.search_text = [(p, p.name.casefold(), p.category.casefold()) for p in self.points]

    @classmethod
    def load(cls, region):
        payload = decode(ROOT / "maps" / "poi" / FILES[region])
        # 瓦片区域：8192 画布，y = 8192 - lat；整图区域：先按自身边长翻转，再平移到画布中央。
        _, height, offset = NATIVE.get(region, (None, SIZE, 0))
        points = []
        for p in point_entries(payload):
            if isinstance(p, dict) and p.get("markerType") == "spawner":
                continue
            if not valid_point(p):
                logging.warning("忽略区域 %s 的无效点位", region)
                continue
            points.append(Point(str(p["id"]), p.get("displayName") or p["categoryLabel"],
                                point_category(p), p["map"]["lng"] + offset,
                                height - p["map"]["lat"] + offset))
        return cls(points)

    def search(self, query):
        query = query.strip().casefold()
        return (p for p, name, label in self.search_text if query in name or query in label)

    def visible(self, center, zoom, width, height, filters, done, hide_done, extras=(), selected=None,
                allowed_ids=None, padding=14):
        x, y = center
        dx, dy = (width/2+padding)/zoom, (height/2+padding)/zoom
        candidates = list(extras)
        columns = range(math.floor((x-dx)/CELL), math.floor((x+dx)/CELL)+1)
        rows = range(math.floor((y-dy)/CELL), math.floor((y+dy)/CELL)+1)
        if len(columns) * len(rows) > len(self.grid):
            # 全图预览或窗口很窄时，避免遍历大量空格。
            candidates.extend(self.points)
        else:
            for ix in columns:
                for iy in rows:
                    candidates.extend(self.grid.get((ix, iy), ()))
        result = []
        for p in candidates:
            if abs(p.x-x) > dx or abs(p.y-y) > dy:
                continue
            if allowed_ids is not None:
                if p.id not in allowed_ids:
                    continue
            elif p != selected and not enabled(p.category, filters):
                continue
            if hide_done and p.id in done and p != selected:
                continue
            result.append(p)
        # 缩小只调整图标尺寸。按缩放后的网格去重会让相邻点在放大时反而消失。
        result.sort(key=pin_priority)
        if selected and abs(selected.x-x) <= dx and abs(selected.y-y) <= dy:
            if selected in result:
                result.remove(selected)
            elif allowed_ids is not None:
                return result
            result.insert(0, selected)
        return result

    def nearby(self, x, y, filters, done, limit=10):
        # Visit cells in order of their minimum possible distance from the origin.
        def lower_bound(cell):
            gx, gy = (v*CELL for v in cell)
            return max(gx-x, 0, x-gx-CELL)**2 + max(gy-y, 0, y-gy-CELL)**2

        best = []
        cells = [(lower_bound(cell), order, cell) for order, cell in enumerate(self.grid)]
        heapq.heapify(cells)
        while cells:
            bound, _, cell = heapq.heappop(cells)
            if len(best) == limit and bound > best[-1][0]:
                break
            candidates = ((math.hypot(p.x-x, p.y-y)**2, p.id, p) for p in self.grid[cell]
                          if p.id not in done and enabled(p.category, filters))
            best = heapq.nsmallest(limit, (*best, *candidates), key=lambda entry: entry[:2])
        return [(p, math.sqrt(d), direction(p.x-x, p.y-y)) for d, _, p in best]


def direction(dx, dy):
    if not (dx or dy):
        return "当前位置"
    return ("北", "东北", "东", "东南", "南", "西南", "西", "西北")[
        round(math.atan2(dx, -dy)/(math.pi/4)) % 8]
