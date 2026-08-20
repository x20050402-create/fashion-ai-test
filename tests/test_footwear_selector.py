import unittest

from backend.ai.footwear import select_footwear


class FootwearSelectorTest(unittest.TestCase):
    def test_returns_s001_minimalist_sneakers_for_default_case(self) -> None:
        self._assert_s001(select_footwear("T恤", ["休闲"]))

    def test_returns_s001_for_summer_dress(self) -> None:
        self._assert_s001(select_footwear("连衣裙", ["夏季", "优雅"]))

    def test_returns_s001_for_outerwear(self) -> None:
        self._assert_s001(select_footwear("大衣", "秋冬 通勤"))

    def test_returns_s001_for_sporty_outerwear(self) -> None:
        self._assert_s001(select_footwear("外套", "运动 秋冬"))

    def test_returns_s001_for_commute_shirt(self) -> None:
        self._assert_s001(select_footwear("衬衫", ["通勤", "知性"]))

    def test_returns_s001_for_regular_skirt(self) -> None:
        self._assert_s001(select_footwear("半身裙", "温柔"))

    def test_returns_s001_for_english_dress_and_vacation(self) -> None:
        self._assert_s001(select_footwear("dress", "vacation 清凉"))

    def _assert_s001(self, shoe: dict[str, str]) -> None:
        self.assertEqual(shoe["shoe_id"], "S001")
        self.assertEqual(shoe["shoe_name"], "极简小白鞋")
        self.assertEqual(set(shoe), _shoe_fields())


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
