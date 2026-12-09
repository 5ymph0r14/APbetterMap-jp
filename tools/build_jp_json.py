"""ローカル管理用の bsm/names_ja.csv から、アプリが読む localization/jp.json を作る。

CSV の「最終訳」を使う（空の行は「仮訳(中)」→「仮訳(英)」の順で補い、警告を出す）。
カテゴリ列の「（カテゴリ名）」は「カテゴリ」、「（共通語句）」は「共通」として書き出す。
使い方：python tools/build_jp_json.py
"""
import csv
import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "bsm" / "names_ja.csv"
JSON_PATH = ROOT / "localization" / "jp.json"
CATEGORY_NAMES = {"（カテゴリ名）": "カテゴリ", "（共通語句）": "共通"}


def main():
    text = CSV_PATH.read_bytes()
    for encoding in ("utf-8-sig", "cp932"):
        try:
            text = text.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise SystemExit(f"CSV を読み込めません：{CSV_PATH}")
    result, seen = {}, {}
    for line, row in enumerate(csv.DictReader(io.StringIO(text)), start=2):
        name = (row.get("原名") or "").strip()
        if not name:
            continue
        value = next((cell.strip() for column in ("最終訳", "仮訳(中)", "仮訳(英)")
                      if (cell := row.get(column)) and cell.strip()), "")
        if not value:
            print(f"{line} 行目：訳が空のため書き出しません（{name}）")
            continue
        if not (row.get("最終訳") or "").strip():
            print(f"{line} 行目：最終訳が空のため仮訳を使います（{name} → {value}）")
        if name in seen:
            print(f"{line} 行目：原名が {seen[name]} 行目と重複しています（{name}）。後の行を使います")
            for names in result.values():
                names.pop(name, None)
        seen[name] = line
        category = (row.get("カテゴリ") or "").strip() or "その他"
        result.setdefault(CATEGORY_NAMES.get(category, category), {})[name] = value
    result = {category: names for category, names in result.items() if names}
    JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    JSON_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8", newline="\r\n")
    total = sum(map(len, result.values()))
    print(f"{total} 件（{len(result)} カテゴリ）を書き出しました：{JSON_PATH}")


if __name__ == "__main__":
    main()
