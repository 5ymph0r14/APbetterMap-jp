"""「アップデート」カード：新しいバージョンの確認、ダウンロード、インストール。

確認先とダウンロード元は日本語版の GitHub リリースだけ（本家の Mirror酱・CDK と更新元の選択は使わない）。
「最新版を自動でダウンロードし、閉じるときにインストール」をオンにすると、起動時の確認で見つけた最新版をダウンロードし、ソフトを閉じるときにインストールする（初期設定はオフ）。
通信とディスクの処理はバックグラウンドのスレッドで行い、結果はキュー経由で Tk のスレッドに返す（poll はメインウィンドウが呼ぶ）。
"""
import logging
from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread
import tkinter as tk
from tkinter import ttk
import webbrowser

from . import config, update, updater
from .theme import C
from .version import VERSION
from .widgets import Pill, px

FAMILY = "Yu Gothic UI"


class UpdateCard:
    def __init__(self, window):
        self.window = window
        self.kind = updater.install_kind()
        self.events = SimpleQueue()
        self.work_lock = Lock()      # 古いファイルの片付けとダウンロードが一時フォルダーを同時に触らないように
        self.stop = Event()
        self.card = None
        self.info = None             # 直近の確認結果
        self.state = "idle"          # idle / checking / downloading / ready
        self.message = ""
        self.failed = False
        self.progress = (0, 1)
        self.ready = None            # ダウンロード済みのファイル。ソフトの終了時にインストールする
        self.reopen = False
        auto = window.settings.get("update_auto")
        self.auto = auto if isinstance(auto, bool) else False

    # —— バックグラウンド ——
    def run(self, name, target, *args):
        Thread(target=target, args=args, daemon=True, name=name).start()

    def startup(self):
        self.check(quiet=True)

    def check(self, quiet=False):
        if self.state != "idle":
            return
        self.state, self.failed = "checking", False
        self.message = "新しいバージョンを確認しています…"
        self.refresh()
        self.run("新バージョンを確認", self._check, quiet)

    def _check(self, quiet):
        if quiet and self.kind:
            with self.work_lock:
                updater.discard_work(attempts=5)
        try:
            info = update.check(self.kind)
        except Exception as error:  # noqa: BLE001 — オフラインのときは邪魔をしない
            logging.info("新バージョンの確認に失敗しました：%s", type(error).__name__)
            info = None
        self.events.put(("checked", (info, quiet)))

    def download(self):
        if self.state != "idle" or not self.kind or not self.newer:
            return
        self.state, self.failed, self.progress = "downloading", False, (0, 1)
        self.message = "ダウンロードの準備をしています…"
        self.stop = Event()
        self.refresh()
        self.run("アップデートをダウンロード", self._download, self.info, self.stop)

    def _download(self, info, stop):
        try:
            package = info["github"]
            if package is None:
                raise updater.UpdateError("このリリースには自動アップデート用のファイルがありません。リリースページから手動でダウンロードしてください")
            with self.work_lock:
                path = updater.download(package, self.kind, self._progress, stop)
        except updater.UpdateError as error:
            self.events.put(("failed", str(error)))
        except Exception as error:  # noqa: BLE001
            logging.warning("アップデートに失敗しました：%s", type(error).__name__)
            self.events.put(("failed", "アップデートに失敗しました。「リリースページを開く」から手動でダウンロードしてください"))
        else:
            self.events.put(("ready", path) if path else ("cancelled", None))

    def _progress(self, done, total):
        self.progress = done, total  # 画面側が自分のペースで読む。データの塊ごとにイベントは送らない

    # —— Tk のスレッド ——
    @property
    def newer(self):
        return bool(self.info and update.is_newer(self.info["tag"]))

    def poll(self):
        while True:
            try:
                event, payload = self.events.get_nowait()
            except Empty:
                break
            self.handle(event, payload)
        if self.state == "downloading" and self.card is not None:
            self.show_progress()

    def handle(self, event, payload):
        self.state = "idle"
        if event == "checked":
            info, _quiet = payload
            if info is None:
                self.failed, self.message = True, "新しいバージョンを確認できませんでした。ネットワークを確認してもう一度お試しください"
            else:
                self.info = info
                self.message = (f"新しいバージョン {info['tag']} があります（現在 v{VERSION}）" if self.newer
                                else f"v{VERSION} は最新バージョンです")
                if self.newer:
                    self.window.show_update_link(f"🆕 新バージョン {info['tag']} があります。クリックして更新")
                    if _quiet and self.auto and info["github"] and self.kind:
                        self.refresh()
                        self.download()
                        return
        elif event == "ready":
            self.state, self.ready = "ready", payload
            self.message = "新しいバージョンのダウンロードが終わりました。「インストールして再起動」を押すか、ソフトを閉じたときに自動でインストールします。"
            self.window.show_update_link(f"✓ {self.info['tag']} のダウンロード済み。クリックしてインストール")
        elif event == "failed":
            self.failed, self.message = True, payload
        else:
            self.message = "ダウンロードをキャンセルしました"
        self.refresh()

    def cancel(self):
        self.stop.set()
        self.message = "キャンセルしています…"
        self.refresh()

    def remember(self, key, value):
        self.window.settings[key] = value
        try:
            config.save_values(**{key: value})
        except OSError:
            logging.warning("アップデートの設定を保存できませんでした")  # ソフトを閉じるときにもう一度保存する

    def toggle_auto(self):
        self.auto = not self.auto
        self.remember("update_auto", self.auto)
        self.refresh()

    def install(self):
        """通常の終了処理（進捗の保存）を通してから、メインループの終了後にインストールを始める。"""
        self.reopen = True
        self.window.close()
        self.reopen = self.window.closed  # 保存に失敗して「終了しない」を選んだ場合

    # —— 画面 ——
    def open(self):
        if self.card is not None:
            self.card.lift()
            return
        card = self.card = self.window.floating_card()
        background = {"bg": C.CARD_ELEVATED}
        self.window.floating_header(card, "アップデート", self.close)
        self.message_label = tk.Label(card, fg=C.TEXT, font=(FAMILY, 10), justify="left", anchor="w", **background)
        self.message_label.pack(fill="x", pady=(px(6), 0))
        self.hint = tk.Label(card, fg=C.MUTED, font=(FAMILY, 9), justify="left", anchor="w", **background)
        self.hint.pack(fill="x", pady=(px(4), 0))
        footer = tk.Frame(card, **background)
        footer.pack(side="bottom", fill="x")
        tk.Frame(footer, height=1, bg=C.BORDER).pack(fill="x", pady=(px(12), px(8)))
        self.auto_pill = Pill(footer, self.toggle_auto, compact=True, background=C.CARD_ELEVATED)
        self.auto_pill.pack(anchor="w")
        self.actions = tk.Frame(card, **background)
        self.actions.pack(side="bottom", fill="x", pady=(px(8), 0))
        self.bar = ttk.Progressbar(card, mode="determinate")
        self.notes = tk.Text(card, height=8, width=1, wrap="char", borderwidth=0, highlightthickness=0,
                             bg=C.FIELD, fg=C.TEXT, font=(FAMILY, 9), padx=px(8), pady=px(6))
        self.refresh()
        if self.info is None and self.state == "idle":
            self.check()

    def close(self, _event=None):
        if self.card is not None:
            self.card.destroy()
            self.card = None
            return "break"

    def refresh(self):
        if self.card is None:
            return
        self.message_label.configure(text=self.message, fg=C.DANGER_TEXT if self.failed else C.TEXT)
        self.hint.configure(text="ダウンロード元：日本語版の GitHub リリース。進捗・設定・マップ（data、config.json、maps）はそのまま残ります。"
                            if self.kind else "ソースから実行しているため、自動アップデートはできません。リリースページから更新してください。")
        for child in self.actions.winfo_children():
            child.destroy()

        def button(text, command, primary=True):
            primary = primary and not self.actions.winfo_children()
            Pill(self.actions, command, text, kind="primary" if primary else "normal",
                 background=C.CARD_ELEVATED).pack(side="left", padx=(0, px(6)))

        if self.state == "ready":
            button("インストールして再起動", self.install)
        elif self.state == "downloading":
            if not self.stop.is_set():
                button("キャンセル", self.cancel, primary=False)
        elif self.state == "idle":
            available = self.newer and self.kind and self.info["github"]
            if available:
                button("今すぐ更新", self.download)
            else:
                button("もう一度確認" if self.newer else "更新を確認", self.check, primary=False)
            if self.newer:
                button("リリースページを開く", lambda: webbrowser.open(self.info["page"]), primary=False)
                if self.kind and not available and not self.failed:
                    # 新しい版はあるのに、自動アップデート用のファイル（SHA-256 付き）が見つからないとき
                    self.message_label.configure(text=f"{self.message}\nGitHub から配布ファイルを取得できませんでした。"
                                                      "もう一度確認するか、リリースページから手動でダウンロードしてください。")
        self.auto_pill.update_label(("● " if self.auto else "○ ") + "最新版を自動でダウンロードし、閉じるときにインストール", self.auto)
        if self.newer:
            self.notes.configure(state="normal")
            self.notes.delete("1.0", "end")
            notes = update.release_notes(self.info["notes"], self.info["tag"])
            self.notes.insert("1.0", notes)
            lines = sum(1 + len(line) // 30 for line in notes.split("\n"))
            self.notes.configure(state="disabled", height=max(3, min(10, lines)))
        self.bar.pack_forget()
        self.notes.pack_forget()
        if self.state == "downloading":
            self.bar.pack(side="bottom", fill="x", pady=(px(8), 0))
            self.show_progress()
        if self.newer:
            self.notes.pack(fill="both", expand=True, pady=(px(8), 0))
        self.place()

    def show_progress(self):
        done, total = self.progress
        self.bar.configure(value=done, maximum=max(total, 1))
        if done and not self.stop.is_set():
            self.message_label.configure(text=f"{self.info['tag']} をダウンロード中 · {done / 1e6:.0f} / {total / 1e6:.0f} MB"
                                         if done < total else "確認して解凍しています…")

    def place(self):
        if self.card is None:
            return
        canvas = self.window.canvas
        width = max(1, min(px(440), canvas.winfo_width() - px(16)))
        for label in (self.message_label, self.hint):
            label.configure(wraplength=max(1, width - px(36)))
        self.card.update_idletasks()
        height = max(1, min(self.card.winfo_reqheight(), canvas.winfo_height() - px(16)))
        self.card.place(relx=.5, rely=.5, anchor="center", width=width, height=height)
        self.card.lift()
