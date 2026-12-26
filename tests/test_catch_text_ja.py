import unittest

from bsm.automark import classify_toasts, parse_exp

from bsm.kibo_catch import (CATCH_KEYWORDS, NON_CATCH_BOT_KEYWORDS, NON_CATCH_HEADER_KEYWORDS,
                             PREFIX_KEYS, PREFIX_PATTERN)


class JapaneseCatchTextTests(unittest.TestCase):
    def test_japanese_prefix_maps_to_stored_key(self):
        match = PREFIX_PATTERN.search("73/90異彩ピカリン")
        self.assertEqual(match.group(1), "異彩")
        self.assertEqual(PREFIX_KEYS.get(match.group(1), match.group(1)), "异色")
        self.assertEqual(match.group(3), "ピカリン")
        named = PREFIX_PATTERN.search("74/90星彩のアルマロ")
        self.assertEqual((named.group(1), named.group(2), named.group(3)), ("星彩", "の", "アルマロ"))
        self.assertEqual(PREFIX_PATTERN.search("异色阿尔玛洛").group(3), "阿尔玛洛")
        self.assertEqual(PREFIX_PATTERN.search("星彩ピカリン").group(1), "星彩")

    def test_japanese_bottom_buttons_are_catch_keywords(self):
        for text in ("お別れ小屋詳細確認", "空白部分をタップ"):
            self.assertTrue(any(k in text for k in CATCH_KEYWORDS), text)

    def test_japanese_hut_and_feeding_screens_are_excluded(self):
        hut_bottom = "キボを長押しするとドラッグして位置を変更できる20キボ小屋総合評価お別れ整理"
        self.assertTrue(any(k in hut_bottom for k in NON_CATCH_BOT_KEYWORDS))
        for header in ("キボ小屋", "キボ餌やり", "設備管理"):
            self.assertTrue(any(k in header for k in NON_CATCH_HEADER_KEYWORDS), header)

    def test_japanese_catch_bottom_is_not_excluded(self):
        catch_bottom = "お別れ小屋詳細確認空白部分をタップ"
        self.assertFalse(any(k in catch_bottom for k in NON_CATCH_BOT_KEYWORDS))

    def test_japanese_exp_badge(self):
        self.assertEqual(parse_exp(["60", "LEVEL", "星識レベル", "6970/7000"]), (6970, 7000))
        self.assertEqual(parse_exp("60 星 識 レ ベ ル 6970/7000"), (6970, 7000))
        self.assertEqual(parse_exp("星識レベル"), None)
        self.assertTrue(any(k in "星識レベル6970/7000" for k in NON_CATCH_BOT_KEYWORDS))

    def test_japanese_astraxiom_toast(self):
        for text in ("星の律動・芽吹の谷", "星の律動・都市国家フリス x1", "星 の 律 動 ・ 芽 吹 の 谷", "星律動·芽吹の谷"):
            self.assertEqual(classify_toasts(text), "astraxiom", text)

    def test_japanese_chest_toasts(self):
        self.assertEqual(classify_toasts("精巧な貝殻 x2 精巧な貝殻。シャルル村ではアイテム交換の証として使用されている。"),
                         "puzzle_loot")
        for text in ("結晶の霊薬 x1", "特殊なステラカード x1", "元素の砂 x3"):
            self.assertEqual(classify_toasts(text), "chest", text)

    def test_japanese_reading_toast(self):
        for text in ("書籍を獲得 森番日誌 I クイック閲覧", "書籍を獲得森番日誌", "Iクイック閲覧"):
            self.assertEqual(classify_toasts(text), "reading", text)

    def test_japanese_puzzle_loot_toast(self):
        for text in ("潮水のエコー・蛍x1", "荊棘を破る者・蛍 x1", "潮水のエコー·蛍x1", "繊維x1 潮水のエコー.蛍x1", "潮水のエコー・爍x1"):
            self.assertEqual(classify_toasts(text), "puzzle_loot", text)


if __name__ == "__main__":
    unittest.main()
