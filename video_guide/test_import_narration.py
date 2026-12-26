"""Exercise word-time anchoring, skipped names and mismatched recordings."""

import unittest

from video_guide.import_narration import align


class AlignmentTests(unittest.TestCase):
    def test_timing_uses_seconds_instead_of_character_offsets(self):
        text="Welcome to the complete seller guide."
        words=text.split()
        recording={"duration":6,"words":[{"word":word,"start":n*.7,"end":n*.7+.4} for n,word in enumerate(words)]}
        aligned,coverage=align(text,recording)
        self.assertEqual(coverage,1)
        self.assertAlmostEqual(aligned[1]["time_start"],.7)
        self.assertAlmostEqual(aligned[-1]["time_end"],3.9)
        self.assertTrue(all(a["time_end"]<=b["time_start"] for a,b in zip(aligned,aligned[1:])))

    def test_unrecognized_product_name_is_interpolated_between_neighbors(self):
        text="one two three four five VERA seven eight nine ten"
        recording={"duration":10,"words":[{"word":word,"start":n,"end":n+.6} for n,word in enumerate(text.split()) if word!="VERA"]}
        aligned,coverage=align(text,recording)
        self.assertEqual(coverage,.9)
        self.assertEqual(aligned[5]["text"],"vera")
        self.assertGreaterEqual(aligned[5]["time_start"],4.6)
        self.assertLessEqual(aligned[5]["time_end"],6)

    def test_different_recording_is_rejected(self):
        with self.assertRaisesRegex(ValueError,"does not match"):
            align("the seller guide",{"duration":2,"words":[{"word":"unrelated","start":0,"end":1}]})


if __name__=="__main__":
    unittest.main()
