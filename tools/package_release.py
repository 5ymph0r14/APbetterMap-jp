"""PyInstaller の出力（dist/APbetterMap）から配布用 zip を作る。

許可したファイルだけを入れる（data/・config.json・logs/・maps/ などの個人データやマップ素材は入れない）。
出力：.release/APbetterMap-v<バージョン>-win64.zip（例：APbetterMap-v1.8.1-jp2-win64.zip） と .release/SHA256SUMS.txt
使い方：
    pyinstaller --noconfirm APbetterMap-jp.spec
    python tools/package_release.py
"""
import hashlib
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bsm.version import VERSION  # noqa: E402

SOURCE = ROOT / "dist" / "APbetterMap"
OUTPUT = ROOT / ".release"
TOP = "APbetterMap-jp"
FILENAME = f"APbetterMap-v{VERSION}-win64.zip"
# exe と同じフォルダーに置く文書（リポジトリから入れる）
DOCUMENTS = ["README.md", "README-ORIGIN.md", "THIRD-PARTY-NOTICES.md"]
# _internal 内に必ず入っているべきもの（ビルド設定の漏れを検出する）
REQUIRED = ["_internal/localization/jp.json", "_internal/bsm/web/index.html",
            "_internal/assets/app.ico", "_internal/assets/routes"]


def main():
    exe = SOURCE / "APbetterMap.exe"
    internal = SOURCE / "_internal"
    if not exe.is_file() or not internal.is_dir():
        raise SystemExit(f"ビルド結果が見つかりません：{SOURCE}\n先に pyinstaller --noconfirm APbetterMap-jp.spec を実行してください")
    missing = [name for name in REQUIRED if not (SOURCE / name).exists()]
    if missing:
        raise SystemExit("ビルド結果に必要なファイルがありません：" + "、".join(missing))
    entries = [(exe, exe.name)]
    entries += [(path, path.relative_to(SOURCE).as_posix())
                for path in sorted(internal.rglob("*")) if path.is_file()]
    for name in DOCUMENTS:
        path = ROOT / name
        if not path.is_file():
            raise SystemExit(f"文書が見つかりません：{path}")
        entries.append((path, name))
    for path, _ in entries:
        if path.is_symlink():
            raise SystemExit(f"リンクは入れられません：{path}")
    OUTPUT.mkdir(exist_ok=True)
    archive = OUTPUT / FILENAME
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path, name in entries:
            z.write(path, f"{TOP}/{name}")
    with zipfile.ZipFile(archive) as z:
        if bad := z.testzip():
            raise SystemExit(f"zip が壊れています：{bad}")
    with archive.open("rb") as handle:
        checksum = hashlib.file_digest(handle, "sha256").hexdigest()
    (OUTPUT / "SHA256SUMS.txt").write_text(f"{checksum}  {FILENAME}\n", encoding="ascii")
    print(f"{archive}：{archive.stat().st_size:,} バイト、{len(entries)} ファイル")
    print(f"SHA256：{checksum}")


if __name__ == "__main__":
    main()
