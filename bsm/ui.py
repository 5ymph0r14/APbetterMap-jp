from collections import Counter, deque
from concurrent.futures import Future
from copy import copy, deepcopy
from itertools import chain
import logging
import math
import os
from pathlib import Path
from queue import Empty
from threading import Thread
from time import perf_counter, time
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk
import webbrowser

from PIL import Image, ImageTk

from .automark import AUTO_RADIUS, CATEGORIES_BY_HINT, FIX_MAX_AGE
from .capture import (ENGINE_CLASSES, GameWindowPreference, ancestor, browser_window, foreground, web_browser,
                      game_window_choices, is_window, mouse_down, preferred_game_window, set_foreground,
                      show_window, suppress_startup_activation)
from .config import save
from .hotkey import GlobalHotkey, event_hotkey, hotkey_hint
from .i18n import ja
from .locator import FOG_STATE
from .mapdata import clear_tiles, REGIONS, SIZE
from . import migrate, minimap_done
from .overlay import OverlayWindow, WARNING, short_tracker_status
from .kibo_attributes import (ATTRIBUTE_ORDER, FILTER_CATEGORY as KIBO_FILTER_CATEGORY, ICON_PREFIX as ELEMENT_ICON_PREFIX,
                              filter_key, icon_key, load_icon)
from .poi import POIIndex, Point, enabled
from .regions import region_revision, regions_if_ready, set_ready_listener
from .render import (GAME_PIN_STYLE, LEGACY_PIN_STYLE, METERS_PER_PIXEL, SpawnViewport,
                     clear_region_render_cache,
                     clipped_route, pin, pin_size_limit, player_marker, preset_route_layer, scale_pill,
                     screen_point, viewport_image)
from .explore import SCAN_METERS_STEP
from .sweep import (SPAWN_RANGE_METERS, SweepTracker, catch_image_path, delete_catch_image,
                    save_catch_image, spawn_layer)
from .store import (DRAW_COLORS, MAIN_OPACITY_MAX, MAIN_OPACITY_MIN, MAIN_OPACITY_STEP,
                    MAX_POINTS, MAX_STROKES, REGION_LAYER_KEYS, ROUTE_EXTENSION, ROUTE_LIMIT_NOTICE, UserStore,
                    clamp_main_opacity, clamp_sweep_radius, merge_route_strokes, overlay_defaults,
                    copy_preset_strokes, decode_share_code, encode_share_code, load_route_presets,
                    read_route_file, shown_route_presets, toggle_route_preset, write_route_file,
                    MARKER_EXTENSION, SAVED_ROUTE_LIMIT, decode_marker_code, delete_saved_route,
                    encode_marker_code, merge_markers, read_marker_file, save_route_snapshot,
                    shown_saved_routes, toggle_saved_route, write_marker_file)
from .drawing import new_stroke
from .theme import C, apply_theme, dark_title, recolor, set_noactivate, set_palette
from .update_card import UpdateCard
from .version import VERSION
from . import widgets
from .widgets import (DarkList, Pill, Row, SearchField, Segmented, StatusChip, layer_groups, rounded,
                      px, rounded_coords)

CHOICES = {"auto": "自動", **REGIONS}
UNCOVERED_MAX_ZOOM = .2
PRESET_VIEW_MARGIN = 72
SHARE_POLL_MS = 40
MOVE_MODES = (("auto", "自動"), ("foot", "徒歩"), ("mount", "騎乗"))
TABS = (("layers", "表示"), ("search", "検索"), ("nearby", "周辺"), ("markers", "マーカー"), ("sweep", "キボ周回"), ("routes", "ルート"))
CATCH_CATEGORY = "特殊キボ"
ASSETS_README = "https://github.com/KaCarl19/APbetterMap#素材来源与免责声明"
GAME_ICON_CREDIT = "ゲームアイコン：素素地図 lsxy.susudesu.com（CC BY-NC 4.0、ゲーム画像の著作権は Manjuu（上海蛮啾）に帰属）"
REGION_LAYER_LABELS = ("エリア境界", "エリア名", "マップ外縁")


def geometry_on_screen(geometry):
    """上次保存的窗口位置是否还在某块显示器上（副屏拔掉后窗口会开在看不见的地方）。"""
    import ctypes
    import re
    from ctypes import wintypes as w
    match = re.fullmatch(r"(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)", str(geometry).strip())
    if not match:
        return False
    width, height = int(match[1]), int(match[2])
    x, y = int(match[3].replace("+-", "-").lstrip("+")), int(match[4].replace("+-", "-").lstrip("+"))
    if match[3].startswith("-") and not match[3].startswith("+"):
        return True  # 从右边缘算起的位置（默认值），交给系统处理
    rect = w.RECT(x + 40, y + 10, x + min(width, 200), y + min(height, 60))  # 标题栏附近要能看到
    try:
        user = ctypes.windll.user32
        user.MonitorFromRect.restype = w.HMONITOR
        return bool(user.MonitorFromRect(ctypes.byref(rect), 0))  # MONITOR_DEFAULTTONULL
    except (AttributeError, OSError):
        return True


DONE_RADIUS_METERS = 20
DONE_UNDO_SECONDS = 10
DONE_FEEDBACK_MS = 2000
AUTO_DONE_LABEL = "探索済み自動化（宝箱/謎解き/星の律動）"
MINIMAP_DONE_LABEL = "ミニマップのチェックを同期（ウミィ／チャレンジ）"
# 毎日リポップしうる宝箱（「宝箱の出現候補」）。探索済みをまとめて解除できるようにする
REPOP_CHEST_CATEGORY = "宝箱刷新候选"
REPOP_CHEST_CLEAR_LABEL = "リポップ宝箱の探索状態をクリア"
SPECIAL_KIBO_MESSAGE = "近くに特殊キボがいます"
SPECIAL_KIBO_NOTICE_SECONDS = 6
ALERT_SOUND_LIMIT = 5 * 1024 * 1024
SPECIAL_KIBO_OPTIONS = (("special_kibo", "特殊キボ通知"), ("special_kibo_sound", "通知音"))


def nearest_done_candidate(index, fix, region, filters, done, *, radius=DONE_RADIUS_METERS):
    meters = METERS_PER_PIXEL.get(region)
    if index is None or fix is None or fix.region != region or meters is None:
        return None
    nearby = index.nearby(fix.x, fix.y, {**filters, "自定义标记": False}, done, limit=1)
    if nearby:
        point, pixels, _ = nearby[0]
        distance = pixels * meters
        if distance <= radius:
            return point, distance
    return None


def nearest_auto_candidate(index, fix, region, filters, done, hint):
    if index is None or fix is None or fix.region != region:
        return None
    allowed = CATEGORIES_BY_HINT.get(hint, CATEGORIES_BY_HINT[None])
    visible = {p.category: p.category in allowed and enabled(p.category, filters) for p in index.points}
    return nearest_done_candidate(index, fix, region, visible, done, radius=AUTO_RADIUS)


class MapWindow:
    def __init__(self, root, settings, worker, lan_factory, hotkey, done_hotkey=None):
        self.root, self.settings, self.worker = root, settings, worker
        set_ready_listener(lambda: worker.events.put(("regions_ready", None)))
        self.store = UserStore()
        self.route_presets = load_route_presets()
        self.preset_ui_key = self.preset_map_cache = None
        self.route_share_card = self.route_share_job = None
        saved_window = self.store.data.get("game_window")
        self.worker.game_window = GameWindowPreference(saved_window) if saved_window else None
        self.game_missing_since = None
        self.game_window_card = None
        self.minimap_picker = None
        self.minimap_shot_waiting = False
        self.sweep = SweepTracker.from_data(self.store.data["sweep"], store=self.store)
        self.catch_root = self.store.path.parent.parent
        self.catch_viewer = None
        self.sweep_list_next = 0
        self.sweep_stats_cache = {}
        self.sweep_lan_key = None
        self.spawn_revision = 0
        self.spawn_layers = {}
        self.spawn_cache = SpawnViewport()
        self.sync_sweep_worker()
        self.migration_search = self.migration_card = self.migration_notice_timer = None
        self.migration_manual = False
        self.sweep_draw_key = None
        self.hotkey = hotkey
        self.done_hotkey = done_hotkey if done_hotkey is not None else GlobalHotkey(binding_id=2)
        self.last_hotkey_mark = self.done_flash = self.done_feedback_timer = None
        self.auto_marked = set()
        self.auto_undone = {}
        self.auto_done_buttons = []
        self.special_kibo_buttons = {}
        self.special_kibo_until = 0
        self.overlay = OverlayWindow(root, self.store.data["overlay"], self.overlay_changed)
        self.overlay.presets = self.shown_presets
        self.overlay.lines = lambda region: self.store.data["drawings"].get(region, ())
        self.overlay.coverage = self.explore_view
        self.overlay.spawn = self.spawn_view
        self.overlay.catches = self.visible_catches
        self.overlay.region_layers = self.region_layers
        self.overlay.pin_style = self.pin_style
        self.overlay_snapshot = (None, None, None)
        self.overlay_revision = 0
        self.sync_auto_done()
        self.sync_special_kibo()
        self.draw_mode = None          # None / "pen" / "eraser"：画线模式
        self.pen_color = DRAW_COLORS[0]
        self.route_limit_until = 0
        self.stroke = None             # 正在画的一笔（地图坐标）
        self.stroke_items = []         # 正在画的一笔在画布上的临时线
        self.drawing_items = {}        # 线 id -> (阴影线, 彩色线)
        self.drawing_undo = []         # 画线撤销栈
        self.drawings_dirty = True
        self.pan_origin = None         # 画线模式下右键拖动平移
        self.maps = {}
        self.source_pois = {}
        self.pois = {}
        self.choice = settings["region"] if settings["region"] in CHOICES else "auto"
        self.generation = 0
        self.region = self.choice if self.choice != "auto" else "xysg"
        self.fix = self.heading = self.selected = None
        self.trail = deque(maxlen=35)
        self.undo_stack = deque(maxlen=30)  # (区域, 点位 id 或 None, 原完成状态或批量快照)
        self.closed = False
        self.update_card = UpdateCard(self)
        self.center = (SIZE/2, SIZE/2)
        self.drag_origin = self.preview_zoom = None
        self.follow = True
        self.zoom = min(5, max(.08, float(settings["zoom"])))
        # 启动时优先用当前区域自己记住的缩放（下面 store 建好后再读）
        self.map_cache = None
        self.pin_images = {}
        self.pin_items = {}
        self.marker_view = None
        self.draw_pending = False
        self.save_pending = None
        self.save_failures = 0
        self.pending_catch_deletes = set()
        self.last_nearby = 0
        self.editing = None
        self.dirty_layers = True
        self.assets_busy = False
        self.lan_factory = lan_factory
        self.lan = self.lan_start = self.lan_stopping = None
        self.lan_retry_at = None
        self.lan_retry_delay = .5
        self.lan_discovery = None
        self.lan_discover_at = 0
        self.lan_dirty = True
        self.lan_state = None
        self.lan_published = 0

        set_palette(self.store.data.get("theme", "dark"))
        self.zoom = self.store.data["zooms"]["main"].get(self.region, self.zoom)
        overlay_zoom = self.store.data["zooms"]["overlay"].get(self.region)
        if overlay_zoom:
            self.overlay.settings["zoom"] = overlay_zoom
        widgets.set_scale(float(root.tk.call("tk", "scaling")) / (96 / 72))  # 高分屏按系统缩放放大
        apply_theme(root)
        root.title("APbetterMap 日本語版")
        geometry = settings["geometry"] if geometry_on_screen(settings["geometry"]) else "1100x760+80+80"
        try:
            root.geometry(geometry)
        except tk.TclError:
            root.geometry("840x650-30+80")
        # 最小尺寸保证六个页签不被裁切；但小屏（如 1366x768 + 125% 缩放）不能超过屏幕，否则窗口放不下。
        root.minsize(min(round(px(580)), round(root.winfo_screenwidth() * .9)),
                     min(round(px(620)), round(root.winfo_screenheight() * .85)))
        root.wm_attributes("-topmost", self.store.data["main_topmost"])
        top = ttk.Frame(root, padding=(8, 7, 8, 6))
        top.pack(fill="x")
        self.sidebar_button = Pill(top, self.toggle_sidebar, compact=True)
        self.region_picker = Segmented(top, CHOICES.items(), self.choose, self.choice)
        self.follow_button = Pill(top, self.recenter, compact=True)
        actions = ttk.Frame(top)
        self.follow_button.tip = "マップをドラッグすると追従を一時停止します。クリックまたは F キーでキャラクター位置に戻ります"
        for label, steps in (("−", -2), ("+", 2)):
            Pill(actions, lambda n=steps: self.adjust_zoom(n), label, compact=True).pack(side="left", padx=2)
        self.update_follow()
        appearance = ttk.Frame(top)
        self.quick_buttons = {}
        for icon, kind, tip in (("💾", "save", "セーブデータ：進捗のエクスポート / インポート"), ("⌨", "keys", "ショートカットキーとミニマップ位置")):
            button = self.quick_buttons[kind] = Pill(appearance, lambda k=kind: self.toggle_quick_card(k), icon,
                                                     compact=True)
            button.tip = tip
            button.pack(side="left", padx=(0, 4))
        self.lan_button = Pill(appearance, self.toggle_lan, "📱", compact=True)
        self.lan_button.tip = "スマホで表示（同じ LAN 内、有線にも対応）"
        self.lan_button.pack(side="left", padx=(0, 4))
        self.theme_button = Pill(appearance, self.toggle_theme, compact=True)
        self.theme_button.pack(side="left", padx=(0, 8))
        self.update_theme_button()
        overlay_actions = ttk.Frame(top)
        self.overlay_button = Pill(overlay_actions, self.open_overlay_card, "🗗 オーバーレイ", compact=True)
        self.overlay_button.pack(side="left", padx=(0, 4))
        self.topmost_button = Pill(overlay_actions, self.toggle_topmost, "📌", compact=True)
        self.topmost_button.tip = "メインウィンドウを最前面に表示"
        self.topmost_button.pack(side="left", padx=(0, 4))
        self.topmost_button.update_label("📌", self.store.data["main_topmost"])
        # 点一下降一档（到最低后回到 100%），滚轮上下调；和顶栏其他按钮同样式，深色主题下看得清。
        self.main_opacity = Pill(overlay_actions, lambda: self.step_main_opacity(-1, wrap=True),
                                 compact=True)
        self.main_opacity.tip = "メインウィンドウの透明度：クリックで下げる、ホイールで調整"
        self.main_opacity.bind("<MouseWheel>",
                               lambda event: self.step_main_opacity(1 if event.delta > 0 else -1) or "break")
        self.main_opacity.pack(side="left", padx=(0, 4))
        self.apply_main_opacity()
        self.draw_button = Pill(overlay_actions, self.toggle_draw_mode, "✏ 線を描く", compact=True)
        self.draw_button.pack(side="left", padx=(0, 4))
        for group in (overlay_actions, appearance):
            tk.Frame(group, width=1, bg=C.BORDER).pack(side="left", fill="y",
                                                       padx=(0, px(4)), before=group.winfo_children()[0])
        self.chip = StatusChip(top)
        fixed = (self.sidebar_button, self.region_picker, self.follow_button, actions, overlay_actions,
                 appearance, self.chip)
        toolbar_layout = None

        def arrange_toolbar(event):
            nonlocal toolbar_layout
            row = used = 0
            layout = []
            for widget in fixed:
                width = widget.winfo_reqwidth() + (px(16) if widget is self.region_picker else 0)
                if used and used+width > event.width-px(16):
                    row, used = row+1, 0
                layout.append(row)
                used += width
            if layout == toolbar_layout:
                return
            toolbar_layout = layout
            # Pack each row independently to avoid shared grid columns stretching wrapped rows.
            for widget in fixed:
                widget.pack_forget()
            for band in toolbar_rows:
                band.pack_forget()
            for i in range(row+1):
                toolbar_rows[i].pack(fill="x", pady=(5 if i else 0, 0))
            for widget, i in zip(fixed, layout):
                widget.pack(in_=toolbar_rows[i], side="right" if widget is self.chip else "left",
                            padx=px(8) if widget is self.region_picker else 0)
                # 行容器是后创建的，堆叠顺序在按钮之上，会把按钮整个盖住；把按钮提到最上层。
                # 注意：Canvas 的 .lift() 被改写成了画布元素的 tag_raise，这里必须用 Tk 原生的 raise。
                widget.tk.call("raise", widget._w, toolbar_rows[i]._w)

        toolbar_rows = [ttk.Frame(top) for _ in fixed]
        top.bind("<Configure>", arrange_toolbar)
        tk.Frame(root, height=1, bg=C.BORDER).pack(fill="x")

        self.status = tk.StringVar(value="マップキャッシュを確認中")
        self.status_notice_until = 0
        self.searching_since = self.last_searching_frame = None
        self.marker_feedback = tk.StringVar()
        self.deleted_marker = None
        self.marker_undo_timer = None
        self.done_feedback = tk.StringVar()
        self.search_feedback = tk.StringVar()
        self.sampling_notices = []
        self.lan_status = tk.StringVar()
        display = tk.StringVar(value=self.status.get())
        self.startup_hotkey_hint = tk.StringVar()
        self.migration_notice = tk.StringVar()
        self.startup_hotkey_pending = True

        def update_status(*_):
            lan_notice = self.lan_status.get().lstrip(" ·")
            if lan_notice.startswith("スマホ接続中"):
                lan_notice = ""
            display.set(self.marker_feedback.get() or self.done_feedback.get()
                        or lan_notice or next(iter(self.sampling_notices), "") or self.migration_notice.get()
                        or self.search_feedback.get() or self.startup_hotkey_hint.get()
                        or self.status.get())

        self.marker_feedback.trace_add("write", update_status)
        self.lan_status.trace_add("write", update_status)
        self.status.trace_add("write", update_status)
        self.done_feedback.trace_add("write", update_status)
        self.search_feedback.trace_add("write", update_status)
        self.startup_hotkey_hint.trace_add("write", update_status)
        self.migration_notice.trace_add("write", update_status)
        status_bar = tk.Frame(root, bg=C.STATUS)
        status_bar.pack(side="bottom", fill="x")
        tk.Frame(status_bar, height=1, bg=C.BORDER).pack(fill="x")
        self.diagnostic_buttons = tk.Frame(status_bar, bg=C.STATUS)
        Pill(status_bar, self.save_diagnostic, "診断を保存", compact=True, background=C.STATUS).pack(side="right")
        self.announcement_button = Pill(status_bar, self.open_announcement, "お知らせ",
                                        compact=True, background=C.STATUS)
        self.announcement_button.pack(side="right")
        self.undo_marker_button = Pill(status_bar, self.undo_marker_delete, "元に戻す",
                                       compact=True, background=C.STATUS)
        Pill(self.diagnostic_buttons, self.start_manual_minimap, "ミニマップを手動で選択",
             background=C.STATUS).pack(side="left", padx=(0, px(4)))
        Pill(self.diagnostic_buttons, self.reset_minimap_calibration, "ミニマップの位置調整をリセット",
             background=C.STATUS).pack(side="left")
        self.retry_tracking = Pill(status_bar, self.retry_worker, "測定を再試行", background=C.STATUS)
        self.status_label = ttk.Label(status_bar, textvariable=display, width=1, padding=(10, 4),
                                      style="Status.TLabel")
        self.status_label.pack(side="left", fill="x", expand=True)
        self.game_window_buttons = tk.Frame(status_bar, bg=C.STATUS)
        Pill(self.game_window_buttons, self.choose_game_window, "ゲームウィンドウを手動で選択",
             compact=True, background=C.STATUS).pack(side="left")
        self.restore_game_window = Pill(status_bar, lambda: self.set_game_window(None),
                                        "自動認識に戻す", compact=True, background=C.STATUS)
        if self.worker.game_window:
            self.restore_game_window.pack(side="right", before=self.status_label)
        self.lan_link_button = Pill(status_bar, self.open_lan_card,
                                    "スマホ用リンク", compact=True, background=C.STATUS)
        qualifier = Pill(status_bar, lambda: None, "未実装コンテンツを含むポイント", compact=True, background=C.STATUS)
        qualifier.configure(takefocus=False, cursor="")
        qualifier.tip = "ポイントはゲームの設定データ由来のため、未実装のものが含まれる場合があります"
        qualifier.pack(side="right", before=self.status_label)
        self.update_link = tk.Label(status_bar, bg=C.STATUS, fg=C.ACCENT, cursor="hand2",
                                    font=("Yu Gothic UI", 9, "underline"))
        self.update_link.bind("<Button-1>", lambda _: self.update_card.open())
        self.assets_offer = Pill(status_bar, self.place_assets_card, "ポイントをダウンロード", compact=True,
                                 background=C.STATUS)

        body = self.body = ttk.Frame(root)
        body.pack(fill="both", expand=True)
        self.sidebar = ttk.Frame(body, width=round(px(306)), padding=(8, 8, 8, 6))
        self.sidebar.pack_propagate(False)
        self.done_key_notice = tk.StringVar()
        self.overlay_key_notice = tk.StringVar()
        self.build_sidebar()
        self.canvas = tk.Canvas(body, background=C.CANVAS, highlightthickness=0)
        self.canvas.pack(side="right", fill="both", expand=True)
        self.notice_banner = None
        self.announcement_card = None
        self.show_store_notice()
        self.build_assets_card()
        self.build_lan_card()
        self.build_overlay_card()
        self.sidebar_edge = tk.Frame(body, width=1, bg=C.BORDER)
        self.layout_sidebar()
        self.refresh_extras()

        c = self.canvas
        self.map_item = c.create_image(0, 0, anchor="nw")
        self.trail_items = []
        self.trail_under_items = []
        self.done_ring = c.create_oval(0, 0, 0, 0, width=3, state="hidden")
        self.ring = c.create_oval(0, 0, 0, 0, outline=C.ACCENT, width=2, state="hidden")
        self.player = c.create_image(0, 0, state="hidden")
        self.player_photos = {}
        self.scale_item = c.create_image(10, 0, anchor="sw", tags=("scale",))
        self.scale_key = None
        self.tooltip_box = rounded(c, 0, 0, px(20), px(20), px(widgets.RADIUS_MD), fill=C.FIELD, outline=C.BORDER, state="hidden")
        self.tooltip = c.create_text(0, 0, fill=C.TEXT, anchor="nw", state="hidden",
                                     font=("Yu Gothic UI", 10))
        self.menu = tk.Menu(c, tearoff=False, bg=C.FIELD, fg=C.TEXT, activebackground=C.SELECTED,
                            activeforeground=C.TEXT, relief="flat", borderwidth=1)
        self.menu.add_command(label="ここにマーカーを追加", command=self.add_here)
        c.bind("<Configure>", self.resize_canvas)
        self.show_startup_announcement()
        c.bind("<MouseWheel>", self.wheel)
        c.bind("<ButtonPress-1>", self.press)
        c.bind("<ButtonRelease-1>", self.release)
        c.bind("<Double-Button-1>", self.double)
        c.bind("<B1-Motion>", self.drag)
        for key in ("Shift_L", "Shift_R"):
            c.bind(f"<KeyPress-{key}>", self.start_straight_segment)
            c.bind(f"<KeyRelease-{key}>", self.end_straight_segment)
        c.bind("<Button-3>", self.right_click)
        c.bind("<B3-Motion>", self.pan_drag)
        c.bind("<ButtonRelease-3>", lambda _: setattr(self, "pan_origin", None))
        c.bind("<Motion>", self.hover)
        c.bind("<Leave>", lambda _: self.hide_tooltip())
        root.bind("<Control-f>", self.focus_search)
        root.bind("<Escape>", self.close_floating_card, add="+")
        root.bind("<Control-z>", lambda event: None if isinstance(event.widget, (tk.Entry, ttk.Entry))
                  else self.undo_last())
        root.bind("<KeyPress-f>", self.follow_key)
        root.bind("<KeyPress-h>", self.hide_key)
        root.bind("<space>", self.done_space)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.report_callback_exception = self.callback_error
        root.bind("<Destroy>", self.cancel_timers, add="+")
        self.poll_timer = root.after(40, self.poll)
        if self.sweep.version:
            self.schedule_save()
        if self.lan_settings().get("enabled"):
            self.start_lan(show_card=False)

    def build_sidebar(self):
        self.tab_bar = Segmented(self.sidebar, TABS, self.show_tab, "layers", shrink=True)
        self.tab_bar.pack(fill="x", pady=(0, 8))
        self.pages = ttk.Frame(self.sidebar)
        self.pages.pack(fill="both", expand=True)
        self.layers = ttk.Frame(self.pages)
        self.search_tab = ttk.Frame(self.pages)
        self.nearby_tab = ttk.Frame(self.pages)
        self.marker_tab = ttk.Frame(self.pages)
        self.tab_frames = {"layers": self.layers, "search": self.search_tab,
                           "nearby": self.nearby_tab, "markers": self.marker_tab}
        self.sweep_tab = ttk.Frame(self.pages)
        self.tab_frames["sweep"] = self.sweep_tab
        self.build_sweep_tab()
        self.routes_tab = ttk.Frame(self.pages)
        self.tab_frames["routes"] = self.routes_tab
        self.build_routes_tab()
        self.current_tab = None

        self.hide_done = tk.BooleanVar(value=self.store.data["hide_done"])
        layer_actions = ttk.Frame(self.layers)
        layer_actions.pack(fill="x", pady=(0, px(4)))
        self.hide_done_button = Pill(layer_actions, self.toggle_hide_done, "探索済みを隠す (H)", compact=True)
        self.hide_done_button.pack(side="left", padx=(0, px(4)))
        region_actions = ttk.Frame(self.layers)
        region_actions.pack(fill="x", pady=(0, 4))
        self.region_buttons = []
        for key, label, tip in zip(REGION_LAYER_KEYS, ("境界", "地名", "外縁"), REGION_LAYER_LABELS):
            button = Pill(region_actions, lambda key=key: self.toggle_region_layer(key), label, compact=True)
            button.pack(side="left", padx=(0, 4))
            button.tip = tip
            self.region_buttons.append(button)
        self.sync_region_buttons()
        self.game_icons_button = Pill(layer_actions, self.toggle_game_icons, "ゲームアイコン", compact=True)
        self.game_icons_button.pack(side="left")
        self.add_auto_done_button(self.layers).pack(anchor="w", pady=(0, px(4)))
        self.minimap_done_button = Pill(self.layers, self.toggle_minimap_done, compact=True)
        self.minimap_done_button.tip = ("マップを移動中、ウミィやチャレンジのアイコンの右下にある完了のチェックが"
                                        "はっきり見えたときだけ探索済みにします。Ctrl+Z で戻したポイントは、ソフトを閉じるまで自動では探索済みにしません。")
        self.minimap_done_button.pack(anchor="w", pady=(0, px(4)))
        self.sync_minimap_done()
        Pill(self.layers, self.clear_repop_chests, REPOP_CHEST_CLEAR_LABEL, compact=True).pack(
            anchor="w", pady=(0, px(4)))
        self.game_icons_button.update_label("ゲームアイコン", self.store.data["game_icons"])
        self.restore_hidden_button = Pill(region_actions, self.restore_hidden_points, compact=True)
        self.filters = DarkList(self.layers, self.click_filter, self.pin_image)

        self.query = tk.StringVar()
        self.search_box = SearchField(self.search_tab, self.query, "ポイント名またはカテゴリで検索…")
        self.search_box.pack(fill="x", pady=(0, 8))
        self.search_entry = self.search_box.entry
        self.search_map_only = False
        self.search_allowed_ids = None
        search_info = ttk.Frame(self.search_tab)
        search_info.pack(fill="x", pady=(0, px(6)))
        self.search_count = ttk.Label(search_info, text="全 0 件", style="Muted.TLabel")
        self.search_count.pack(side="left")
        self.search_map_filter = Pill(search_info, self.toggle_search_map_filter, "マップ表示中のみ", compact=True)
        self.search_map_filter.pack(side="right")
        self.search_map_filter.set_enabled(False)
        self.search_list = self.make_list(self.search_tab, "現在のマップを検索", "名前またはカテゴリを入力し、Enter で移動")
        self.query.trace_add("write", self.schedule_search)
        self.search_entry.bind("<Return>", lambda _: self.jump_first())
        self.nearby_label = ttk.Label(self.nearby_tab, style="Muted.TLabel")
        self.nearby_label.pack(anchor="w", pady=(0, 6))
        self.nearby_list = self.make_list(self.nearby_tab, "周辺に表示中の未探索ポイントはありません")
        self.add_marker_button = Pill(self.marker_tab, lambda: self.edit_marker(*self.center),
                                      "＋ 表示中央にマーカーを追加", kind="primary")
        self.add_marker_button.pack(fill="x", pady=(0, 8))
        Pill(self.marker_tab, self.clear_region_done, "このマップの完了記録を消去", kind="danger").pack(fill="x", pady=(0, 8))
        for buttons in (((self.copy_marker_code, "共有コードをコピー"), (self.paste_marker_code, "共有コードを貼り付け")),
                        ((self.export_markers, "マーカーをエクスポート"), (self.import_markers, "マーカーをインポート"))):
            row = ttk.Frame(self.marker_tab)
            row.pack(fill="x", pady=(0, px(4)))
            for command, label in buttons:
                Pill(row, command, label, compact=True).pack(side="left", padx=(0, px(4)))
        ttk.Label(self.marker_tab, text="このマップのカスタムマーカーを共有します。数が多い場合は「マーカーをエクスポート」を使ってください",
                  style="Muted.TLabel", wraplength=px(250)).pack(anchor="w", pady=(0, 8))
        self.editor = ttk.Frame(self.marker_tab)
        self.marker_name = tk.StringVar()
        self.marker_field = SearchField(self.editor, self.marker_name, "マーカー名")
        self.marker_field.icon.configure(text="✎")
        self.marker_field.pack(fill="x", pady=(0, 6))
        self.marker_entry = self.marker_field.entry
        self.marker_entry.bind("<Return>", lambda _: self.commit_marker())
        self.marker_entry.bind("<Escape>", lambda _: self.cancel_marker())
        self.marker_error = tk.Label(self.editor, bg=C.PANEL, fg=C.DANGER_TEXT, font=widgets.FONT)
        self.marker_name.trace_add("write", lambda *_: self.marker_error.pack_forget())
        editor_buttons = ttk.Frame(self.editor)
        editor_buttons.pack(fill="x")
        Pill(editor_buttons, self.commit_marker, "保存", kind="primary").pack(side="left")
        Pill(editor_buttons, self.cancel_marker, "キャンセル").pack(side="left", padx=6)
        self.marker_list = self.make_list(self.marker_tab, "カスタムマーカーはまだありません", "マップの空いている所を右クリックしても追加できます")

        card = tk.Frame(self.sidebar, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER)
        card.pack(side="bottom", fill="x", pady=(px(8), 0), before=self.pages)
        head = tk.Frame(card, bg=C.FIELD)
        head.pack(fill="x", padx=10, pady=(9, 4))
        self.detail_icon = tk.Label(head, bg=C.FIELD)
        self.detail_title = tk.Label(head, text="ポイントをクリックすると詳細を表示します", bg=C.FIELD, fg=C.TEXT, anchor="w", justify="left",
                                     font=("Yu Gothic UI", 10, "bold"), wraplength=px(268))
        self.detail_title.pack(side="left", fill="x", expand=True)
        self.detail_title.bind("<Configure>", lambda event: self.detail_title.configure(wraplength=event.width))
        self.detail = tk.StringVar()
        self.detail_text = tk.Label(card, textvariable=self.detail, bg=C.FIELD, fg=C.MUTED, anchor="w",
                                    justify="left", font=("Yu Gothic UI", 9), wraplength=px(250))
        self.detail_actions = tk.Frame(card, bg=C.FIELD)
        self.done_button = Pill(self.detail_actions, self.toggle_selected, "完了にする", kind="primary",
                                background=C.FIELD)
        self.center_button = Pill(self.detail_actions, lambda: self.jump(self.selected), "中央に表示",
                                  background=C.FIELD)
        self.rename_button = Pill(self.detail_actions, self.rename_marker, "名前を変更", background=C.FIELD)
        self.delete_button = Pill(self.detail_actions, self.delete_marker, "削除", kind="danger",
                                  background=C.FIELD)
        self.hide_point_button = Pill(self.detail_actions, self.hide_selected_point, "このポイントを隠す",
                                      compact=True, background=C.FIELD)
        self.undo_button = Pill(head, self.undo_last, "↶ 元に戻す", compact=True,
                                background=C.FIELD)
        self.show_tab("layers")

    def show_tab(self, key):
        if key == self.current_tab:
            return
        for frame in self.tab_frames.values():
            frame.pack_forget()
        self.tab_frames[key].pack(fill="both", expand=True)
        self.current_tab = key
        self.tab_bar.set(key)
        if key == "sweep":
            self.refresh_sweep_ui()
        elif key == "routes":
            self.refresh_routes_ui()
        elif key == "nearby":
            self.last_nearby = float("-inf")
            self.root.after_idle(self.refresh_nearby)
        self.request_draw()

    def build_sweep_tab(self):
        tab = self.sweep_tab
        actions = ttk.Frame(tab)
        actions.pack(fill="x")
        self.sweep_record = Pill(actions, self.toggle_sweep, "巡回", compact=True)
        self.sweep_record.pack(side="left")
        self.sweep_show = Pill(actions, self.toggle_sweep_visibility, "巡回済み表示", compact=True)
        self.sweep_show.tip = "今日の巡回範囲を表示（毎日 5:00（日本時間）にリセット）"
        self.sweep_show.pack(side="left", padx=px(4))
        self.spawn_show = Pill(actions, self.toggle_spawn_range, "キボ出現範囲", compact=True)
        self.spawn_show.tip = f"キボ出現範囲外を暗くする（出現ポイントから {SPAWN_RANGE_METERS} m 以内を強調）"
        self.spawn_show.pack(side="left")
        maintenance = ttk.Frame(tab)
        maintenance.pack(fill="x")
        Pill(maintenance, self.confirm_clear_sweep, "今日の記録を消去", compact=True, kind="danger").pack(side="left")
        self.sweep_undo_clear = Pill(maintenance, self.undo_clear_sweep, "消去を取り消す", compact=True)
        radii = ttk.Frame(tab)
        radii.pack(fill="x", pady=(px(2), 0))
        self.sweep_radii = {}
        for key, title in (("foot_radius", "徒歩"), ("mount_radius", "騎乗")):
            row = ttk.Frame(radii)
            row.pack(side="left", padx=(0, px(4)))
            Pill(row, lambda k=key: self.change_sweep_radius(k, -SCAN_METERS_STEP), "−", compact=True).pack(side="left")
            label = self.sweep_radii[key] = ttk.Label(row, text=title, anchor="center", font=widgets.FONT)
            label.pack(side="left")
            Pill(row, lambda k=key: self.change_sweep_radius(k, SCAN_METERS_STEP), "+", compact=True).pack(side="left")
        # 移动方式：自动识别失灵（如飞行坐骑界面不同）时可手动指定；不保存，重启后回到自动。
        self.move_mode, self.detected_mounted, self.mount_pending = "auto", False, False
        move = ttk.Frame(tab)
        move.pack(fill="x", pady=(4, 0))
        self.move_picker = Segmented(move, MOVE_MODES, self.set_move_mode, "auto", height=round(px(26)))
        self.move_picker.pack(side="left", padx=(0, px(4)))
        Pill(move, self.redetect_mount, "再認識", compact=True).pack(side="left")
        self.move_info = ttk.Label(maintenance, style="Muted.TLabel", wraplength=px(142), font=widgets.FONT)
        self.move_info.pack(side="right")
        self.sweep_info = ttk.Label(tab, style="Muted.TLabel", wraplength=px(282), font=widgets.FONT)
        self.sweep_info.pack(anchor="w", pady=4)
        catches = ttk.Frame(tab)
        catches.pack(fill="x", pady=(0, 4))
        Pill(catches, self.open_catch_viewer, "結果のスクリーンショット", compact=True).pack(side="left")
        Pill(catches, self.undo_catch, "捕獲を取り消す", compact=True).pack(side="left", padx=4)
        manual = tk.Menu(catches, tearoff=False, bg=C.FIELD, fg=C.TEXT,
                         activebackground=C.SELECTED, activeforeground=C.TEXT)
        add_catch = Pill(catches, lambda: manual.tk_popup(add_catch.winfo_rootx(),
                        add_catch.winfo_rooty() + add_catch.winfo_height()), "＋捕獲", compact=True)
        add_catch.pack(side="left")
        for label, prefix, shiny in ((ja("异色"), "异色", False), (ja("星彩"), "星彩", False), ("輝き", "", True)):
            manual.add_command(label=label, command=lambda p=prefix, f=shiny: self.manual_catch(p, f))
        reminders = ttk.Frame(tab)
        reminders.pack(fill="x", pady=(0, px(4)))
        for key, label in SPECIAL_KIBO_OPTIONS:
            button = Pill(reminders, lambda key=key: self.toggle_special_kibo(key), compact=True)
            self.special_kibo_buttons[key] = button
            button.update_label(label, self.store.data[key])
            button.pack(side="left", padx=(0, px(4)))
        sound_menu = tk.Menu(reminders, tearoff=False, bg=C.FIELD, fg=C.TEXT,
                             activebackground=C.SELECTED, activeforeground=C.TEXT)
        sound_menu.add_command(label="WAV ファイルを選択…", command=self.choose_alert_sound)
        sound_menu.add_command(label="試聴", command=self.play_alert_sound)
        sound_menu.add_command(label="既定の通知音に戻す", command=self.reset_alert_sound)
        self.alert_sound_button = Pill(reminders, lambda: sound_menu.tk_popup(
            self.alert_sound_button.winfo_rootx(),
            self.alert_sound_button.winfo_rooty() + self.alert_sound_button.winfo_height()),
            "通知音設定", compact=True)
        self.alert_sound_button.pack(side="left")
        self.refresh_alert_sound_tip()
        self.sweep_list = self.make_list(tab, "未巡回のポイントはありません")


    def build_routes_tab(self):
        """「路线」页：我的路线（画线、导入导出、分享码）+ 预设路线。"""
        tab = self.routes_tab
        ttk.Label(tab, text="マイルート", font=("Yu Gothic UI", 10, "bold")).pack(anchor="w")
        self.my_routes_info = ttk.Label(tab, style="Muted.TLabel", wraplength=px(250))
        self.my_routes_info.pack(anchor="w", pady=(0, 4))
        for buttons in (((self.toggle_draw_mode, "線を描く / 編集"), (self.import_route, "インポート"),
                         (self.export_route, "エクスポート")),
                        ((self.copy_route_share_code, "共有コードをコピー"), (self.paste_route_share_code, "共有コードを貼り付け"))):
            row = ttk.Frame(tab)
            row.pack(fill="x", pady=(0, 4))
            for command, label in buttons:
                button = Pill(row, command, label, compact=True)
                button.pack(side="left", padx=(0, px(4)))
                if label == "線を描く / 編集":
                    self.route_draw_button = button
        ttk.Label(tab, text="短いルートは共有コードをコピー、長いルートは「エクスポート」を使ってください",
                  style="Muted.TLabel", wraplength=px(250)).pack(anchor="w", pady=(0, 8))
        saved_head = self.saved_head = ttk.Frame(tab)
        saved_head.pack(fill="x")
        ttk.Label(saved_head, text="保存したルート", font=("Yu Gothic UI", 10, "bold")).pack(side="left")
        Pill(saved_head, self.begin_save_route, "＋ 現在のルートを保存", compact=True).pack(side="right")
        # 保存 / 重命名时出现的名称输入框
        self.saved_editor = ttk.Frame(tab)
        self.saved_name = tk.StringVar()
        self.saved_field = SearchField(self.saved_editor, self.saved_name, "ルート名")
        self.saved_field.icon.configure(text="✎")
        self.saved_field.pack(fill="x", pady=(px(4), px(4)))
        self.saved_field.entry.bind("<Return>", lambda _: self.commit_saved_name())
        self.saved_field.entry.bind("<Escape>", lambda _: self.cancel_saved_name())
        editor_buttons = ttk.Frame(self.saved_editor)
        editor_buttons.pack(fill="x")
        Pill(editor_buttons, self.commit_saved_name, "保存", kind="primary", compact=True).pack(side="left")
        Pill(editor_buttons, self.cancel_saved_name, "キャンセル", compact=True).pack(side="left", padx=px(4))
        self.saved_editing = None  # ("new", 区域) 或 ("rename", 区域, 路线 id)
        self.saved_info = ttk.Label(tab, style="Muted.TLabel", wraplength=px(250))
        self.saved_info.pack(anchor="w", pady=(px(2), px(2)))
        # 保存的路线和预设路线放在同一个滚动列表里，小窗口也放得下
        self.preset_canvas, scrollbar = self.scroll_canvas(tab)
        scrollbar.pack(side="right", fill="y")
        self.preset_canvas.pack(fill="both", expand=True)
        self.saved_canvas = self.preset_canvas
        inner = tk.Frame(self.preset_canvas, bg=C.FIELD)
        window = self.preset_canvas.create_window(0, 0, window=inner, anchor="nw")
        self.preset_canvas.bind("<Configure>", lambda event: self.preset_canvas.itemconfigure(window, width=event.width))
        inner.bind("<Configure>", lambda _: self.preset_canvas.configure(
            scrollregion=self.preset_canvas.bbox("all")))
        self.saved_rows = tk.Frame(inner, bg=C.FIELD)
        self.saved_rows.pack(fill="x", pady=(px(2), px(6)))
        heading = tk.Frame(inner, bg=C.FIELD, padx=px(4))
        heading.pack(fill="x")
        tk.Label(heading, text="プリセットルート", font=("Yu Gothic UI", 10, "bold"), bg=C.FIELD,
                 fg=C.TEXT).pack(side="left")
        tk.Label(heading, text="ルート名をクリックすると重ねて表示します", font=widgets.FONT, bg=C.FIELD,
                 fg=C.MUTED).pack(side="left", padx=px(6))
        self.preset_rows = tk.Frame(inner, bg=C.FIELD)
        self.preset_rows.pack(fill="x")
        for widget in (inner, heading, *heading.winfo_children(), self.saved_rows, self.preset_rows):
            widget.bind("<MouseWheel>", lambda event: self.scroll_canvas_by_wheel(self.preset_canvas, event))
        self.saved_ui_key = None

    def scroll_canvas(self, parent):
        canvas = tk.Canvas(parent, bg=C.FIELD, highlightthickness=1, highlightbackground=C.BORDER,
                           width=1, height=1, yscrollincrement=round(px(12)))
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview, style="Thin.Vertical.TScrollbar")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.bind("<MouseWheel>", lambda event: self.scroll_canvas_by_wheel(canvas, event))
        canvas.bind("<Prior>", lambda _: canvas.yview_scroll(-1, "pages") or "break")
        canvas.bind("<Next>", lambda _: canvas.yview_scroll(1, "pages") or "break")
        canvas.configure(takefocus=True)
        return canvas, scrollbar

    @staticmethod
    def scroll_canvas_by_wheel(canvas, event):
        canvas.yview_scroll(-round(event.delta / 40), "units")
        return "break"

    def refresh_routes_ui(self):
        count = len(self.store.data["drawings"].get(self.region, ()))
        self.my_routes_info.configure(
            text=f"このマップ：{count} 件" if count else "このマップにはまだルートがありません")
        self.refresh_saved_rows()
        self.refresh_preset_rows()

    def shown_presets(self, region):
        return (shown_route_presets(getattr(self, "route_presets", {}), self.store.data, region)
                + shown_saved_routes(self.store.data, region))

    # —— 保存的路线 ——
    def saved_routes(self, region=None):
        return self.store.data["saved_routes"].get(region or self.region, [])

    def find_saved_route(self, region, route_id):
        return next((entry for entry in self.saved_routes(region) if entry["id"] == route_id), None)

    def begin_save_route(self):
        if not self.drawings(self.region):
            self.status.set("このマップにはまだルートがありません。「線を描く / 編集」で描いてから保存してください")
            return
        if len(self.saved_routes()) >= SAVED_ROUTE_LIMIT:
            self.status.set(f"このマップには保存済みルートが {SAVED_ROUTE_LIMIT} 本あります。先にいくつか削除してください")
            return
        self.open_saved_editor(("new", self.region), f"マイルート {len(self.saved_routes()) + 1}")

    def rename_saved_route(self, entry):
        self.open_saved_editor(("rename", entry["region"], entry["id"]), entry["name"])

    def open_saved_editor(self, editing, name):
        self.saved_editing = editing
        self.saved_name.set(name)
        self.saved_editor.pack(fill="x", after=self.saved_head)
        self.saved_field.entry.focus_set()
        self.saved_field.entry.selection_range(0, "end")

    def cancel_saved_name(self):
        self.saved_editing = None
        self.saved_editor.pack_forget()

    def commit_saved_name(self):
        editing = self.saved_editing
        if editing is None:
            return
        name = self.saved_name.get()
        data = self.store.data
        before = deepcopy((data["saved_routes"], data["shown_saved"]))
        try:
            if editing[0] == "new":
                region = editing[1]
                entry = save_route_snapshot(data, region, name, self.drawings(region))
                data["shown_saved"].setdefault(region, [])
                notice = f"ルート「{entry['name']}」（{len(entry['strokes'])} 本の線）を保存しました"
            else:
                _, region, route_id = editing
                entry = self.find_saved_route(region, route_id)
                from .store import clean_saved_name
                clean = clean_saved_name(name)
                if entry is None:
                    raise ValueError("ルートはもう存在しません")
                if not clean:
                    raise ValueError("名前を入力してください")
                entry["name"] = clean
                notice = f"名前を「{clean}」に変更しました"
            self.store.save()
        except ValueError as error:
            data["saved_routes"], data["shown_saved"] = before
            self.status.set(str(error))
            return
        except OSError as error:
            data["saved_routes"], data["shown_saved"] = before
            self.status.set(f"保存に失敗：{error}")
            return
        self.cancel_saved_name()
        self.saved_ui_key = None
        self.refresh_routes_ui()
        self.status.set(notice)

    def toggle_saved(self, route_id):
        toggle_saved_route(self.store.data, self.region, route_id)
        self.saved_routes_changed()

    def saved_routes_changed(self):
        try:
            self.store.save()
        except OSError as error:
            self.tracking_notice(f"保存に失敗：{error}")
        self.saved_ui_key = None
        self.refresh_saved_rows()
        self.sweep_lan_key = None
        self.preset_map_cache = None
        self.drawings_changed()

    def delete_saved(self, entry):
        if not messagebox.askyesno("保存したルートを削除", f"「{entry['name']}」を削除しますか？このマップに描いた線は影響を受けません。",
                                   parent=self.root):
            return
        removed = delete_saved_route(self.store.data, entry["region"], entry["id"])
        if removed is not None:
            self.saved_routes_changed()
            self.status.set(f"保存したルート「{entry['name']}」を削除しました")

    def share_saved(self, entry):
        try:
            code = encode_share_code(entry["region"], entry["strokes"], name=entry["name"])
        except ValueError as error:
            self.status.set(str(error))
            return
        self.write_route_clipboard(code)

    def export_saved(self, entry):
        path = filedialog.asksaveasfilename(
            parent=self.root, title="ルートをエクスポート", initialfile=f"{entry['name']}{ROUTE_EXTENSION}",
            defaultextension=ROUTE_EXTENSION, filetypes=[("ルートファイル", f"*{ROUTE_EXTENSION}")])
        if not path:
            return
        try:
            write_route_file(path, entry["region"], entry["strokes"], name=entry["name"])
        except OSError:
            self.status.set("ルートのエクスポートに失敗しました。別の場所で再試行してください")
        except ValueError as error:
            self.status.set(f"ルートのエクスポートに失敗：{error}")
        else:
            self.status.set(f"「{entry['name']}」をエクスポートしました")

    def refresh_saved_rows(self):
        entries = self.saved_routes()
        shown = tuple(self.store.data["shown_saved"].get(self.region, ()))
        key = self.region, shown, tuple((e["id"], e["name"], len(e["strokes"])) for e in entries)
        if key == self.saved_ui_key:
            return
        self.saved_ui_key = key
        self.saved_info.configure(
            text=f"このマップ：{len(entries)} 件\n名前をクリックすると重ねて表示します" if entries
            else "ルートを描いたら「現在のルートを保存」を押すと、いつでも表示・共有・読み込んで編集できます")
        for widget in self.saved_rows.winfo_children():
            widget.destroy()
        if not entries:
            ttk.Label(self.saved_rows, text="保存したルートはまだありません", style="Muted.TLabel").pack(anchor="w", padx=px(4))
        for entry in entries:
            selected = entry["id"] in shown
            background = C.SELECTED if selected else C.PANEL
            row = tk.Frame(self.saved_rows, bg=background, highlightthickness=1,
                           highlightbackground=C.BORDER, padx=px(6), pady=px(3))
            row.pack(fill="x", padx=px(3), pady=px(2))
            title = tk.Label(row, text=("✓ " if selected else "") + entry["name"],
                             font=("Yu Gothic UI", 10, "bold"), bg=background, fg=C.TEXT,
                             cursor="hand2", wraplength=px(252), takefocus=True, anchor="w", justify="left")
            title.pack(anchor="w")
            detail = tk.Label(row, text=f"{len(entry['strokes'])} 本の線" + (f" · {entry['created']}" if entry["created"] else ""),
                              bg=background, fg=C.MUTED, cursor="hand2", wraplength=px(252))
            detail.pack(anchor="w")

            def highlight(active, widgets=(row, title, detail), selected=selected):
                fill = C.HOVER if active else C.SELECTED if selected else C.PANEL
                for widget in widgets:
                    widget.configure(bg=fill)

            for widget in (row, title, detail):
                widget.bind("<Enter>", lambda _, paint=highlight: paint(True))
                widget.bind("<Leave>", lambda _, paint=highlight: paint(False))
                widget.bind("<MouseWheel>", lambda event: self.scroll_canvas_by_wheel(self.saved_canvas, event))
                widget.bind("<Button-1>", lambda _, value=entry["id"]: self.toggle_saved(value))
            title.bind("<Return>", lambda _, value=entry["id"]: self.toggle_saved(value))
            if not selected:
                continue
            for actions_spec in ((("読み込んで編集", self.copy_preset_to_mine), ("名前を変更", self.rename_saved_route),
                                  ("削除", self.delete_saved)),
                                 (("共有コードをコピー", self.share_saved), ("エクスポート", self.export_saved))):
                actions = tk.Frame(row, bg=background)
                actions.pack(fill="x", pady=(px(2), 0))
                for label, command in actions_spec:
                    Pill(actions, lambda value=entry, command=command: command(value), label, compact=True,
                         kind="danger" if label == "削除" else "normal").pack(side="left", padx=(0, px(4)))

    def refresh_preset_rows(self):
        shown = tuple(self.store.data["shown_presets"].get(self.region, ()))
        key = self.region, shown
        if key == self.preset_ui_key:
            return
        self.preset_ui_key = key
        for widget in self.preset_rows.winfo_children():
            widget.destroy()
        available = [(pid, route) for pid, route in self.route_presets.items()
                     if route["region"] == self.region]
        if not available:
            ttk.Label(self.preset_rows, text="プリセットルートはありません", style="Muted.TLabel").pack(anchor="w")
        for pid, route in available:
            selected = pid in shown
            background = C.SELECTED if selected else C.PANEL
            row = tk.Frame(self.preset_rows, bg=background, highlightthickness=1,
                           highlightbackground=C.BORDER, padx=px(6), pady=px(3))
            row.pack(fill="x", padx=px(3), pady=px(2))
            name = ("✓ " if pid in shown else "") + route["name"]
            title = tk.Label(row, text=name, font=("Yu Gothic UI", 10, "bold"), bg=background,
                             fg=C.TEXT, cursor="hand2", wraplength=px(252), takefocus=True)
            title.pack(anchor="w")
            detail = tk.Label(row, text=f"{route['author']} · {len(route['strokes'])} 件",
                              bg=background, fg=C.MUTED, cursor="hand2", wraplength=px(252))
            detail.pack(anchor="w")
            def highlight(active, widgets=(row, title, detail), selected=selected):
                fill = C.HOVER if active else C.SELECTED if selected else C.PANEL
                for widget in widgets:
                    widget.configure(bg=fill)

            for widget in (row, title, detail):
                widget.bind("<Enter>", lambda _, paint=highlight: paint(True))
                widget.bind("<Leave>", lambda _, paint=highlight: paint(False))
                widget.bind("<MouseWheel>", lambda event: self.scroll_canvas_by_wheel(self.preset_canvas, event))
                widget.bind("<Button-1>", lambda _, value=pid: self.toggle_preset(value))
            title.bind("<Return>", lambda _, value=pid: self.toggle_preset(value))
            if pid not in shown:
                continue
            if description := route.get("description"):
                ttk.Label(row, text=description, style="Muted.TLabel", wraplength=px(250),
                          justify="left").pack(anchor="w", pady=(2, 0))
            actions = tk.Frame(row, bg=background)
            actions.pack(fill="x", pady=(px(2), px(4)))
            Pill(actions, lambda value=route: self.copy_preset_to_mine(value),
                 "マイルートにコピー", compact=True).pack(side="left")
            if source := route.get("source"):
                Pill(actions, lambda url=source: webbrowser.open(url), "出典",
                     compact=True).pack(side="left", padx=4)

    def toggle_preset(self, preset_id):
        toggle_route_preset(self.store.data, self.region, preset_id)
        self.refresh_preset_rows()
        self.sweep_lan_key = None
        self.preset_map_cache = None
        self.drawings_changed()

    def copy_preset_to_mine(self, preset):
        region = preset["region"]
        current = self.drawings(region)
        added = copy_preset_strokes(current, preset)
        if added:
            current.extend(added)
            self.remember_drawing(("import", region, {region: {stroke["id"] for stroke in added}}))
            self.drawings_changed()
        notice = f"コピー完了：{len(added)} 件"
        if blocked := len(preset["strokes"]) - len(added):
            notice += f"、{blocked} 件は上限のためコピーされませんでした"
        self.status.set(notice)

    def sync_sweep_worker(self):
        flag = getattr(self.worker, "sweep_active", None)
        if flag is not None:
            (flag.set if self.sweep.enabled else flag.clear)()

    def sweep_stats(self, region):
        index = self.pois.get(region)
        key = self.sweep.version, index
        cached = self.sweep_stats_cache.get(region)
        if cached is None or cached[0] != key:
            cached = key, self.sweep.stats(region, index.points if index else ())
            self.sweep_stats_cache[region] = cached
        return cached[1]

    def explore_view(self, region):
        if region not in REGIONS or not self.sweep.visible:
            return None, None
        grid = self.sweep.grid(region)
        return self.sweep.version, grid.cells if grid.cells.any() else None

    def uncovered_view(self, region, zoom):
        if self.current_tab == "sweep" and zoom <= UNCOVERED_MAX_ZOOM:
            return self.sweep_stats(region)["uncovered"]
        return ()

    def map_catches(self, region):
        return [entry for entry in self.sweep.today_catches() if entry["region"] == region]

    def visible_catches(self, region):
        if region == self.region and self.search_allowed_ids is not None:
            return ()
        return self.map_catches(region)

    def refresh_sweep_ui(self):
        self.refresh_move_info()
        stats = self.sweep_stats(self.region)
        if self.sweep.can_undo_clear(self.region):
            self.sweep_undo_clear.pack(side="left", padx=px(4))
        else:
            self.sweep_undo_clear.pack_forget()
        self.sweep_record.update_label("巡回", self.sweep.enabled)
        self.sweep_show.update_label("巡回済み表示", self.sweep.visible)
        self.spawn_show.update_label("キボ出現範囲", self.store.data["show_spawn_range"])
        if hasattr(self, "overlay_sweep_button"):
            self.overlay_sweep_button.update_label("巡回済みエリアを表示", self.sweep.visible)
        for key, label in self.sweep_radii.items():
            mode = "徒歩" if key == "foot_radius" else "騎乗"
            label.configure(text=f"{mode} {getattr(self.sweep, key):g}m")
        covered = sum(stats[key][0] for key in ("kibo", "boss"))
        total = sum(stats[key][1] for key in ("kibo", "boss"))
        summary = self.sweep.catch_summary()
        fraction = self.sweep.area_fraction(self.region, self.source_pois.get(self.region))
        percentage = "—" if fraction is None else f"{fraction:.0%}"
        self.sweep_info.configure(text=f"巡回済み {percentage} · キボ/ボス {covered}/{total} · 毎日 5:00（日本時間）にリセット\n"
                                       f"今日の特殊キボ\n{ja('异色')} {summary['variant']} / 星彩 {summary['star']} / "
                                       f"輝き {summary['shiny']}\n{ja('异色')}＋輝き {summary['variant_shiny']} / "
                                       f"星彩＋輝き {summary['star_shiny']}")
        origin = (self.fix.x, self.fix.y) if self.fix else self.center
        distance = lambda p: math.hypot(p.x - origin[0], p.y - origin[1])
        points = sorted(stats["uncovered"], key=distance)
        self.set_list(self.sweep_list, points, [p.name for p in points],
                      [f"{distance(p) * METERS_PER_PIXEL[self.region]:.0f} m" for p in points])

    def sweep_changed(self, *, save=True):
        self.sweep_lan_key = None
        if save:
            self.schedule_save()
        self.dirty_layers = True
        self.overlay_revision += 1
        self.request_draw()
        if save:
            self.sweep_list_next = 0

    def toggle_sweep(self):
        self.sweep.set_enabled(not self.sweep.enabled)
        if self.sweep.enabled:
            self.resume_optional("キボ周回の認識")
        self.sync_sweep_worker()
        self.sweep_changed()
        self.refresh_sweep_ui()

    def toggle_sweep_visibility(self):
        self.sweep.set_visible(not self.sweep.visible)
        self.sweep_changed()
        self.refresh_sweep_ui()

    def toggle_spawn_range(self):
        self.store.data["show_spawn_range"] = not self.store.data["show_spawn_range"]
        self.schedule_save()
        self.request_draw()
        self.refresh_sweep_ui()

    def build_spawn_layers(self, indexes):
        layers = {region: spawn_layer(region, index) for region, index in indexes.items()}
        self.worker.events.put(("spawn_ready", (indexes, layers)))

    def spawn_view(self, region):
        if self.store.data["show_spawn_range"] and region in self.spawn_layers:
            return self.spawn_revision, self.spawn_layers[region][0]
        return None, None

    def effective_mounted(self):
        return {"foot": False, "mount": True}.get(self.move_mode, self.detected_mounted)

    def refresh_move_info(self):
        if self.move_mode == "auto" and getattr(self, "mount_pending", False):
            self.move_info.configure(text="現在：認識中…（ゲームに戻ると自動で認識します）")
            return
        state = "騎乗" if self.effective_mounted() else "徒歩"
        source = "自動認識" if self.move_mode == "auto" else "手動"
        self.move_info.configure(text=f"現在：{state}（{source}）")

    def update_detected_mount(self, mounted):
        self.mount_pending = False
        self.detected_mounted = mounted
        self.refresh_move_info()

    def set_move_mode(self, mode):
        self.move_mode = mode
        self.move_picker.set(mode)
        self.refresh_move_info()

    def redetect_mount(self):
        # 不先假设成步行：等游戏回到前台、看清右下角按键后再更新（期间扫图沿用上一次的结果）。
        self.mount_pending = True
        reset = getattr(self.worker, "mount_reset", None)
        if reset is not None:
            reset.set()
        self.set_move_mode("auto")
        self.status.set("徒歩 / 騎乗を再認識しています。ゲーム画面に戻ってください")

    def change_sweep_radius(self, key, delta):
        current = getattr(self.sweep, key)
        setattr(self.sweep, key, clamp_sweep_radius(current + delta, current))
        self.sweep_changed()
        self.refresh_sweep_ui()

    def confirm_clear_sweep(self):
        region = self.region
        if messagebox.askyesno("キボ周回", "現在のマップの今日の巡回記録を消去しますか？", parent=self.root):
            self.clear_sweep(region)

    def clear_sweep(self, region=None):
        reset = self.sweep.ensure_fresh_day()
        if self.sweep.clear(region or self.region) or reset:
            self.sweep_changed()
            self.refresh_sweep_ui()

    def undo_clear_sweep(self, region=None):
        if self.sweep.ensure_fresh_day() or self.sweep.undo_clear(region or self.region):
            self.sweep_changed()
            self.refresh_sweep_ui()

    def manual_catch(self, prefix, shiny):
        x, y = (self.fix.x, self.fix.y) if self.fix else self.center
        self.sweep.add_catch(self.region, x, y, prefix=prefix, shiny=shiny, source="manual")
        self.sweep_changed()
        self.refresh_sweep_ui()
        self.refresh_catch_viewer()

    def undo_catch(self):
        entry = self.sweep.undo_catch()
        if entry:
            if entry["image"]:
                self.pending_catch_deletes.add(entry["image"])
            self.sweep_changed()
            self.refresh_catch_viewer()

    def record_catch(self, generation, fix, catch_id, action, result, frame):
        if generation != self.generation:
            return
        if action == "new":
            entry = self.sweep.add_catch(fix.region, fix.x, fix.y, result.name, result.prefix,
                                         result.shiny, catch_id=catch_id)
        else:
            entry = next((entry for entry in self.sweep.today_catches() if entry["id"] == catch_id), None)
            if entry is None:
                return
        try:
            image = save_catch_image(frame, entry["day"], catch_id, fix.region, result.name,
                                     self.catch_root, entry["image"])
        except OSError:
            logging.exception("捕獲スクリーンショットの保存に失敗しました")
            image = ""
        self.sweep.update_catch(catch_id, name=result.name, prefix=result.prefix,
                                shiny=result.shiny, image=image)
        self.sweep_changed()
        self.refresh_sweep_ui()
        self.refresh_catch_viewer()

    def open_catch_viewer(self):
        if self.catch_viewer is not None:
            return
        card = self.catch_viewer = self.floating_card()
        self.floating_header(card, "結果のスクリーンショット", self.close_catch_viewer)
        controls = tk.Frame(card, bg=C.CARD_ELEVATED)
        controls.pack(fill="x")
        self.catch_prev = Pill(controls, lambda: self.step_catch(-1), "‹ 前へ", compact=True,
                               background=C.CARD_ELEVATED)
        self.catch_next = Pill(controls, lambda: self.step_catch(1), "次へ ›", compact=True,
                               background=C.CARD_ELEVATED)
        self.catch_prev.pack(side="left")
        self.catch_next.pack(side="left", padx=px(4))
        Pill(controls, self.jump_to_catch, "位置へ移動", compact=True,
             background=C.CARD_ELEVATED).pack(side="right")
        self.catch_choice = ttk.Combobox(card, state="readonly")
        self.catch_choice.pack(fill="x", pady=5)
        self.catch_choice.bind("<<ComboboxSelected>>", lambda _: self.show_catch_image())
        self.catch_preview_size = None
        card.bind("<Configure>", self.resize_catch_viewer)
        self.catch_details = tk.Label(card, bg=C.CARD_ELEVATED, fg=C.MUTED, font=widgets.FONT)
        self.catch_details.bind("<Configure>", lambda event: self.catch_details.configure(wraplength=event.width))
        self.catch_details.pack(fill="x")
        self.catch_preview = ttk.Label(card, anchor="center", style="Elevated.TLabel")
        self.catch_preview.pack(fill="both", expand=True)
        card.place(relx=.5, rely=.5, relwidth=.92, relheight=.90, anchor="center")
        self.refresh_catch_viewer()

    def resize_catch_viewer(self, event):
        size = event.width, event.height
        if size != self.catch_preview_size:
            self.catch_preview_size = size
            self.show_catch_image()

    def close_catch_viewer(self):
        self.catch_viewer.destroy()
        self.catch_viewer = self.catch_photo = None
        self.catch_preview_pending = None
        self.catch_preview_token = object()

    def refresh_catch_viewer(self):
        if self.catch_viewer is None:
            return
        index = self.catch_choice.current()
        selected = self.gallery_catches[index]["id"] if index >= 0 else None
        self.gallery_catches = sorted(self.sweep.catches,
                                      key=lambda c: (c["day"], c["time"] < "05:00", c["time"]),
                                      reverse=True)
        self.catch_choice.configure(values=[f"{c['day']} {c['time']}  "
                                            f"{c['name'] or ja(c['prefix']) or '輝き'} · {REGIONS[c['region']]}"
                                            for c in self.gallery_catches])
        if self.gallery_catches:
            self.catch_choice.current(next((i for i, c in enumerate(self.gallery_catches)
                                            if c["id"] == selected), 0))
        else:
            self.catch_choice.set("")
        self.show_catch_image()

    def step_catch(self, delta):
        target = self.catch_choice.current() + delta
        if 0 <= target < len(self.gallery_catches):
            self.catch_choice.current(target)
            self.show_catch_image()

    def show_catch_image(self):
        index = self.catch_choice.current()
        token = self.catch_preview_token = object()
        self.catch_photo = None
        self.catch_prev.set_enabled(index > 0)
        self.catch_next.set_enabled(0 <= index < len(self.gallery_catches) - 1)
        self.catch_details.configure(text="")
        if index < 0:
            self.catch_preview_pending = None
            self.catch_preview.configure(image="", text="捕獲記録はありません")
            return
        width, height = self.catch_preview_size or (self.canvas.winfo_width(), self.canvas.winfo_height())
        entry = self.gallery_catches[index]
        kind = " / ".join(part for part in (ja(entry["prefix"]), "輝き" if entry.get("shiny") else "") if part)
        self.catch_details.configure(text=f"{entry['day']} {entry['time']} · {REGIONS[entry['region']]} · {kind or entry['name']}")
        size = max(1, width - round(px(28))), max(1, height - round(px(142)))
        self.catch_preview_pending = token, entry["image"], size
        self.catch_preview.configure(image="", text="スクリーンショットを読み込み中")
        self.start_catch_preview()

    def start_catch_preview(self):
        if getattr(self, "catch_preview_running", False) or self.catch_preview_pending is None:
            return
        token, relative, size = self.catch_preview_pending
        self.catch_preview_pending = None
        self.catch_preview_running = True
        root, events = self.catch_root, self.worker.events

        def load_preview():
            image, notice = None, "ローカルのスクリーンショットがありません"
            try:
                path = catch_image_path(relative, root)
                if path is not None:
                    with Image.open(path) as source:
                        source.draft("RGB", size)
                        source.thumbnail(size, Image.Resampling.LANCZOS)
                        image = source.convert("RGB")
                    notice = ""
            except FileNotFoundError:
                notice = "スクリーンショットは削除されています"
            except Exception:
                logging.exception("捕獲スクリーンショットの読み込みに失敗しました")
                notice = "スクリーンショットの読み込みに失敗"
            finally:
                events.put(("catch_preview", (token, image, notice)))

        Thread(target=load_preview, daemon=True, name="捕獲スクリーンショットのプレビュー").start()

    def finish_catch_preview(self, token, image, notice):
        self.catch_preview_running = False
        if self.catch_viewer is not None and token is self.catch_preview_token:
            self.catch_photo = ImageTk.PhotoImage(image, master=self.root) if image is not None else None
            self.catch_preview.configure(image=self.catch_photo or "", text=notice)
        self.start_catch_preview()

    def jump_to_catch(self):
        index = self.catch_choice.current()
        if index < 0:
            return
        entry = self.gallery_catches[index]
        self.close_catch_viewer()
        if entry["region"] != self.region:
            self.choose(entry["region"])
        self.jump(Point(entry["id"], entry["name"] or ja(entry["prefix"]) or "輝き", CATCH_CATEGORY,
                        entry["x"], entry["y"]))

    def pin_image(self, category, done=False, limit=None):
        key = category, done, limit
        if key not in self.pin_images:
            image = None
            if category.startswith(ELEMENT_ICON_PREFIX):
                image = load_icon(category)
            if image is None:
                image = pin(category, done, self.pin_style(), limit)
            if widgets.SCALE > 1.05:  # 高分屏下图标同比放大
                size = round(image.width * widgets.SCALE)
                image = image.resize((size, size), resample=3)  # 3 = LANCZOS
            self.pin_images[key] = ImageTk.PhotoImage(image, master=self.root)
        return self.pin_images[key]

    def make_list(self, parent, empty_title="", empty_hint=""):
        listing = DarkList(parent, lambda i: self.jump(listing.points[i]), self.pin_image, empty_title, empty_hint)
        return listing

    def set_list(self, listing, points, labels, suffixes=None):
        selected = next((i for i, point in enumerate(points) if point == self.selected), None)
        listing.points = points
        suffixes = suffixes if suffixes is not None else ("",)*len(points)
        done = self.done
        listing.set_rows((Row(label, point.category, suffix, done=point.id in done)
                          for point, label, suffix in zip(points, labels, suffixes)), selected)

    def layout_sidebar(self):
        collapsed = self.store.data["collapsed"]
        self.sidebar_button.update_label("▶ サイドバー" if collapsed else "◀ サイドバー")
        if collapsed:
            self.sidebar.pack_forget()
            self.sidebar_edge.pack_forget()
        else:
            self.sidebar.pack(side="left", fill="y", before=self.canvas)
            self.sidebar_edge.pack(side="left", fill="y", before=self.canvas)

    def toggle_sidebar(self):
        self.store.data["collapsed"] = not self.store.data["collapsed"]
        self.layout_sidebar()
        self.schedule_save()

    def rebuild_filters(self):
        index = self.pois.get(self.region)
        points = (index.points if index else ()) + tuple(self.extra_points())
        totals = Counter(p.category for p in points)
        done = self.done
        completed = Counter(p.category for p in points if p.id in done)
        filters = self.store.data["filters"]
        categories = totals.keys() | {"自定义标记"}
        self.hide_done_button.update_label("探索済みを隠す (H)", self.hide_done.get())
        self.filter_actions = []
        rows = []
        for header, group in layer_groups(categories, totals, completed, lambda c: enabled(c, filters)):
            rows.append(Row(header.label, toggle=header.toggle, color=header.color, header=True,
                            suffix="すべてオフ" if header.toggle else "すべてオン"))
            self.filter_actions.append(tuple(row.category for row in group))
            for row in group:
                rows.append(row)
                self.filter_actions.append((row.category,))
                if row.category == KIBO_FILTER_CATEGORY and row.toggle:
                    self.add_kibo_filter_rows(rows)
        self.filters.set_rows(rows, self.filters.selected)

    def add_kibo_filter_rows(self, rows):
        """「捕獲可能キボ」の下に属性フィルタのメニューを差し込む（属性フィルタ有効のときだけ属性の行を出す）。"""
        kibo_filter = self.store.data["kibo_filter"]
        rows.append(Row("属性フィルタ有効", toggle=kibo_filter["enabled"], indent=2))
        self.filter_actions.append(lambda value: self.store.data["kibo_filter"].update(enabled=value))
        if not kibo_filter["enabled"]:
            return
        rows.append(Row("単一属性のみ表示", toggle=kibo_filter["single_only"], indent=2))
        self.filter_actions.append(lambda value: self.store.data["kibo_filter"].update(single_only=value))
        off = set(kibo_filter["off"])
        all_on = not off.intersection(ATTRIBUTE_ORDER)
        rows.append(Row("属性", toggle=all_on, indent=2, header=True,
                        suffix="すべてオフ" if all_on else "すべてオン"))
        self.filter_actions.append(lambda value: self.set_kibo_attributes(ATTRIBUTE_ORDER, value))
        for attribute in ATTRIBUTE_ORDER:
            rows.append(Row(attribute, toggle=attribute not in off, indent=3, icon=icon_key(attribute)))
            self.filter_actions.append(lambda value, a=attribute: self.set_kibo_attributes((a,), value))

    def set_kibo_attributes(self, attributes, value):
        kibo_filter = self.store.data["kibo_filter"]
        off = [a for a in kibo_filter["off"] if a not in attributes]
        if not value:
            off += attributes
        kibo_filter["off"] = list(dict.fromkeys(off))

    def click_filter(self, index):
        action = self.filter_actions[index]
        value = not self.filters.rows[index].toggle
        if callable(action):
            action(value)
        else:
            self.store.data["filters"].update(dict.fromkeys(action, value))
            if any(c in minimap_done.KINDS for c in action):
                self.sync_minimap_done()
        self.layers_changed()

    def toggle_hide_done(self):
        self.hide_done.set(not self.hide_done.get())
        self.change_hide()

    def change_hide(self):
        self.store.data["hide_done"] = self.hide_done.get()
        if self.hide_done.get() and self.selected and self.selected.id in self.done:
            self.select_point(None)
        self.layers_changed()

    def region_layers(self):
        return tuple(self.store.data.get(key, True) for key in REGION_LAYER_KEYS)

    def pin_style(self):
        return GAME_PIN_STYLE if self.store.data.get("game_icons", True) else LEGACY_PIN_STYLE

    def refresh_pin_style(self):
        self.game_icons_button.update_label("ゲームアイコン", self.store.data["game_icons"])
        pin.cache_clear()
        self.pin_images.clear()
        if self.lan:
            self.lan.pin_style = self.pin_style()
            self.lan.refresh_icons()
        self.overlay_revision += 1
        self.dirty_layers = True

    def toggle_game_icons(self):
        self.store.data["game_icons"] = not self.store.data["game_icons"]
        self.refresh_pin_style()
        self.schedule_save()
        self.rebuild_filters()
        self.refresh_search()
        self.select_point(self.selected)
        self.request_draw()

    def sync_region_buttons(self):
        for button, label, enabled in zip(self.region_buttons, ("境界", "地名", "外縁"), self.region_layers()):
            button.update_label(label, enabled)

    def toggle_region_layer(self, key):
        self.store.data[key] = not self.store.data[key]
        self.sync_region_buttons()
        self.schedule_save()
        self.request_draw()

    def layers_changed(self):
        self.overlay_revision += 1
        self.lan_dirty = True
        self.schedule_save()
        self.rebuild_filters()
        self.dirty_layers = True
        self.refresh_nearby()
        self.request_draw()

    def export_progress(self):
        """导出完成记录和自定义标记（用户点按钮才弹出保存对话框）。"""
        from tkinter import filedialog
        from .store import japan_now
        name = f"APbetterMap進捗-{japan_now()[:10]}.json"
        path = filedialog.asksaveasfilename(parent=self.root, title="進捗をエクスポート", initialfile=name,
                                            defaultextension=".json", filetypes=[("進捗ファイル", "*.json")])
        if not path:
            return
        try:
            self.store.data["sweep"] = self.sweep.to_data()
            done, markers = self.store.export_to(path)
            self.status.set(f"進捗をエクスポートしました：{done} 件の完了記録、{markers} 件のカスタムマーカー")
        except (OSError, ValueError):
            logging.exception("進捗のエクスポートに失敗しました")
            self.status.set("進捗のエクスポートに失敗しました。別の場所で再試行してください")

    def import_progress(self):
        """导入并合并进度：只会新增，不会删掉现有记录；导入前自动另存一份当前存档。"""
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.root, title="進捗をインポート",
                                          filetypes=[("進捗ファイル", "*.json")])
        if not path:
            return
        try:
            done, markers = self.store.import_from(path, current_sweep=self.sweep.to_data())
        except OSError as error:
            logging.warning("進捗のインポートに失敗：%s", error)
            self.status.set(self.store.notice if self.store.primary_unread else "インポートに失敗：進捗を読み込めないか保存できません")
            return
        except ValueError as error:
            logging.warning("進捗のインポートに失敗：%s", error)
            self.status.set("インポートに失敗：有効な進捗ファイルではありません")
            return
        self.refresh_import()
        if self.store.import_routes_full:
            self.show_route_limit()
            self.status.set("進捗をインポートしました（上限を超えたルートはインポートされていません）")
        else:
            self.status.set(f"進捗をインポートしました：追加 {done} 件の完了記録、{markers} 件のカスタムマーカー")

    def refresh_import(self):
        for region in self.source_pois:
            self.update_poi_index(region)
        previous = self.sweep
        self.sweep = SweepTracker.from_data(self.store.data["sweep"], store=self.store)
        if self.sweep.day == previous.day:
            self.sweep._cleared_today.update(previous._cleared_today)
        self.cleanup_catch_images()
        self.sweep_stats_cache.clear()
        self.sync_sweep_worker()
        self.sync_auto_done()
        self.sync_minimap_done()
        self.sync_special_kibo()
        self.sweep_changed()
        self.refresh_sweep_ui()
        self.refresh_catch_viewer()
        self.drawings_dirty = True
        self.refresh_extras()
        self.layers_changed()
        self.select_point(None)

    def report_migration(self, message):
        if self.migration_notice_timer is not None:
            self.root.after_cancel(self.migration_notice_timer)
        self.migration_notice.set(message)
        self.migration_notice_timer = self.root.after(6000, self.clear_migration_notice)

    def clear_migration_notice(self):
        self.migration_notice_timer = None
        self.migration_notice.set("")

    def search_migration(self, manual=False):
        if not manual and not migrate.should_discover(self.store, self.settings):
            return
        self.migration_manual = self.migration_manual or manual
        if self.migration_search is not None:
            return
        self.close_migration_card()
        future = self.migration_search = Future()

        def search():
            try:
                future.set_result(migrate.find_previous(self.store.path.parent.parent))
            except Exception as error:
                future.set_exception(error)

        Thread(target=search, daemon=True, name="旧バージョンの進捗を検索").start()

    def poll_migration(self):
        future = self.migration_search
        if future is None or not future.done():
            return
        self.migration_search = None
        manual, self.migration_manual = self.migration_manual, False
        try:
            candidate = future.result()
        except Exception:
            logging.exception("旧バージョンの進捗の検索に失敗しました")
            if manual:
                self.report_migration("旧バージョンの進捗の検索に失敗しました")
            return
        if candidate and (manual or migrate.should_discover(self.store, self.settings)):
            self.show_migration_card(candidate, manual)
        elif manual:
            self.report_migration("旧バージョンの進捗は見つかりませんでした")

    def show_migration_card(self, candidate, manual):
        self.close_migration_card()
        card = self.migration_card = self.floating_card()
        self.migration_card_manual = manual
        self.floating_header(card, "旧バージョンの進捗が見つかりました", self.close_migration_card)
        details = (f"{candidate.folder}\n{candidate.done} 件の完了記録 · {candidate.markers} 件のカスタムマーカー"
                   f" · {candidate.routes} 本のルート · {candidate.catches} 件の捕獲")
        self.migration_detail = tk.Label(card, text=details, bg=C.CARD_ELEVATED, fg=C.MUTED, justify="left",
                 font=("Yu Gothic UI", 10))
        self.migration_detail.pack(anchor="w", pady=(px(6), 0))
        actions = tk.Frame(card, bg=C.CARD_ELEVATED)
        actions.pack(anchor="w", pady=(8, 0))
        Pill(actions, lambda: self.import_previous(candidate), "インポート", kind="primary",
             background=C.CARD_ELEVATED).pack(side="left")
        Pill(actions, self.dismiss_migration, "今はしない", background=C.CARD_ELEVATED).pack(side="left", padx=6)
        self.place_migration_card()
        card.lift()

    def place_migration_card(self):
        self.migration_card.place(relx=.5, y=px(12), anchor="n")
        self.fit_floating_copy(self.migration_card, self.migration_detail)

    def close_migration_card(self):
        if self.migration_card is not None:
            self.migration_card.destroy()
            self.migration_card = None

    def dismiss_migration(self):
        try:
            migrate.finish(self.settings)
        except OSError:
            logging.exception("旧バージョン進捗のインポート選択の保存に失敗しました")
            self.report_migration("インポートの選択を保存できませんでした。再試行してください")
        else:
            self.close_migration_card()

    def import_previous(self, candidate):
        adopt = not self.store.has_progress()
        keys = {key: self.overlay.settings[key] for key in ("hotkey", "done_hotkey")}
        geometry = self.settings["geometry"]
        try:
            payload, old_settings = migrate.load_previous(candidate)
            done, markers = self.store.import_data(payload, adopt_settings=adopt,
                                                   current_sweep=self.sweep.to_data(),
                                                   migration_root=candidate.folder)
        except (OSError, ValueError):
            logging.exception("旧バージョンの進捗のインポートに失敗しました")
            self.report_migration("旧バージョンの進捗のインポートに失敗しました")
            return
        self.close_migration_card()
        try:
            migrate.finish(self.settings, old_settings if adopt else None)
        except OSError:
            logging.exception("旧バージョンの設定の保存に失敗しました")
            message = "旧バージョンの進捗をインポートしましたが、インポート設定の保存に失敗しました"
        else:
            message = f"旧バージョンの進捗をインポートしました：追加 {done} 件の完了記録、{markers} 件のカスタムマーカー"
        if adopt:
            self.apply_migrated_settings(keys, geometry)
        self.refresh_import()
        if self.store.import_routes_full:
            self.show_route_limit()
            message += " · " + ROUTE_LIMIT_NOTICE
        self.report_migration(message)

    def apply_migrated_settings(self, keys, geometry):
        data = self.store.data
        self.hide_done.set(data["hide_done"])
        self.sync_region_buttons()
        self.refresh_pin_style()
        self.layout_sidebar()
        if C.name != data["theme"]:
            self.toggle_theme()
        self.root.wm_attributes("-topmost", data["main_topmost"])
        self.topmost_button.update_label("📌", data["main_topmost"])
        self.apply_main_opacity()
        target = self.settings["geometry"]
        if target != geometry and geometry_on_screen(target):
            try:
                self.root.geometry(target)
            except tk.TclError:
                logging.warning("旧バージョンのウィンドウサイズが無効です：%s", target)
        choice = self.settings["region"]
        if choice not in REGIONS:
            choice = "auto"
        region = self.settings["last_region"] if choice == "auto" else choice
        if region not in REGIONS:
            region = self.region if self.region in REGIONS else next(iter(REGIONS))
        self.set_region(region, remember_zoom=False)
        self.region_picker.set(choice)
        self.choose(choice)
        self.zoom = data["zooms"]["main"].get(region, min(5, max(.08, self.settings["zoom"])))
        self.overlay.settings["zoom"] = data["zooms"]["overlay"].get(region, self.overlay.settings["zoom"])
        self.cancel_hotkey_capture()
        changed = {key: self.overlay.settings[key] for key in keys
                   if self.overlay.settings[key] != keys[key]}
        for key in changed:
            buttons, _, binding = self.hotkey_control(key)
            binding.stop()
            for button in buttons:
                button.update_label(changed[key])
        for key, combo in changed.items():
            self.apply_hotkey_combo(key, combo)
        self.overlay_changed()

    def schedule_save(self):
        if self.save_pending is None:
            self.save_pending = self.root.after(1200, self.flush_store)

    def flush_store(self):
        self.save_pending = None
        try:
            if self.sweep.ensure_fresh_day():
                self.sweep_changed(save=False)
            self.store.data["sweep"] = self.sweep.to_data()
            self.store.save()
        except OSError:
            logging.exception("ユーザーデータの保存に失敗しました")
            delays = (2000, 5000, 15000, 30000)
            delay = delays[min(self.save_failures, len(delays) - 1)]
            self.save_failures += 1
            self.save_pending = self.root.after(delay, self.flush_store)
            self.tracking_notice(self.store.notice if self.store.primary_unread else "保存に失敗しました。しばらくして自動で再試行します")
            return False
        if self.save_failures:
            self.tracking_notice("進捗を保存しました")
        self.save_failures = 0
        self.cleanup_catch_images()
        return True

    def cleanup_catch_images(self):
        referenced = {entry["image"] for entry in self.store.data["sweep"]["catches"]}
        self.pending_catch_deletes.difference_update(referenced)
        for image in tuple(self.pending_catch_deletes):
            if delete_catch_image(image, self.catch_root):
                self.pending_catch_deletes.remove(image)

    @property
    def done(self):
        return self.store.done(self.region)

    def extra_points(self, region=None):
        return [Point(entry["id"], entry["name"], "自定义标记", entry["x"], entry["y"])
                for entry in self.store.data["markers"].get(region or self.region, ())]

    def refresh_extras(self, refresh_search=True):
        self.overlay_revision += 1
        self.lan_dirty = True
        extras = self.extra_points()
        markers = [p for p in extras if p.category == "自定义标记"]
        self.set_list(self.marker_list, markers, (p.name for p in markers))
        if refresh_search:
            self.sync_hidden_button()
            self.rebuild_filters()
            self.refresh_search()

    def update_poi_index(self, region):
        index = self.source_pois.get(region)
        if index is not None:
            hidden = self.store.hidden(region)
            self.pois[region] = POIIndex(p for p in index.points if p.id not in hidden) if hidden else index

    def sync_hidden_button(self):
        count = len(self.store.hidden(self.region))
        if count:
            self.restore_hidden_button.update_label(f"隠したポイントを再表示 ({count})")
            self.restore_hidden_button.pack(side="left")
        else:
            self.restore_hidden_button.pack_forget()

    def hidden_points_changed(self):
        self.update_poi_index(self.region)
        self.sync_minimap_done()
        self.select_point(None)
        self.refresh_extras()
        self.last_nearby = float("-inf")
        self.refresh_nearby()
        self.schedule_save()

    def hide_selected_point(self):
        point = self.selected
        if point and point.category not in ("自定义标记", CATCH_CATEGORY):
            self.store.hide_point(self.region, point.id)
            if self.done_flash == (self.region, point):
                self.cancel_done_feedback()
            self.hidden_points_changed()

    def restore_hidden_points(self):
        self.store.restore_hidden(self.region)
        self.hidden_points_changed()

    def schedule_search(self, *_):
        self.cancel_search_refresh()
        if self.query.get().strip():
            self.search_timer = self.root.after(150, self.refresh_search)
        else:
            self.refresh_search()

    def cancel_search_refresh(self):
        timer = getattr(self, "search_timer", None)
        if timer is not None:
            self.root.after_cancel(timer)
            self.search_timer = None

    def refresh_search(self):
        self.cancel_search_refresh()
        query = self.query.get().strip()
        index = self.pois.get(self.region)
        if query:
            extra = (p for p in self.extra_points() if query.casefold() in p.name.casefold()
                     or query.casefold() in p.category.casefold() or query.casefold() in ja(p.category).casefold())
            results = list(extra)
            if index:
                results.extend(index.search(query))
        else:
            results = []
        visible = results[:200]
        self.search_list.empty_title = f"「{query}」は見つかりません" if query else "現在のマップを検索"
        self.search_list.empty_hint = "別の名前で検索するか、マップを切り替えてください" if query else "名前またはカテゴリを入力し、Enter で移動"
        self.set_list(self.search_list, visible, (p.name for p in visible), (ja(p.category) for p in visible))
        if not visible:
            self.search_list.paint()
        self.search_count.configure(text=f"全 {len(results)} 件")
        self.search_map_filter.set_enabled(bool(results))
        if not results:
            self.search_map_only = False
        self.search_map_filter.update_label("マップ表示中のみ", self.search_map_only)
        self.search_feedback.set(f"ほかに {len(results) - len(visible)} 件あります。検索語を絞り込んでください" if len(results) > len(visible) else "")
        allowed = {p.id for p in results} if self.search_map_only else None
        if allowed != self.search_allowed_ids:
            self.search_allowed_ids = allowed
            self.dirty_layers = True
            self.overlay_revision += 1
            self.request_draw()

    def toggle_search_map_filter(self):
        self.search_map_only = not self.search_map_only
        self.refresh_search()

    def refresh_nearby(self):
        if self.current_tab != "nearby":
            return
        now = perf_counter()
        if now-self.last_nearby < .5 or not self.nearby_tab.winfo_viewable():
            return
        self.last_nearby = now
        index = self.pois.get(self.region)
        located = self.fix is not None
        origin = (self.fix.x, self.fix.y) if located else self.center
        filters, done = self.store.data["filters"], self.done
        kibo_filter = self.store.data["kibo_filter"]
        inputs = self.region, index, located, filters, done, filter_key(kibo_filter)
        previous = getattr(self, "nearby_view", None)
        if previous and inputs == previous[0] and math.dist(origin, previous[1]) <= 8:
            return
        self.nearby_view = (self.region, index, located, filters.copy(), done, filter_key(kibo_filter)), origin
        title = "キャラクターに近い順" if located else "未測定 · 表示中央からの距離"
        hidden = sum(not enabled(category, filters) for category in {p.category for p in index.points}) if index else 0
        if hidden:
            title += f"\n「表示」で非表示：{hidden} カテゴリ"
        self.nearby_label.configure(text=title)
        hits = index.nearby(*origin, filters, done, kibo_filter=kibo_filter) if index else []
        self.set_list(self.nearby_list, [p for p, _, _ in hits],
                      (p.name for p, _, _ in hits),
                      (f"{distance * METERS_PER_PIXEL[self.region]:.0f} m · {angle}"
                       if self.region in METERS_PER_PIXEL else f"{distance:.0f} px · {angle}"
                       for _, distance, angle in hits))

    def ensure_sidebar(self):
        if self.store.data["collapsed"]:
            self.toggle_sidebar()

    def focus_search(self, _):
        self.ensure_sidebar()
        self.show_tab("search")
        self.search_entry.focus_set()
        return "break"

    def jump_first(self):
        if getattr(self, "search_timer", None) is not None:
            self.refresh_search()
        if self.search_list.points:
            self.jump(self.search_list.points[0])

    def jump(self, point):
        self.center = self.clamped(point.x, point.y)
        self.follow = False
        self.update_follow()
        if self.fix is None:
            self.preview_zoom = max(.4, self.view_zoom())
        else:
            self.zoom = max(.4, self.zoom)
        self.select_point(point)

    def select_point(self, point):
        self.selected = point
        self.detail_icon.pack_forget()
        for button in (self.done_button, self.center_button, self.rename_button, self.delete_button,
                       self.hide_point_button):
            button.pack_forget()
        if point is None:
            self.detail_title.configure(text="ポイントをクリックすると詳細を表示します")
            self.detail_text.pack_forget()
            self.detail_actions.pack_forget()
        else:
            is_done = point.id in self.done
            self.detail_icon.configure(image=self.pin_image(point.category, is_done))
            self.detail_icon.pack(side="left", anchor="n", padx=(0, 8), before=self.detail_title)
            self.detail_title.configure(text=point.name)
            self.detail_text.pack(fill="x", padx=px(10), pady=(0, px(6)))
            self.detail_actions.pack(fill="x", padx=px(8), pady=(0, px(8)))
            state = "探索済み" if is_done else "未探索"
            lines = []
            if self.fix is not None and self.fix.region == self.region:
                meters = METERS_PER_PIXEL.get(self.region)
                distance = math.hypot(point.x-self.fix.x, point.y-self.fix.y)
                lines.append(f"距離 {distance*meters:.0f} m" if meters else f"距離 {distance:.0f}")
            lines.append(f"座標 {point.x:.0f}, {point.y:.0f}")
            category = ja(point.category) if point.category in ("自定义标记", CATCH_CATEGORY) else f"{ja(point.category)} · {state}"
            self.detail.set(category + "\n" + " · ".join(lines))
            if point.category == "自定义标记":
                self.rename_button.pack(side="left")
                self.delete_button.pack(side="left", padx=6)
            elif point.category != CATCH_CATEGORY:
                self.done_button.kind = "normal" if is_done else "primary"
                self.done_button.update_label("完了を取り消す" if is_done else "✓ 完了にする")
                self.done_button.pack(side="left")
            self.center_button.pack(side="left", padx=6 if point.category != "自定义标记" else 0)
            if point.category not in ("自定义标记", CATCH_CATEGORY):
                self.hide_point_button.pack(side="right")
        for listing in (self.search_list, self.nearby_list, self.marker_list):
            selected = next((i for i, candidate in enumerate(listing.points) if candidate == point), None)
            listing.set_rows((Row(row.label, row.category, row.suffix, done=candidate.id in self.done)
                              for row, candidate in zip(listing.rows, listing.points)), selected)
        self.dirty_layers = True
        self.request_draw()

    def toggle_selected(self):
        point = self.selected
        if point and point.category not in ("自定义标记", CATCH_CATEGORY):
            self.toggle_completion(point)

    def toggle_completion(self, point):
        is_done = point.id not in self.done
        self.store.set_done(self.region, point.id, is_done)
        if not is_done:
            self.remember_auto_undo(self.region, point.id)
        self.undo_stack.append((self.region, point.id, not is_done))
        self.schedule_save()
        self.refresh_completion(is_done and self.selected == point)

    def done_space(self, event):
        if isinstance(event.widget, (tk.Entry, ttk.Entry, Pill, DarkList)):
            return None
        if self.selected and self.selected.category not in ("自定义标记", CATCH_CATEGORY):
            self.toggle_selected()
            return "break"
        return None

    def mark_nearby_done(self, now):
        if self.fix is None or self.fix.region != self.region:
            self.show_done_feedback("まだキャラクターの位置を特定できていません", now)
            return
        candidate = nearest_done_candidate(self.pois.get(self.region), self.fix, self.region,
                                           self.store.data["filters"], self.done)
        if candidate:
            point, distance = candidate
            self.toggle_completion(point)
            self.last_hotkey_mark = now, self.undo_stack[-1], point
            self.show_done_feedback(f"✓ 完了：{point.name}（{distance:.0f} m）", now, point)
            return
        if self.undo_hotkey_mark(now):
            return
        self.show_done_feedback(f"周辺 {DONE_RADIUS_METERS} m 以内に未探索のポイントはありません", now)

    def mark_auto_done(self, generation, fix, hint, sampled):
        now = perf_counter()
        if (not self.store.data["auto_done"] or generation != self.generation
                or now - sampled > FIX_MAX_AGE):
            return
        excluded = self.done | self.auto_undone.get(self.region, set())
        filters = self.store.data["filters"]
        if self.store.data["minimap_done"]:
            # 开启勾选同步后，奖励文字不能代替乌咪的完成勾。
            filters = {**filters, "乌咪": False}
        candidate = nearest_auto_candidate(self.pois.get(self.region), fix, self.region,
                                           filters, excluded, hint)
        if candidate is None:
            logging.debug("探索済み自動化：周辺に一致する未探索ポイントがありません（%s）", hint)
            return
        point, distance = candidate
        self.toggle_completion(point)
        self.auto_marked.add((self.region, point.id))
        self.last_hotkey_mark = now, self.undo_stack[-1], point
        self.show_done_feedback(f"✓ 探索済み自動化：{point.name}（{distance:.0f} m）", now, point)

    def mark_minimap_done(self, generation, fix, points, hits, sampled):
        now = perf_counter()
        if (not self.store.data["minimap_done"] or generation != self.generation
                or fix.region != self.region or not 0 <= now - sampled <= FIX_MAX_AGE
                or points is not self.worker.minimap_targets.get(self.region)):
            return
        excluded = self.store.hidden(self.region) | self.auto_undone.get(self.region, set())
        marked = []
        for point in hits:
            if (point.id in excluded or point not in points
                    or not enabled(point.category, self.store.data["filters"])
                    or not self.store.set_done(self.region, point.id, True)):
                continue
            self.undo_stack.append((self.region, point.id, False))
            self.auto_marked.add((self.region, point.id))
            marked.append(point)
        if marked:
            self.schedule_save()
            self.refresh_completion(self.selected in marked)
            self.last_hotkey_mark = now, self.undo_stack[-1], marked[-1]
            label = marked[-1].name if len(marked) == 1 else f"{len(marked)} 件のポイント"
            self.show_done_feedback(f"✓ ミニマップで完了：{label}", now, marked[-1])

    def remember_auto_undo(self, region, point_id):
        # 用户也可能取消上次运行就已保存的勾。
        if ((region, point_id) in getattr(self, "auto_marked", ())
                or (self.store.data["minimap_done"] and any(
                    p.id == point_id for p in self.worker.minimap_targets.get(region, ())))):
            self.auto_undone.setdefault(region, set()).add(point_id)

    def undo_hotkey_mark(self, now):
        if self.last_hotkey_mark is None:
            return False
        marked_at, entry, point = self.last_hotkey_mark
        if now - marked_at > DONE_UNDO_SECONDS or entry[0] != self.region or point.id not in self.done:
            return False
        for index in range(len(self.undo_stack) - 1, -1, -1):
            change = self.undo_stack[index]
            if change is entry:
                del self.undo_stack[index]
                self.last_hotkey_mark = None
                self.store.set_done(self.region, point.id, False)
                self.remember_auto_undo(self.region, point.id)
                self.schedule_save()
                self.refresh_completion(False)
                self.show_done_feedback(f"完了を取り消しました：{point.name}", now, point)
                return True
            if change[:2] == entry[:2]:
                break
        return False

    def show_done_feedback(self, message, now, point=None):
        if self.done_feedback_timer is not None:
            self.root.after_cancel(self.done_feedback_timer)
        self.done_feedback.set(message)
        self.overlay.show_toast(message, now + DONE_FEEDBACK_MS / 1000)
        self.done_flash = (self.region, point) if point else None
        self.request_draw()
        self.done_feedback_timer = self.root.after(DONE_FEEDBACK_MS, self.clear_done_feedback)

    def clear_done_feedback(self):
        self.done_feedback_timer = None
        self.done_feedback.set("")
        self.done_flash = None
        self.request_draw()

    def cancel_done_feedback(self):
        if self.done_feedback_timer is not None:
            self.root.after_cancel(self.done_feedback_timer)
        self.clear_done_feedback()

    def undo_last(self):
        """撤销最近一次完成记录操作；画线模式下撤销画线。"""
        if getattr(self, "deleted_marker", None) is not None:
            return self.undo_marker_delete()
        if self.draw_mode:
            return self.undo_drawing()
        if not self.undo_stack:
            self.status.set("元に戻せる操作はありません")
            return "break"
        region, point_id, was_done = self.undo_stack[-1]
        if point_id is None:
            if self.save_region_done(region, self.store.done(region) | was_done):
                self.undo_stack.pop()
                self.last_nearby = float("-inf")
                self.refresh_completion(False)
                self.status.set(f"復元しました：{len(was_done)} 件の完了記録")
            return "break"
        previous = point_id in self.store.done(region)
        self.store.set_done(region, point_id, was_done)
        try:
            self.store.save()
        except OSError as error:
            self.store.set_done(region, point_id, previous)
            self.tracking_notice(f"保存に失敗：{error}")
            return "break"
        self.undo_stack.pop()
        if not was_done:
            self.remember_auto_undo(region, point_id)
        index = self.pois.get(region)
        name = next((p.name for p in index.points if p.id == point_id), "ポイント") if index else "ポイント"
        self.refresh_completion(False)
        self.status.set(f"元に戻しました：{name} → {'探索済み' if was_done else '未探索'}")
        return "break"

    def save_region_done(self, region, ids):
        previous = self.store.done(region)
        self.store.replace_done(region, ids)
        try:
            self.store.save()
        except OSError as error:
            self.store.replace_done(region, previous)
            self.tracking_notice(f"保存に失敗：{error}")
            return False
        return True

    def clear_region_done(self):
        region = self.region
        done = self.store.done(region)
        if not done:
            self.status.set("このマップには完了記録がありません")
            return
        if not messagebox.askyesno(
                "このマップの完了記録を消去",
                f"「{REGIONS[region]}」の {len(done)} 件の完了記録を消去します。先に「進捗をエクスポート」でバックアップできます。\n\n消去してよろしいですか？",
                parent=self.root):
            return
        done = self.store.done(region)
        if done and self.save_region_done(region, ()):
            self.undo_stack.append((region, None, done))
            if self.store.data["minimap_done"]:
                self.auto_undone.setdefault(region, set()).update(
                    p.id for p in self.worker.minimap_targets.get(region, ()) if p.id in done)
            if self.draw_mode:
                self.set_draw_mode(None)
            self.last_hotkey_mark = None
            self.last_nearby = float("-inf")
            self.refresh_completion(False)
            self.cancel_done_feedback()
            self.status.set(f"消去しました：{len(done)} 件の完了記録（Ctrl+Z で元に戻せます）")
            self.canvas.focus_set()

    def clear_repop_chests(self):
        """全マップの「宝箱の出現候補」だけ、探索済みを解除する（確認・元に戻すはなし）。"""
        targets = {}
        for region, index in self.source_pois.items():
            ids = {p.id for p in index.points if p.category == REPOP_CHEST_CATEGORY} & self.store.done(region)
            if ids:
                targets[region] = ids
        total = sum(len(ids) for ids in targets.values())
        if not total:
            self.status.set("探索済みのリポップ宝箱はありません")
            return
        previous = {region: self.store.done(region) for region in targets}
        for region, ids in targets.items():
            self.store.replace_done(region, previous[region] - ids)
        try:
            self.store.save()
        except OSError as error:
            for region, ids in previous.items():
                self.store.replace_done(region, ids)
            self.tracking_notice(f"保存に失敗：{error}")
            return
        self.last_hotkey_mark = None
        self.last_nearby = float("-inf")
        self.refresh_completion(False)
        self.status.set(f"リポップ宝箱 {total} 件の探索済みを解除しました")

    def update_undo_button(self):
        if self.undo_stack:
            if not self.undo_button.winfo_manager():
                self.undo_button.pack(side="right", before=self.detail_title)
        else:
            self.undo_button.pack_forget()

    def refresh_completion(self, hide_selected):
        self.overlay_revision += 1
        self.lan_dirty = True
        self.update_undo_button()
        self.select_point(None if hide_selected and self.hide_done.get() else self.selected)
        self.rebuild_filters()
        self.refresh_nearby()

    # —— 自定义标记分享 / 导入导出 ——
    def copy_marker_code(self):
        try:
            code = encode_marker_code(self.region, self.store.markers(self.region))
        except ValueError as error:
            self.status.set(str(error))
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(code)
        except tk.TclError:
            self.status.set("クリップボードに書き込めません")
        else:
            self.status.set(f"コピー完了：{len(self.store.markers(self.region))} 件のマーカーの共有コード")

    def paste_marker_code(self):
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = ""
        try:
            incoming = decode_marker_code(text)
        except ValueError:
            self.status.set("クリップボードに有効なマーカー共有コード（APBM1: で始まるもの）がありません。共有コードを最後までコピーしてください")
            return
        self.import_marker_items(*incoming)

    def export_markers(self):
        markers = self.store.markers(self.region)
        if not markers:
            self.status.set("このマップにカスタムマーカーがありません")
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title="マーカーをエクスポート", initialfile=f"{REGIONS[self.region]}マーカー{MARKER_EXTENSION}",
            defaultextension=MARKER_EXTENSION, filetypes=[("マーカーファイル", f"*{MARKER_EXTENSION}")])
        if not path:
            return
        try:
            write_marker_file(path, self.region, markers)
        except OSError:
            self.status.set("マーカーのエクスポートに失敗しました。別の場所で再試行してください")
        except ValueError as error:
            self.status.set(f"マーカーのエクスポートに失敗：{error}")
        else:
            self.status.set(f"エクスポートしました：{len(markers)} 件のマーカー")

    def import_markers(self):
        path = filedialog.askopenfilename(
            parent=self.root, title="マーカーをインポート",
            filetypes=[("マーカーファイル", f"*{MARKER_EXTENSION}"), ("JSON ファイル", "*.json"), ("共有コードのテキスト", "*.txt")])
        if not path:
            return
        try:
            incoming = read_marker_file(path)
        except OSError:
            self.status.set("マーカーのインポートに失敗：ファイルを読み込めません")
            return
        except ValueError as error:
            self.status.set(f"マーカーのインポートに失敗：{error}")
            return
        self.import_marker_items(*incoming)

    def import_marker_items(self, region, items):
        if region != self.region:
            name = REGIONS[region]
            if not messagebox.askyesno("マーカーをインポート", f"これは{name}のマーカーです。{name}に切り替えてインポートしますか？", parent=self.root):
                return
            self.region_picker.set(region)
            self.choose(region)
        entries = self.store.markers(region)
        added, duplicates = merge_markers(entries, items)
        if added:
            entries.extend(added)
            try:
                self.store.save()
            except OSError as error:
                del entries[len(entries) - len(added):]
                self.tracking_notice(f"保存に失敗：{error}")
                return
            self.refresh_extras()
        notice = f"インポートしました：{len(added)} 件のマーカー"
        if duplicates:
            notice += f"、{duplicates} 件は重複のためスキップ"
        self.status.set(notice)

    def add_here(self):
        self.edit_marker(*self.context_coords)

    def edit_marker(self, x, y, point=None):
        self.ensure_sidebar()
        self.show_tab("markers")
        self.editing = self.region, x, y, point
        self.editor.pack(fill="x", pady=(0, 8), after=self.add_marker_button)
        self.marker_name.set(point.name if point else "新しいマーカー")
        self.marker_entry.focus_set()
        self.marker_entry.selection_range(0, "end")

    def cancel_marker(self):
        self.editing = None
        self.editor.pack_forget()

    def commit_marker(self):
        name = self.marker_name.get().strip()
        if not self.editing:
            return
        if not name:
            self.marker_error.configure(text="名前を入力してください")
            self.marker_error.pack(anchor="w", after=self.marker_field)
            return
        region, x, y, point = self.editing
        entries = self.store.markers(region)
        previous = [entry.copy() for entry in entries]
        try:
            if point:
                entry = next(entry for entry in entries if entry["id"] == point.id)
                entry["name"] = name
                self.store.save()
            else:
                entry = self.store.add_marker(region, name, x, y)
        except OSError as error:
            entries[:] = previous
            self.tracking_notice(f"保存に失敗：{error}")
            return
        self.cancel_marker()
        self.refresh_extras()
        self.select_point(Point(entry["id"], name, "自定义标记", x, y))

    def rename_marker(self):
        if self.selected:
            self.edit_marker(self.selected.x, self.selected.y, self.selected)

    def delete_marker(self):
        if not self.selected or self.selected.category != "自定义标记":
            return
        entries = self.store.markers(self.region)
        previous = entries[:]
        found = next(((i, item) for i, item in enumerate(entries) if item["id"] == self.selected.id), None)
        if found is None:
            return
        index, entry = found
        entries.pop(index)
        try:
            self.store.save()
        except OSError as error:
            entries[:] = previous
            self.tracking_notice(f"保存に失敗：{error}")
            return
        if self.editing:
            self.cancel_marker()
        self.expire_marker_undo()
        self.deleted_marker = self.region, index, entry
        self.marker_feedback.set(f"マーカー「{entry['name']}」を削除しました")
        self.undo_marker_button.pack(side="right", before=self.status_label)
        self.marker_undo_timer = self.root.after(8000, self.expire_marker_undo)
        self.refresh_extras()
        self.select_point(None)

    def expire_marker_undo(self):
        if self.marker_undo_timer is not None:
            self.root.after_cancel(self.marker_undo_timer)
            self.marker_undo_timer = None
        self.deleted_marker = None
        self.marker_feedback.set("")
        self.undo_marker_button.pack_forget()

    def undo_marker_delete(self):
        if self.deleted_marker is None:
            return "break"
        region, index, entry = self.deleted_marker
        entries = self.store.markers(region)
        index = min(index, len(entries))
        if any(existing["id"] == entry["id"] for existing in entries):
            self.expire_marker_undo()
            return "break"
        entries.insert(index, entry)
        try:
            self.store.save()
        except OSError as error:
            entries.pop(index)
            self.marker_feedback.set(f"マーカーの復元に失敗：{error}")
            return "break"
        self.expire_marker_undo()
        self.refresh_extras()
        self.status.set(f"マーカー「{entry['name']}」を復元しました")
        return "break"

    def show_startup_announcement(self):
        if not self.store.data.get("onboarding_done"):
            # 第一次打开先看新手提示，看完（或跳过）再弹公告
            self.root.after(800, self.start_tour)
            return
        if self.store.data.get("dismissed_announcement_version") == VERSION:
            return
        self.open_announcement()

    # —— 新手提示 ——
    def tour_steps(self):
        """(标题, 说明, 目标控件, 要切到的页签)。"""
        return (
            ("APbetterMap へようこそ", "ゲームを起動し、左上のミニマップが見える状態にしておくと、自動で測定して現在地を表示します。"
             "これから各機能の場所を順に紹介します。いつでも「スキップ」できます。", None, None),
            ("マップの選択", "既定の「自動」では、いる場所に合わせてマップを切り替えます。芽吹の谷・都市国家フリス・シャルル村を手動で選ぶこともできます。",
             self.region_picker, None),
            ("キャラクターに追従", "マップをドラッグすると追従を一時停止します。ここをクリックするか F キーでキャラクター位置に戻ります。横の − / + でマップを拡大縮小します。",
             self.follow_button, None),
            ("表示", "サイドバーの「表示」タブ：カテゴリごとにポイントを表示 / 非表示、探索済みのポイントを隠す（H）、エリア境界や地名のオン / オフができます。",
             self.tab_bar, "layers"),
            ("検索と周辺", "「検索」では名前やカテゴリでポイントを探せます。「周辺」ではキャラクターの周りの未探索ポイントを一覧表示し、クリックでその場所へ移動します。",
             self.tab_bar, "search"),
            ("マーカー", "「マーカー」タブ：マップを右クリックするか「＋ 表示中央にマーカーを追加」で自分のマーカーを追加できます。"
             "共有コードをコピーして人に送ったり、マーカーファイルをエクスポート / インポートしたりできます。", self.tab_bar, "markers"),
            ("キボ周回", "「キボ周回」タブ：今日回った範囲を記録し（毎日 5:00（日本時間）に消去）、徒歩 / 騎乗を自動で認識します。"
             "特殊キボ通知の通知音は好きな音に変更できます。", self.tab_bar, "sweep"),
            ("ルート", "「ルート」タブ：線を描く、名前を付けてルートを保存する、共有コードをコピーするなどができます。内蔵のプリセット巡回ルートもあり、名前をクリックすると重ねて表示します。",
             self.tab_bar, "routes"),
            ("線を描く", "「✏ 線を描く」を押してから左ボタンを押したままマップ上をなぞると、なぞるためのルートを描けます。Shift を押しながらで直線、Ctrl+Z で元に戻します。",
             self.draw_button, None),
            ("オーバーレイ", "モニターが 1 台の場合は、オーバーレイミニマップをゲームに重ねて表示できます（フォーカスは奪いません）。Ctrl+Alt+M で表示 / 非表示。",
             self.overlay_button, None),
            ("スマホで表示", "同じ LAN 内のスマホで QR コードを読み取ると、スマホでリアルタイムの位置とマーカーを確認できます。", self.lan_button, None),
            ("セーブデータ", "進捗（完了記録・マーカー・ルート・保存したルート）をエクスポート / インポートできます。PC の買い替えや再インストールでも進捗を失いません。",
             self.quick_buttons["save"], None),
            ("ショートカットキーとミニマップ位置", "ショートカットキーを設定できます。ミニマップが見つからない・誤認識する場合は、ここの「ミニマップを手動で選択」で範囲を指定してください。",
             self.quick_buttons["keys"], None),
            ("困ったときは", "ステータスバー右下：「お知らせ」にフィードバック用 QQ グループ（中国語）があり、「診断を保存」で報告用の診断ファイルを作成できます。"
             "このガイドは後から「お知らせ」で再表示できます。", self.announcement_button, None),
        )

    def start_tour(self, _event=None):
        self.close_tour(finished=False, save=False)
        if self.announcement_card is not None:
            self.announcement_card.destroy()
            self.announcement_card = None
        self.tour_index = 0
        card = self.tour_card = self.floating_card()
        header = tk.Frame(card, bg=C.CARD_ELEVATED)
        header.pack(fill="x")
        self.tour_step_label = tk.Label(header, bg=C.CARD_ELEVATED, fg=C.MUTED, font=widgets.FONT)
        self.tour_step_label.pack(side="right")
        self.tour_title = tk.Label(header, bg=C.CARD_ELEVATED, fg=C.TEXT, anchor="w",
                                   font=("Yu Gothic UI", 12, "bold"))
        self.tour_title.pack(side="left", fill="x", expand=True)
        self.tour_text = tk.Label(card, bg=C.CARD_ELEVATED, fg=C.TEXT, font=widgets.FONT, justify="left",
                                  anchor="w")
        self.tour_text.pack(fill="x", pady=(px(6), px(10)))
        footer = tk.Frame(card, bg=C.CARD_ELEVATED)
        footer.pack(fill="x")
        Pill(footer, self.skip_tour, "ガイドをスキップ", compact=True,
             background=C.CARD_ELEVATED).pack(side="left")
        self.tour_next = Pill(footer, lambda: self.tour_move(1), "次へ", kind="primary", compact=True,
                              background=C.CARD_ELEVATED)
        self.tour_next.pack(side="right")
        self.tour_back = Pill(footer, lambda: self.tour_move(-1), "戻る", compact=True,
                              background=C.CARD_ELEVATED)
        self.tour_back.pack(side="right", padx=px(4))
        self.tour_marks = [tk.Frame(self.root, bg=C.ACCENT) for _ in range(4)]
        self.show_tour_step()

    def show_tour_step(self):
        steps = self.tour_steps()
        title, text, target, tab = steps[self.tour_index]
        if tab is not None:
            self.ensure_sidebar()
            self.show_tab(tab)
        self.tour_target = target
        self.tour_title.configure(text=title)
        self.tour_text.configure(text=text)
        self.tour_step_label.configure(text=f"{self.tour_index + 1} / {len(steps)}")
        self.tour_back.set_enabled(self.tour_index > 0)
        self.tour_next.update_label("完了" if self.tour_index == len(steps) - 1 else "次へ")
        self.place_tour()
        self.tour_next.focus_set()

    def place_tour(self):
        card = getattr(self, "tour_card", None)
        if card is None or not card.winfo_exists():
            return
        width = max(1, min(round(px(400)), self.canvas.winfo_width() - round(px(16))))
        self.tour_text.configure(wraplength=max(1, width - round(px(28))))
        card.place(relx=.5, rely=1.0, y=-round(px(12)), anchor="s", width=width)
        card.lift()
        target = self.tour_target
        for mark in self.tour_marks:
            mark.place_forget()
        if target is None or not target.winfo_ismapped():
            return
        self.root.update_idletasks()
        x = target.winfo_rootx() - self.root.winfo_rootx()
        y = target.winfo_rooty() - self.root.winfo_rooty()
        w, h, t = target.winfo_width(), target.winfo_height(), max(2, round(px(2)))
        pad = t + 1
        x, y, w, h = x - pad, y - pad, w + 2 * pad, h + 2 * pad
        for mark, geometry in zip(self.tour_marks, ((x, y, w, t), (x, y + h - t, w, t),
                                                    (x, y, t, h), (x + w - t, y, t, h))):
            mark.place(x=geometry[0], y=geometry[1], width=geometry[2], height=geometry[3])
            mark.tk.call("raise", mark._w)

    def tour_move(self, step):
        index = self.tour_index + step
        if index >= len(self.tour_steps()):
            self.close_tour(finished=True)
            return
        self.tour_index = max(0, index)
        self.show_tour_step()

    def skip_tour(self):
        self.close_tour(finished=False)

    def close_tour(self, finished=False, save=True):
        card = getattr(self, "tour_card", None)
        if card is None:
            return
        self.tour_card = None
        card.destroy()
        for mark in self.tour_marks:
            mark.destroy()
        self.tour_marks = []
        if save:
            first = not self.store.data.get("onboarding_done")
            self.store.data["onboarding_done"] = True
            self.schedule_save()
            self.status.set("ガイドを完了しました。「お知らせ」から再表示できます" if finished
                            else "ガイドをスキップしました。「お知らせ」から再表示できます")
            if first and self.store.data.get("dismissed_announcement_version") != VERSION:
                self.open_announcement()

    def open_announcement(self):
        if self.announcement_card is not None:
            self.announcement_card.lift()
            return
        card = self.announcement_card = ttk.Frame(self.canvas, padding=(px(14), px(10)), relief="solid")
        title = ttk.Frame(card)
        title.pack(fill="x")
        ttk.Label(title, text=f"最新のお知らせ · v{VERSION}",
                  font=("Yu Gothic UI", 11, "bold")).pack(side="left")
        Pill(title, lambda: (close(), self.update_card.open()), "更新を確認", compact=True).pack(side="right")
        actions = ttk.Frame(card)
        actions.pack(side="bottom", fill="x")
        content = ttk.Frame(card)
        content.pack(fill="both", expand=True, pady=(px(8), px(10)))
        scroll = ttk.Scrollbar(content, orient="vertical")
        message = self.announcement_text = tk.Text(content, height=16, width=1, wrap="char", borderwidth=0,
                          bg=C.CARD_ELEVATED, fg=C.TEXT, font=widgets.FONT,
                          padx=px(6), pady=px(4), yscrollcommand=scroll.set)
        scroll.configure(command=message.yview)
        scroll.pack(side="right", fill="y")
        message.pack(side="left", fill="both", expand=True)

        def scroll_announcement(event):
            if event.delta:
                lines = max(1, abs(event.delta) // 120) * 3
                message.yview_scroll(-lines if event.delta > 0 else lines, "units")
            return "break"

        for widget in (card, content, message, scroll, actions):
            widget.bind("<MouseWheel>", scroll_announcement)
        message.tag_configure("group", font=("Yu Gothic UI", 15, "bold"),
                              spacing1=px(2), spacing3=px(2))
        self.color_announcement()
        message.tag_configure("heading", font=("Yu Gothic UI", 10, "bold"), spacing1=px(4))
        message.insert("end", "不具合の報告先：日本語版 GitHub Issues\n", "group")
        message.insert("end", "日本語化や日本語版独自の機能（文字認識の日本語対応、属性フィルタ、リポップ宝箱のクリアなど）の不具合は、"
                              "日本語版の GitHub Issues（github.com/5ymph0r14/APbetterMap-jp/issues）へ報告してください。\n"
                              "報告するときは、ソフトのバージョン、ゲームの配信元、ウィンドウモード、再現手順を添えてください。"
                              "下部の「診断を保存」でファイルを作成して添付できます。送信前に、個人情報が含まれていないか確認してください。\n\n",
                       "group_hint")
        for heading, lines in (
                ("更新内容", (
                    "本家 v1.9.1 および v1.9.2 の変更を取り込みました。",
                    "マップを拡大・縮小したときに、一部のピンが消える問題を直しました。縮小するとアイコンを小さくして、表示中のポイントを残します。",
                    "表示タブで「ミニマップのチェックを同期（ウミィ／チャレンジ）」をオンにできるようになりました。ミニマップのアイコンの右下にある完了のチェックを3回続けて見つけると、マップのポイントを探索済みにします。",
                    "同期をオンにすると、ウミィは完了のチェックだけで判定します。誤って探索済みになったときはCtrl+Zで戻せます。戻したポイントは、ソフトを閉じるまで自動では探索済みにしません。",
                    "アップデートカードに「最新版を自動でダウンロードし、閉じるときにインストール」を追加しました。オンにすると、起動時に見つけた最新版を自動でダウンロードし、ソフトを閉じるときにインストールします。",
                    "最新版があるのにダウンロードできないときは、その旨と対処をアップデートカードに表示するようにしました。",
                    "キボ周回タブの「今日の特殊キボ」を、異彩・星彩・輝き・異彩＋輝き・星彩＋輝きの 5 つに分けて数えるようにしました。（日本語版独自機能）",
                    "一部の時刻が北京時間のまま扱われていた問題を修正しました。（日本語版独自機能）")),
                ("ご利用にあたって", (
                    "文字認識には Windows の日本語 OCR を使います。日本語環境の Windows には通常入っています。"
                    "動かない場合は、リリースページの手順でインストールしてください。",
                    "開けても星識の経験値がもらえない宝箱（宝箱の出現候補など）は、探索済み自動化の対象外です。")),
                ("残っている可能性のある問題", (
                    "ポイントが密集している場所では、縮小するとピンが重なります。拡大すると選びやすくなります。",
                    "ミニマップのアイコンが隠れていたり、ミニマップの縁に近かったりすると、完了のチェックを見落とすことがあります。",
                    "排他的フルスクリーンでは測定できません。ウィンドウモードかボーダーレスで起動してください。",
                    "捕獲結果の文字認識、宝箱の探索済み自動化、特殊キボ通知は、エフェクトや遮蔽物があると検出漏れが起こる場合があります。",
                    "背景が明るい場面などでは、日本語の文字の読み取りに失敗することがあります。"))):
            message.insert("end", heading + "\n", "heading")
            message.insert("end", "".join(f"• {line}\n" for line in lines) + "\n")
        message.delete("end-3c", "end-1c")  # 去掉最后一节后多余的空行
        message.configure(state="disabled")
        hidden_version = self.store.data.get("dismissed_announcement_version")
        hide = tk.BooleanVar(master=card, value=hidden_version == VERSION)
        ttk.Checkbutton(actions, text="このバージョンでは今後表示しない", variable=hide).pack(side="left")

        def close():
            if hide.get():
                self.store.data["dismissed_announcement_version"] = VERSION
                self.schedule_save()
            elif hidden_version == VERSION:
                self.store.data["dismissed_announcement_version"] = ""
                self.schedule_save()
            self.announcement_card = None
            card.destroy()

        Pill(actions, close, "OK", compact=True).pack(side="right")
        Pill(actions, lambda: (close(), self.start_tour()), "ガイド", compact=True).pack(side="right", padx=px(4))
        self.place_announcement()

    def color_announcement(self):
        self.announcement_text.tag_configure("group", foreground=C.ACCENT)
        self.announcement_text.tag_configure("group_hint", foreground=C.MUTED)

    def place_announcement(self):
        card = self.announcement_card
        available = self.canvas.winfo_height()
        requested = card.winfo_reqheight()
        height = min(requested, max(1, available - px(12))) if min(available, requested) > 1 else ""
        card.place(relx=.5, rely=.5, relwidth=.94, height=height, anchor="center")

    def show_store_notice(self):
        if self.store.notice and self.notice_banner is None:
            banner = self.notice_banner = tk.Frame(self.canvas, bg=C.CARD_ELEVATED,
                                                   highlightthickness=1, highlightbackground=C.BORDER)
            Pill(banner, self.dismiss_store_notice, "×", compact=True,
                 background=C.CARD_ELEVATED).pack(side="right")
            label = tk.Message(banner, text=self.store.notice, bg=C.CARD_ELEVATED, fg=C.TEXT,
                               font=widgets.FONT, width=px(300))
            label.pack(side="left", fill="x", expand=True, padx=px(8), pady=px(4))
            banner.bind("<Configure>", lambda event: label.configure(width=max(1, event.width-px(50))))
            banner.place(relx=.5, y=px(8), relwidth=.95, anchor="n")

    def dismiss_store_notice(self):
        if self.notice_banner is not None:
            self.notice_banner.destroy()
            self.notice_banner = None

    def show(self, previous=None):
        previous = previous or foreground()
        with suppress_startup_activation():
            self.root.update_idletasks()
            child = self.root.winfo_id()
            hwnd = ancestor(child, 2)
            before_map = hwnd and hwnd != child
            if before_map:
                previous_style = set_noactivate(hwnd, True)
                dark_title(hwnd, C.name == "dark")
            self.root.deiconify()
            self.root.update_idletasks()
            hwnd = ancestor(child, 2)
            if not before_map:
                previous_style = set_noactivate(hwnd, True)
                dark_title(hwnd, C.name == "dark")
            show_window(hwnd, 4)  # SW_SHOWNOACTIVATE
        restored = []

        def restore_style():
            if not restored:
                restored.append(True)
                set_noactivate(hwnd, previous_style)

        self.startup_style_timer = self.root.after(1000, restore_style)
        # 兜底：启动后 3 秒内如果系统仍把前台给了本窗口（用户没点它），把前台还给原窗口（通常是游戏）。
        # 用户一旦在本窗口点鼠标或按键，就说明是主动来用地图，立刻停止兜底并让窗口正常获得焦点。
        deadline = perf_counter() + 3
        touched = []

        def on_user_input(_):
            if not touched:
                touched.append(True)
                restore_style()
                set_foreground(hwnd)

        for sequence in ("<ButtonPress>", "<KeyPress>"):
            self.root.bind_all(sequence, on_user_input, add="+")

        def guard():
            if touched:
                return
            if (previous and previous != hwnd and foreground() in (hwnd, None, 0)
                    and not mouse_down() and is_window(previous)):
                set_foreground(previous)
                logging.info("起動時に元のウィンドウを前面に戻す")
            if perf_counter() < deadline:
                self.startup_guard_timer = self.root.after(30, guard)
        guard()
        self.update_timer = self.root.after(8000, self.update_card.startup)

    def show_update_link(self, text):
        self.update_link.configure(text=text)
        self.update_link.pack(side="right", padx=(0, 6), before=self.status_label)

    def show_loading(self, text):
        """地图中央的加载卡片：首次打开生成缓存时让人知道软件在干什么。"""
        card = getattr(self, "loading_card", None)
        if text is None:
            if card is not None:
                card.place_forget()
            return
        if card is None:
            card = self.loading_card = self.floating_card()
            self.loading_title = self.floating_header(card, "", lambda: self.show_loading(None))
            self.loading_text = tk.Label(card, bg=C.CARD_ELEVATED, fg=C.MUTED, justify="left",
                                         font=("Yu Gothic UI", 10), wraplength=360)
            self.loading_text.pack(anchor="w", pady=(6, 0))
            self.loading_retry = Pill(card, self.worker.map_retry.set, "再試行", background=C.CARD_ELEVATED)
        failed = text.startswith("マップファイルの読み込みに失敗しました")
        self.loading_title.configure(text="マップの読み込みに失敗しました" if failed else "マップを準備中…")
        if failed:
            self.loading_retry.pack(anchor="w", pady=(6, 0))
        else:
            self.loading_retry.pack_forget()
        self.loading_text.configure(text=text)
        # 地图已经有一张能显示了，就把卡片挪到角落，不挡地图
        if self.maps or self.assets_card.winfo_manager():
            card.place(relx=1, rely=1, x=-12, y=-12, anchor="se")
        else:
            card.place(relx=.5, rely=.5, anchor="center")
        self.fit_floating_copy(card, self.loading_text)
        card.lift()

    def callback_error(self, error_type, error, traceback):
        logging.error("画面のエラー", exc_info=(error_type, error, traceback))
        self.status.set("画面でエラーが発生しました。ログを確認してください")

    def choose(self, value):
        self.choice = value
        self.sweep.break_segment()
        self.searching_since = self.last_searching_frame = None
        self.diagnostic_buttons.pack_forget()
        self.generation += 1
        self.worker.selection.put((self.generation, None if self.choice == "auto" else self.choice))
        self.trail.clear()
        self.fix = self.heading = self.preview_zoom = None
        if self.follow:
            self.center = (SIZE/2, SIZE/2)
        if self.choice != "auto":
            self.set_region(self.choice)
        self.status.set(f"{REGIONS.get(self.region, 'マップ')}  ·  検索中")
        self.update_tracker_status("検索中", "wait")
        self.refresh_nearby()
        self.request_draw()

    def set_region(self, region, *, remember_zoom=True):
        if region in REGIONS and self.region != region:
            if remember_zoom:
                self.swap_region_zoom(self.region, region)
            self.preview_zoom = None
            self.region = region
            self.center = (SIZE/2, SIZE/2)
            self.trail.clear()
            self.cancel_marker()
            self.select_point(None)
            self.refresh_extras()

    # 夏露露村是建筑密集的小村子，同样缩放下显得太小；第一次进入时默认放大一些。
    REGION_ZOOM_FACTOR = {"xll": 2.0}

    def swap_region_zoom(self, old, new):
        """每张地图分别记住主窗口和悬浮窗的缩放；没调过的区域用按区域调整后的默认值。"""
        zooms = self.store.data["zooms"]
        kind = self.REGION_ZOOM_FACTOR.get

        def pick(table, current):
            if new in table:
                return table[new]
            # 第一次进入：优先沿用同类地图（野外对野外）最近一次的缩放，否则按比例从当前缩放推算
            same = [z for region, z in table.items() if kind(region, 1.0) == kind(new, 1.0)]
            if same:
                return same[-1]
            return min(5, max(.08, current * kind(new, 1.0) / kind(old, 1.0)))

        if old in REGIONS:
            zooms["main"].pop(old, None)
            zooms["main"][old] = self.zoom  # 重新插入，保证“最近一次”排在最后
        self.zoom = pick(zooms["main"], self.zoom)
        overlay = self.overlay.settings
        if old in REGIONS:
            zooms["overlay"].pop(old, None)
            zooms["overlay"][old] = overlay["zoom"]
        overlay["zoom"] = pick(zooms["overlay"], overlay["zoom"])
        self.schedule_save()
        self.overlay_changed()

    def recenter(self):
        self.follow = True
        if self.fix:
            self.center = self.fix.x, self.fix.y
        else:
            self.preview_zoom = None
            self.center = (SIZE/2, SIZE/2)
        self.update_follow()
        self.request_draw()

    def update_theme_button(self):
        self.theme_button.update_label("☀" if C.name == "dark" else "☾")
        self.theme_button.tip = "ライトテーマに切り替え" if C.name == "dark" else "ダークテーマに切り替え"

    def toggle_theme(self):
        """深色 / 浅色切换：调色板换掉后，把已有控件原地改色，不重建界面。"""
        mapping = set_palette("light" if C.name == "dark" else "dark")
        apply_theme(self.root)
        recolor(self.root, mapping)
        if getattr(self, "game_window_card", None) is not None:
            self.draw_game_window_choices()
        self.menu.configure(bg=C.FIELD, fg=C.TEXT, activebackground=C.SELECTED, activeforeground=C.TEXT)
        try:
            dark_title(ancestor(self.root.winfo_id(), 2), C.name == "dark")
        except Exception:  # noqa: BLE001 — 标题栏改色失败不影响使用
            logging.exception("タイトルバーの色変更に失敗しました")
        self.update_theme_button()
        self.store.data["theme"] = C.name
        self.schedule_save()
        self.scale_key = None
        self.map_cache = None
        if getattr(self, "announcement_card", None) is not None:
            self.color_announcement()  # 文字标签的颜色不在 recolor 的范围里
        self.marker_view = None  # 让比例尺等覆盖层按新主题重画
        self.request_draw()

    def toggle_follow(self):
        if self.follow:
            self.follow = False
            self.update_follow()
        else:
            self.recenter()

    def update_follow(self):
        self.follow_button.update_label("⌖ 追従中" if self.follow else "⌖ キャラクターに戻る", self.follow)

    def follow_key(self, event):
        if not isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Combobox)) and not event.state & 4:
            self.toggle_follow()

    def hide_key(self, event):
        if not isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Combobox)) and not event.state & 4:
            self.toggle_hide_done()

    def view_zoom(self):
        if self.preview_zoom is not None:
            return self.preview_zoom
        if self.fix is None:
            return max(1, min(self.canvas.winfo_width(), self.canvas.winfo_height()))/SIZE
        return self.zoom

    @staticmethod
    def clamped(x, y):
        return min(SIZE, max(0, x)), min(SIZE, max(0, y))

    def wheel(self, event):
        self.adjust_zoom(event.delta/120, (event.x, event.y))

    def adjust_zoom(self, steps, anchor=None):
        old = self.view_zoom()
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        minimum = min(.08, width/SIZE, height/SIZE)
        zoom = min(5, max(minimum, old * 1.16**steps))
        if self.fix is None:
            self.preview_zoom = zoom
        else:
            self.zoom = zoom
        self.follow = False
        self.update_follow()
        ax, ay = anchor if anchor is not None else (width/2, height/2)
        x, y = ax-width/2, ay-height/2
        scale = 1/old - 1/zoom
        self.center = self.clamped(self.center[0]+x*scale, self.center[1]+y*scale)
        self.hide_tooltip()
        self.request_draw()

    def press(self, event):
        if getattr(self, "quick_card_open", None):
            self.close_quick_card()
        self.canvas.focus_set()
        self.hide_tooltip()
        if self.draw_mode == "pen":
            if len(self.drawings()) >= MAX_STROKES:
                self.show_route_limit()
                return
            self.stroke = [list(self.map_coords(event))]
            self.straight_anchor = 0 if getattr(event, "state", 0) & 1 else None
            self.stroke_corners = set()
            return
        if self.draw_mode == "eraser":
            self.erase_at(event)
            return
        self.drag_origin = (event.x, event.y, *self.center, self.view_zoom())
        self.dragged = False

    def drag(self, event):
        if self.draw_mode == "pen" and self.stroke is not None:
            self.extend_stroke(event)
            return
        if self.draw_mode == "eraser":
            self.erase_at(event)
            return
        if self.drag_origin is None:
            return
        x, y, start_x, start_y, zoom = self.drag_origin
        if not self.dragged and math.hypot(event.x-x, event.y-y) < 4:
            return
        self.dragged = True
        self.follow = False
        self.update_follow()
        self.center = self.clamped(start_x-(event.x-x)/zoom, start_y-(event.y-y)/zoom)
        self.hide_tooltip()
        self.request_draw()

    def release(self, event):
        if self.draw_mode:
            if self.draw_mode == "pen" and self.stroke is not None:
                if self.straight_anchor is not None or getattr(event, "state", 0) & 1:
                    self.extend_stroke(event)
                self.finish_stroke()
            return
        if self.drag_origin is not None and not self.dragged:
            point = self.hit(event)
            if point:
                self.ensure_sidebar()
            self.select_point(point)
        self.drag_origin = None

    def hit(self, event):
        c = self.canvas
        items = c.find_overlapping(event.x, event.y, event.x, event.y)
        # 先看距离，再以图层顺序打破平局，避免上层图标拦住相邻点的点击。
        best, distance = None, math.inf
        for item in reversed(items):
            if item in self.pin_items:
                x, y = c.coords(item)[:2]
                d = (x - event.x)**2 + (y - event.y)**2
                if d < distance:
                    best, distance = self.pin_items[item], d
        return best

    def double(self, event):
        self.drag_origin = None
        if self.draw_mode:
            return
        point = self.hit(event)
        if point:
            self.select_point(point)
            self.toggle_selected()

    def right_click(self, event):
        self.close_quick_card()
        self.hide_tooltip()
        if self.draw_mode:  # 画线模式：右键拖动 = 平移地图
            self.pan_origin = (event.x, event.y, *self.center, self.view_zoom())
            return
        point = self.hit(event)
        if point:
            self.select_point(point)
            self.toggle_selected()
        else:
            width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
            zoom = self.view_zoom()
            self.context_coords = self.clamped(self.center[0]+(event.x-width/2)/zoom,
                                               self.center[1]+(event.y-height/2)/zoom)
            try:
                self.menu.tk_popup(event.x_root, event.y_root)
            finally:
                self.menu.grab_release()

    def hover(self, event):
        point = self.hit(event)
        if not point:
            self.hide_tooltip()
            return
        c = self.canvas
        state = "探索済み" if point.id in self.done else "未探索"
        origin = (self.fix.x, self.fix.y) if self.fix and self.fix.region == self.region else self.center
        meters = METERS_PER_PIXEL.get(self.region)
        distance = math.dist((point.x, point.y), origin)
        label = f"{distance * meters:.0f} m" if meters else f"{distance:.0f} px"
        c.itemconfigure(self.tooltip, text=f"{point.name}\n{ja(point.category)} · {state} · {label}",
                        width=max(1, c.winfo_width()-px(20)), state="normal")
        c.coords(self.tooltip, event.x+px(14), event.y-px(48))
        bounds = c.bbox(self.tooltip)
        c.move(self.tooltip, max(px(8)-bounds[0], min(0, c.winfo_width()-bounds[2]-px(8))),
               max(px(5)-bounds[1], min(0, c.winfo_height()-bounds[3]-px(5))))
        x1, y1, x2, y2 = c.bbox(self.tooltip)
        c.coords(self.tooltip_box, *rounded_coords(x1-px(7), y1-px(4), x2+px(7), y2+px(4), px(widgets.RADIUS_MD)))
        c.itemconfigure(self.tooltip_box, state="normal")
        c.tag_raise(self.tooltip_box)
        c.tag_raise(self.tooltip)

    def hide_tooltip(self):
        self.canvas.itemconfigure(self.tooltip, state="hidden")
        self.canvas.itemconfigure(self.tooltip_box, state="hidden")

    def floating_card(self):
        return tk.Frame(self.canvas, bg=C.CARD_ELEVATED, highlightbackground=C.BORDER,
                        highlightthickness=1, padx=px(widgets.SPACE_LG), pady=px(widgets.SPACE_LG))

    def fit_floating_copy(self, card, label):
        width = max(1, min(round(px(380)), self.canvas.winfo_width() - round(px(16))))
        card.place_configure(width=width)
        label.configure(wraplength=max(1, width - round(px(28))))

    def floating_header(self, card, title, close):
        header = tk.Frame(card, bg=C.CARD_ELEVATED)
        header.pack(fill="x")
        Pill(header, close, "✕", compact=True, background=C.CARD_ELEVATED).pack(side="right")
        label = tk.Label(header, text=title, bg=C.CARD_ELEVATED, fg=C.TEXT, anchor="w",
                         font=("Yu Gothic UI", 12, "bold"))
        label.pack(side="left", fill="x", expand=True)
        return label

    def close_floating_card(self, _=None):
        cards = (
            (self.update_card.card, self.update_card.close),
            (self.game_window_card, self.close_game_window_card),
            (self.minimap_picker, self.close_minimap_picker),
            (getattr(self, "tour_card", None), self.skip_tour),
            (self.catch_viewer, self.close_catch_viewer),
            (self.route_share_card, self.close_route_share_card),
            (getattr(self, "completed_share_card", None), self.close_completed_share_card),
            (self.quick_cards.get(self.quick_card_open) if getattr(self, "quick_card_open", None) else None,
             self.close_quick_card),
            (self.migration_card, self.close_migration_card),
            (self.assets_card, self.assets_card.place_forget),
            (getattr(self, "loading_card", None), lambda: self.show_loading(None)),
            (getattr(self, "draw_palette", None), lambda: self.set_draw_mode(None)),
        )
        for card, close in cards:
            if card is not None and card.winfo_manager():
                close()
                return "break"

    def build_assets_card(self):
        card = self.assets_card = self.floating_card()
        self.assets_title = self.floating_header(card, "", card.place_forget)
        self.assets_copy = tk.Label(card, bg=C.CARD_ELEVATED, fg=C.MUTED, justify="left", anchor="w",
                                    font=("Yu Gothic UI", 9))
        self.assets_copy.pack(fill="x", pady=(4, 8))
        self.assets_bar = ttk.Progressbar(card, mode="determinate")
        self.assets_note = tk.Label(card, bg=C.CARD_ELEVATED, fg=C.TEXT, anchor="w",
                                    font=("Yu Gothic UI", 9))
        self.assets_actions = tk.Frame(card, bg=C.CARD_ELEVATED)
        self.assets_actions.pack(fill="x")
        self.assets_download = Pill(self.assets_actions, self.start_assets, "素材をダウンロード", kind="primary")
        self.assets_download.pack(side="left")
        self.assets_readme = Pill(self.assets_actions, lambda: webbrowser.open(ASSETS_README),
                                  "説明を開く")
        self.assets_readme.pack(side="left", padx=5)
        self.assets_cancel = Pill(self.assets_actions, self.cancel_assets, "キャンセル")
        self.assets_later = Pill(self.assets_actions, card.place_forget, "後で")
        card.bind("<Configure>", lambda event: self.assets_copy.configure(
            wraplength=max(1, event.width - 30)))

    def resize_canvas(self, _):
        if getattr(self, "tour_card", None) is not None:
            self.root.after_idle(self.place_tour)
        if getattr(self, "announcement_card", None) is not None:
            self.place_announcement()
        if getattr(self, "quick_card_open", None):
            self.place_quick_card(self.quick_cards[self.quick_card_open])
        self.update_card.place()
        if self.route_share_card is not None:
            self.place_route_share_card()
        if getattr(self, "completed_share_card", None):
            self.fit_floating_copy(self.completed_share_card, self.completed_share_title)
        if self.migration_card is not None:
            self.place_migration_card()
        if getattr(self, "loading_card", None) and self.loading_card.winfo_manager():
            self.fit_floating_copy(self.loading_card, self.loading_text)
        if self.assets_card.winfo_manager():
            self.place_assets_card()
        if self.lan_card.winfo_manager():
            self.place_lan_card()
        if getattr(self, "overlay_card", None) is not None and self.overlay_card.winfo_manager():
            self.place_overlay_card()
        if self.game_window_card is not None:
            self.place_game_window_card()
        self.request_draw()

    def build_lan_card(self):
        card = self.lan_card = tk.Frame(self.canvas, bg=C.PANEL, highlightbackground=C.BORDER,
                                        highlightthickness=1, padx=14, pady=10)
        self.lan_title = tk.Label(card, bg=C.PANEL, fg=C.TEXT, font=("Yu Gothic UI", 13, "bold"))
        self.lan_title.pack(anchor="w")
        self.lan_links = tk.Frame(card, bg=C.PANEL)
        self.lan_links.pack(fill="x", pady=6)
        note = tk.Label(card, text="同じ LAN 内で使用してください（Wi-Fi・有線に対応）。ファイアウォールの確認が出たら「プライベート ネットワーク」を選んでください。",
                        bg=C.PANEL, fg=C.MUTED, justify="left")
        note.pack(anchor="w", pady=(0, 8))
        card.bind("<Configure>", lambda event: note.configure(wraplength=max(1, event.width - 30)))
        Pill(card, self.close_lan_card, "閉じる", background=C.PANEL).pack(anchor="w")

    def place_lan_card(self):
        width = self.canvas.winfo_width()
        self.lan_card.place(relx=.5, rely=.5, anchor="center", width=min(460, max(1, width-16)))
        self.lan_card.lift()

    def close_lan_card(self):
        self.lan_card.place_forget()

    def build_overlay_card(self):
        card = self.overlay_card = tk.Frame(self.canvas, bg=C.PANEL, highlightbackground=C.BORDER,
                                            highlightthickness=1, padx=14, pady=10)
        scroll = tk.Canvas(card, bg=C.PANEL, highlightthickness=0,
                                                         takefocus=False)
        bar = ttk.Scrollbar(card, orient="vertical", command=scroll.yview)
        body = tk.Frame(scroll, bg=C.PANEL)
        body_window = scroll.create_window(0, 0, anchor="nw", window=body)
        scroll.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        close = Pill(card, self.close_overlay_card, "閉じる", background=C.PANEL)
        close.pack(side="bottom", anchor="w", pady=(6, 0))
        scroll.pack(side="left", fill="both", expand=True)
        rows = []

        def layout(event):
            scroll.itemconfigure(body_window, width=event.width)
            for widget in wrapped_labels:
                widget.configure(wraplength=max(1, event.width))
            for frame in rows:
                children = frame.winfo_children()
                for child in children:
                    child.pack_forget()
                    child.grid_forget()
                fits = sum(child.winfo_reqwidth() + 4 for child in children) <= event.width
                for index, child in enumerate(children):
                    row, column = (0, index) if fits else (index, 0)
                    child.grid(row=row, column=column, sticky="w", padx=(0, 4))

        scroll.bind("<Configure>", layout)
        body.bind("<Configure>", lambda _: scroll.configure(scrollregion=scroll.bbox(body_window)))
        cfg = self.overlay.settings
        self.overlay_enabled = tk.BooleanVar(value=cfg["enabled"])
        self.overlay_excluded = tk.BooleanVar(value=cfg["exclude_capture"])
        self.done_key_notice = getattr(self, "done_key_notice", None) or tk.StringVar()
        self.hotkey_capture = self.hotkey_capture_button = None
        self.overlay_opacity = tk.StringVar()
        self.overlay_zoom_text = tk.StringVar()
        self.overlay_key_notice = getattr(self, "overlay_key_notice", None) or tk.StringVar()
        self.overlay_notice = tk.StringVar()
        self.overlay_banner = ttk.Label(self.root, textvariable=self.overlay_notice, style="Status.TLabel",
                                        wraplength=310, justify="left")

        def label(parent, text=None, variable=None, muted=False, bold=False):
            return tk.Label(parent, text=text, textvariable=variable, bg=C.PANEL,
                            fg=C.MUTED if muted else C.TEXT, anchor="w", justify="left",
                            font=("Yu Gothic UI", 13 if bold else 9, "bold" if bold else "normal"))

        def row():
            frame = tk.Frame(body, bg=C.PANEL)
            frame.pack(fill="x", pady=3)
            rows.append(frame)
            return frame

        label(body, "オーバーレイミニマップ", bold=True).pack(anchor="w")
        intro = label(body, "このカードを開いている間はプレビューし続けます。閉じるとゲームが前面にあるときだけ表示します。",
                      muted=True)
        intro.pack(anchor="w", pady=(2, 6))
        line = row()
        self.overlay_toggle = Pill(line, lambda: self.set_overlay_enabled(not self.overlay.settings["enabled"]),
                                   "オーバーレイを表示", background=C.PANEL)
        self.overlay_toggle.pack(side="left")
        self.overlay_edit = Pill(line, self.toggle_overlay_edit, "位置を調整", kind="primary", background=C.PANEL)
        self.overlay_edit.pack(side="left", padx=6)
        Pill(line, self.reset_overlay, "既定の位置に戻す", background=C.PANEL).pack(side="left")
        tip = label(body, "ドラッグで移動、右下をドラッグで拡大縮小、ホイールで透明度を調整。終わったら「固定」を押してください。", muted=True)
        tip.pack(anchor="w", pady=(0, 4))

        line = row()
        label(line, variable=self.overlay_zoom_text).pack(side="left")
        for text, multiplier in (("−", 1/1.25), ("+", 1.25)):
            Pill(line, lambda n=multiplier: self.zoom_overlay(n), text, compact=True,
                 background=C.PANEL).pack(side="left", padx=(6, 0))
        line = row()
        label(line, variable=self.overlay_opacity).pack(side="left")
        for text, delta in (("−", -.05), ("+", .05)):
            Pill(line, lambda n=delta: self.change_overlay_opacity(n), text, compact=True,
                 background=C.PANEL).pack(side="left", padx=(6, 0))
        line = row()
        self.overlay_exclude_button = Pill(line, self.toggle_overlay_exclusion, "キャプチャから隠す",
                                           background=C.PANEL)
        self.overlay_exclude_button.pack(side="left")
        exclusion_tip = label(body, "オンにすると、対応する録画・配信でオーバーレイを隠せます（効果はキャプチャ方式によります）。", muted=True)
        exclusion_tip.pack(anchor="w")
        wrapped_labels = [intro, tip, exclusion_tip]
        self.overlay_sweep_button = Pill(row(), self.toggle_sweep_visibility, "巡回済みエリアを表示",
                                         background=C.PANEL)
        self.overlay_sweep_button.pack(side="left")
        self.overlay_sweep_button.update_label("巡回済みエリアを表示", self.sweep.visible)
        self.hotkey_footer_button = Pill(row(), self.toggle_hotkey_footer, background=C.PANEL)
        self.hotkey_footer_button.pack(side="left")
        for title, key, notice in (
            ("表示切替のショートカットキー", "hotkey", self.overlay_key_notice),
            ("完了にするショートカットキー", "done_hotkey", self.done_key_notice),
        ):
            line = row()
            label(line, title).pack(side="left")
            self.add_hotkey_button(line, key, background=C.PANEL).pack(side="left", padx=6)
            label(body, variable=notice, muted=True).pack(anchor="w")
        self.sync_overlay_controls()

    def toggle_quick_card(self, kind):
        """顶栏「💾 存档」「⌨ 快捷键」：地图右上角的小卡片，再点一次收起。"""
        cards = self.__dict__.setdefault("quick_cards", {})
        current = getattr(self, "quick_card_open", None)
        if current is not None:
            self.close_quick_card()
            if current == kind:
                return
        if self.overlay.preview:
            self.close_overlay_card()
        if kind not in cards:
            cards[kind] = self.build_quick_card(kind)
        self.place_quick_card(cards[kind])
        cards[kind].lift()
        self.quick_card_open = kind

    def place_quick_card(self, card):
        width = max(1, min(round(px(360)), self.canvas.winfo_width() - round(px(16))))
        card.place(relx=1, x=-px(8), y=px(8), anchor="ne", width=width)
        for label, reserve in card.wrap_labels:
            label.configure(wraplength=max(1, width - round(px(28)) - reserve))

    def close_quick_card(self):
        current = getattr(self, "quick_card_open", None)
        if current is not None:
            self.cancel_hotkey_capture()
            self.quick_cards[current].place_forget()
            self.quick_card_open = None

    def build_quick_card(self, kind):
        card = self.floating_card()

        card.wrap_labels = []

        def text(parent, value=None, variable=None, muted=False, reserve=0):
            label = tk.Label(parent, text=value, textvariable=variable, bg=C.CARD_ELEVATED,
                             fg=C.MUTED if muted else C.TEXT, justify="left",
                             font=("Yu Gothic UI", 9 if muted else 10))
            card.wrap_labels.append((label, reserve))
            return label

        def done(action):
            def run():
                self.toggle_quick_card(kind)
                action()
            return run

        if kind == "save":
            self.floating_header(card, "セーブデータ", self.close_quick_card)
            text(card, "インポートは記録を追加するだけで、既存の進捗は削除しません", muted=True).pack(anchor="w", pady=(2, 8))
            for label, action in (("⇩ 進捗をエクスポート", self.export_progress),
                                  ("⇧ 進捗ファイルをインポート", self.import_progress),
                                  ("旧バージョンからインポート", lambda: self.search_migration(manual=True))):
                Pill(card, done(action), label, background=C.CARD_ELEVATED).pack(fill="x", pady=2)
        else:
            self.floating_header(card, "ショートカットキー", self.close_quick_card)
            text(card, "ボタンを押してから新しい組み合わせを押してください（Ctrl または Alt を含むこと）。Esc でキャンセル", muted=True).pack(
                anchor="w", pady=(2, 8))
            for title, key, notice in (("オーバーレイの表示切替", "hotkey", self.overlay_key_notice),
                                       ("完了にする（20 m 以内の最寄りのポイント）", "done_hotkey", self.done_key_notice)):
                line = tk.Frame(card, bg=C.CARD_ELEVATED)
                line.pack(fill="x", pady=2)
                button = self.add_hotkey_button(line, key, background=C.CARD_ELEVATED)
                button.pack(side="right")
                text(line, title, reserve=button.winfo_reqwidth()).pack(side="left")
                self.show_when_filled(text(card, variable=notice, muted=True), notice, line)
            text(card, "メインウィンドウでポイントを選択してスペースキーを押しても完了にできます", muted=True).pack(anchor="w", pady=(6, 0))
            self.add_auto_done_button(card, C.CARD_ELEVATED).pack(anchor="w", pady=(6, 0))
            tk.Frame(card, height=1, bg=C.BORDER).pack(fill="x", pady=(px(10), px(6)))
            text(card, "ミニマップの位置").pack(anchor="w")
            text(card, "ミニマップが自動で見つからない・誤認識する場合は、ゲームのスクリーンショット上で範囲を手動指定できます（ウィンドウサイズごとに保存。クラウドゲームや手動で選んだウィンドウでも使えます）",
                 muted=True).pack(anchor="w")
            line = tk.Frame(card, bg=C.CARD_ELEVATED)
            line.pack(fill="x", pady=(4, 0))
            Pill(line, done(self.start_manual_minimap), "ミニマップを手動で選択", compact=True,
                 background=C.CARD_ELEVATED).pack(side="left")
            Pill(line, done(self.reset_minimap_calibration), "自動認識に戻す", compact=True,
                 background=C.CARD_ELEVATED).pack(side="left", padx=px(4))
        return card

    @staticmethod
    def show_when_filled(label, variable, after):
        """没有提示文字时不占一行空白。"""
        def update(*_):
            if variable.get():
                label.pack(anchor="w", after=after)
            else:
                label.pack_forget()

        trace = variable.trace_add("write", update)
        label.bind("<Destroy>", lambda _: variable.trace_remove("write", trace))
        update()

    def open_overlay_card(self):
        """只打开设置卡片（不再顺手切换开关）；卡片开着时悬浮窗作为预览一直显示。"""
        self.close_quick_card()
        if not self.overlay.settings["enabled"]:
            self.set_overlay_enabled(True)
        self.overlay.preview = True
        self.place_overlay_card()
        self.overlay_changed()

    def place_overlay_card(self):
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        self.overlay_card.place(relx=.5, rely=.5, anchor="center",
                                width=min(470, max(1, width - 16)),
                                height=min(460, max(1, height - 16)))
        self.overlay_card.lift()

    def close_overlay_card(self):
        self.cancel_hotkey_capture()
        self.overlay.preview = False
        self.overlay_card.place_forget()
        self.overlay_changed()

    def sync_overlay_controls(self):
        cfg = self.overlay.settings
        enabled = cfg["enabled"]
        self.overlay_enabled.set(enabled)
        self.overlay_button.update_label("🗗 オーバーレイ", enabled)
        self.overlay_toggle.update_label("● 表示中" if enabled else "○ 非表示", enabled)
        self.overlay_edit.update_label("固定" if self.overlay.editing else "位置を調整")
        self.overlay_exclude_button.update_label(("● " if cfg["exclude_capture"] else "○ ") + "キャプチャから隠す",
                                                 cfg["exclude_capture"])
        footer = cfg["hotkey_footer"]
        self.hotkey_footer_button.update_label(("● " if footer else "○ ") + "オーバーレイにショートカットキーのヒントを表示", footer)
        self.overlay_opacity.set(f"透明度 {cfg['opacity']:.0%}")
        self.overlay_zoom_text.set(f"拡大率 {cfg['zoom']:.2f}")

    def overlay_changed(self):
        self.schedule_save()
        cfg = self.overlay.settings
        state = (cfg["enabled"], self.overlay.editing, cfg["opacity"], cfg["zoom"],
                 cfg["exclude_capture"], cfg["hotkey_footer"])
        if state != getattr(self, "overlay_controls_state", None):
            self.overlay_controls_state = state
            self.sync_overlay_controls()

    def set_overlay_enabled(self, enabled):
        self.overlay.settings["enabled"] = enabled
        if not enabled and self.overlay.editing:
            self.overlay.set_editing(False, perf_counter())
        self.overlay_changed()

    def toggle_overlay_edit(self):
        if not self.overlay.editing:
            self.set_overlay_enabled(True)
        self.overlay.set_editing(not self.overlay.editing, perf_counter())

    def zoom_overlay(self, multiplier):
        cfg = self.overlay.settings
        cfg["zoom"] = min(5, max(.08, cfg["zoom"]*multiplier))
        self.overlay_changed()

    def change_overlay_opacity(self, delta):
        cfg = self.overlay.settings
        cfg["opacity"] = round(min(1, max(.3, cfg["opacity"]+delta)), 2)
        if self.overlay.editing:
            self.overlay.last_input = perf_counter()
        self.overlay_changed()

    def toggle_overlay_exclusion(self):
        cfg = self.overlay.settings
        cfg["exclude_capture"] = not cfg["exclude_capture"]
        self.overlay_excluded.set(cfg["exclude_capture"])
        self.overlay_changed()

    def reset_overlay(self):
        defaults = overlay_defaults()
        self.overlay.settings.update({key: defaults[key] for key in ("x", "y", "w", "h")})
        self.overlay.drag = None
        self.overlay_changed()

    def toggle_hotkey_footer(self):
        cfg = self.overlay.settings
        cfg["hotkey_footer"] = not cfg["hotkey_footer"]
        self.overlay_changed()

    def hotkey_control(self, key):
        """快捷键按钮可出现在多处（悬浮窗卡片、标记页），共用一条提示。"""
        controls = self.__dict__.setdefault("hotkey_controls", {})
        if key not in controls:
            notice, binding = ((self.overlay_key_notice, self.hotkey) if key == "hotkey"
                               else (self.done_key_notice, self.done_hotkey))
            controls[key] = [], notice, binding
        return controls[key]

    def add_hotkey_button(self, parent, key, background=None):
        tag = "HotkeyCapture"
        if not getattr(self, "hotkey_tag_bound", False):
            self.root.bind_class(tag, "<KeyPress>", self.capture_hotkey_event)
            self.hotkey_tag_bound = True
        kwargs = {"background": background} if background else {}
        button = Pill(parent, lambda: self.begin_hotkey_capture(key, button),
                      self.overlay.settings[key], compact=True, **kwargs)
        button.bindtags((tag, *button.bindtags()))
        button.bind("<FocusOut>", lambda _: self.cancel_hotkey_capture(key)
                    if self.hotkey_capture_button is button else None, add="+")
        self.hotkey_control(key)[0].append(button)
        return button

    def begin_hotkey_capture(self, key, button=None):
        self.cancel_hotkey_capture()
        self.hotkey_capture = key
        buttons, notice, _ = self.hotkey_control(key)
        notice.set("新しいショートカットキーを押してください…")
        self.hotkey_capture_button = button or buttons[0]
        self.hotkey_capture_button.focus_set()

    def cancel_hotkey_capture(self, key=None):
        active = self.hotkey_capture
        if active and (key is None or active == key):
            self.hotkey_capture = None
            self.hotkey_capture_button = None
            self.hotkey_control(active)[1].set("")

    def capture_hotkey_event(self, event):
        if self.hotkey_capture is None:
            return
        if event.keysym == "Escape":
            self.cancel_hotkey_capture()
        elif event.keysym not in ("Control_L", "Control_R", "Alt_L", "Alt_R", "Shift_L", "Shift_R"):
            self.apply_hotkey_combo(self.hotkey_capture, event_hotkey(event.keycode, event.state))
        return "break"

    def apply_hotkey_combo(self, key, combo):
        cfg = self.overlay.settings
        buttons, notice, binding = self.hotkey_control(key)
        if combo is None:
            notice.set("Ctrl または Alt と、英字・数字・F1–F12 を組み合わせてください")
            return
        self.hotkey_capture = None
        self.hotkey_capture_button = None
        other = "done_hotkey" if key == "hotkey" else "hotkey"
        if combo == cfg[other] or not binding.start(combo):
            notice.set("ショートカットキーが他で使用されています")
            return
        cfg[key] = combo
        for button in buttons:
            button.update_label(combo)
        notice.set("")
        self.overlay_changed()

    def toggle_topmost(self):
        enabled = not self.store.data["main_topmost"]
        self.root.wm_attributes("-topmost", enabled)
        self.store.data["main_topmost"] = enabled
        self.topmost_button.update_label("📌", enabled)
        self.schedule_save()

    def apply_main_opacity(self):
        value = clamp_main_opacity(self.store.data["main_opacity"])
        self.root.attributes("-alpha", value / MAIN_OPACITY_MAX)
        self.main_opacity.update_label(f"◐ {value}%", value < MAIN_OPACITY_MAX)

    def step_main_opacity(self, direction, wrap=False):
        value = clamp_main_opacity(self.store.data["main_opacity"]) + direction * MAIN_OPACITY_STEP
        if wrap and value < MAIN_OPACITY_MIN:
            value = MAIN_OPACITY_MAX
        self.store.data["main_opacity"] = clamp_main_opacity(value)
        self.apply_main_opacity()
        self.schedule_save()

    def update_tracker_status(self, state, level):
        if state != self.chip.text:
            self.overlay.tracker_status = short_tracker_status(state)
        self.chip.update_state(state, level)
        if isinstance(self.chip, StatusChip):
            self.chip.set_command(self.choose_game_window if state == "ゲームが見つかりません" else None)
            if state == "ゲームが見つかりません":
                self.chip.tip = "ゲームが見つかりません。クリックしてウィンドウを手動で選択"
            else:
                self.chip.tip = "緑：測定済み · 黄：測定中 · 灰：未測定"

    def add_auto_done_button(self, parent, background=None):
        button = Pill(parent, self.toggle_auto_done, compact=True, background=background)
        self.auto_done_buttons.append(button)
        button.update_label(AUTO_DONE_LABEL, self.store.data["auto_done"])
        return button

    def toggle_auto_done(self):
        self.store.data["auto_done"] = not self.store.data["auto_done"]
        if self.store.data["auto_done"]:
            self.resume_optional("探索済み自動化")
        self.sync_auto_done()
        self.schedule_save()

    def sync_auto_done(self):
        active = self.store.data["auto_done"]
        for button in self.auto_done_buttons:
            button.update_label(AUTO_DONE_LABEL, active)
        self.publish_auto_done_options()

    def toggle_minimap_done(self):
        active = not self.store.data["minimap_done"]
        self.store.data["minimap_done"] = active
        if active:
            self.resume_optional("ミニマップのチェック")
            self.tracking_notice("ミニマップのチェックの同期をオンにしました。ウミィとチャレンジの右下のチェックを認識します")
        self.sync_minimap_done()
        self.schedule_save()

    def sync_minimap_done(self):
        active = self.store.data["minimap_done"]
        self.minimap_done_button.update_label(MINIMAP_DONE_LABEL, active)
        # 整体替换只读点位快照。切换开关、筛选或重载后，旧快照的排队事件失效。
        self.worker.minimap_targets = {
            region: tuple(p for p in index.points if p.category in minimap_done.KINDS)
            for region, index in self.source_pois.items()
        } if active else {}

    def toggle_special_kibo(self, key):
        self.store.data[key] = not self.store.data[key]
        refresh = getattr(self.worker, "special_kibo_refresh", None)
        if key == "special_kibo" and refresh is not None:
            refresh.set()
        self.sync_special_kibo()
        self.schedule_save()

    def sync_special_kibo(self):
        self.worker.special_kibo_enabled = self.store.data["special_kibo"]
        for key, label in SPECIAL_KIBO_OPTIONS:
            button = self.special_kibo_buttons.get(key)
            if button is not None:
                button.update_label(label, self.store.data[key])

    def show_special_kibo(self, sampled):
        deadline = sampled + SPECIAL_KIBO_NOTICE_SECONDS
        if not self.store.data["special_kibo"] or perf_counter() >= deadline:
            return
        self.special_kibo_until = deadline
        self.tracking_notice(SPECIAL_KIBO_MESSAGE)
        self.overlay.show_toast(SPECIAL_KIBO_MESSAGE, deadline)
        if self.store.data["special_kibo_sound"]:
            self.play_alert_sound()

    # —— 自定义提示音 ——
    def alert_sound_dir(self):
        return Path(self.store.path).parent / "sounds"

    def alert_sound_path(self):
        name = self.store.data.get("alert_sound")
        return self.alert_sound_dir() / name if name else None

    def refresh_alert_sound_tip(self):
        button = getattr(self, "alert_sound_button", None)
        if button is not None:
            button.tip = ("特殊キボの通知音：カスタム WAV" if self.alert_sound_path()
                          else "特殊キボの通知音：システム既定（自分の WAV に変更できます）")

    def play_alert_sound(self):
        try:
            import winsound
        except ImportError:
            return
        path = self.alert_sound_path()
        if path is not None and path.is_file():
            try:
                winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                return
            except RuntimeError:
                logging.warning("カスタム通知音を再生できないため、既定の通知音を使用します", exc_info=True)
        try:
            winsound.MessageBeep(winsound.MB_OK)
        except RuntimeError:
            logging.debug("特殊キボの通知音を再生できません", exc_info=True)

    def choose_alert_sound(self):
        path = filedialog.askopenfilename(parent=self.root, title="通知音を選択（WAV）",
                                          filetypes=[("WAV オーディオ", "*.wav")])
        if not path:
            return
        try:
            with open(path, "rb") as file:
                content = file.read(ALERT_SOUND_LIMIT + 1)
        except OSError:
            self.status.set("この音声ファイルを読み込めません")
            return
        if len(content) > ALERT_SOUND_LIMIT:
            self.status.set("通知音ファイルが大きすぎます。5 MB 以内の WAV を選んでください")
            return
        if len(content) < 44 or content[:4] != b"RIFF" or content[8:12] != b"WAVE":
            self.status.set("通知音は WAV 形式のみ対応しています")
            return
        import uuid
        folder = self.alert_sound_dir()
        name = f"custom-{uuid.uuid4().hex[:8]}.wav"
        previous = self.alert_sound_path()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(content)
            self.store.data["alert_sound"] = name
            self.store.save()
        except OSError as error:
            self.store.data["alert_sound"] = previous.name if previous else ""
            (folder / name).unlink(missing_ok=True)
            self.status.set(f"通知音の保存に失敗：{error}")
            return
        if previous is not None:
            previous.unlink(missing_ok=True)
        self.refresh_alert_sound_tip()
        self.status.set("カスタム通知音に変更しました")
        self.play_alert_sound()

    def reset_alert_sound(self):
        previous = self.alert_sound_path()
        if previous is None:
            self.status.set("すでにシステム既定の通知音です")
            return
        self.store.data["alert_sound"] = ""
        try:
            self.store.save()
        except OSError as error:
            self.store.data["alert_sound"] = previous.name
            self.status.set(f"保存に失敗：{error}")
            return
        previous.unlink(missing_ok=True)
        self.refresh_alert_sound_tip()
        self.status.set("システム既定の通知音に戻しました")

    def publish_auto_done_options(self):
        overlay = self.overlay
        occludes = overlay.shown and (not overlay.settings["exclude_capture"] or overlay.affinity_error)
        self.worker.auto_done_options = self.store.data["auto_done"], overlay.rect if occludes else None

    def poll_overlay(self, now):
        while True:
            try:
                self.hotkey.events.get_nowait()
            except Empty:
                break
            if self.hotkey_capture:
                self.apply_hotkey_combo(self.hotkey_capture, self.overlay.settings["hotkey"])
            elif self.overlay.editing:
                self.overlay.set_editing(False, now)
            else:
                self.set_overlay_enabled(not self.overlay.settings["enabled"])
        while True:
            try:
                self.done_hotkey.events.get_nowait()
            except Empty:
                break
            if self.hotkey_capture:
                self.apply_hotkey_combo(self.hotkey_capture, self.overlay.settings["done_hotkey"])
            else:
                self.mark_nearby_done(now)
        self.overlay.update(now, self.overlay_snapshot, self.fix, self.heading, self.maps,
                            self.visible_pins, self.overlay_revision)
        self.publish_auto_done_options()
        if self.startup_hotkey_pending:
            self.startup_hotkey_pending = False
            if not self.overlay.shown:
                self.startup_hotkey_hint.set(hotkey_hint(self.overlay.settings))
                self.hotkey_hint_timer = self.root.after(5000, lambda: self.startup_hotkey_hint.set(""))
        notices = []
        if self.overlay.overlap:
            notices.append(WARNING)
        if self.overlay.affinity_error and self.overlay.settings["exclude_capture"]:
            notices.append("「キャプチャから隠す」をオンにできません")
        if self.overlay.failed:
            notices.append("オーバーレイを作成できません")
        if "ショートカットキーが他で使用されています" in (self.overlay_key_notice.get(), self.done_key_notice.get()):
            notices.append("ショートカットキーが他で使用されています")
        notice = " · ".join(notices)
        if notice != self.overlay_notice.get():
            self.overlay_notice.set(notice)
            if notice:
                self.overlay_banner.pack(side="bottom", fill="x", before=self.body)
            else:
                self.overlay_banner.pack_forget()

    def lan_settings(self):
        value = self.store.data.get("lan")
        return value if isinstance(value, dict) else {}

    def toggle_lan(self):
        if self.lan_start is not None:
            return
        if self.lan or self.lan_retry_at is not None:
            self.stop_lan()
        else:
            self.start_lan(show_card=True)

    def stop_lan(self):
        if self.lan:
            self.lan.stop(wait=False)
            self.drain_lan_actions(128)
            self.lan_stopping, self.lan = self.lan, None
        self.lan_retry_at = None
        self.lan_retry_delay = .5
        self.lan_status.set("")
        self.close_lan_card()
        self.lan_link_button.pack_forget()
        self.lan_button.update_label("📱")
        self.store.data["lan"]["enabled"] = False
        self.schedule_save()

    def start_lan(self, show_card):
        port = self.lan_settings().get("port", 8765)
        if type(port) is not int or not 1 <= port <= 65535:
            port = 8765
        future = self.lan_start = Future()
        stopping, self.lan_stopping = self.lan_stopping, None
        self.lan_show_card = show_card
        if self.lan_retry_at is None:
            self.lan_button.update_label("起動中")

        def start():
            server = None
            try:
                if stopping:
                    stopping.stop()
                server = self.lan_factory(lambda: self.maps)
                server.start(port)
                urls = server.urls()
            except Exception as error:
                if server:
                    server.stop(wait=False)
                future.set_exception(error)
            else:
                future.set_result((server, urls))

        Thread(target=start, name="スマホ同期を開始", daemon=True).start()

    def copy_lan_url(self, url):
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        self.lan_title.configure(text="スマホ同期中 · リンクをコピーしました")

    def open_lan_card(self):
        if self.lan:
            self.show_lan_links(self.lan_urls)
            self.lan_discover_at = 0
        else:
            self.show_lan_links((), self.lan_status.get())

    def poll_lan_discovery(self, now):
        if self.lan_discovery is not None:
            server, future = self.lan_discovery
            if not future.done():
                return
            self.lan_discovery = None
            if server is self.lan and self.lan_card.winfo_manager():
                try:
                    urls = future.result()
                except OSError:
                    logging.exception("スマホ同期アドレスの更新に失敗しました")
                else:
                    if urls != self.lan_urls:
                        self.lan_urls = urls
                        self.show_lan_links(urls)
        if not self.lan_card.winfo_manager() or now < self.lan_discover_at:
            return
        server, future = self.lan, Future()
        self.lan_discovery = server, future
        self.lan_discover_at = now + 30

        def discover():
            try:
                future.set_result(server.urls())
            except OSError as error:
                future.set_exception(error)

        Thread(target=discover, name="スマホ同期アドレスを更新", daemon=True).start()

    def show_lan_links(self, urls, title="スマホ同期中"):
        self.lan_title.configure(text=title)
        for child in self.lan_links.winfo_children():
            child.destroy()
        if urls:
            selected = getattr(self, "lan_selected_url", None)
            picker = ttk.Combobox(self.lan_links, values=urls, state="readonly", width=1)
            picker.current(urls.index(selected) if selected in urls else 0)
            picker.pack(fill="x", pady=2)
            picker.bind("<<ComboboxSelected>>", lambda _: self.select_lan_url(picker.get()))
            Pill(self.lan_links, lambda: self.copy_lan_url(picker.get()), "リンクをコピー",
                 background=C.PANEL).pack(anchor="w", pady=2)
            self.lan_qr = tk.Frame(self.lan_links, bg=C.PANEL)
            self.lan_qr.pack(fill="x")
            self.select_lan_url(picker.get())
        elif self.lan:
            tk.Label(self.lan_links, text="LAN のアドレスが見つかりません", bg=C.PANEL, fg=C.MUTED).pack(anchor="w")
        self.place_lan_card()

    def select_lan_url(self, url):
        self.lan_selected_url = url
        for child in self.lan_qr.winfo_children():
            child.destroy()
        self.draw_qr(url)

    def draw_qr(self, url):
        from .qr import cached_matrix
        try:
            matrix = cached_matrix(url)
        except ValueError:
            return
        cell, quiet = 4, 4
        size = (len(matrix) + quiet * 2) * cell
        canvas = tk.Canvas(self.lan_qr, width=size, height=size, bg="white", highlightthickness=0)
        canvas.pack(side="left")
        for r, line in enumerate(matrix):
            for c, dark in enumerate(line):
                if dark:
                    x, y = (c + quiet) * cell, (r + quiet) * cell
                    canvas.create_rectangle(x, y, x + cell, y + cell, fill="#000000", width=0)
        tk.Label(self.lan_qr, text="スマホのカメラで\n読み取って開く", bg=C.PANEL, fg=C.MUTED,
                 justify="left").pack(side="left", padx=12)

    @staticmethod
    def lan_sweep_revision(sweep, region):
        # Grid changes may precede the batched sweep version bump.
        return f"{sweep.version}:{sweep.grid(region).version}"

    def apply_lan_sweep_action(self, item):
        region, action, *details = item
        if action in ("clear", "undo_clear"):
            day, revision, result = details
            if not result.set_running_or_notify_cancel():
                return
            status = 503
            try:
                if self.sweep.ensure_fresh_day():
                    self.sweep_changed()
                    self.refresh_sweep_ui()
                if (day, revision) != (self.sweep.day, self.lan_sweep_revision(self.sweep, region)):
                    status = 409
                    return
                change = self.sweep.clear if action == "clear" else self.sweep.undo_clear
                if change(region):
                    self.sweep_changed()
                    self.refresh_sweep_ui()
                status = 200
            finally:
                result.set_result(status)
            return
        current, change = {
            "toggle": (lambda: self.sweep.enabled, self.toggle_sweep),
            "visibility": (lambda: self.sweep.visible, self.toggle_sweep_visibility),
            "spawn": (lambda: self.store.data["show_spawn_range"], self.toggle_spawn_range),
        }[action]
        if not details or details[0] != current():
            change()

    def sync_lan_sweep(self, *, background=False):
        for _ in range(32):
            try:
                item = self.lan.next_sweep_action()
            except Empty:
                break
            self.apply_lan_sweep_action(item)
        show_spawn = self.store.data["show_spawn_range"]
        drawings = {region: tuple(strokes) for region, strokes in self.store.data.get("drawings", {}).items()}
        key = (self.lan, self.sweep.version, C.name, tuple(self.pois.items()),
               show_spawn, self.spawn_revision, drawings)
        if key == self.sweep_lan_key:
            return
        # During a build the live state is the pending revision. Snapshot it only
        # once the builder is free, even if several poll ticks changed it.
        job = getattr(self, "sweep_lan_job", None)
        if job is not None and not job.done():
            return
        self.sweep_lan_key = key
        sweep = self.sweep
        lan, color, accent = self.lan, C.EXPLORED, C.ACCENT
        layers = dict(self.spawn_layers) if show_spawn else {}
        revision = str(self.spawn_revision)
        source_indexes = dict(self.source_pois)
        presets = {region: self.shown_presets(region) for region in REGIONS}
        if background:
            sweep = copy(sweep)
            sweep.store = None
            sweep.catches = [dict(catch) for catch in self.sweep.catches]
            sweep._area_cache = {}
            previous_grids = getattr(self, "sweep_lan_grids", {})
            grids = {}
            for region in REGIONS:
                live = self.sweep.grid(region)
                previous = previous_grids.get(region)
                if previous and previous[0] is live and previous[1].version == live.version:
                    grids[region] = previous
                else:
                    grid = copy(live)
                    grid.cells = live.cells.copy()
                    grid.cells.flags.writeable = False
                    grids[region] = live, grid
            self.sweep_lan_grids = grids
            sweep.grids = {region: pair[1] for region, pair in grids.items()}
            sweep._cleared_today = dict(self.sweep._cleared_today)
            indexes = dict(self.pois)
            if not hasattr(self, "sweep_lan_stats"):
                self.sweep_lan_stats = {}
            stats_cache = self.sweep_lan_stats

            def stats_for(region):
                index = indexes.get(region)
                source_index = source_indexes.get(region)
                signature = sweep.grids[region], index, source_index
                cached = stats_cache.get(region)
                if cached is None or cached[0] != signature:
                    stats = sweep.stats(region, index.points if index else ())
                    fraction = sweep.area_fraction(region, source_index)
                    cached = stats_cache[region] = signature, stats, fraction
                return cached[1], cached[2]

            def catches_for(region):
                return (catch for catch in sweep.today_catches() if catch["region"] == region)
        else:
            catches_for = self.map_catches

            def stats_for(region):
                return self.sweep_stats(region), sweep.area_fraction(region, source_indexes.get(region))

        def publish():
            summary = sweep.catch_summary()
            for region in REGIONS:
                stats, fraction = stats_for(region)
                layer = layers.get(region)
                grid = sweep.grid(region)
                coverage_key = lan.publish_explore(region, grid.version, grid.cells, color)
                lan.publish_sweep(region, dict(
                    show_spawn_range=show_spawn, spawn_key=revision if layer else None,
                    presets=presets[region], drawings=drawings.get(region, ()),
                    enabled=sweep.enabled, visible=sweep.visible,
                    revision=self.lan_sweep_revision(sweep, region),
                    catch_color=accent, coverage_key=coverage_key,
                    can_undo_clear=sweep.can_undo_clear(region), day=sweep.day,
                    area_fraction=fraction,
                    stats={name: stats[name] for name in ("kibo", "boss")},
                    uncovered=[(p.x, p.y, p.category == "地区首领") for p in stats["uncovered"]],
                    catches=[{k: c[k] for k in ("x", "y", "name", "prefix", "shiny", "time")}
                             for c in catches_for(region)], catch_summary=summary),
                    layer[1] if layer else None)

        if not background:
            publish()
            return
        job = self.sweep_lan_job = Future()
        events = self.worker.events

        def run():
            try:
                publish()
            except Exception:
                logging.exception("スマホ用の巡回データの生成に失敗しました")
                events.put(("lan_sweep_failed", key))
            finally:
                job.set_result(None)

        Thread(target=run, daemon=True, name="スマホ巡回同期").start()

    def schedule_lan_restart(self, now):
        self.lan_retry_at = now + self.lan_retry_delay
        self.lan_retry_delay = min(30, self.lan_retry_delay * 2)
        notice = "スマホ同期が切断されました。再起動しています…"
        self.lan_status.set(notice)
        self.lan_urls = ()
        if self.lan_card.winfo_manager():
            self.show_lan_links((), notice)

    def poll_lan(self, now):
        if self.lan and getattr(self.lan, "failed", False) is True:
            self.lan_stopping, self.lan = self.lan, None
            self.schedule_lan_restart(now)
        retry_at = getattr(self, "lan_retry_at", None)
        if self.lan_start is None and retry_at is not None and now >= retry_at:
            self.start_lan(show_card=bool(self.lan_card.winfo_manager()))
        if self.lan_start is not None and self.lan_start.done():
            future, self.lan_start = self.lan_start, None
            try:
                self.lan, self.lan_urls = future.result()
            except Exception:
                logging.exception("スマホ同期の開始に失敗しました")
                if self.lan_retry_at is not None:
                    self.schedule_lan_restart(now)
                    return
                self.lan_button.update_label("📱")
                self.lan_status.set("· スマホ同期の開始に失敗")
                if self.lan_show_card:
                    self.show_lan_links((), "スマホ同期の開始に失敗しました")
            else:
                recovering = self.lan_retry_at is not None
                self.lan_retry_at = None
                self.lan_retry_delay = .5
                self.lan_discover_at = now + 30
                self.lan_button.update_label("📱", True)
                self.lan.pin_style = self.pin_style()
                self.lan_link_button.pack(side="left", padx=(4, 0))
                self.store.data["lan"] = {"enabled": True, "port": self.lan.port}
                self.schedule_save()
                self.lan_dirty = True
                self.lan_state = None
                self.lan_published = 0
                self.lan_status.set("")
                if (self.lan_show_card and not recovering) or self.lan_card.winfo_manager():
                    self.show_lan_links(self.lan_urls)
        if self.lan is None:
            return

        if hasattr(self, "lan_card"):
            self.poll_lan_discovery(now)
        self.drain_lan_actions(32)
        self.sync_lan_sweep(background=True)
        if self.lan_dirty:
            # Phone follows desktop category and completion filters, while desktop search is local.
            for region in REGIONS:
                index = self.pois.get(region)
                markers = (Point(m["id"], m["name"], "自定义标记", m["x"], m["y"])
                           for m in self.store.markers(region))
                points = chain(index.points if index else (), markers)
                self.lan.publish_pois(region, points, self.store.data["filters"],
                                      self.store.done(region), self.hide_done.get(),
                                      kibo_filter=self.store.data["kibo_filter"])
            self.lan_dirty = False
        if now - self.lan_published >= .2:
            fix = self.fix
            state = dict(region=self.region, region_name=REGIONS.get(self.region, "マップ"),
                         x=float(fix.x) if fix else None, y=float(fix.y) if fix else None,
                         heading=float(self.heading) if self.heading is not None else None,
                         score=float(fix.score) if fix else None, state=self.chip.text,
                         fix=fix is not None, trail=[(float(x), float(y)) for x, y in self.trail],
                         m_per_px=METERS_PER_PIXEL[self.region], map_ready=self.region in self.maps,
                         tiles=self.lan.tile_revision, icons=self.lan.icon_revision,
                         game_icons=self.lan.pin_style == GAME_PIN_STYLE,
                         region_layers=self.region_layers(), region_revision=region_revision())
            if now < getattr(self, "special_kibo_until", 0):
                state["notice"] = SPECIAL_KIBO_MESSAGE
            if state != self.lan_state:
                self.lan_state = state
                self.lan.publish_state({**state, "t": time()})
            self.lan_published = now
        with self.lan.lock:
            clients = self.lan.clients
        suffix = f"· スマホ接続数 {clients}" if clients else ""
        if suffix != self.lan_status.get():
            self.lan_status.set(suffix)

    def drain_lan_actions(self, limit):
        changed = False
        for _ in range(limit):
            try:
                region, point_id, done = self.lan.next_action()
            except Empty:
                break
            if point_id not in self.store.hidden(region) and self.store.set_done(region, point_id, done):
                self.undo_stack.append((region, point_id, not done))
                if not done:
                    self.remember_auto_undo(region, point_id)
                changed = True
        if changed:
            self.schedule_save()
            self.refresh_completion(self.selected is not None and self.selected.id in self.done)

    def place_assets_card(self):
        width = self.canvas.winfo_width()
        self.assets_card.place(relx=.5, rely=.5, anchor="center", width=min(round(px(400)), max(1, width-round(px(16)))))
        self.assets_card.lift()
        loading = getattr(self, "loading_card", None)
        if loading and loading.winfo_manager():
            loading.place_configure(relx=1, rely=1, x=-12, y=-12, anchor="se")

    def show_assets(self, summary):
        tiles = any(tile["missing"] for tile in summary["tiles"].values())
        poi = bool(summary["poi"]["missing"])
        self.assets_title.configure(text="マップ素材のダウンロードが必要です" if tiles else "マップのポイントをダウンロードできます")
        sources = []
        if tiles:
            sources.append("ベースマップ：bilibili Wiki コミュニティマップ（約 60 MB）")
        if poi:
            sources.append("ポイント：星原档案室（約 2 MB）")
        self.assets_copy.configure(text="、".join(sources) + "。素材の著作権は原作者に帰属し、個人利用に限ります。"
                                        "詳しくは README の免責事項を参照してください。" + ("" if tiles else "先にベースマップだけ使うこともできます。")
                                        + "\n" + GAME_ICON_CREDIT)
        if not tiles:
            self.assets_later.pack(side="left")
            self.assets_offer.pack(side="left")
        self.place_assets_card()

    def offer_region_assets(self):
        if self.maps and not self.assets_busy and not self.assets_offer.winfo_manager() and regions_if_ready() == {}:
            self.assets_title.configure(text="エリア境界をダウンロードできます")
            self.assets_copy.configure(text="エリア境界：星原档案室（約 300 KB）。先にベースマップだけ使うこともできます。\n" + GAME_ICON_CREDIT)
            self.assets_later.pack(side="left")
            self.assets_offer.update_label("エリア境界をダウンロード")
            self.assets_offer.pack(side="left")

    def start_assets(self):
        if self.assets_busy or not self.worker.start_asset_download():
            return
        self.assets_busy = True
        self.assets_download.pack_forget()
        self.assets_later.pack_forget()
        self.assets_cancel.update_label("キャンセル")
        self.assets_cancel.pack(side="left")
        self.assets_bar.configure(value=0, maximum=1)
        self.assets_bar.pack(fill="x", before=self.assets_actions)
        self.assets_note.configure(text="ダウンロードを準備中")
        self.assets_note.pack(fill="x", pady=(3, 6), before=self.assets_actions)

    def cancel_assets(self):
        self.worker.cancel_asset_download()
        self.assets_cancel.update_label("キャンセル中")
        self.assets_note.configure(text="ダウンロードをキャンセル中")

    def asset_progress(self, done, total, label):
        self.assets_bar.configure(value=done, maximum=max(total, 1))
        if self.assets_cancel.label == "キャンセル中":
            return
        if done == total:
            self.assets_cancel.pack_forget()
        percent = min(100, round(100 * done / total)) if total else 0
        action = label if done < total else "マップ素材を読み込み中"
        self.assets_note.configure(text=f"{percent}% · ダウンロード済み {done}/{total} · {action}")

    def asset_error(self, message):
        if not self.assets_busy:
            return
        self.assets_busy = False
        self.assets_bar.pack_forget()
        self.assets_cancel.pack_forget()
        self.assets_note.configure(text=message)
        self.assets_download.update_label("再試行")
        self.assets_download.pack(side="left", before=self.assets_readme)
        if self.assets_offer.winfo_manager():
            self.assets_later.pack(side="left")

    def tracking_notice(self, message):
        self.status_notice_until = perf_counter() + 12
        self.status.set(message)

    def retry_worker(self):
        if self.worker.retry():
            self.retry_tracking.pack_forget()
        else:
            self.tracking_notice("測定がまだ終了していません。しばらくして再試行してください")

    def reset_minimap_calibration(self):
        self.worker.calibration_reset.set()

    # —— 手动选择小地图位置 ——
    def start_manual_minimap(self):
        self.close_minimap_picker()
        self.minimap_shot_waiting = True
        self.worker.minimap_shot.set()
        self.tracking_notice("ゲーム画面に切り替えてください。スクリーンショットを 1 枚自動で撮るので、その後ここに戻ってミニマップの範囲を指定します（ゲームは操作しません）")

    def show_minimap_picker(self, size, frame):
        from .theme import C as palette
        self.close_minimap_picker()
        cloud, _, plain = size.rpartition(":")
        width, height = map(int, plain.split("x"))
        card = self.minimap_picker = self.floating_card()
        self.floating_header(card, "ミニマップを手動で選択", self.close_minimap_picker)
        hint = tk.Label(card, bg=C.CARD_ELEVATED, fg=C.MUTED, font=widgets.FONT, justify="left",
                        text="スクリーンショット上で、ミニマップの円の左上から右下までドラッグして円全体を囲んでください。"
                             "方向キーで位置を微調整、+ / - で大きさを調整できます。右側の小さな画像で合っているか確認できます。")
        hint.pack(anchor="w", fill="x", pady=(px(2), px(6)))
        body = tk.Frame(card, bg=C.CARD_ELEVATED)
        body.pack(fill="both", expand=True)
        avail_w = max(200, self.canvas.winfo_width() - round(px(250)))
        avail_h = max(150, self.canvas.winfo_height() - round(px(170)))
        scale = min(avail_w / width, avail_h / height, 1.0)
        shown_w, shown_h = max(1, round(width * scale)), max(1, round(height * scale))
        rgb = Image.fromarray(frame[:, :, ::-1].copy())
        view = tk.Canvas(body, width=shown_w, height=shown_h, highlightthickness=1,
                         highlightbackground=C.BORDER, cursor="crosshair", takefocus=True, bg="#000000")
        view.pack(side="left")
        photo = ImageTk.PhotoImage(rgb.resize((shown_w, shown_h), Image.BILINEAR), master=self.root)
        view.create_image(0, 0, image=photo, anchor="nw")
        side = tk.Frame(body, bg=C.CARD_ELEVATED, padx=px(8))
        side.pack(side="left", fill="y")
        zoom_size = round(px(170))
        zoom = tk.Canvas(side, width=zoom_size, height=zoom_size, highlightthickness=1,
                         highlightbackground=C.BORDER, bg="#000000")
        zoom.pack(anchor="n")
        info = tk.Label(side, bg=C.CARD_ELEVATED, fg=C.MUTED, font=widgets.FONT, justify="left",
                        wraplength=zoom_size)
        info.pack(anchor="w", pady=(px(6), 0))
        state = {"circle": None, "start": None, "photo": photo, "zoom_photo": None}

        def redraw():
            view.delete("mark")
            zoom.delete("all")
            circle = state["circle"]
            if circle is None:
                info.configure(text="まだ範囲が指定されていません")
                return
            x, y, r = circle
            view.create_oval((x - r) * scale, (y - r) * scale, (x + r) * scale, (y + r) * scale,
                             outline="#38D9F5", width=2, tags="mark")
            view.create_line(x * scale - 4, y * scale, x * scale + 4, y * scale, fill="#38D9F5", tags="mark")
            view.create_line(x * scale, y * scale - 4, x * scale, y * scale + 4, fill="#38D9F5", tags="mark")
            half = r * 1.25
            box = (round(x - half), round(y - half), round(x + half), round(y + half))
            crop = rgb.crop(box).resize((zoom_size, zoom_size), Image.BILINEAR)
            state["zoom_photo"] = ImageTk.PhotoImage(crop, master=self.root)
            zoom.create_image(0, 0, image=state["zoom_photo"], anchor="nw")
            k = zoom_size / (2 * half)
            zoom.create_oval((half - r) * k, (half - r) * k, (half + r) * k, (half + r) * k,
                             outline="#38D9F5", width=2)
            info.configure(text=f"中心 {x:.0f}, {y:.0f}\n半径 {r:.0f} px")
            confirm.set_enabled(self.manual_circle_ok(width, height, circle))

        def clamp(circle):
            x, y, r = circle
            r = max(8, min(r, height / 2, width / 2))
            return min(max(x, r), width - r), min(max(y, r), height - r), r

        def press(event):
            view.focus_set()
            state["start"] = event.x / scale, event.y / scale

        def drag(event):
            if state["start"] is None:
                return
            x0, y0 = state["start"]
            x1, y1 = event.x / scale, event.y / scale
            side_len = max(abs(x1 - x0), abs(y1 - y0))
            if side_len * scale < 4:
                return
            r = side_len / 2
            cx = x0 + (r if x1 >= x0 else -r)
            cy = y0 + (r if y1 >= y0 else -r)
            state["circle"] = clamp((cx, cy, r))
            redraw()

        def release(_event):
            state["start"] = None

        def nudge(dx=0, dy=0, dr=0):
            if state["circle"] is not None:
                x, y, r = state["circle"]
                state["circle"] = clamp((x + dx, y + dy, r + dr))
                redraw()
            return "break"

        view.bind("<ButtonPress-1>", press)
        view.bind("<B1-Motion>", drag)
        view.bind("<ButtonRelease-1>", release)
        for key, delta in (("<Left>", (-1, 0, 0)), ("<Right>", (1, 0, 0)), ("<Up>", (0, -1, 0)),
                           ("<Down>", (0, 1, 0)), ("<plus>", (0, 0, 1)), ("<equal>", (0, 0, 1)),
                           ("<KP_Add>", (0, 0, 1)), ("<minus>", (0, 0, -1)), ("<KP_Subtract>", (0, 0, -1))):
            view.bind(key, lambda _e, d=delta: nudge(*d))
        view.bind("<Escape>", lambda _e: self.close_minimap_picker())

        def apply():
            circle = state["circle"]
            if circle is None or not self.manual_circle_ok(width, height, circle):
                info.configure(text="先にミニマップの円を囲んでください")
                return
            self.worker.manual_minimap.put((size, tuple(round(v, 1) for v in circle)))
            self.close_minimap_picker()

        def restore_auto():
            self.worker.manual_minimap.put((size, None))
            self.close_minimap_picker()

        footer = tk.Frame(card, bg=C.CARD_ELEVATED)
        footer.pack(fill="x", pady=(px(8), 0))
        confirm = Pill(footer, apply, "この位置を使う", kind="primary", compact=True, background=C.CARD_ELEVATED)
        confirm.pack(side="left")
        confirm.set_enabled(False)
        Pill(footer, self.start_manual_minimap, "撮り直す", compact=True,
             background=C.CARD_ELEVATED).pack(side="left", padx=px(4))
        Pill(footer, restore_auto, "自動認識に戻す", compact=True,
             background=C.CARD_ELEVATED).pack(side="left")
        tk.Label(footer, text=(f"ウィンドウ {plain}（このウィンドウサイズ用に保存します）" if cloud
                               else f"解像度 {plain}（この解像度でのみ有効です）"), bg=C.CARD_ELEVATED, fg=C.MUTED,
                 font=widgets.FONT).pack(side="right")
        card.picker_state = state
        card.picker_view = view
        card.place(relx=.5, rely=.5, anchor="center")
        hint.configure(wraplength=shown_w + zoom_size)
        card.lift()
        redraw()
        view.focus_set()

    @staticmethod
    def manual_circle_ok(width, height, circle):
        x, y, r = circle
        return 8 <= r <= height / 2 and r <= x <= width - r and r <= y <= height - r

    def close_minimap_picker(self, _event=None):
        self.minimap_shot_waiting = False
        if self.minimap_picker is not None:
            self.minimap_picker.destroy()
            self.minimap_picker = None
            self.canvas.focus_set()
            return "break"

    def update_game_window_buttons(self, state, now):
        if state == "測定済み":
            self.close_game_window_card()
        if state != "ゲームが見つかりません":
            self.game_missing_since = None
            self.game_window_buttons.pack_forget()
        elif self.game_missing_since is None:
            self.game_missing_since = now
        elif now - self.game_missing_since >= 5 and not self.game_window_buttons.winfo_manager():
            self.game_window_buttons.pack(side="right", before=self.status_label)

    def set_game_window(self, preference, *, hwnd=None):
        previous = self.store.data.get("game_window")
        self.store.data["game_window"] = preference
        try:
            self.store.save()
        except (OSError, ValueError):
            self.store.data["game_window"] = previous
            logging.exception("ゲームウィンドウ設定の保存に失敗しました")
            self.tracking_notice("ゲームウィンドウ設定の保存に失敗しました")
            return False
        self.worker.game_window = GameWindowPreference(preference) if preference else None
        if preference:
            self.worker.game_window.picked_hwnd = hwnd
            self.restore_game_window.pack(side="right", before=self.status_label)
        else:
            self.restore_game_window.pack_forget()
        if preference and preference["class"] not in ENGINE_CLASSES:
            self.tracking_notice("クラウドゲームのウィンドウを保存しました")
        else:
            self.tracking_notice("ゲームウィンドウを保存しました" if preference else "自動認識に戻しました")
        return True

    def choose_game_window(self):
        if self.game_window_card is not None:
            self.game_window_card.lift()
            return
        card = self.game_window_card = self.floating_card()
        family = "Yu Gothic UI"
        self.game_window_title_font = font.Font(card, family=family, size=10, weight="bold")
        self.game_window_detail_font = font.Font(card, family=family, size=9)
        self.game_window_title = self.floating_header(card, "ゲームウィンドウを選択", self.close_game_window_card)
        header = self.game_window_header = tk.Frame(card, bg=C.CARD_ELEVATED)
        header.pack(fill="x")
        self.game_window_hint = tk.Label(header, text="ゲームを認識できない場合は、ゲームまたはクラウドゲームのウィンドウを選んでください。選んだウィンドウは記憶されます。",
                                        bg=C.CARD_ELEVATED, fg=C.MUTED, font=(family, 9), justify="left")
        self.game_window_hint.pack(anchor="w")
        footer = self.game_window_footer = tk.Frame(card, bg=C.CARD_ELEVATED)
        footer.pack(side="bottom", fill="x", pady=(6, 0))
        Pill(footer, self.refresh_game_window_choices, "更新", compact=True).pack(side="left")
        self.game_window_auto = Pill(footer, self.restore_game_window_choice, "自動認識に戻す", compact=True)
        if self.store.data.get("game_window"):
            self.game_window_auto.pack(side="left", padx=4)
        self.game_window_toggle = Pill(footer, self.toggle_other_game_windows, "他のウィンドウを表示", compact=True)
        self.game_window_toggle.pack(side="right")
        rows, scrollbar = self.scroll_canvas(card)
        self.game_window_rows = rows
        scrollbar.pack(side="right", fill="y")
        rows.pack(fill="both", expand=True)
        rows.bind("<Configure>", lambda _: self.draw_game_window_choices())
        self.show_other_game_windows = False
        self.refresh_game_window_choices()
        card.after_idle(lambda: self.place_game_window_card() if self.game_window_card is card else None)

    def close_game_window_card(self, _event=None):
        if self.game_window_card is not None:
            self.game_window_card.destroy()
            self.game_window_card = None
            return "break"

    def restore_game_window_choice(self):
        if self.set_game_window(None):
            self.close_game_window_card()

    def select_game_window_choice(self, window):
        hwnd, stem, kind, title, _, _ = window
        if self.set_game_window({"exe_stem": stem, "class": kind, "title": title}, hwnd=hwnd):
            self.close_game_window_card()

    def refresh_game_window_choices(self):
        self.game_window_choices = game_window_choices()
        self.game_window_rows.yview_moveto(0)
        self.place_game_window_card()
        self.draw_game_window_choices()

    def toggle_other_game_windows(self):
        self.show_other_game_windows = not self.show_other_game_windows
        self.game_window_toggle.update_label("他のウィンドウを隠す" if self.show_other_game_windows else "他のウィンドウを表示",
                                             self.show_other_game_windows)
        self.game_window_rows.yview_moveto(0)
        self.place_game_window_card()
        self.draw_game_window_choices()

    def game_window_sections(self):
        likely, other = self.game_window_choices
        if self.show_other_game_windows and other:
            return ([("ゲームの可能性あり", likely)] if likely else []) + [("その他のウィンドウ", other)]
        return [("ゲームの可能性あり", likely)]

    def place_game_window_card(self):
        card = self.game_window_card
        if card is None:
            return
        width = max(1, min(widgets.px(510), self.canvas.winfo_width() - 16))
        self.game_window_hint.configure(wraplength=max(1, width - 24))
        sections = self.game_window_sections()
        rows_height = sum(widgets.px(26) + len(windows) * widgets.px(46) for _, windows in sections)
        if not sections[0][1]:
            rows_height += widgets.px(48)
        chrome = (self.game_window_title.master.winfo_reqheight() + self.game_window_header.winfo_reqheight()
                  + self.game_window_footer.winfo_reqheight() + px(28))
        limit = max(chrome + widgets.px(48), round(self.canvas.winfo_height() * .6))
        height = max(1, min(chrome + rows_height, limit, self.canvas.winfo_height() - 16))
        card.place(relx=.5, y=8, anchor="n", width=width, height=height)

    def scroll_game_window_choices(self, event):
        return self.scroll_canvas_by_wheel(self.game_window_rows, event)

    def draw_game_window_choices(self):
        rows = self.game_window_rows
        rows.delete("all")
        width = rows.winfo_width()
        left = widgets.px(10)
        title_font = self.game_window_title_font
        detail_font = self.game_window_detail_font
        saved = getattr(self.worker, "game_window", None) or self.store.data.get("game_window")
        current_window = preferred_game_window(chain.from_iterable(self.game_window_choices), saved)
        y = 0
        for heading, windows in self.game_window_sections():
            rows.create_text(left, y + widgets.px(13), text=heading, fill=C.MUTED, font=detail_font, anchor="w")
            y += widgets.px(26)
            if not windows:
                rows.create_text(left, y + widgets.px(4), text="ゲームウィンドウが見つかりません。ゲームを起動してから「更新」を押してください",
                                 fill=C.MUTED, font=detail_font, anchor="nw", width=max(1, width - 2 * left))
                y += widgets.px(48)
            for window in windows:
                _, stem, kind, title, w, h = window
                current = window == current_window
                tag = f"window-{y}"
                background = C.SELECTED if current else C.FIELD
                box = rows.create_rectangle(2, y, width - 2, y + widgets.px(46), fill=background,
                                            outline="", tags=(tag,))
                if current:
                    rows.create_text(width - left, y + widgets.px(13), text="現在", fill=C.ACCENT,
                                     font=detail_font, anchor="e", tags=(tag,))
                label = " ".join(title.split())
                available = width - 2 * left - (widgets.px(38) if current else 0)
                if title_font.measure(label) > available:
                    while label and title_font.measure(label + "…") > available:
                        label = label[:-1]
                    label += "…"
                rows.create_text(left, y + widgets.px(13), text=label, fill=C.TEXT, font=title_font,
                                 anchor="w", tags=(tag,))
                detail = f"{stem}.exe · {w}×{h}"
                if web_browser(stem):
                    detail += " · ブラウザ"
                rows.create_text(left, y + widgets.px(33), text=detail, fill=C.MUTED,
                                 font=detail_font, anchor="w", tags=(tag,))
                def highlight(hover, item=box, selected=current):
                    rows.configure(cursor="hand2" if hover else "")
                    rows.itemconfigure(item, fill=C.HOVER if hover else C.SELECTED if selected else C.FIELD)

                rows.tag_bind(tag, "<Enter>", lambda _, paint=highlight: paint(True))
                rows.tag_bind(tag, "<Leave>", lambda _, paint=highlight: paint(False))
                rows.tag_bind(tag, "<Button-1>", lambda _, choice=window: self.select_game_window_choice(choice))
                y += widgets.px(46)
        rows.configure(scrollregion=(0, 0, width, y))

    def resume_optional(self, feature):
        self.worker.resume_sampling.put(feature)
        self.sampling_notices[:] = [notice for notice in self.sampling_notices
                                    if not notice.startswith(feature)]
        self.status.set(self.status.get())

    def save_diagnostic(self):
        if getattr(self, "diagnostic_running", False):
            return
        snapshot = self.worker.diagnostic_snapshot
        if snapshot is None:
            # Startup and asset-loading failures can occur before the first capture.
            snapshot = (None, False, False, {"tracker_state": "画面キャプチャのスナップショットがまだありません"})
        frame, foreground, visible, metadata = snapshot
        frame = frame.copy() if frame is not None else None
        if frame is not None:
            frame.flags.writeable = False
        snapshot = frame, foreground, visible, deepcopy(metadata)
        events = self.worker.events
        self.diagnostic_running = True

        def write():
            try:
                from .diagnose import export
                folder = export(snapshot)
            except Exception:
                logging.exception("診断の保存に失敗しました")
                folder = None
            events.put(("diagnostic_saved", (folder, frame is not None)))

        Thread(target=write, daemon=True, name="測定の診断を保存").start()

    def finish_diagnostic(self, folder, has_frame):
        self.diagnostic_running = False
        if folder is None:
            self.tracking_notice("診断の保存に失敗しました。ログを確認してください")
            return
        screenshot = "ミニマップのスクリーンショットのみ、UID は含みません" if has_frame else "ミニマップのスクリーンショットなし"
        self.tracking_notice(f"診断を保存しました：{folder}（{screenshot}）。作者に送ることができます")

    def expire_search_hint(self, now):
        if self.last_searching_frame is not None and now - self.last_searching_frame >= 60:
            self.searching_since = self.last_searching_frame = None
            self.diagnostic_buttons.pack_forget()

    def search_hint(self, fix, state, now):
        self.expire_search_hint(now)
        snapshot = getattr(self.worker, "diagnostic_snapshot", None)
        if snapshot is not None and snapshot[3].get("capture_hint"):
            return snapshot[3]["capture_hint"]
        if state == FOG_STATE:
            self.searching_since = self.last_searching_frame = None
            self.diagnostic_buttons.pack_forget()
            return "ミニマップが未開放のエリアです。探索すると測定できるようになります"
        foreground = snapshot is not None and snapshot[1]
        waiting = state == "検索中" or (state == "ミニマップが見えません" and foreground)
        if fix or state == "ゲームが見つかりません":
            self.searching_since = self.last_searching_frame = None
        elif waiting:
            if self.searching_since is None:
                self.searching_since = now
            self.last_searching_frame = now
        elif (self.searching_since is not None
              and self.last_searching_frame - self.searching_since < 15
              and now - self.last_searching_frame > .65):
            self.searching_since = None
        stuck = (self.searching_since is not None
                 and self.last_searching_frame - self.searching_since >= 15)
        if not stuck:
            self.diagnostic_buttons.pack_forget()
            return None
        if not self.diagnostic_buttons.winfo_manager():
            self.diagnostic_buttons.pack(side="right", padx=4, before=self.status_label)
        if self.choice != "auto":
            hint = "「自動」に戻してください"
        elif snapshot is None or not snapshot[2] or snapshot[3].get("circle") is None:
            hint = "ミニマップが見えるようにしてください"
        else:
            hint = "HDR やフィルターをオフにし、拡大率を元に戻してください"
        return f"{hint}。それでも直らない場合は「診断を保存」で作者に送ってください"

    def poll(self):
        try:
            for event, payload in self.worker.drain():
                if event == "roi":
                    self.overlay_snapshot = payload
                elif event == "assets_missing":
                    self.show_assets(payload)
                    if self.maps:
                        # Local maps remain usable while the download is offered.
                        self.assets_later.pack(side="left")
                        tiles_missing = any(tile["missing"] for tile in payload["tiles"].values())
                        self.assets_offer.update_label("マップ素材をダウンロード" if tiles_missing else "ポイントをダウンロード")
                        self.assets_offer.pack(side="left")
                elif event == "assets_progress":
                    self.asset_progress(*payload)
                elif event == "assets_error":
                    self.asset_error(payload)
                elif event == "assets_ready":
                    clear_tiles()
                    clear_region_render_cache()
                    self.map_cache = self.sweep_draw_key = None
                    self.overlay_revision += 1
                    if payload:
                        self.asset_error(payload)
                        self.tracking_notice(payload)
                    else:
                        self.assets_busy = False
                        self.assets_card.place_forget()
                        self.assets_offer.pack_forget()
                        self.assets_bar.pack_forget()
                        self.assets_note.pack_forget()
                        self.assets_cancel.pack_forget()
                        self.assets_download.update_label("素材をダウンロード")
                        self.assets_download.pack(side="left", before=self.assets_readme)
                    pin.cache_clear()
                    if self.lan:
                        self.lan.refresh_tiles()
                        self.lan.refresh_icons()
                    self.pin_images.clear()
                    self.dirty_layers = True
                    self.request_draw()
                    self.offer_region_assets()
                elif event == "regions_ready":
                    self.map_cache = None
                    self.overlay_revision += 1
                    self.dirty_layers = True
                    self.request_draw()
                    self.offer_region_assets()
                elif event == "maps":
                    clear_tiles()
                    self.maps = payload
                    self.offer_region_assets()
                    if self.lan:
                        self.lan.refresh_tiles()
                    self.marker_view = None
                    self.map_cache = None
                    if self.choice == "auto" and self.region not in self.maps and self.maps:
                        self.set_region(next(iter(self.maps)))
                    self.request_draw()
                elif event == "spawn_ready":
                    indexes, layers = payload
                    if indexes is self.source_pois:
                        self.spawn_layers = layers
                        self.spawn_revision += 1
                        self.request_draw()
                elif event == "pois":
                    self.source_pois = payload
                    self.sync_minimap_done()
                    self.spawn_layers = {}
                    self.spawn_revision += 1
                    Thread(target=lambda indexes=payload: self.build_spawn_layers(indexes), daemon=True).start()
                    self.pois = {}
                    for region in payload:
                        self.update_poi_index(region)
                    self.refresh_extras()
                    self.dirty_layers = True
                    self.request_draw()
                elif event == "status":
                    if payload != "ミニマップを調整中" or perf_counter() >= self.status_notice_until:
                        self.status.set(payload)
                elif event == "worker_failed":
                    self.status.set(payload)
                    self.retry_tracking.pack(side="right", padx=4)
                elif event == "tracking_notice":
                    self.tracking_notice(payload)
                elif event == "minimap_shot":
                    if self.minimap_shot_waiting:
                        self.minimap_shot_waiting = False
                        self.show_minimap_picker(*payload)
                elif event == "special_kibo":
                    self.show_special_kibo(payload)
                elif event == "region_unavailable":
                    generation, region = payload
                    if generation == self.generation and self.choice == region:
                        self.region_picker.set("auto")
                        self.choose("auto")
                        if self.region not in self.maps and self.maps:
                            self.set_region(next(iter(self.maps)))
                        self.tracking_notice(f"「{REGIONS.get(region, region)}」のマップが読み込まれていないため、「自動」に戻しました")
                elif event == "sampling_paused":
                    self.sampling_notices.append(payload)
                    self.status.set(self.status.get())
                elif event == "ocr_capability":
                    self.sampling_notices[:] = [notice for notice in self.sampling_notices
                                                if not notice.startswith("文字認識を利用できません")]
                    if payload:
                        self.sampling_notices.append(payload)
                    self.status.set(self.status.get())
                elif event == "diagnostic_saved":
                    self.finish_diagnostic(*payload)
                elif event == "catch_preview":
                    self.finish_catch_preview(*payload)
                elif event == "lan_sweep_failed":
                    if payload == self.sweep_lan_key:
                        self.sweep_lan_key = None
                elif event == "sweep_break":
                    if payload == self.generation:
                        self.sweep.break_segment()
                elif event == "loading":
                    self.show_loading(payload)
                elif event == "sweep_fix":
                    generation, fix, mounted, sampled = payload
                    if generation != self.generation:
                        continue
                    mounted = self.effective_mounted()
                    day = self.sweep.day
                    if self.sweep.record(
                            fix.region, fix.x, fix.y, mono=sampled, mounted=mounted):
                        self.sweep_changed(save=day != self.sweep.day)
                elif event == "mount_state":
                    generation, mounted = payload
                    if generation == self.generation:
                        self.update_detected_mount(mounted)
                elif event == "sweep_catch":
                    self.record_catch(*payload)
                elif event == "auto_done":
                    self.mark_auto_done(*payload)
                elif event == "minimap_done":
                    self.mark_minimap_done(*payload)
                elif event == "frame":
                    generation, fix, state, elapsed, fps, heading = payload
                    if generation != self.generation:
                        continue
                    old_position = (self.fix.region, self.fix.x, self.fix.y) if self.fix else None
                    new_position = (fix.region, fix.x, fix.y) if fix else None
                    if old_position != new_position or self.heading != heading:
                        self.request_draw()
                    if fix:
                        previous = self.fix
                        self.set_region(fix.region)
                        if previous is None and self.follow:
                            self.center = (fix.x, fix.y)
                        if previous is None and self.preview_zoom and not self.follow:
                            self.zoom = self.preview_zoom
                            self.preview_zoom = None
                        if state == "測定済み" and (not self.trail or self.trail[-1] != (fix.x, fix.y)):
                            self.trail.append((fix.x, fix.y))
                            self.request_draw()
                    elif self.fix:
                        self.preview_zoom = self.zoom
                        self.trail.clear()
                    self.fix, self.heading = fix, heading
                    if fix and self.follow:
                        self.preview_zoom = None
                    level = "ok" if state == "測定済み" else (
                        "wait" if state == FOG_STATE or state.startswith(("追跡中", "検索中")) else "off")
                    self.update_tracker_status(state, level)
                    score = f"一致度 {fix.score:.2f}  ·  " if fix else ""
                    now = perf_counter()
                    self.update_game_window_buttons(state, now)
                    hint = self.search_hint(fix, state, now)
                    if now >= max(self.route_limit_until, self.status_notice_until):
                        self.status.set(hint or f"{REGIONS.get(self.region, 'マップ')}  ·  {score}{fps:.1f} fps")
            now = perf_counter()
            self.expire_search_hint(now)
            self.refresh_daily_explore(now)
            if self.current_tab == "sweep" and now >= self.sweep_list_next:
                self.sweep_list_next = now + 1
                self.refresh_sweep_ui()
            elif self.current_tab == "routes" and now >= self.sweep_list_next:
                self.sweep_list_next = now + 1
                self.refresh_routes_ui()
            self.poll_overlay(now)
            self.poll_lan(now)
            self.update_card.poll()
            self.poll_migration()
            if (self.migration_card is not None and not self.migration_card_manual
                    and self.store.has_progress()):
                self.close_migration_card()
            if self.current_tab == "nearby":
                self.refresh_nearby()
            if self.fix and self.follow:
                dx, dy = self.fix.x-self.center[0], self.fix.y-self.center[1]
                if dx or dy:
                    if math.hypot(dx, dy)*self.view_zoom() < .8:
                        self.center = self.fix.x, self.fix.y
                    else:
                        self.center = self.center[0]+dx*.33, self.center[1]+dy*.33
                    self.request_draw()
            if getattr(self, "draw_deferred", False) and self.root.state() != "iconic":
                self.request_draw()
        finally:
            self.poll_timer = self.root.after(40, self.poll)

    def refresh_daily_explore(self, now):
        if self.sweep.ensure_fresh_day():
            self.sweep_changed()
        elif self.sweep.flush_coverage(now):
            self.sweep_changed(save=False)
        if any(grid.save_due is not None and now >= grid.save_due for grid in self.sweep.grids.values()):
            self.schedule_save()

    def request_draw(self):
        if getattr(self, "draw_deferred", False) and self.root.state() == "iconic":
            return
        if not self.draw_pending:
            self.draw_pending = True
            self.draw_timer = self.root.after_idle(self.draw)

    def draw_map(self, data, width, height, zoom):
        c = self.canvas
        if not data:
            c.itemconfigure(self.map_item, image="")
            self.map_cache = None
            return
        margin = 72
        sweep_version, cells = self.explore_view(self.region)
        uncovered = self.uncovered_view(self.region, zoom)
        layers = self.region_layers()
        spawn_version, spawn = self.spawn_view(self.region)
        key = (data, width, height, zoom, self.region, sweep_version, self.current_tab == "sweep",
               self.sweep.version if uncovered else None, spawn_version, C.name, layers)
        cached = self.map_cache
        if cached and cached[0] == key:
            dx = (cached[1][0]-self.center[0])*zoom
            dy = (cached[1][1]-self.center[1])*zoom
            if max(abs(dx), abs(dy)) <= margin-2:
                c.coords(self.map_item, cached[2]+round(dx), cached[3]+round(dy))
                return
        visible = viewport_image(data, self.center, zoom, width+margin*2, height+margin*2,
                                 cells, C.name, uncovered,
                                 region=self.region, region_layers=layers, spawn=spawn, spawn_cache=self.spawn_cache)
        if visible:
            image, x, y = visible
            self.map_photo = ImageTk.PhotoImage(image, master=self.root)
            c.itemconfigure(self.map_item, image=self.map_photo)
            c.coords(self.map_item, x-margin, y-margin)
            self.map_cache = key, self.center, x-margin, y-margin
        else:
            c.itemconfigure(self.map_item, image="")
            self.map_cache = None

    def draw(self):
        self.draw_pending = False
        # Keep the invalidation pending until the window can paint again.
        self.draw_deferred = self.root.state() == "iconic"
        if self.draw_deferred:
            return
        c = self.canvas
        width, height = c.winfo_width(), c.winfo_height()
        if min(width, height) <= 1:
            return
        zoom = self.view_zoom()
        c.delete("uncovered-hint")
        if self.current_tab == "sweep" and zoom > UNCOVERED_MAX_ZOOM:
            hint = c.create_text(width-px(12), height-px(12), anchor="se", fill=C.TEXT,
                                 text="マップを縮小して未巡回のポイントを確認", font=widgets.FONT, tags="uncovered-hint")
            x1, y1, x2, y2 = c.bbox(hint)
            base = rounded(c, x1-px(5), y1-px(3), x2+px(5), y2+px(3),
                           px(widgets.RADIUS_MD), fill=C.FIELD, outline=C.BORDER, tags="uncovered-hint")
            c.tag_lower(base, hint)
        view = self.region, self.center, zoom, width, height
        changed_view = view != self.marker_view
        layer_key = (self.sweep.version, self.current_tab == "sweep", self.spawn_view(self.region)[0],
                     C.name, self.region_layers())
        if changed_view or layer_key != self.sweep_draw_key:
            self.draw_map(self.maps.get(self.region), width, height, zoom)
            self.sweep_draw_key = layer_key

        def screen(x, y):
            return screen_point(x, y, self.center, zoom, width, height)

        if changed_view or self.dirty_layers:
            self.draw_pins(screen, width, height, zoom)
            c.delete("catch-marker")
            for entry in self.visible_catches(self.region):
                x, y = screen(entry["x"], entry["y"])
                c.create_polygon(x, y-7, x+7, y, x, y+7, x-7, y,
                                 fill=C.ACCENT, outline=C.CANVAS, tags="catch-marker")
            self.marker_view = view
            self.dirty_layers = False
            scale_key = self.region, zoom, C.name
            if self.scale_key != scale_key:
                self.scale_photo = ImageTk.PhotoImage(scale_pill(*scale_key), master=self.root)
                c.itemconfigure(self.scale_item, image=self.scale_photo)
                self.scale_key = scale_key
            c.coords(self.scale_item, 10, height-9)
            c.tag_raise("scale")
            c.tag_raise(self.tooltip_box)
            c.tag_raise(self.tooltip)

        if changed_view or self.drawings_dirty:
            self.draw_presets(width, height, zoom)
            self.draw_drawings(screen, view)
        self.draw_trail(screen)
        if self.done_flash and self.done_flash[0] == self.region:
            _, point = self.done_flash
            x, y = screen(point.x, point.y)
            c.coords(self.done_ring, x-18, y-18, x+18, y+18)
            c.itemconfigure(self.done_ring, outline=C.ACCENT, state="normal")
            c.tag_raise(self.done_ring)
        else:
            c.itemconfigure(self.done_ring, state="hidden")
        if self.fix and self.fix.region == self.region:
            x, y = screen(self.fix.x, self.fix.y)
            step = None if self.heading is None else round(self.heading/5) % 72
            if step not in self.player_photos:
                self.player_photos[step] = ImageTk.PhotoImage(player_marker(step), master=self.root)
            c.itemconfigure(self.player, image=self.player_photos[step], state="normal")
            c.coords(self.player, x, y)
            c.tag_raise(self.player)
            c.tag_raise("scale")
            c.tag_raise(self.tooltip_box)
            c.tag_raise(self.tooltip)
        else:
            c.itemconfigure(self.player, state="hidden")

    # —— 画线（玩家自己的跟跑路线）——
    def map_coords(self, event):
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        zoom = self.view_zoom()
        return self.clamped(self.center[0]+(event.x-width/2)/zoom, self.center[1]+(event.y-height/2)/zoom)

    def drawings(self, region=None):
        return self.store.data["drawings"].setdefault(region or self.region, [])

    def export_route(self):
        region = self.region
        strokes = self.store.data["drawings"].get(region)
        if not strokes:
            self.status.set("このマップにエクスポートできるルートがありません")
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title="ルートをエクスポート", initialfile=f"{REGIONS[region]}ルート{ROUTE_EXTENSION}",
            defaultextension=ROUTE_EXTENSION, filetypes=[("ルートファイル", f"*{ROUTE_EXTENSION}")])
        if not path:
            return
        try:
            write_route_file(path, region, strokes)
        except OSError:
            self.status.set("ルートのエクスポートに失敗しました。別の場所で再試行してください")
        except ValueError as error:
            self.status.set(f"ルートのエクスポートに失敗：{error}")
        else:
            self.status.set(f"エクスポートしました：{len(strokes)} 本のルート")

    def import_route(self):
        path = filedialog.askopenfilename(
            parent=self.root, title="ルートをインポート",
            filetypes=[("ルートファイル", f"*{ROUTE_EXTENSION}"), ("JSON ファイル", "*.json"), ("共有コードのテキスト", "*.txt")])
        if not path:
            return
        try:
            incoming = read_route_file(path)
        except OSError:
            self.status.set("ルートのインポートに失敗：ファイルを読み込めません")
            return
        except ValueError as error:
            self.status.set(f"ルートのインポートに失敗：{error}")
            return
        self.import_route_strokes(incoming)

    def import_route_strokes(self, incoming):
        incoming = {region: strokes for region, strokes in incoming.items() if strokes}
        if len(incoming) == 1 and self.region not in incoming:
            region = next(iter(incoming))
            name = REGIONS[region]
            if not messagebox.askyesno("ルートをインポート", f"これは{name}のルートです。{name}に切り替えてインポートしますか？",
                                       parent=self.root):
                return
            self.region_picker.set(region)
            self.choose(region)
        batch = {}
        count = full = duplicates = 0
        for region, strokes in incoming.items():
            added, blocked, skipped = merge_route_strokes(
                self.store.data["drawings"].get(region, ()), strokes)
            full += blocked
            duplicates += skipped
            if added:
                self.drawings(region).extend(added)
                batch[region] = {stroke["id"] for stroke in added}
                count += len(added)
        if batch:
            self.remember_drawing(("import", self.region, batch))
            self.drawings_changed()
        notice = f"インポートしました：{count} 件"
        if full:
            notice += f"、{full} 件は上限のためインポートされませんでした"
        if duplicates:
            notice += f"、{duplicates} 件は重複"
        self.status.set(notice)

    def copy_route_share_code(self):
        if self.route_share_job is not None:
            return
        region = self.region
        strokes = self.drawings(region)
        if not strokes:
            self.status.set("このマップに共有できるルートがありません")
            return
        if sum(len(stroke["points"]) for stroke in strokes) <= MAX_POINTS:
            try:
                self.write_route_clipboard(encode_share_code(region, strokes))
            except ValueError as error:
                self.status.set(str(error))
            return
        # Existing strokes are immutable after being added; only the drawing list changes.
        snapshot = list(strokes)
        clipboard = self.route_clipboard_state()
        self.route_share_context = region, snapshot, clipboard
        future = self.route_share_job = Future()

        def encode():
            try:
                future.set_result(encode_share_code(region, snapshot))
            except Exception as error:
                future.set_exception(error)

        Thread(target=encode, name="ルート共有コードを生成", daemon=True).start()
        self.status.set("ルート共有コードを生成中…")
        self.root.after(SHARE_POLL_MS, self.finish_route_share_code)

    def finish_route_share_code(self):
        future = self.route_share_job
        if not future.done():
            self.root.after(SHARE_POLL_MS, self.finish_route_share_code)
            return
        self.route_share_job = None
        try:
            code = future.result()
            region, strokes, clipboard = self.route_share_context
            if (region == self.region and list(self.drawings(region)) == strokes
                    and clipboard == self.route_clipboard_state()):
                self.write_route_clipboard(code)
            else:
                self.show_completed_share_code(region, code)
        except ValueError as error:
            self.status.set(str(error))
        except Exception:
            logging.exception("ルート共有コードの生成に失敗しました")
            self.status.set("ルート共有コードの生成に失敗しました")

    def route_clipboard_state(self):
        from . import capture
        get_sequence = getattr(getattr(capture, "user", None), "GetClipboardSequenceNumber", None)
        sequence = get_sequence() if get_sequence else None
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = None
        return sequence, text

    def show_completed_share_code(self, region, code):
        previous = getattr(self, "completed_share_card", None)
        if previous is not None:
            previous.destroy()
        card = self.completed_share_card = self.floating_card()
        title = f"共有コードを生成しました（{REGIONS[region]} のマップ）"
        self.completed_share_title = self.floating_header(card, title, self.close_completed_share_card)

        def copy_code():
            self.write_route_clipboard(code)
            self.close_completed_share_card()

        Pill(card, copy_code, "コピー", background=C.CARD_ELEVATED).pack(anchor="w", pady=(px(4), 0))
        card.place(relx=.5, rely=1, y=-px(12), anchor="s")
        self.fit_floating_copy(card, self.completed_share_title)
        card.lift()
        self.status.set(title)

    def close_completed_share_card(self):
        if self.completed_share_card is not None:
            self.completed_share_card.destroy()
            self.completed_share_card = None

    def write_route_clipboard(self, code):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(code)
        except tk.TclError:
            self.status.set("クリップボードに書き込めません")
        else:
            self.status.set("ルート共有コードをコピーしました")

    def paste_route_share_code(self):
        try:
            incoming = decode_share_code(self.root.clipboard_get())
        except (tk.TclError, ValueError):
            self.show_route_share_card()
        else:
            self.close_route_share_card()
            self.import_route_strokes(incoming)

    def show_route_share_card(self):
        if self.route_share_card is not None:
            self.route_share_entry.focus_set()
            return
        card = self.route_share_card = self.floating_card()
        self.floating_header(card, "ルート共有コードを貼り付け", self.close_route_share_card)
        entry = self.route_share_entry = ttk.Entry(card, width=32)
        entry.pack(fill="x", pady=5)
        hint = ttk.Label(card, style="Muted.TLabel", background=C.CARD_ELEVATED)
        hint.pack(anchor="w")

        def submit(_event=None):
            try:
                incoming = decode_share_code(entry.get())
            except ValueError as error:
                hint.configure(text=str(error))
            else:
                self.close_route_share_card()
                self.import_route_strokes(incoming)
            return "break"

        footer = tk.Frame(card, bg=C.CARD_ELEVATED)
        footer.pack(fill="x")
        Pill(footer, submit, "インポート", compact=True, background=C.CARD_ELEVATED).pack(side="left")
        entry.bind("<Return>", submit)
        entry.bind("<Escape>", self.close_route_share_card)
        self.route_share_hint = hint
        self.place_route_share_card()
        card.lift()
        entry.focus_set()

    def place_route_share_card(self):
        self.route_share_card.place(relx=.5, rely=.5, anchor="center")
        self.fit_floating_copy(self.route_share_card, self.route_share_hint)

    def close_route_share_card(self, _event=None):
        if self.route_share_card is not None:
            self.route_share_card.destroy()
            self.route_share_card = None
            self.canvas.focus_set()
            return "break"

    def toggle_draw_mode(self):
        if self.draw_mode:
            self.set_draw_mode(None)
        else:
            self.set_draw_mode("pen")

    def set_draw_mode(self, mode):
        self.draw_mode = mode
        self.stroke = self.straight_anchor = None
        self.stroke_corners = set()
        self.clear_stroke_preview()
        self.draw_button.update_label("✏ 描画中" if mode else "✏ 線を描く", bool(mode))
        self.route_draw_button.update_label("線を描く / 編集", bool(mode))
        if mode:
            self.hide_tooltip()
            self.build_draw_palette()
            self.draw_palette.place(x=10, y=10)
            self.draw_palette.lift()
            self.canvas.configure(cursor="pencil" if mode == "pen" else "X_cursor")
            self.status.set("描画モード：左ドラッグで線を描く、右ドラッグで移動、ホイールで拡大縮小、Ctrl+Z で元に戻す")
        else:
            self.close_route_share_card()
            if getattr(self, "draw_palette", None) is not None:
                self.draw_palette.place_forget()
            self.canvas.configure(cursor="")
        self.paint_palette()

    def build_draw_palette(self):
        if getattr(self, "draw_palette", None) is not None:
            return
        bar = self.draw_palette = self.floating_card()
        top = tk.Frame(bar, bg=C.CARD_ELEVATED)
        top.pack(fill="x")
        Pill(top, lambda: self.set_draw_mode(None), "✕", compact=True,
             background=C.CARD_ELEVATED).pack(side="right")
        ttk.Label(top, text="Shift を押しながらで直線", style="Muted.TLabel",
                  background=C.CARD_ELEVATED).pack(side="left")
        colors = tk.Frame(bar, bg=C.CARD_ELEVATED)
        colors.pack(anchor="w")
        self.swatches = []
        for color in DRAW_COLORS:
            swatch = tk.Canvas(colors, width=px(26), height=px(26), bg=C.CARD_ELEVATED,
                               highlightthickness=0, cursor="hand2")
            swatch.pack(side="left", padx=px(1))
            swatch.bind("<Button-1>", lambda _, value=color: self.pick_color(value))
            self.swatches.append((swatch, color))
        tools = tk.Frame(bar, bg=C.CARD_ELEVATED)
        tools.pack(anchor="w")
        self.eraser_button = Pill(tools, lambda: self.set_draw_mode("pen" if self.draw_mode == "eraser" else "eraser"),
                                  "消しゴム", compact=True, background=C.CARD_ELEVATED)
        self.eraser_button.pack(side="left")
        Pill(tools, self.undo_drawing, "↶ 元に戻す", compact=True, background=C.CARD_ELEVATED).pack(side="left", padx=px(3))
        Pill(tools, self.clear_drawings, "このマップを消去", compact=True, kind="danger", background=C.CARD_ELEVATED).pack(side="left")
        Pill(tools, lambda: self.set_draw_mode(None), "完了", compact=True, kind="primary", background=C.CARD_ELEVATED).pack(
            side="left", padx=px(3))
        for commands in (((self.export_route, "ルートをエクスポート"), (self.import_route, "ルートをインポート")),
                         ((self.copy_route_share_code, "共有コードをコピー"), (self.paste_route_share_code, "共有コードを貼り付け"))):
            files = tk.Frame(bar, bg=C.CARD_ELEVATED)
            files.pack(anchor="w", pady=(px(3), 0))
            for command, label in commands:
                Pill(files, command, label, compact=True, background=C.CARD_ELEVATED).pack(side="left", padx=(0, px(3)))

    def paint_palette(self):
        for swatch, color in getattr(self, "swatches", ()):
            swatch.delete("all")
            selected = color == self.pen_color and self.draw_mode == "pen"
            if selected:
                swatch.create_oval(px(1), px(1), px(25), px(25), outline=C.TEXT, width=2)
            swatch.create_oval(px(5), px(5), px(21), px(21), fill=color, outline="#10151F", tags=("fixed-color",))
        if getattr(self, "eraser_button", None) is not None:
            self.eraser_button.update_label("消しゴム", self.draw_mode == "eraser")

    def pick_color(self, color):
        self.pen_color = color
        self.set_draw_mode("pen")

    def pan_drag(self, event):
        if not self.pan_origin:
            return
        x, y, start_x, start_y, zoom = self.pan_origin
        self.follow = False
        self.update_follow()
        self.center = self.clamped(start_x-(event.x-x)/zoom, start_y-(event.y-y)/zoom)
        self.request_draw()

    def start_straight_segment(self, _):
        if self.stroke is not None and self.straight_anchor is None:
            self.straight_anchor = len(self.stroke) - 1

    def end_straight_segment(self, _=None):
        if self.stroke is not None and self.straight_anchor is not None:
            self.stroke_corners.update((self.straight_anchor, len(self.stroke) - 1))
            self.straight_anchor = None

    def extend_stroke(self, event):
        if not self.stroke:
            return
        point = list(self.map_coords(event))
        if getattr(event, "state", 0) & 1:
            self.start_straight_segment(event)
            self.stroke[self.straight_anchor + 1:] = [point]
        else:
            self.end_straight_segment()
            if math.dist(point, self.stroke[-1]) * self.view_zoom() < 2:
                return
            self.stroke.append(point)
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        zoom = self.view_zoom()
        coords = [v for p in self.stroke for v in screen_point(*p, self.center, zoom, width, height)]
        c = self.canvas
        if not self.stroke_items:
            self.stroke_items = [c.create_line(*coords, fill="#10151F", width=7, capstyle="round",
                                               joinstyle="round"),
                                 c.create_line(*coords, fill=self.pen_color, width=4, capstyle="round",
                                               tags=("fixed-color",),
                                               joinstyle="round")]
        else:
            for item in self.stroke_items:
                c.coords(item, *coords)

    def clear_stroke_preview(self):
        for item in self.stroke_items:
            self.canvas.delete(item)
        self.stroke_items = []

    def show_route_limit(self):
        self.route_limit_until = perf_counter() + 3
        self.status.set(ROUTE_LIMIT_NOTICE)

    def remember_drawing(self, action):
        self.drawing_undo.append(action)
        if len(self.drawing_undo) > 50:
            del self.drawing_undo[0]

        def points(entry):
            kind, _, payload, *_ = entry
            if kind == "import":
                return sum(map(len, payload.values()))
            if kind == "clear":
                return sum(len(stroke["points"]) for stroke in payload)
            return len(payload["points"])

        retained = sum(map(points, self.drawing_undo))
        while retained > MAX_STROKES * MAX_POINTS:
            retained -= points(self.drawing_undo[0])
            del self.drawing_undo[0]

    def finish_stroke(self):
        self.end_straight_segment()
        points, self.stroke = self.stroke, None
        self.clear_stroke_preview()
        if len(self.drawings()) >= MAX_STROKES:
            self.show_route_limit()
            return
        stroke = new_stroke(points, self.pen_color, self.view_zoom(), self.stroke_corners)
        if stroke:
            self.drawings().append(stroke)
            self.remember_drawing(("add", self.region, stroke))
            self.drawings_changed()

    def erase_at(self, event):
        items = self.canvas.find_overlapping(event.x-4, event.y-4, event.x+4, event.y+4)
        hit = {item for item in items}
        for stroke_id, (shadow, line) in list(self.drawing_items.items()):
            if shadow in hit or line in hit:
                strokes = self.drawings()
                index = next((i for i, s in enumerate(strokes) if s["id"] == stroke_id), None)
                if index is not None:
                    self.remember_drawing(("delete", self.region, strokes[index], index))
                    del strokes[index]
                    self.drawings_changed()
                return

    def clear_drawings(self):
        strokes = self.drawings()
        if not strokes:
            return
        self.remember_drawing(("clear", self.region, list(strokes)))
        strokes.clear()
        self.drawings_changed()
        self.status.set("このマップの線を消去しました（Ctrl+Z で元に戻せます）")

    def undo_drawing(self):
        if not self.drawing_undo:
            self.status.set("元に戻せる描画操作はありません")
            return "break"
        action = self.drawing_undo.pop()
        kind, region = action[0], action[1]
        if kind == "import":
            for imported_region, ids in action[2].items():
                strokes = self.drawings(imported_region)
                strokes[:] = [stroke for stroke in strokes if stroke["id"] not in ids]
            self.drawings_changed()
            return "break"
        strokes = self.drawings(region)
        if kind == "add":
            strokes[:] = [s for s in strokes if s["id"] != action[2]["id"]]
        else:
            ids = {stroke["id"] for stroke in strokes}
            candidates = action[2] if kind == "clear" else [action[2]]
            missing = [stroke for stroke in candidates if stroke["id"] not in ids]
            capacity = max(0, MAX_STROKES - len(strokes))
            index = min(action[3], len(strokes)) if kind == "delete" else 0
            strokes[index:index] = missing[:capacity]
            if len(missing) > capacity:
                self.show_route_limit()
                self.status.set(f"ルートが上限に達したため、{len(missing) - capacity} 本のルートを復元できませんでした")
        self.drawings_changed()
        return "break"

    def drawings_changed(self):
        if getattr(self, "current_tab", None) == "routes":
            self.refresh_routes_ui()
        self.drawings_dirty = True
        self.route_geometry = None
        self.overlay_revision += 1
        self.schedule_save()
        self.request_draw()

    def draw_presets(self, width, height, zoom):
        c = self.canvas
        if not hasattr(self, "preset_map_item"):
            self.preset_map_item = c.create_image(0, 0, anchor="nw")
            c.tag_raise(self.preset_map_item, self.map_item)
        presets = self.shown_presets(self.region)
        if not presets:
            if self.preset_map_cache is not None or c.itemcget(self.preset_map_item, "image"):
                c.itemconfigure(self.preset_map_item, image="")
                self.preset_photo = None
            self.preset_map_cache = None
            return
        margin = PRESET_VIEW_MARGIN
        key = (self.region, width, height, zoom, tuple(map(id, presets)))
        cached = self.preset_map_cache
        if cached and key == cached[0]:
            dx = (cached[1][0] - self.center[0]) * zoom
            dy = (cached[1][1] - self.center[1]) * zoom
            if max(abs(dx), abs(dy)) <= margin - 2:
                c.coords(self.preset_map_item, round(dx) - margin, round(dy) - margin)
                return
        image = preset_route_layer(presets, self.center, zoom, width + 2 * margin, height + 2 * margin)
        self.preset_photo = ImageTk.PhotoImage(image, master=self.root)
        c.itemconfigure(self.preset_map_item, image=self.preset_photo)
        c.coords(self.preset_map_item, -margin, -margin)
        self.preset_map_cache = key, self.center

    def draw_drawings(self, screen, view=None):
        """把本区域的线画到画布上：深色描边 + 彩色主线 + 末端箭头，位于底图之上、点位之下。"""
        c = self.canvas
        cached = getattr(self, "route_geometry", None)
        if view is not None and cached and cached[0] == view and not self.drawings_dirty:
            return
        bounds_cache = getattr(self, "route_bounds", None)
        if self.drawings_dirty or not bounds_cache or bounds_cache[0] != self.region:
            bounds = []
            for stroke in self.drawings():
                points = stroke.get("points", ())
                if len(points) >= 2:
                    xs, ys = zip(*points)
                    bounds.append((stroke, (min(xs), min(ys)), (max(xs), max(ys))))
            bounds_cache = self.route_bounds = self.region, bounds
        width, height = view[-2:] if view is not None else (c.winfo_width(), c.winfo_height())
        strokes = {}
        for stroke, low, high in bounds_cache[1]:
            left, top = screen(*low)
            right, bottom = screen(*high)
            if right < -20 or bottom < -20 or left >= width + 20 or top >= height + 20:
                continue
            for i, (coords, arrow) in enumerate(clipped_route(stroke["points"], screen, width, height)):
                item_key = stroke["id"] if i == 0 else (stroke["id"], i)
                strokes[item_key] = coords, arrow, stroke["color"]
        if view is not None:
            self.route_geometry = view, strokes
        for stroke_id in list(self.drawing_items):
            if stroke_id not in strokes:
                for item in self.drawing_items.pop(stroke_id):
                    c.delete(item)
        for stroke_id, (coords, arrow, color) in strokes.items():
            if stroke_id not in self.drawing_items:
                shadow = c.create_line(*coords, fill="#10151F", width=7, capstyle="round", joinstyle="round",
                                       arrow=arrow, arrowshape=(14, 16, 7), tags=("drawing",))
                line = c.create_line(*coords, fill=color, width=4, capstyle="round",
                                     joinstyle="round", arrow=arrow, arrowshape=(12, 14, 5),
                                     tags=("drawing", "fixed-color"))
                self.drawing_items[stroke_id] = (shadow, line)
            else:
                for item in self.drawing_items[stroke_id]:
                    c.coords(item, *coords)
                    c.itemconfigure(item, arrow=arrow)
        for shadow, line in self.drawing_items.values():
            c.tag_raise(shadow, getattr(self, "preset_map_item", self.map_item))
            c.tag_raise(line, shadow)
        self.drawings_dirty = False

    def draw_trail(self, screen):
        """用深色描边提高轨迹在亮底图上的可见度。"""
        c = self.canvas
        points = [screen(*p) for p in self.trail]
        segments = max(0, len(points)-1)
        while len(self.trail_items) < segments:
            under = c.create_line(0, 0, 0, 0, width=px(5), capstyle="round")
            item = c.create_line(0, 0, 0, 0, width=px(3), capstyle="round")
            c.tag_lower(under, self.trail_items[0] if self.trail_items else self.ring)
            c.tag_lower(item, self.ring)
            self.trail_under_items.append(under)
            self.trail_items.append(item)
        for i, (under, item) in enumerate(zip(self.trail_under_items, self.trail_items)):
            shade = C.TRAIL[min(len(C.TRAIL) - 1, (i + 1) * len(C.TRAIL) // max(1, segments))]
            for line, fill in ((under, C.TRAIL_UNDER), (item, shade)):
                if i < segments:
                    c.coords(line, *points[i], *points[i+1])
                c.itemconfigure(line, fill=fill, state="normal" if i < segments else "hidden")

    def visible_pins(self, region, center, zoom, width, height, selected=None, padding=14):
        index = self.pois.get(region)
        extras = self.extra_points(region)
        done = self.store.done(region)
        filters = self.store.data["filters"]
        allowed = self.search_allowed_ids if region == self.region else None
        if index is None:
            index = POIIndex(())
        points = index.visible(center, zoom, width, height, filters, done,
                               self.hide_done.get(), extras, selected, allowed, padding,
                               kibo_filter=self.store.data["kibo_filter"])
        return points, done

    def draw_pins(self, screen, width, height, zoom):
        c = self.canvas
        points, done = self.visible_pins(self.region, self.center, zoom, width, height,
                                         self.selected, padding=px(14))
        # 按从上到下的顺序复用画布项。只在数量增加时调整层级，选中点始终在最上方。
        existing = iter(self.pin_items)
        self.pin_items = {}
        above = self.ring
        limit = pin_size_limit(zoom)
        c.itemconfigure(self.ring, state="hidden")
        for p in points:
            selected = p == self.selected
            photo = self.pin_image(p.category, p.id in done, None if selected else limit)
            item = next(existing, None)
            x, y = screen(p.x, p.y)
            if item is None:
                item = c.create_image(x, y, image=photo, tags=("pin",))
                c.tag_lower(item, above)
            else:
                c.coords(item, x, y)
                if c.itemcget(item, "image") != str(photo):
                    c.itemconfigure(item, image=photo)
            self.pin_items[item] = p
            above = item
            if selected:
                radius = max(13, photo.width() / 2)
                c.coords(self.ring, x-radius, y-radius, x+radius, y+radius)
                c.itemconfigure(self.ring, state="normal")
        for item in existing:
            c.delete(item)

    def cancel_timers(self, event):
        if event.widget is not self.root:
            return
        for name in ("poll_timer", "draw_timer", "save_pending", "migration_notice_timer",
                     "done_feedback_timer", "hotkey_hint_timer", "startup_style_timer",
                     "startup_guard_timer", "update_timer", "search_timer", "marker_undo_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                self.root.after_cancel(timer)
                setattr(self, name, None)

    def close(self):
        if self.lan:
            self.drain_lan_actions(128)
        # 记下当前区域的缩放（主窗口 + 悬浮窗），下次进入该区域时沿用
        if self.region in REGIONS:
            self.store.data["zooms"]["main"][self.region] = self.zoom
            self.store.data["zooms"]["overlay"][self.region] = self.overlay.settings["zoom"]
        if self.save_pending is not None:
            self.root.after_cancel(self.save_pending)
        if not self.flush_store() and not messagebox.askyesno(
                "終了", "進捗がまだ保存されていません（ファイルが使用中の可能性があります）。それでも終了しますか？", parent=self.root):
            return
        if self.lan:
            self.lan.stop(wait=False)
        if self.lan_start is not None:
            def stop_after_start(future):
                if not future.cancelled() and future.exception() is None:
                    future.result()[0].stop(wait=False)
            self.lan_start.add_done_callback(stop_after_start)
        try:
            save({**self.settings, "geometry": self.root.geometry(),
                  "zoom": round(self.zoom, 4), "region": self.choice, "last_region": self.region})
        except OSError:
            logging.exception("設定の保存に失敗しました")
        self.closed = True
        self.worker.stop.set()
        self.worker.cancel_asset_download()
        self.root.destroy()
