"""Draai met: /usr/bin/python3 -m unittest"""
import tempfile
import unittest
from pathlib import Path

import footselect as fs


class FilesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def add(self, *names):
        for name in names:
            (self.folder / name).touch()

    def left(self):
        return {p.name for p in self.folder.iterdir()}

    def test_trashes_only_marked_photos_with_their_raw(self):
        self.add("a.JPG", "a.CR2", "b.jpg", "b.cr2", "c.JPG", "c.CR2")
        done, errors = fs.trash_photos(self.folder, {"a.JPG", "b.jpg"}, Path.unlink)
        self.assertEqual((done, errors), ({"a.JPG", "b.jpg"}, []))
        self.assertEqual(self.left(), {"c.JPG", "c.CR2"})

    def test_raw_stays_when_another_kept_photo_uses_it(self):
        self.add("a.jpg", "a.png", "a.CR2")
        fs.trash_photos(self.folder, {"a.png"}, Path.unlink)
        self.assertEqual(self.left(), {"a.jpg", "a.CR2"})

    def test_failed_raw_keeps_the_photo(self):
        self.add("a.jpg", "a.CR2")

        def fail(_path):
            raise OSError("geen prullenbak")

        done, errors = fs.trash_photos(self.folder, {"a.jpg"}, fail)
        self.assertEqual((done, len(errors)), (set(), 1))
        self.assertEqual(self.left(), {"a.jpg", "a.CR2"})

    def test_marks_round_trip_and_cleanup(self):
        fs.save_marks(self.folder, {"a.jpg"})
        self.assertEqual(fs.load_marks(self.folder), {"a.jpg"})
        fs.save_marks(self.folder, set())
        self.assertEqual(self.left(), set())

    def test_broken_marks_file_is_ignored(self):
        (self.folder / fs.MARKS_FILE).write_text("{kapot")
        self.assertEqual(fs.load_marks(self.folder), set())


if __name__ == "__main__":
    unittest.main()
