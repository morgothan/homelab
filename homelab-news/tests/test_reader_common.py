import unittest

import reader_common as rc


class ReaderCommonTests(unittest.TestCase):
    def test_record_date_rejects_impossible_date(self):
        self.assertEqual(
            rc.record_date({"date": "2026-13-45", "built_at": "2026-11-28T03:00:00+00:00"}),
            "2026-11-27")

    def test_record_date_prefers_valid_date(self):
        self.assertEqual(rc.record_date({"date": "2026-11-01"}), "2026-11-01")

    def test_eastern_date_handles_z_and_naive(self):
        self.assertEqual(rc.eastern_date("2026-11-28T03:00:00Z"), "2026-11-27")
        self.assertEqual(rc.eastern_date("2026-11-28T03:00:00"), "2026-11-27")
        self.assertEqual(rc.eastern_date("nope"), "")

    def test_valid_date(self):
        self.assertFalse(rc.valid_date("2026-02-29"))
        self.assertTrue(rc.valid_date("2024-02-29"))
        self.assertFalse(rc.valid_date("2026-1-01"))
        self.assertFalse(rc.valid_date(None))

    def test_clamp_and_offset(self):
        self.assertEqual(rc.clamp("x", 1, 50), 1)
        self.assertEqual(rc.clamp(999, 1, 50), 50)
        self.assertEqual(rc.offset(-5), 0)

    def test_clean_empty_non_strings(self):
        self.assertEqual(rc.clean(False, 10), "")
        self.assertEqual(rc.clean([], 10), "")
        self.assertEqual(rc.clean(0, 10), "0")
        self.assertEqual(rc.clean(None, 10), "")

    def test_cache_headers(self):
        self.assertEqual(rc.cache_headers(None), {"Cache-Control": "no-store"})
        self.assertEqual(rc.cache_headers(300), {"Cache-Control": "max-age=300"})


if __name__ == "__main__":
    unittest.main()
