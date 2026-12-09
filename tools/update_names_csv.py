"""点位データに出てくる名前のうち、bsm/names_ja.csv に無いものを末尾に追記する。

既存の行は変更しない。localization/jp.json に載っている名前も追加しない。
追記後に最終訳を埋めたら tools/build_jp_json.py で jp.json に反映する。
新しい行の仮訳(中)は今の変換規則の結果（訳せない場合は原名のまま）。
使い方：python tools/update_names_csv.py
"""
import csv
import io
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bsm.i18n import PATTERNS, TABLE, ja, ja_name  # noqa: E402
from bsm.poi import FILES, decode, point_category, point_entries  # noqa: E402

NAMES_CSV = ROOT / "bsm" / "names_ja.csv"
HEADER = ["カテゴリ", "原名", "英名", "仮訳(中)", "仮訳(英)", "最終訳", "件数", "備考"]
CHINESE = re.compile(r"[一-鿿]")


def atoms(name, known=()):
    """「A、B」や「地名·星脉节点」のような名前を、訳す単位の部品に分ける。"""
    if name in known or name in TABLE:
        yield name
        return
    if "、" in name:
        for part in name.split("、"):
            yield from atoms(part, known)
        return
    for pattern, _, _ in PATTERNS:
        if match := pattern.match(name):
            yield from atoms(match[1], known)
            return
    yield name


def main():
    rows, known = [], set()
    if NAMES_CSV.exists():
        reader = csv.reader(io.StringIO(NAMES_CSV.read_text(encoding="utf-8-sig")))
        next(reader, None)
        rows = [row for row in reader if row]
        known = {row[1] for row in rows if len(row) > 1}
    counts, categories = Counter(), {}
    for region, filename in FILES.items():
        path = ROOT / "maps" / "poi" / filename
        if not path.exists():
            print(f"見つかりません（スキップ）：{path}")
            continue
        for point in point_entries(decode(path)):
            if not isinstance(point, dict) or point.get("markerType") == "spawner":
                continue
            label = point.get("displayName") or point.get("categoryLabel")
            if not isinstance(label, str):
                continue
            for name in atoms(label, known):
                counts[name] += 1
                categories.setdefault(name, point_category(point))
    added = []
    for name, count in counts.most_common():
        if name in known or name in TABLE or not CHINESE.search(name):
            continue
        added.append([ja(categories[name]), name, "", ja_name(name), "", "", str(count), "自動追加（変換規則による仮訳）"])
    if not added:
        print("追加する名前はありません")
        return
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(HEADER)
    writer.writerows(rows + added)
    NAMES_CSV.write_text(buffer.getvalue(), encoding="utf-8-sig", newline="")
    print(f"{len(added)} 件追加しました：{NAMES_CSV}")


if __name__ == "__main__":
    main()
