import unittest

from app.searchtext import (
    digits_to_words,
    expand_abbreviations,
    fuzzy_similarity,
    number_to_digits,
    phonetic_key,
    search_variants,
    similarity,
)


class SearchTextTests(unittest.TestCase):
    def test_number_conversion_handles_words_digits_and_attached_tokens(self):
        self.assertEqual(number_to_digits("ba thang hai"), "3 thang 2")
        self.assertEqual(number_to_digits("quoc lo mot a"), "quoc lo 1a")
        self.assertEqual(
            number_to_digits("hem mot51 29 lien khu 4 5"),
            "hem 151 29 lien khu 4 5",
        )
        self.assertEqual(digits_to_words("3 thang 2"), "ba thang hai")
        self.assertEqual(digits_to_words("quoc lo 1a"), "quoc lo mot a")

    def test_abbreviations_and_variants(self):
        self.assertEqual(expand_abbreviations("ql1a"), "quoc lo 1a")
        self.assertEqual(expand_abbreviations("tp hcm"), "thanh pho hcm")
        variants = search_variants("Đường 3 Tháng 2")
        self.assertIn("duong 3 thang 2", variants)
        self.assertIn("duong ba thang hai", variants)
        self.assertEqual(variants, tuple(dict.fromkeys(variants)))

    def test_phonetic_key_merges_common_confusions(self):
        self.assertEqual(phonetic_key("trường chinh"), phonetic_key("chường chinh"))
        self.assertEqual(phonetic_key("sài gòn"), phonetic_key("xài gòn"))
        self.assertEqual(phonetic_key("rạch giá"), phonetic_key("gạch giá"))
        self.assertEqual(phonetic_key("phú"), phonetic_key("fú"))

    def test_similarity_rewards_typos_and_token_order(self):
        self.assertGreater(similarity("truong chinh", "truong chihn"), 80)
        self.assertGreater(similarity("nguyen van cu", "van nguyen cu"), 80)
        self.assertGreaterEqual(
            fuzzy_similarity("truong tieu hoc an", "truong tieu hoc thanh an"),
            similarity("truong tieu hoc an", "truong tieu hoc thanh an"),
        )


if __name__ == "__main__":
    unittest.main()
