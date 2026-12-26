"""A recording must identify the recipe snapshot it actually executed."""

import json
import unittest
from unittest.mock import patch

from video_guide.capture import fingerprint


class RecipeSnapshotTest(unittest.TestCase):
    def test_editing_recipe_file_does_not_relabel_an_in_progress_recording(self):
        chapter = {"id": "test-scene", "route": "/", "shots": [{"view": "form"}]}
        loaded = {"test-scene": {"views": {"form": {"actions": [{"op": "pause", "ms": 100}]}}}}
        edited = {"test-scene": {"views": {"form": {"actions": [{"op": "pause", "ms": 200}]}}}}
        original_signature = fingerprint(chapter, loaded)
        with patch("pathlib.Path.read_text", return_value=json.dumps(edited)):
            self.assertEqual(fingerprint(chapter, loaded), original_signature)
            self.assertNotEqual(fingerprint(chapter), original_signature)


if __name__ == "__main__":
    unittest.main()
