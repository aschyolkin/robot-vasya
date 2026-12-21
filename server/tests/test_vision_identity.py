import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
from server.vision_service.identity import FaceGallery


class GalleryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with patch.dict("sys.modules", cv2=MagicMock()):
            self.gallery = FaceGallery(Path("unused"), Path(self.tmp.name) / "private" / "gallery.json")
        self.a = np.eye(128, dtype=np.float32)[0]
        self.b = np.eye(128, dtype=np.float32)[1]

    def test_register_identify_delete(self):
        self.assertIsNone(self.gallery.identify(self.a))
        self.gallery.enroll("аня", self.a)
        self.assertEqual(self.gallery.identify(self.a), "Аня")
        self.assertIsNone(self.gallery.identify(self.b))
        self.assertEqual(self.gallery.path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.gallery.forget("АНЯ"))
        self.assertIsNone(self.gallery.identify(self.a))

    def test_ambiguous_and_invalid(self):
        self.gallery.enroll("Один", self.a)
        self.gallery.enroll("Другой", self.a)
        self.assertIsNone(self.gallery.identify(self.a))
        for vector in (np.zeros(128), np.full(128, np.nan), np.ones(127)):
            with self.assertRaises(ValueError):
                self.gallery.enroll("Тест", vector)

    def test_legacy_lowercase_key_can_be_removed(self):
        import json
        self.gallery.path.parent.mkdir()
        self.gallery.path.write_text(json.dumps({"ирина": self.a.tolist()}))
        self.assertTrue(self.gallery.forget("Ирина"))
        self.assertIsNone(self.gallery.identify(self.a))
