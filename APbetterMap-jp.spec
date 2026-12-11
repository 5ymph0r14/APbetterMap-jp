# APbetterMap 日本語版の Windows ビルド設定（PyInstaller）。
# 使い方：pyinstaller --noconfirm APbetterMap-jp.spec  → dist\APbetterMap\APbetterMap.exe
# マップ素材（maps\）は同梱しない。初回起動時にアプリの「素材をダウンロード」で取得する。
# exe 名は installer\APbetterMap.iss に合わせて APbetterMap.exe のままにしている。
import importlib.util

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = [
    ('assets', 'assets'),                    # アイコン・プリセットルート・境界データ・特殊キボのテンプレート
    ('bsm/web/index.html', 'bsm/web'),       # スマホ同期のページ
    ('localization/jp.json', 'localization'),  # 日本語の対訳
    ('localization/kibo_attributes.json', 'localization'),  # キボの属性（表示タブの属性フィルタ）
]
hiddenimports = []
# 文字認識（WinRT OCR）を使う場合だけ winrt を同梱する。入っていなければ文字認識なしでビルドされる。
if importlib.util.find_spec('winrt') is not None:
    datas += collect_data_files('winrt', includes=['**/*.pywinrt'])
    hiddenimports += collect_submodules('winrt')

a = Analysis(['app.py'], pathex=[], binaries=[], datas=datas,
             hiddenimports=hiddenimports, hookspath=[], hooksconfig={},
             runtime_hooks=[], excludes=['pytest'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='APbetterMap',
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=False, icon='assets/app.ico')
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='APbetterMap')
