import json
import tempfile
import unittest
from pathlib import Path

from bsm.kibo_attributes import (ATTRIBUTE_ORDER, ICON_DIR, PET_ATTRIBUTES, clean_filter, default_filter, filter_key,
                                 icon_key, kibo_matches, load_attributes, load_icon)
from bsm.poi import POIIndex, Point, capture_pets, shown
from bsm.store import defaults

TABLE = {"1": frozenset({"火"}), "2": frozenset({"火", "風"}), "3": frozenset({"水"})}


def kibo(*pets, category="可捕捉奇波"):
    return Point("p" + "-".join(pets), "キボ", category, 0, 0, tuple(pets))


def on(*off, single_only=False):
    return {"enabled": True, "single_only": single_only, "off": list(off)}


class KiboAttributeTests(unittest.TestCase):
    def test_bundled_data(self):
        self.assertEqual(ATTRIBUTE_ORDER, ("火", "風", "地", "木", "氷", "水", "雷", "光", "闇"))
        self.assertGreater(len(PET_ATTRIBUTES), 100)
        self.assertTrue(all(1 <= len(a) <= 2 and a <= set(ATTRIBUTE_ORDER) for a in PET_ATTRIBUTES.values()))

    def test_disabled_filter_shows_everything(self):
        for kibo_filter in (None, default_filter(), {"enabled": False, "single_only": True, "off": list("火風水")}):
            self.assertTrue(kibo_matches(kibo("99"), kibo_filter, TABLE))
            self.assertTrue(kibo_matches(kibo("1"), kibo_filter, TABLE))

    def test_any_attribute_matches(self):
        everything_but_fire = [a for a in ATTRIBUTE_ORDER if a != "火"]
        self.assertTrue(kibo_matches(kibo("1"), on(*everything_but_fire), TABLE))
        self.assertTrue(kibo_matches(kibo("2"), on(*everything_but_fire), TABLE))
        self.assertFalse(kibo_matches(kibo("3"), on(*everything_but_fire), TABLE))

    def test_single_only_skips_dual_attribute(self):
        self.assertTrue(kibo_matches(kibo("1"), on(single_only=True), TABLE))
        self.assertFalse(kibo_matches(kibo("2"), on(single_only=True), TABLE))

    def test_point_with_several_kibo_needs_one_match(self):
        only_water = on(*[a for a in ATTRIBUTE_ORDER if a != "水"])
        self.assertTrue(kibo_matches(kibo("1", "3"), only_water, TABLE))
        self.assertFalse(kibo_matches(kibo("1", "2"), only_water, TABLE))

    def test_all_off_or_unknown_hides(self):
        self.assertFalse(kibo_matches(kibo("1"), on(*ATTRIBUTE_ORDER), TABLE))
        self.assertFalse(kibo_matches(kibo("99"), on(), TABLE))
        self.assertFalse(kibo_matches(kibo(), on(), TABLE))

    def test_other_categories_are_not_filtered(self):
        self.assertTrue(kibo_matches(kibo("1", category="奇波候选出生位置"), on(*ATTRIBUTE_ORDER), TABLE))
        self.assertTrue(shown(kibo(category="宝箱"), {}, on(*ATTRIBUTE_ORDER)))

    def test_clean_filter(self):
        self.assertEqual(clean_filter(None), default_filter())
        self.assertEqual(clean_filter({"enabled": True, "single_only": "x", "off": ["火", 1, "火", ""]}),
                         {"enabled": True, "single_only": False, "off": ["火"]})
        self.assertEqual(defaults()["kibo_filter"], default_filter())
        self.assertIsNone(filter_key(default_filter()))
        self.assertNotEqual(filter_key(on("火")), filter_key(on("風")))

    def test_load_attributes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.json"
            path.write_text(json.dumps({"属性": ["火", "水"], "キボ": {
                "1": {"属性": ["火", "謎"]}, "2": {"属性": []}, "3": "壊れた行"}}), encoding="utf-8")
            self.assertEqual(load_attributes(path), (("火", "水"), {"1": frozenset({"火"})}))
            self.assertEqual(load_attributes(Path(folder) / "none.json")[1], {})

    def test_capture_pets_and_index(self):
        self.assertEqual(capture_pets({"capture": {"entries": [{"petId": "1"}, {"petId": 2}, {"petId": "1"}, {}]}}),
                         ("1", "2"))
        self.assertEqual(capture_pets({}), ())
        fire, water = Point("a", "A", "可捕捉奇波", 10, 10, ("500001",)), Point("b", "B", "宝箱", 12, 12)
        index = POIIndex([fire, water])
        none_on = on(*ATTRIBUTE_ORDER)
        self.assertEqual([p for p, *_ in index.nearby(10, 10, {"可捕捉奇波": True}, set())], [fire, water])
        self.assertEqual([p for p, *_ in index.nearby(10, 10, {"可捕捉奇波": True}, set(), kibo_filter=none_on)],
                         [water])
        self.assertEqual(index.visible((10, 10), 1, 200, 200, {"可捕捉奇波": True}, set(), False,
                                       kibo_filter=none_on), [water])

    @unittest.skipUnless(ICON_DIR.is_dir(), "属性アイコンがありません")
    def test_icons(self):
        for attribute in ATTRIBUTE_ORDER:
            key = icon_key(attribute)
            self.assertTrue(key, attribute)
            self.assertEqual(load_icon(key).size, (21, 21))
        self.assertEqual(icon_key("謎"), "")
        self.assertIsNone(load_icon("element:謎"))


if __name__ == "__main__":
    unittest.main()
