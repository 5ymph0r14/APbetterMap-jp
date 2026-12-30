"""小地图勾选识别。所有输入均用几何图形合成，不依赖下载的素材。"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PIL import Image

import app
from bsm import minimap_done as md
from bsm.locator import CENTER, Fix
from bsm.poi import Point
from bsm.store import UserStore, sanitize


FIX = Fix("fls", 3200, 2700, 1.74, .82, .13)


def target(kind="乌咪", x=57, y=-46, key="a"):
    return Point(key, kind, kind, FIX.x + x * FIX.scale, FIX.y + y * FIX.scale)


def glyph(kind):
    icon = np.zeros((48, 32, 4), np.uint8)
    white = (240, 240, 240, 255)
    if kind == "乌咪":
        cv2.rectangle(icon, (0, 12), (31, 47), white, -1)
        cv2.rectangle(icon, (10, 0), (21, 14), white, -1)
        cv2.circle(icon, (10, 23), 5, (0, 0, 0, 0), -1)
    else:
        cv2.fillConvexPoly(icon, np.int32([(16, 0), (31, 22), (15, 47), (0, 22)]), white)
        cv2.rectangle(icon, (13, 15), (17, 29), (0, 0, 0, 0), -1)
    return icon


def scene(*markers, scale=1, height=24):
    noise = np.random.default_rng(812).integers(55, 130, (55, 65, 3), np.uint8)
    frame = cv2.resize(noise, (310, 290))
    for point, mark in markers:
        x = CENTER[0] + round((point.x - FIX.x) / FIX.scale)
        y = CENTER[1] + round((point.y - FIX.y) / FIX.scale)
        w = round(height * 2 / 3)
        left, top = x - w // 2, y - height // 2
        roi = frame[top:top+height, left:left+w]
        icon = cv2.resize(glyph(point.category), (w, height), interpolation=cv2.INTER_AREA)
        alpha = icon[:, :, 3:] / 255
        roi[:] = roi * (1 - alpha) + 240 * alpha
        if not mark:
            continue
        x += round(height * .36)
        y += round(height * (.36 if mark != "above" else -.36))
        r = round(height * .24)
        cv2.circle(frame, (x, y), r, (41, 65, 35), -1, cv2.LINE_AA)
        color = (55, 218, 95) if mark == "green" else (250, 250, 250)
        if mark == "dot":
            cv2.circle(frame, (x, y), 2, color, -1)
        elif mark == "ring":
            cv2.circle(frame, (x, y), r - 1, color, 2, cv2.LINE_AA)
        elif mark == "slash":
            cv2.line(frame, (x-4, y+3), (x+4, y-3), color, 2, cv2.LINE_AA)
        elif mark == "cross":
            cv2.drawMarker(frame, (x, y), color, cv2.MARKER_TILTED_CROSS, 8, 2)
        elif mark == "vee":
            path = np.int32([(x-4, y-2), (x, y+2), (x+4, y-2)])
            cv2.polylines(frame, [path], False, color, 2, cv2.LINE_AA)
        else:
            path = np.int32([(x-round(r*.7), y), (x-round(r*.2), y+round(r*.47)),
                             (x+round(r*.7), y-round(r*.54))])
            cv2.polylines(frame, [path], False, color, round(height * .085), cv2.LINE_AA)
    return cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


class DetectionTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(md, "ICONS", folder))
        self.addCleanup(md.icon_templates.cache_clear)
        md.icon_templates.cache_clear()
        self.folder = folder
        (folder / "game").mkdir()
        Image.fromarray(glyph("乌咪")).save(folder / "game/mapnode_wumi.png")
        Image.fromarray(glyph("挑战")).save(folder / "challenge.png")

    def test_checked_icons_at_multiple_sizes_and_projected_offsets(self):
        a, b = target(), target("探索挑战", -64, 33, "b")
        fix = replace(FIX, x=FIX.x + 5, y=FIX.y - 3)
        for scale, height in ((1, 24), (.75, 24), (1.25, 28), (.5, 32)):
            with self.subTest(scale=scale, height=height):
                frame = scene((a, "check"), (b, "check"), scale=scale, height=height)
                self.assertEqual(md.detect(frame, fix, (a, b)), (a, b))

    def test_only_right_lower_check_counts(self):
        for kind in ("挑战", "乌咪"):
            point = target(kind)
            self.assertEqual(md.detect(scene((point, "green")), FIX, (point,)), (point,))
            for mark in (None, "dot", "ring", "slash", "cross", "vee", "above"):
                with self.subTest(kind=kind, mark=mark):
                    self.assertEqual(md.detect(scene((point, mark)), FIX, (point,)), ())

    def test_reject_wrong_kind_center_rim_unrelated_and_ambiguous_points(self):
        a = target("挑战")
        frame = scene((a, "check"))
        self.assertEqual(md.detect(frame, FIX, (a,)), (a,))
        self.assertEqual(md.detect(frame, FIX, (target(), target("宝箱"))), ())
        self.assertEqual(md.detect(frame, FIX, (target("挑战", x=73),)), ())
        conflict = target("探索挑战", 59, -46, "b")
        self.assertEqual(md.detect(frame, FIX, (a, conflict)), ())
        for x in (10, 105):
            point = target(x=x, y=0)
            self.assertEqual(md.detect(scene((point, "check")), FIX, (point,)), ())
        self.assertEqual(md.detect(frame, replace(FIX, scale=0), (a,)), ())

    def test_one_check_cannot_complete_two_overlapping_kinds(self):
        a, b = target(), target("挑战", 60, -46, "b")
        with (patch.object(md, "_find_icon", return_value=(210, 99, 24)),
              patch.object(md, "_check_center", side_effect=[(218, 107), (219, 106)])):
            self.assertEqual(md.detect(scene((a, "check")), FIX, (a, b)), ())

    def test_point_identity_follows_moving_player_not_nearest_point(self):
        monitor = md.MinimapDoneMonitor()
        a, b = target("挑战"), target("挑战", -25, 20, "b")
        points = (a, b)
        for i, dx in enumerate((0, 9, 18)):
            frame = scene((replace(a, x=a.x - dx * FIX.scale), "check"))
            fix = replace(FIX, x=FIX.x + dx * FIX.scale)
            hits = monitor.sample(.25 * i, frame, fix, points, 0)
            self.assertEqual(hits, (a,) if i == 2 else ())

    def test_missing_or_invalid_icons_and_flat_frames_are_safe(self):
        p = target()
        frame = scene((p, "check"))
        self.assertEqual(md.detect(np.full_like(frame, 135), FIX, (p,)), ())
        (self.folder / "game/mapnode_wumi.png").write_bytes(b"broken")
        md.icon_templates.cache_clear()
        self.assertEqual(md.detect(frame, FIX, (p,)), ())

    def test_live_worker_uses_only_three_consecutive_valid_foreground_samples(self):
        a = target()
        worker = app.LiveWorker(5, None)
        worker.special_kibo_enabled = False
        worker.minimap_targets = {FIX.region: (a,)}
        capture = Mock(window_snapshot=(1, None, None), client_key=None, circle=None,
                       circle_source="manual", is_foreground=True)
        tracker = Mock(visible=True, matchable=True, provisional=False)
        frame = scene((a, "check"))
        sequence = iter(["ok", "ok", "weak", "ok", "ok", "background", "ok", "ok",
                         "missing", "ok", "ok", "ok", "ok"])

        def grab(*args, **kwargs):
            step = next(sequence)
            capture.is_foreground = step != "background"
            tracker.provisional = step == "weak"
            tracker.step.return_value = FIX, "測定済み", "tracking"
            tracker.search_due.return_value = False
            return (scene((a, None)) if step == "missing" else frame), None

        capture.grab.side_effect = grab
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False] * 13 + [True]
        with (patch.object(app, "Tracker", return_value=tracker),
              patch.object(app, "SweepSampler"), patch.object(app, "estimate_heading"),
              patch.object(app, "perf_counter", side_effect=[i / 4 for i in range(13) for _ in range(3)])):
            worker.track(capture, Mock(levels={"fls": object()}), Mock())
        events = [payload for event, payload in worker.drain() if event == "minimap_done"]
        self.assertEqual(events, [(0, FIX, (a,), (a,), 2.75)])
        capture.grab_client.assert_not_called()


class CompletionTests(unittest.TestCase):
    def test_monitor_throttle_interrupts_and_target_replacement(self):
        a = target()
        points = (a,)
        tracker = md.MinimapDoneMonitor()
        with patch.object(md, "detect", return_value=(a,)) as detect:
            for t, token in ((0, 1), (.1, 1), (.3, 1), (.55, 2), (.8, 2), (2.3, 2), (2.6, 2)):
                self.assertEqual(tracker.sample(t, None, FIX, points, token), ())
            self.assertEqual(detect.call_count, 6)
            points = (a,)
            for t in (3, 3.3):
                self.assertEqual(tracker.sample(t, None, FIX, points, 2), ())
            self.assertEqual(tracker.sample(3.6, None, FIX, points, 2), points)
            self.assertEqual(tracker.sample(4, None, FIX, points, 2), ())

    def test_opt_in_saved_independently_of_reward_ocr(self):
        self.assertIs(sanitize({})["minimap_done"], False)
        self.assertIs(sanitize({"minimap_done": "true"})["minimap_done"], False)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "progress.json"
            store = UserStore(path)
            store.data.update(minimap_done=True, auto_done=False)
            store.save()
            saved = UserStore(path)
            self.assertTrue(saved.data["minimap_done"])
            self.assertFalse(saved.data["auto_done"])
