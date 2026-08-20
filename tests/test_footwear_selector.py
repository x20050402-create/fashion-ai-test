import unittest

from backend.ai.footwear import select_footwear


class FootwearSelectorTest(unittest.TestCase):
    def test_default_returns_s001_minimalist_sneakers(self) -> None:
        shoe = select_footwear("T恤", ["休闲"])

        self.assertEqual(shoe["shoe_id"], "S001")
        self.assertEqual(shoe["shoe_name"], "极简小白鞋")
        self.assertEqual(set(shoe), _shoe_fields())

    def test_s004_summer_dress_returns_sandals_before_regular_skirt_rule(self) -> None:
        shoe = select_footwear("连衣裙", ["夏季", "优雅"])

        self.assertEqual(shoe["shoe_id"], "S004")
        self.assertEqual(shoe["shoe_name"], "极简细带凉鞋")

    def test_s005_outerwear_returns_ankle_boots(self) -> None:
        shoe = select_footwear("大衣", "秋冬 通勤")

        self.assertEqual(shoe["shoe_id"], "S005")
        self.assertEqual(shoe["shoe_type"], "minimalist ankle boots")

    def test_s005_excludes_sporty_outerwear(self) -> None:
        shoe = select_footwear("外套", "运动 秋冬")

        self.assertEqual(shoe["shoe_id"], "S001")

    def test_s002_commute_returns_loafers(self) -> None:
        shoe = select_footwear("衬衫", ["通勤", "知性"])

        self.assertEqual(shoe["shoe_id"], "S002")
        self.assertEqual(shoe["shoe_color"], "black")

    def test_s003_regular_skirt_returns_ballet_flats(self) -> None:
        shoe = select_footwear("半身裙", "温柔")

        self.assertEqual(shoe["shoe_id"], "S003")
        self.assertEqual(shoe["shoe_color"], "neutral beige")

    def test_english_dress_and_vacation_matches_s004(self) -> None:
        shoe = select_footwear("dress", "vacation 清凉")

        self.assertEqual(shoe["shoe_id"], "S004")


def _shoe_fields() -> set[str]:
    return {
        "shoe_id",
        "shoe_name",
        "shoe_type",
        "shoe_color",
        "shoe_prompt",
        "shoe_lock",
    }


if __name__ == "__main__":
    unittest.main()
