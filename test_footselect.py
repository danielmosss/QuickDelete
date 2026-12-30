"""Draai met: /usr/bin/python3 -m unittest"""
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_marks_of_older_versions_are_taken_over(self):
        (self.folder / fs.OLD_MARKS_FILE).write_text('["a.jpg"]')
        self.assertEqual(fs.load_marks(self.folder), {"a.jpg"})
        self.assertEqual(self.left(), {fs.MARKS_FILE})

    def test_broken_marks_file_is_ignored(self):
        (self.folder / fs.MARKS_FILE).write_text("{kapot")
        self.assertEqual(fs.load_marks(self.folder), set())

    def test_own_trash_keeps_both_files_with_the_same_name(self):
        data = self.folder / "data"
        photo = self.folder / "mijn foto é.png"
        with mock.patch.dict(os.environ, HOST_XDG_DATA_HOME=str(data)):
            for content in ("een", "twee"):
                photo.write_text(content)
                fs.move_to_home_trash(photo)
        self.assertFalse(photo.exists())
        self.assertEqual((data / "Trash/files/mijn foto é.png").read_text(), "een")
        self.assertEqual((data / "Trash/files/mijn foto é.2.png").read_text(), "twee")
        info = (data / "Trash/info/mijn foto é.2.png.trashinfo").read_text()
        self.assertIn("mijn%20foto%20%C3%A9.png\n", info)

    def test_failed_own_trash_leaves_no_traces(self):
        data = self.folder / "data"
        self.add("a.jpg")
        with mock.patch.dict(os.environ, HOST_XDG_DATA_HOME=str(data)), \
                mock.patch.object(fs.shutil, "move", side_effect=OSError("vol")):
            with self.assertRaises(OSError):
                fs.move_to_home_trash(self.folder / "a.jpg")
        self.assertTrue((self.folder / "a.jpg").exists())
        self.assertEqual(list((data / "Trash/info").iterdir()), [])

    def test_portrait_thumbnail_is_rotated(self):
        pixbuf = fs.GdkPixbuf.Pixbuf.new(fs.GdkPixbuf.Colorspace.RGB, False, 8, 160, 120)
        _ok, thumb = pixbuf.save_to_bufferv("jpeg", [], [])
        # EXIF: hoofd-IFD met Orientation=6, tweede IFD met plek en grootte van de thumbnail.
        def entry(tag, kind, value):
            return struct.pack("<HHII", tag, kind, 1, value)
        tiff = (b"II*\0" + struct.pack("<I", 8)
                + struct.pack("<H", 1) + entry(0x0112, 3, 6) + struct.pack("<I", 26)
                + struct.pack("<H", 2) + entry(0x0201, 4, 56) + entry(0x0202, 4, len(thumb)) + struct.pack("<I", 0)
                + thumb)
        app1 = b"Exif\0\0" + tiff
        path = self.folder / "staand.jpg"
        path.write_bytes(b"\xff\xd8\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9")
        texture = fs.load_thumbnail(path)
        self.assertEqual((texture.get_width(), texture.get_height()), (120, 160))


class LessonTest(unittest.TestCase):
    def test_only_the_expected_action_moves_on(self):
        lesson = fs.Lesson()
        self.assertFalse(lesson.do("mark"))
        for action in ("next", "mark", "mark", "undo", "done"):
            self.assertTrue(lesson.do(action))
        self.assertEqual((lesson.step, lesson.trashed, lesson.marked), (4, [1], []))
        self.assertFalse(lesson.do("done"))


if __name__ == "__main__":
    unittest.main()
