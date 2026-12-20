"""キボの属性（火・風・地…）による「捕獲可能キボ」の絞り込み。

属性データは localization/kibo_attributes.json（tools/build_kibo_attributes.py で CSV から作る）。
形式：{"属性": [メニュー順の属性], "キボ": {"petId": {"原名": "...", "属性": ["火", ...]}, ...}}
絞り込みの設定は保存データの "kibo_filter"：{"enabled": bool, "single_only": bool, "off": [オフの属性]}。
"""
import json
import logging
from pathlib import Path
import sys

RESOURCES = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
ATTRIBUTES_JSON = RESOURCES / "localization" / "kibo_attributes.json"
FILTER_CATEGORY = "可捕捉奇波"
DEFAULT_ORDER = ("火", "風", "地", "木", "氷", "水", "雷", "光", "闇")
# 表示タブの属性アイコン（assets/elements/*.png）。ファイルがなければアイコンなしで表示する。
ICON_DIR = RESOURCES / "assets" / "elements"
ICON_FILES = {"火": "fire", "風": "wind", "地": "earth", "木": "wood", "氷": "ice",
              "水": "water", "雷": "thunder", "光": "light", "闇": "dark"}
ICON_PREFIX = "element:"
ICON_SIZE = 21  # マップのピン（カテゴリのアイコン）と同じ大きさ


def load_attributes(path=ATTRIBUTES_JSON):
    """(属性の並び順, {petId: frozenset(属性)}) を返す。読めなければ空の対応表。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        logging.warning("キボの属性データがありません：%s", path)
        return DEFAULT_ORDER, {}
    except (OSError, ValueError):
        logging.exception("キボの属性データを読み込めません：%s", path)
        return DEFAULT_ORDER, {}
    order = data.get("属性") if isinstance(data, dict) else None
    if not isinstance(order, list) or not order or not all(isinstance(a, str) and a for a in order):
        order = DEFAULT_ORDER
    order = tuple(dict.fromkeys(order))
    table = {}
    kibo = data.get("キボ") if isinstance(data, dict) else None
    for pet_id, entry in (kibo.items() if isinstance(kibo, dict) else ()):
        values = entry.get("属性") if isinstance(entry, dict) else None
        if isinstance(values, list):
            attributes = frozenset(a for a in values if a in order)
            if attributes:
                table[str(pet_id)] = attributes
    return order, table


ATTRIBUTE_ORDER, PET_ATTRIBUTES = load_attributes()


def icon_key(attribute):
    """一覧の行に付けるアイコンのキー（属性アイコンのファイルがあるときだけ）。"""
    name = ICON_FILES.get(attribute)
    return f"{ICON_PREFIX}{attribute}" if name and (ICON_DIR / f"{name}.png").is_file() else ""


def load_icon(key, size=ICON_SIZE):
    """icon_key() のキーから PIL 画像を作る。読めなければ None。"""
    from PIL import Image

    name = ICON_FILES.get(key.removeprefix(ICON_PREFIX))
    if not name:
        return None
    try:
        with Image.open(ICON_DIR / f"{name}.png") as source:
            image = source.convert("RGBA")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        logging.warning("属性アイコンを読み込めません：%s", name)
        return None
    if bounds := image.getbbox():
        image = image.crop(bounds)
    image.thumbnail((size, size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (size, size))
    canvas.alpha_composite(image, ((size - image.width) // 2, (size - image.height) // 2))
    return canvas


def default_filter():
    return {"enabled": False, "single_only": False, "off": []}


def clean_filter(raw):
    result = default_filter()
    if isinstance(raw, dict):
        for key in ("enabled", "single_only"):
            if isinstance(raw.get(key), bool):
                result[key] = raw[key]
        off = raw.get("off")
        if isinstance(off, list):
            result["off"] = list(dict.fromkeys(a for a in off if isinstance(a, str) and a))
    return result


def filter_key(kibo_filter):
    """キャッシュの比較用（設定が同じなら同じ値）。"""
    if not kibo_filter or not kibo_filter.get("enabled"):
        return None
    return bool(kibo_filter.get("single_only")), frozenset(kibo_filter.get("off", ()))


def kibo_matches(point, kibo_filter, table=None):
    """絞り込みに合う（または対象外の）ポイントなら True。

    対象は「捕獲可能キボ」だけ。フィルタ有効のときは、出現するキボのどれか 1 種類が
    オンの属性を持てば表示する（「単一属性のみ表示」なら 2 属性のキボは数えない）。
    属性データのないキボは、フィルタ有効のときは表示しない。
    """
    if point.category != FILTER_CATEGORY or not kibo_filter or not kibo_filter.get("enabled"):
        return True
    table = PET_ATTRIBUTES if table is None else table
    off = set(kibo_filter.get("off", ()))
    single_only = kibo_filter.get("single_only")
    for pet_id in getattr(point, "pets", ()):
        attributes = table.get(pet_id)
        if not attributes or (single_only and len(attributes) > 1):
            continue
        if attributes - off:
            return True
    return False
