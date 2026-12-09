"""表示用の日本語訳。

点位データ（星原档案室）や保存データの中ではカテゴリ名やポイント名が中国語のまま使われているため、
コード上のキーは中国語のまま残し、画面に出すときだけ日本語に置き換える。

訳は localization/jp.json で管理する。形式は {"カテゴリ": {"原名": "訳", ...}, ...}。
カテゴリのうち、次のものは特別な意味を持つ：
- カテゴリ：レイヤー一覧やポイント詳細に出るカテゴリの表示名。
- 共通：「任务 600001」「〇〇·简易节点」のような決まった形の名前に使う語句。
- 地域名：名前の一部に含まれていても置き換える地名。
それ以外のカテゴリは整理用で、どれに入っていても同じように使われる。
jp.json はローカル管理用の bsm/names_ja.csv から tools/build_jp_json.py で作れる。
"""

import json
import logging
from pathlib import Path
import re
import sys

RESOURCES = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
JP_JSON = RESOURCES / "localization" / "jp.json"
REGION_CATEGORY = "地域名"


def _load_jp_json(path=JP_JSON):
    """jp.json を読み、(原名 -> 表示名, 地域名の原名の集合) を返す。"""
    table, regions = {}, set()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        logging.warning("日本語の対訳表を読み込めません：%s", path, exc_info=True)
        return table, regions
    if not isinstance(data, dict):
        logging.warning("日本語の対訳表の形式が正しくありません：%s", path)
        return table, regions
    for category, names in data.items():
        if not isinstance(names, dict):
            continue
        for name, value in names.items():
            if isinstance(name, str) and isinstance(value, str) and name.strip() and value.strip():
                table[name.strip()] = value.strip()
                if category == REGION_CATEGORY:
                    regions.add(name.strip())
    return table, regions


TABLE, REGIONS = _load_jp_json()
_REGION_RE = (re.compile("|".join(sorted(map(re.escape, REGIONS), key=len, reverse=True)))
              if REGIONS else None)


def ja(text):
    """jp.json に載っている語なら日本語に、それ以外はそのまま返す。"""
    if not isinstance(text, str):
        return text
    return TABLE.get(text, text)


# 決まった形の名前：(正規表現, 語句の原名, 書式)。
# {w} には語句（jp.json の訳）、{0} には中の部分を ja_name で訳したものが入る。
PATTERNS = [
    (re.compile(r"^任务 (\d+)$"), "任务", "{w} {0}"),
    (re.compile(r"^落点 (\d+)$"), "落点", "{w} {0}"),
    (re.compile(r"^玩法 (\d+)$"), "玩法", "{w} {0}"),
    (re.compile(r"^交互点 (\d+)$"), "交互点", "{w} {0}"),
    (re.compile(r"^采集物 (\d+)$"), "采集物", "{w} {0}"),
    (re.compile(r"^观景点 · (.+)$"), "观景点", "{w} · {0}"),
    (re.compile(r"^解谜\(雷\) (\d+)$"), "解谜(雷)", "{w} {0}"),
    (re.compile(r"^解谜\(风\) (\d+)$"), "解谜(风)", "{w} {0}"),
    (re.compile(r"^解谜\(水\) (\d+)$"), "解谜(水)", "{w} {0}"),
    (re.compile(r"^地解谜 · (.+)$"), "地解谜", "{w} · {0}"),
    (re.compile(r"^委托·(.+)$"), "委托", "{w}·{0}"),
    (re.compile(r"^普通奇波蛋-(.+?)[(（].*$"), "奇波蛋", "{w}-{0}"),
    (re.compile(r"^(.+)·星脉节点$"), "星脉节点", "{0}·{w}"),
    (re.compile(r"^(.+)·简易节点$"), "简易节点", "{0}·{w}"),
    (re.compile(r"^(.+?)星辉矿场$"), "星辉矿场", "{0} {w}"),
    (re.compile(r"^(.+?)采矿场$"), "采矿场", "{0} {w}"),
    (re.compile(r"^(.+?)伐木场$"), "伐木场", "{0} {w}"),
    (re.compile(r"^(.+?)采石场$"), "采石场", "{0} {w}"),
    (re.compile(r"^(.+?)采集小屋$"), "采集小屋", "{0} {w}"),
    (re.compile(r"^(.+?)投食点$"), "投食点", "{0} {w}"),
    (re.compile(r"^(.+?)元素祭坛$"), "元素祭坛", "{0} {w}"),
    (re.compile(r"^飞空艇接待员(.+)$"), "飞空艇接待员", "{w} {0}"),
]


def ja_name(name):
    """ポイント名を表示用に変換する。

    優先順：jp.json にそのままある名前 → 「A、B」の分割 → 決まった形の名前 → 地域名の置き換え。
    """
    if not isinstance(name, str):
        return name
    if name in TABLE:
        return TABLE[name]
    if "、" in name:
        return "、".join(ja_name(part) for part in name.split("、"))
    for pattern, word, template in PATTERNS:
        if match := pattern.match(name):
            return template.format(ja_name(match[1]), w=ja(word))
    if _REGION_RE is None:
        return name
    return _REGION_RE.sub(lambda match: TABLE[match[0]], name)
