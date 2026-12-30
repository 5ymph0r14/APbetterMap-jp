"""アプリ内アップデート：確認、SHA-256 の照合、解凍、入れ替え、失敗時の巻き戻し。通信せず、実際のインストール先にも触れない。"""
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch
import zipfile

from bsm import config, update, updater
from bsm.update_card import UpdateCard


def reply(payload):
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


NOTES = "## APbetterMap 日本語版 {tag}\n\n説明\n\n### 主な変更点\n- **新機能**：[説明](https://x)\n  - 詳細\n\n### 不具合の報告\n- その他"


def github(tag, digest="a" * 64, repo=update.REPO):
    base = f"https://github.com/{repo}/releases/"
    names = (f"APbetterMap-jp-{tag}-win64-setup.exe", f"APbetterMap-{tag}-win64.zip")
    return {"tag_name": tag, "html_url": base + f"tag/{tag}", "body": NOTES.format(tag=tag), "assets": [
        {"name": name, "size": 5, "digest": f"sha256:{digest}", "browser_download_url": base + f"download/{tag}/{name}"}
        for name in names]}


def opener(payload, requests=None):
    def open_(request, timeout):
        if requests is not None:
            requests.append(request.full_url)
        if isinstance(payload, Exception):
            raise payload
        return reply(payload)
    return open_


class QueryTests(unittest.TestCase):
    def test_only_the_japanese_github_release_is_asked(self):
        seen = []
        info = update.check("zip", opener(github("v9.0.0-jp1"), seen))
        self.assertEqual(seen, [update.LATEST_API])
        self.assertIn("5ymph0r14/APbetterMap-jp", seen[0])
        self.assertEqual(info["tag"], "v9.0.0-jp1")
        self.assertTrue(info["github"]["url"].endswith("APbetterMap-v9.0.0-jp1-win64.zip"))
        setup = update.check("setup", opener(github("v9.0.0-jp1")))["github"]
        self.assertTrue(setup["url"].endswith("APbetterMap-jp-v9.0.0-jp1-win64-setup.exe"))
        self.assertIsNone(update.check(None, opener(github("v9.0.0-jp1")))["github"])

    def test_network_failure_or_unreadable_tag_raises(self):
        with self.assertRaises(OSError):
            update.check("zip", opener(OSError()))
        with self.assertRaises(ValueError):
            update.check("zip", opener(github("nightly")))

    def test_unverifiable_or_foreign_package_is_refused(self):
        self.assertIsNone(update.github_package(update.latest_release(opener=opener(
            github("v9.0.0-jp1", digest="bad"))), "zip"))
        foreign = github("v9.0.0-jp1", repo="KaCarl19/APbetterMap")
        self.assertIsNone(update.github_package(update.latest_release(opener=opener(foreign)), "zip"))
        original = github("v9.0.0")
        for asset in original["assets"]:
            asset["name"] = asset["name"].replace("win64.zip", "win64-full.zip")
        self.assertIsNone(update.github_package(update.latest_release(opener=opener(original)), "zip"))

    def test_release_notes_keep_only_main_changes(self):
        self.assertEqual(update.release_notes(NOTES.format(tag="v9.0.0-jp1"), "v9.0.0-jp1"), "• 新機能：説明\n  • 詳細")
        self.assertEqual(update.release_notes("- そのまま", "v1"), "• そのまま")


class SettingsTests(unittest.TestCase):
    def test_saving_keeps_other_settings(self):
        with TemporaryDirectory() as folder, patch.object(config, "PATH", Path(folder) / "config.json"):
            config.PATH.write_text('{"zoom": 2, "calibration": {"1x1": [1]}}', encoding="utf-8")
            config.save_values(extra="x")
            config.save_values(extra=None, flag=True)
            self.assertEqual(json.loads(config.PATH.read_text("utf-8")),
                             {"zoom": 2, "calibration": {"1x1": [1]}, "flag": True})


def package(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, text in files.items():
            bundle.writestr(name, text)
    return buffer.getvalue()


NEW = {"APbetterMap.exe": "new exe", "_internal/a.dll": "new a", "maps/tiles/1.png": "new tile",
       "maps/tiles/same.png": "same", "説明.txt": "new"}


class AutoSettingTests(unittest.TestCase):
    def test_auto_download_setting(self):
        for settings, expected in (({}, False), ({"update_auto": True}, True), ({"update_auto": "bad"}, False),
                                   ({"mirror_auto": True}, False)):  # 本家の Mirror酱 の設定は使わない
            card = UpdateCard(Mock(settings=settings))
            self.assertIs(card.auto, expected)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        for name, text in {"APbetterMap.exe": "old exe", "_internal/a.dll": "old a", "_internal/stale.dll": "old",
                           "maps/tiles/1.png": "old tile", "maps/tiles/same.png": "same", "maps/cache/c": "cache",
                           "data/user.json": "progress", "config.json": "settings", "logs/bsm.log": "log"}.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.before = self.snapshot()

    def snapshot(self):
        return {path.relative_to(self.root).as_posix(): path.read_text("utf-8") for path in self.root.rglob("*")
                if path.is_file() and updater.WORK not in path.parts}

    def fetch(self, content, kind="zip", digest=None, stop=None, progress=lambda *_: None):
        spec = {"url": "https://x/p", "size": len(content),
                "sha256": digest or hashlib.sha256(content).hexdigest()}
        return updater.download(spec, kind, progress, stop or Event(), root=self.root,
                                opener=lambda request, timeout: io.BytesIO(content))

    def test_kind(self):
        self.assertIsNone(updater.install_kind(self.root, frozen=False))
        self.assertEqual(updater.install_kind(self.root, frozen=True), "zip")
        (self.root / "unins000.exe").touch()
        self.assertEqual(updater.install_kind(self.root, frozen=True), "setup")

    def test_replaces_program_and_keeps_player_data(self):
        for prefix in ("", "APbetterMap-jp/"):  # zip にフォルダーが1段挟まっていることがある（日本語版の形）
            exe = self.fetch(package({prefix + name: text for name, text in
                                      {**NEW, "data/user.json": "bad", "config.json": "bad"}.items()}))
            updater.replace_files(exe.parent, self.root)
            after = self.snapshot()
            for name, text in NEW.items():
                self.assertEqual(after[name], text)
            for name in ("data/user.json", "config.json", "logs/bsm.log", "maps/cache/c"):
                self.assertEqual(after[name], self.before[name])
            self.assertNotIn("_internal/stale.dll", after)
        self.assertTrue(updater.discard_work(self.root))
        self.assertFalse((self.root / updater.WORK).exists())

    def test_any_failed_step_restores_the_old_version(self):
        exe = self.fetch(package(NEW))
        real, total = updater.os.rename, 7  # _internal 2 回、マップ画像 2 回、新しい説明 1 回、exe 2 回
        for broken in range(total):
            count = iter(range(100))

            def rename(source, target):
                if next(count) == broken:
                    raise OSError("ディスクのエラー")
                real(source, target)

            with self.subTest(broken=broken), patch.object(updater.os, "rename", rename):
                with self.assertRaises(OSError):
                    updater.replace_files(exe.parent, self.root, sleep=lambda _: None)
                self.assertEqual(self.snapshot(), self.before)
        with patch.object(updater.os, "rename", side_effect=real) as counted:
            updater.replace_files(exe.parent, self.root)
        self.assertEqual(counted.call_count, total)

    def test_busy_file_is_retried(self):
        exe = self.fetch(package(NEW))
        real, failures = updater.os.rename, iter([PermissionError(), PermissionError()])

        def rename(source, target):
            for error in failures:
                raise error
            real(source, target)

        with patch.object(updater.os, "rename", rename):
            updater.replace_files(exe.parent, self.root, sleep=lambda _: None)
        self.assertEqual(self.snapshot()["APbetterMap.exe"], "new exe")

    def test_bad_downloads_leave_nothing_behind(self):
        content = package(NEW)
        cases = [(content, "0" * 64), (b"not a zip", None), (package({"readme.txt": "x"}), None)]
        cases += [(package({**NEW, name: "x"}), None) for name in ("../evil.txt", "/evil.txt", "C:/evil.txt", "a\\..\\..\\b")]
        for data, digest in cases:
            with self.subTest(size=len(data)), self.assertRaises(updater.UpdateError):
                self.fetch(data, digest=digest)
            self.assertFalse((self.root / updater.WORK).exists())
        self.assertEqual(self.snapshot(), self.before)

    def test_cancel_and_network_error(self):
        stop = Event()
        stop.set()
        self.assertIsNone(self.fetch(package(NEW), stop=stop))
        self.assertFalse((self.root / updater.WORK).exists())
        with self.assertLogs(level="WARNING") as logs, self.assertRaises(updater.UpdateError):
            updater.download({"url": "https://x/?sign=1", "size": 1, "sha256": "0" * 64}, "zip", Mock(), Event(),
                             root=self.root, opener=Mock(side_effect=OSError("https://x/?sign=1")))
        self.assertNotIn("sign", "\n".join(logs.output))

    def test_apply_refuses_unrelated_folder(self):
        with patch.object(updater, "start") as start, self.assertRaises(ValueError):
            updater.apply_update(self.root, 1, source=self.root.parent)
        start.assert_not_called()

    def test_launch_commands(self):
        with patch.object(updater, "start") as start:
            updater.launch(self.root / "setup.exe", "setup", self.root)
            self.assertIn("/RELAUNCH=1", start.call_args.args[0])
            updater.launch(self.root / "setup.exe", "setup", self.root, reopen=False)
            self.assertIn("/VERYSILENT", start.call_args.args[0])
            updater.launch(self.root / "x.exe", "zip", self.root, reopen=False)
            self.assertIn("--no-open", start.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
