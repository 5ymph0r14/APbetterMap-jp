"""アプリ内アップデート：ダウンロード、確認、入れ替え、起動し直し。

- インストーラー版（フォルダに unins000.exe がある）：インストーラーをダウンロードし、終了後に上書きインストールする。
- zip 版：zip をダウンロードして .apb-update/new に解凍し、終了後に**新しい版の exe 自身**がファイルを入れ替える。
  失敗したら旧版に戻す。
- ソースから実行：自動アップデートはせず、リリースページを開くだけ。

data/、config.json、logs/ には一切触れない。ダウンロード元は日本語版の GitHub リリースだけ（bsm/update.py）。
"""
import ctypes as c
from ctypes import wintypes as w
import filecmp
import hashlib
import logging
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import time
from urllib.request import Request, urlopen
import zipfile

from .mapdata import ROOT
from .update import USER_AGENT

EXE = "APbetterMap.exe"
WORK = ".apb-update"
KEEP = {"data", "logs", "config.json", WORK, "unins000.exe", "unins000.dat"}
PACKAGE_LIMIT = 600_000_000     # ダウンロードの大きさの上限
UNPACKED_LIMIT = 2_000_000_000  # 解凍後の大きさの上限


class UpdateError(Exception):
    """そのまま画面に表示できる、アップデート失敗の理由。"""


def install_kind(root=ROOT, frozen=None):
    """"setup" / "zip"。ソースから実行しているときは None。"""
    if not (getattr(sys, "frozen", False) if frozen is None else frozen):
        return None
    return "setup" if (Path(root) / "unins000.exe").is_file() else "zip"


# —— ダウンロード ——
def download(package, kind, progress, stop, *, root=ROOT, opener=urlopen):
    """ダウンロードして SHA-256 を確認する。zip 版は解凍まで行う。起動するファイルを返し、キャンセルしたら None。"""
    work = Path(root) / WORK
    discard_work(root)
    size = package["size"]
    need = (size or 200_000_000) * (4 if kind == "zip" else 2)
    try:
        work.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(work).free < need:
            raise UpdateError(f"ディスクの空き容量が足りません（{need / 1e6:.0f} MB 以上必要です）")
        archive = work / ("setup.exe" if kind == "setup" else "package.zip")
        digest, received = hashlib.sha256(), 0
        request = Request(package["url"], headers={"User-Agent": USER_AGENT})
        with opener(request, timeout=30) as reply, open(archive, "wb") as output:
            while chunk := reply.read(1 << 18):
                if stop.is_set():
                    break
                received += len(chunk)
                if received > PACKAGE_LIMIT:
                    raise UpdateError("ダウンロードしたファイルの大きさが異常なため、中止しました")
                output.write(chunk)
                digest.update(chunk)
                progress(received, max(size, received))
        if stop.is_set():
            discard_work(root)
            return None
        if digest.hexdigest() != package["sha256"]:
            raise UpdateError("ダウンロードしたファイルが不完全か壊れています。もう一度お試しください")
        if kind == "setup":
            return archive
        staged = unpack(archive, work / "new", stop)
        archive.unlink(missing_ok=True)
        if staged is None:
            discard_work(root)
        return staged
    except UpdateError:
        discard_work(root)
        raise
    except Exception as error:
        discard_work(root)
        # 元の例外の文字列は残さない（署名付きのダウンロード URL が含まれることがある）。
        logging.warning("アップデートのダウンロードに失敗しました：%s", type(error).__name__)
        raise UpdateError("ファイルを書き込めませんでした。ディスクとフォルダーの権限を確認してください" if isinstance(error, PermissionError)
                          else "ダウンロードに失敗しました。ネットワークを確認してもう一度お試しください") from None


def unpack(archive, folder, stop):
    """すべての中身を確認してから解凍し、新しい版の exe のパスを返す。"""
    try:
        with zipfile.ZipFile(archive) as bundle:
            members = bundle.infolist()
            if sum(member.file_size for member in members) > UNPACKED_LIMIT:
                raise UpdateError("アップデートのファイルの中身が異常なため、中止しました")
            for member in members:
                name = member.filename.replace("\\", "/")
                parts = PurePosixPath(name).parts
                if (not parts or name.startswith("/") or ".." in parts or ":" in name
                        or (member.external_attr >> 16) & 0o170000 == 0o120000):
                    raise UpdateError("アップデートのファイルの中身が異常なため、中止しました")
            for member in members:
                if stop.is_set():
                    return None
                bundle.extract(member, folder)
    except zipfile.BadZipFile:
        raise UpdateError("アップデートのファイルが壊れています。もう一度お試しください") from None
    # zip の直下に exe がある形と、フォルダーを1段挟んだ形（日本語版は APbetterMap-jp/）の両方に対応する。
    for exe in (folder / EXE, *folder.glob(f"*/{EXE}")):
        if exe.is_file() and (exe.parent / "_internal").is_dir():
            return exe
    raise UpdateError("アップデートのファイルの中にプログラムが見つかりません")


def discard_work(root=ROOT, attempts=1, sleep=time.sleep):
    """アップデート用の一時フォルダーを消す（このソフトが作った .apb-update だけ）。"""
    folder = Path(root) / WORK
    for attempt in range(attempts):
        if not folder.exists():
            return True
        shutil.rmtree(folder, ignore_errors=True)
        if folder.exists() and attempt < attempts - 1:
            sleep(1)
    return not folder.exists()


# —— 入れ替え ——
def launch(path, kind, root=ROOT, *, reopen=True):
    """このソフトが終了する直前に呼ぶ：インストーラーか新しい版の exe に引き継ぐ。reopen=False なら入れ替え後に起動しない。"""
    if kind == "setup":
        command = [str(path), "/SILENT" if reopen else "/VERYSILENT", "/NORESTART",
                   f"/RELAUNCH={int(reopen)}", f"/DIR={root}"]
    else:
        command = [str(path), "--apply-update", str(root), "--wait-pid", str(os.getpid())]
        if not reopen:
            command.append("--no-open")
    start(command, cwd=Path(path).parent)


def start(command, cwd):
    """別のプログラムを起動する。PyInstaller が子プロセス用に設定する環境変数を外す（外さないと新しい版が旧版のライブラリを探す）。"""
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(("_PYI_", "_MEIPASS"))}
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    if getattr(sys, "frozen", False):
        c.WinDLL("kernel32").SetDllDirectoryW(None)
    subprocess.Popen(command, cwd=cwd, env=environment, close_fds=True)


def wait_exit(pid, timeout=60):
    """旧版の終了を待つ。タイムアウトしたら False。"""
    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = w.HANDLE
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return True
    try:
        return kernel.WaitForSingleObject(handle, round(timeout * 1000)) == 0
    finally:
        kernel.CloseHandle(handle)


def _retry(action, *args, attempts=20, sleep=time.sleep):
    """ウイルス対策ソフトや検索インデックスが、終了直後のプログラムのファイルを一時的に使っていることがある。"""
    for attempt in range(attempts):
        try:
            return action(*args)
        except PermissionError:
            if attempt == attempts - 1:
                raise
            sleep(.5)


def replace_files(source, target, *, sleep=time.sleep):
    """source の新しい版を target に入れ替える。どこかで失敗したら旧版に戻して例外を出す。"""
    source, target = Path(source), Path(target)
    work = target / WORK
    backup, ready = work / "backup", work / "ready"
    for folder in (backup, ready):
        shutil.rmtree(folder, ignore_errors=True)
    # 時間のかかるコピーを先に済ませ、旧ファイルを動かすときは名前の変更だけにする。
    shutil.copytree(source / "_internal", ready / "_internal")
    swaps = [(ready / "_internal", target / "_internal")]
    for path in source.rglob("*"):
        relative = path.relative_to(source)
        if path.is_dir() or relative.parts[0] in KEEP or relative.parts[0] == "_internal" or relative.name == EXE:
            continue
        destination = target / relative
        if destination.is_file() and filecmp.cmp(path, destination, shallow=False):
            continue
        copy = ready / relative
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, copy)
        swaps.append((copy, destination))
    shutil.copy2(source / EXE, ready / EXE)
    swaps.append((ready / EXE, target / EXE))
    moved, placed = [], []
    try:
        for new, old in swaps:
            if old.exists():
                kept = backup / old.relative_to(target)
                kept.parent.mkdir(parents=True, exist_ok=True)
                _retry(os.rename, old, kept, sleep=sleep)
                moved.append((kept, old))
            old.parent.mkdir(parents=True, exist_ok=True)
            _retry(os.rename, new, old, sleep=sleep)
            placed.append(old)
    except OSError:
        for path in reversed(placed):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        for kept, old in reversed(moved):
            _retry(os.rename, kept, old, sleep=sleep)
        raise


def apply_update(target, pid, *, source=ROOT, reopen=True, show_error=None):
    """新しい版が --apply-update 付きで起動したときに実行する：旧版の終了を待ち、入れ替えて、新しい版を起動する。"""
    target, source = Path(target).resolve(), Path(source).resolve()
    if not (target / EXE).is_file() or (target / WORK).resolve() not in source.parents:
        raise ValueError("アップデート先のフォルダーが正しくありません")
    (target / "logs").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, filename=target / "logs" / "update.log", encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        if not wait_exit(pid):
            raise UpdateError("旧バージョンがまだ終了していません")
        replace_files(source, target)
        logging.info("アップデートが完了しました")
    except (OSError, UpdateError, shutil.Error) as error:
        logging.exception("アップデートに失敗したため、旧バージョンのままにしました")
        if show_error:
            show_error(error)
        if isinstance(error, UpdateError):
            return False  # 旧版がまだ開いているので、起動し直さない
    if reopen:
        start([str(target / EXE)], cwd=target)
    return True
