"""ローカル管理用の bsm/kibo_attributes.csv から、アプリが読む localization/kibo_attributes.json を作る。

CSV の「属性1」「属性2」を使う（空なら「仮属性1」「仮属性2」で補い、警告を出す）。
属性の並び順（表示タブのメニュー順）は ORDER で決める。
使い方：python tools/build_kibo_attributes.py
"""
import csv
import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "bsm" / "kibo_attributes.csv"
JSON_PATH = ROOT / "localization" / "kibo_attributes.json"
ORDER = ("火", "風", "地", "木", "氷", "水", "雷", "光", "闇")


def read_csv(path):
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise SystemExit(f"CSV を読み込めません：{path}")


def cells(row, *columns):
    return [value for column in columns if (value := (row.get(column) or "").strip())]


def main():
    kibo, problems = {}, 0
    for line, row in enumerate(csv.DictReader(io.StringIO(read_csv(CSV_PATH))), start=2):
        pet_id = (row.get("petId") or "").strip()
        if not pet_id:
            continue
        name = (row.get("原名") or "").strip()
        attributes = cells(row, "属性1", "属性2")
        if not attributes:
            attributes = cells(row, "仮属性1", "仮属性2")
            if attributes:
                print(f"{line} 行目：属性が空のため仮属性を使います（{name} → {''.join(attributes)}）")
        unknown = [value for value in attributes if value not in ORDER]
        if not attributes or unknown:
            print(f"{line} 行目：属性が空か不明のため書き出しません（{name}：{''.join(attributes)}）")
            problems += 1
            continue
        if pet_id in kibo:
            print(f"{line} 行目：petId {pet_id} が重複しています。後の行を使います")
        kibo[pet_id] = {"原名": name, "属性": list(dict.fromkeys(attributes))}
    ordered = sorted(kibo.items(), key=lambda item: (not item[0].isdigit(), int(item[0]) if item[0].isdigit() else 0, item[0]))
    # 差分を見やすくするため、1 種類 1 行で書き出す
    lines = [f'  "属性": {json.dumps(list(ORDER), ensure_ascii=False)},', '  "キボ": {']
    lines += [f"    {json.dumps(pet_id)}: {json.dumps(entry, ensure_ascii=False)}," for pet_id, entry in ordered]
    if ordered:
        lines[-1] = lines[-1][:-1]
    text = "{\n" + "\n".join(lines) + "\n  }\n}\n"
    json.loads(text)
    JSON_PATH.write_text(text, encoding="utf-8", newline="\r\n")
    print(f"{JSON_PATH.relative_to(ROOT)} に {len(kibo)} 種類を書き出しました" + (f"（{problems} 行は除外）" if problems else ""))


if __name__ == "__main__":
    main()
