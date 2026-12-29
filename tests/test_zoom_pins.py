"""缩放只能改变图标的大小和视野，不能改变视野内点位的身份。"""
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import Mock, patch

from bsm import overlay, render
from bsm.poi import POIIndex, Point
from bsm.store import overlay_defaults


class ZoomPinsTests(unittest.TestCase):
    def test_neighbors_survive_wheel_in_both_directions(self):
        # 这两个点在旧版 1 倍时分属两格，放大一档却同属第 153 格。
        points = [Point(str(x), "箱", "宝箱", x, 4000) for x in (3034, 3053)]
        index = POIIndex(points)
        for zoom in (1, 1.16, 2, .25, .249, .08, .25, 1):
            with self.subTest(zoom=zoom):
                self.assertCountEqual(index.visible((3040, 4000), zoom, 500, 400, {}, set(), False),
                                      points)

    def test_dense_view_has_no_render_cutoff(self):
        points = [Point(str(i), "箱", "宝箱", i % 21 * 25, i // 21 * 25) for i in range(430)]
        index = POIIndex(points)
        self.assertCountEqual(index.visible((250, 250), 1, 700, 700, {}, set(), False), points)

    def test_filters_selection_and_search_in_overview(self):
        chest = Point("box", "箱", "宝箱", 100, 100)
        ore = Point("ore", "矿", "采集物", 101, 100)
        challenge = Point("done", "挑战", "挑战", 102, 100)
        marker = Point("mark", "标记", "自定义标记", 100, 100)
        outside = Point("far", "箱", "宝箱", 6000, 6000)
        index = POIIndex([chest, ore, challenge, outside])

        def show(**options):
            return index.visible((100, 100), .1, 500, 400, {}, {"done"}, True, [marker], **options)

        self.assertCountEqual(show(), [chest, marker])
        self.assertEqual(show(selected=challenge)[0], challenge)
        self.assertCountEqual(show(allowed_ids={"box", "done", "ore"}), [chest, ore])
        self.assertEqual(show(selected=marker, allowed_ids={"ore"}), [ore])

    def test_overlay_keeps_neighbors_and_draws_landmark_last(self):
        points = [Point("a", "箱", "宝箱", 250, 250), Point("b", "节点", "传送点", 251, 250)]
        index = POIIndex(points)
        window = overlay.OverlayWindow(None, overlay_defaults(), Mock())
        window.last_fix = "fls", (200, 200), None
        window.canvas, window.map_item = Mock(), 1

        def pins(region, center, zoom, width, height):
            return index.visible(center, zoom, width, height, {}, {"a"}, False), {"a"}

        with (patch.object(overlay, "viewport_image", return_value=None),
              patch.object(overlay.ImageTk, "PhotoImage"),
              patch.object(overlay, "pin", wraps=render.pin) as draw):
            for now, zoom in enumerate((.2, 1, .2), 1):
                window.settings["zoom"] = zoom
                draw.reset_mock()
                window.draw(now, 300, 300, False, {"fls": object()}, pins, 0)
                self.assertEqual([c.args[:2] for c in draw.call_args_list],
                                 [("宝箱", True), ("传送点", False)])
                image = render.pin(*draw.call_args_list[0].args)
                self.assertEqual(image.width, 10 if zoom == .2 else 21)

    def test_phone_draws_every_visible_pin_and_selected_last(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js unavailable")
        html = (Path(__file__).resolve().parents[1] / "bsm/web/index.html").read_text(encoding="utf-8")
        code = html[html.index("function drawPins("):html.index("function drawPlayer(")]
        harness = """
const assert = require("node:assert/strict");
const width = 700, height = 700;
const icons = new Map(), ICON_LIMIT = 10, expired = false, activePage = true;
const screen = () => [-16,0], category = () => ({group:"chest"}), iconPath = p => p.id;
const imageNeedsLoad = () => false, trimImages = () => {};
const drawn = [], ctx = {drawImage(img, x, y, w) { drawn.push([img.id, w]); },
  beginPath() {}, arc() {}, fill() {}, stroke() {}};
let zoom, hits, selected = "0";
const pois = Array.from({length:430}, (_, i) =>
  ({id:String(i), x:40 + i % 21 * 25, y:40 + Math.floor(i / 21) * 25}));
pois.unshift({id:"off", x:0, y:40}, {id:"edge", x:20, y:40});
for (const p of pois) icons.set(p.id, {image:{id:p.id, naturalWidth:26}});
for (zoom of [1, .24, 1.16]) {
  drawn.length = 0;
  drawPins();
  assert.equal(hits.length, 431);
  assert.equal(new Set(hits.map(p => p.id)).size, 431);
  assert.ok(hits.some(p => p.id === "edge") && !hits.some(p => p.id === "off"));
  assert.equal(drawn.length, hits.length);
  assert.deepEqual(drawn.at(-1), [selected, 26]);
  if (zoom < .25) assert.ok(drawn[0][1] > 0 && drawn[0][1] < 26);
}
"""
        subprocess.run([node, "-"], input=code + harness, encoding="utf-8",
                       creationflags=0x08000000, check=True)
