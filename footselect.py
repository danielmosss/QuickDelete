#!/usr/bin/python3
"""QuickDelete: markeer JPEG/PNG + Canon CR2 paren en gooi ze pas aan het eind weg."""
from __future__ import annotations

import json
import math
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject, Graphene, Gsk, Gtk, Pango  # noqa: E402

EXTENSIONS = {".jpg", ".jpeg", ".png"}
MARKS_FILE = ".QuickDelete_Cache.json"
OLD_MARKS_FILE = ".foto-uitzoeken.json"  # tot en met versie 1.8
MAX_SIZE = 2560  # grootste zijde waarop een foto wordt getoond
CSS = """
.tag { background: #c43a43; color: white; border-radius: 5px; padding: 1px 7px; font-size: 0.85em; }
.big-tag { font-size: 1.2em; font-weight: bold; padding: 6px 14px; margin: 16px; }
.marked { opacity: 0.4; }
.stage { background: #111418; }
.help { font-weight: bold; font-size: 1.1em; }
.toast { background: #2f9e63; color: white; border-radius: 99px; padding: 10px 22px; margin: 28px; font-weight: bold; }
.practice { background: radial-gradient(circle at center, #21424b, #111418 90%); }
.lesson { padding: 22px 32px 26px; }
.key { font-size: 1.15em; font-weight: bold; padding: 10px 22px; border-bottom: 4px solid alpha(black, 0.45);
       animation: nudge 1.4s ease-in-out infinite; }
@keyframes nudge { 50% { transform: translateY(-4px); } }
.dot { min-width: 9px; min-height: 9px; border-radius: 9px; background: alpha(currentColor, 0.25); transition: all 250ms; }
.dot.on { background: #56b9c6; min-width: 24px; }
.splash { background: radial-gradient(circle at center, #21424b, #111418 65%); }
"""


# --- Bestanden ---------------------------------------------------------------

def list_images(folder: Path) -> list[str]:
    return sorted((p.name for p in folder.iterdir()
                   if p.is_file() and p.suffix.lower() in EXTENSIONS), reverse=True)


def load_marks(folder: Path) -> set[str]:
    try:
        if (folder / OLD_MARKS_FILE).exists() and not (folder / MARKS_FILE).exists():
            os.rename(folder / OLD_MARKS_FILE, folder / MARKS_FILE)
        return set(json.loads((folder / MARKS_FILE).read_text()))
    except (OSError, ValueError, TypeError):
        return set()


def save_marks(folder: Path, names: set[str]) -> None:
    target = folder / MARKS_FILE
    if not names:
        target.unlink(missing_ok=True)
        return
    temp = folder / (MARKS_FILE + ".tmp")
    temp.write_text(json.dumps(sorted(names)))
    os.replace(temp, target)


def raw_files(folder: Path, name: str, kept: set[str]) -> list[Path]:
    """De CR2 bij deze foto, tenzij een foto die blijft (IMG_1.png naast IMG_1.jpg) hem ook gebruikt."""
    stem = Path(name).stem
    if any(Path(other).stem == stem for other in kept):
        return []
    return [p for p in (folder / (stem + ".CR2"), folder / (stem + ".cr2")) if p.is_file()]


def trash_photos(folder: Path, marked: set[str], trash) -> tuple[set[str], list[str]]:
    """Gooi de gemarkeerde foto's + CR2 weg. Geeft (weggegooide namen, foutmeldingen) terug."""
    kept = set(list_images(folder)) - marked
    done, errors = set(), []
    for name in sorted(marked):
        try:
            # Eerst de CR2: mislukt die, dan blijft de foto gemarkeerd en kun je het opnieuw proberen.
            for path in [*raw_files(folder, name, kept), folder / name]:
                if path.exists():
                    trash(path)
            done.add(name)
        except (OSError, GLib.Error) as e:
            errors.append(f"{name}: {getattr(e, 'message', None) or e}")
    return done, errors


def move_to_trash(path: Path) -> None:
    try:
        Gio.File.new_for_path(str(path)).trash()
    except GLib.Error:
        # De trash portal weigert o.a. op Btrfs: https://github.com/flatpak/xdg-desktop-portal/issues/2052
        move_to_home_trash(path)


def move_to_home_trash(path: Path) -> None:
    """Zet een bestand zelf in de prullenbak, volgens de freedesktop.org Trash-specificatie."""
    # In een Flatpak wijst XDG_DATA_HOME naar de map van de app zelf, niet naar die van de gebruiker.
    data = os.environ.get("HOST_XDG_DATA_HOME") or (
        Path.home() / ".local/share" if "FLATPAK_ID" in os.environ else GLib.get_user_data_dir())
    files, infos = Path(data, "Trash/files"), Path(data, "Trash/info")
    for folder in (files.parent, files, infos):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    number = 1
    while True:
        name = path.name if number == 1 else f"{path.stem}.{number}{path.suffix}"
        target, info = files / name, infos / f"{name}.trashinfo"
        number += 1
        if os.path.lexists(target):
            continue
        try:
            with info.open("x") as f:  # "x" reserveert de naam
                f.write(f"[Trash Info]\nPath={quote(str(path))}\nDeletionDate={datetime.now():%Y-%m-%dT%H:%M:%S}\n")
            break
        except FileExistsError:
            continue
    try:
        shutil.move(path, target)
    except OSError:
        if path.exists():  # het origineel staat er nog, dus ruim de halve kopie op
            target.unlink(missing_ok=True)
            info.unlink()
        raise


def embedded_thumbnail(source: Path) -> tuple[bytes, int] | None:
    """Lees de kleine JPEG-preview en de draairichting uit EXIF zonder de 24MP-foto te decoderen."""
    with source.open("rb") as f:
        data = f.read(256 * 1024)
    if data[:2] != b"\xff\xd8":
        return None
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        pos += 2
        length = int.from_bytes(data[pos:pos + 2], "big")
        if marker == 0xE1 and data[pos + 2:pos + 8] == b"Exif\x00\x00":
            tiff = data[pos + 8:pos + length]
            order = "little" if tiff[:2] == b"II" else "big"

            def number(offset, size):
                return int.from_bytes(tiff[offset:offset + size], order)

            def read_ifd(offset):
                count = number(offset, 2)
                tags = {}
                for entry in range(offset + 2, offset + 2 + count * 12, 12):
                    size = 2 if number(entry + 2, 2) == 3 else 4  # type 3 = SHORT
                    tags[number(entry, 2)] = number(entry + 8, size)
                return tags, number(offset + 2 + count * 12, 4)

            main, second = read_ifd(number(4, 4))
            fields = read_ifd(second)[0] if second else {}
            start, size = fields.get(0x0201), fields.get(0x0202)
            if start and size:
                thumb = tiff[start:start + size]
                if thumb[:2] == b"\xff\xd8":
                    return thumb, main.get(0x0112, 1)
        pos += length
    return None


# --- Afbeeldingen laden (draait in threads) ----------------------------------

def to_texture(pixbuf: GdkPixbuf.Pixbuf) -> Gdk.Texture:
    fmt = Gdk.MemoryFormat.R8G8B8A8 if pixbuf.get_has_alpha() else Gdk.MemoryFormat.R8G8B8
    return Gdk.MemoryTexture.new(pixbuf.get_width(), pixbuf.get_height(), fmt,
                                 pixbuf.read_pixel_bytes(), pixbuf.get_rowstride())


def load_scaled(path: Path, size: int) -> Gdk.Texture:
    _format, width, height = GdkPixbuf.Pixbuf.get_file_info(str(path))
    if max(width, height) > size:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True)
    else:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(path))
    return to_texture(pixbuf.apply_embedded_orientation() or pixbuf)


def load_thumbnail(path: Path) -> Gdk.Texture:
    found = embedded_thumbnail(path)
    if found:
        try:
            loader = GdkPixbuf.PixbufLoader()
            loader.write(found[0])
            loader.close()
            pixbuf = loader.get_pixbuf()
            pixbuf.remove_option("orientation")  # nieuwe GdkPixbuf zet hier zelf al "1", set_option weigert dan
            pixbuf.set_option("orientation", str(found[1]))
            return to_texture(pixbuf.apply_embedded_orientation() or pixbuf)
        except GLib.Error:
            pass  # kapotte preview: gebruik de foto zelf
    return load_scaled(path, 160)


# --- Startanimatie -----------------------------------------------------------

def progress(t: float, start: float, duration: float) -> float:
    return min(max((t - start) / duration, 0), 1)


def ease_out(p: float) -> float:
    return 1 - (1 - p) ** 3


def settle(p: float) -> float:
    """Schiet iets door en veert terug."""
    return 1 + 2.2 * (p - 1) ** 3 + 1.2 * (p - 1) ** 2


class Drawing(Gtk.Widget):
    """Gedeeld tekenwerk voor de startanimatie en de uitleg."""

    @staticmethod
    def shape(snap, x, y, w, h, radius, color, shadow=False):
        outline = Gsk.RoundedRect()
        outline.init_from_rect(Graphene.Rect().init(x, y, w, h), radius)
        if shadow:
            snap.append_outset_shadow(outline, rgba("rgba(0,0,0,0.35)"), 0, 1.5, 0, 5)
        snap.push_rounded_clip(outline)
        snap.append_color(rgba(color), Graphene.Rect().init(x, y, w, h))
        snap.pop()

    @staticmethod
    def move(snap, x, y, angle=0.0):
        snap.translate(Graphene.Point().init(x, y))
        snap.rotate(angle)

    def draw_photo(self, snap, colors):
        sky, sun, hill = colors
        self.shape(snap, -24, -28, 48, 56, 5, "#f7f9fb", shadow=True)
        inside = Gsk.RoundedRect()
        inside.init_from_rect(Graphene.Rect().init(-19, -23, 38, 37), 2)
        snap.push_rounded_clip(inside)
        self.shape(snap, -19, -23, 38, 37, 0, sky)
        self.shape(snap, 3, -18, 11, 11, 5.5, sun)
        self.shape(snap, -30, -2, 40, 40, 20, hill)
        self.shape(snap, -4, 4, 40, 40, 20, hill)
        snap.pop()

    def draw_bin(self, snap, closed, front):
        if not front:
            self.shape(snap, -17, 146, 34, 12, 3, "#7d1f28")
            return
        self.shape(snap, -17, 150, 34, 38, 6, "#d9434e")
        for x in (-9, 0, 9):
            self.shape(snap, x - 1.25, 158, 2.5, 22, 1.25, "#a82d35")
        snap.save()
        self.move(snap, -19, 149, -112 * (1 - settle(closed)))
        self.shape(snap, 13, -9, 12, 7, 3, "#b8343e")
        self.shape(snap, -2, -5, 42, 6, 3, "#ef5f69")
        snap.restore()


class Splash(Drawing):
    """Foto's vallen in de zeef en worden al schuddend gesorteerd: prullenbak of mapje.

    Getekend in de maten van het app-icoon (128 x 128).
    """

    DURATION = 3.9
    # start, x, y, eindhoek, draaiing tijdens de val, (lucht, zon, heuvel), blijft
    PHOTOS = [
        (0.50, 33, 40, -24, -120, ("#c9b6f2", "#fff1c9", "#7a5bb5"), False),
        (0.62, 83, 40, 24, 150, ("#ffd1dc", "#ffffff", "#d9688a"), True),
        (0.78, 40, 36, -13, 140, ("#ffb84d", "#fff1c9", "#e8743b"), True),
        (0.96, 76, 33, 10, -160, ("#6cc3f2", "#ffe07a", "#2f8f63"), False),
    ]
    SORT_ORDER = [3, 2, 0, 1]  # voorste foto's eerst, om en om weg en blijven
    SORT_START, SORT_STEP, FLIGHT = 1.6, 0.3, 0.6
    BIN_X, FOLDER_X, TARGET_Y = -8, 124, 166

    def __init__(self, done):
        super().__init__(css_classes=["splash"], overflow=Gtk.Overflow.HIDDEN)
        self.done = done
        self.start = None
        self.time = 0.0
        click = Gtk.GestureClick()
        click.connect("pressed", lambda *_: done())
        self.add_controller(click)
        self.add_tick_callback(self.tick)

    def tick(self, _widget, clock):
        now = clock.get_frame_time() / 1e6
        self.start = self.start or now
        self.time = now - self.start
        if self.time >= self.DURATION:
            self.done()
            return GLib.SOURCE_REMOVE
        self.set_opacity(1 - progress(self.time, self.DURATION - 0.3, 0.3))
        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def do_snapshot(self, snap):
        t, width, height = self.time, self.get_width(), self.get_height()
        scale = min(width, height) / 250
        snap.translate(Graphene.Point().init(width / 2, height / 2))
        snap.scale(scale, scale)
        snap.translate(Graphene.Point().init(-58, -108))

        self.draw_targets(snap, t, front=False)
        leaving = [self.SORT_START + i * self.SORT_STEP for i in range(len(self.PHOTOS))]
        for index, start in zip(self.SORT_ORDER, leaving):
            self.draw_sorted(snap, t, start, *self.PHOTOS[index][-2:])
        self.draw_targets(snap, t, front=True)

        shake = progress(t, 1.35, 1.5)
        snap.save()
        self.move(snap, math.sin(shake * math.pi * 14) * 5 * (1 - shake), 0)
        # Alleen boven de rand zichtbaar: daaronder zit de foto in de zeef.
        snap.push_clip(Graphene.Rect().init(-300, -500, 700, 556))
        for index, photo in enumerate(self.PHOTOS):
            sink = progress(t, leaving[self.SORT_ORDER.index(index)] - 0.25, 0.3)
            self.draw_falling(snap, t, sink, *photo[:-1])
        snap.pop()
        self.draw_sieve(snap, t)
        snap.restore()

        self.draw_name(snap, t)

    def draw_falling(self, snap, t, sink, start, x, y, angle, spin, colors):
        p = progress(t, start, 0.55)
        if p == 0 or sink == 1:
            return
        snap.save()
        self.move(snap, x, y - 190 * (1 - settle(p)) + 60 * sink ** 2, angle + spin * (1 - ease_out(p)))
        self.draw_photo(snap, colors)
        snap.restore()

    def draw_sorted(self, snap, t, start, colors, keep):
        """Een foto die onder uit de zeef komt en in het mapje of de prullenbak valt."""
        p = progress(t, start, self.FLIGHT)
        if p in (0, 1):
            return
        target = self.FOLDER_X if keep else self.BIN_X
        snap.save()
        self.move(snap, 58 + (target - 58) * (1 - (1 - p) ** 2), 82 + (self.TARGET_Y - 82) * p * p,
                  (200 if keep else -200) * (1 - p))
        snap.scale(0.42, 0.42)
        self.draw_photo(snap, colors)
        if not keep:
            for angle in (45, -90):
                snap.rotate(angle)
                self.shape(snap, -24, -4, 48, 8, 4, "#d9434e")
        snap.restore()

    def draw_targets(self, snap, t, front):
        p = progress(t, 0.3, 0.5)
        if p == 0:
            return
        landings = {False: 0.0, True: 0.0}
        for i, index in enumerate(self.SORT_ORDER):
            hit = progress(t, self.SORT_START + i * self.SORT_STEP + self.FLIGHT - 0.08, 0.3)
            landings[self.PHOTOS[index][-1]] += math.sin(hit * math.pi) * 3
        for keep, draw, x in ((False, self.draw_bin, self.BIN_X), (True, self.draw_folder, self.FOLDER_X)):
            snap.save()
            self.move(snap, x, 90 * (1 - settle(p)) + landings[keep])
            snap.push_opacity(ease_out(p))
            draw(snap, progress(t, 3.0, 0.3), front)
            snap.pop()
            snap.restore()

    def draw_folder(self, snap, done, front):
        if not front:
            self.shape(snap, -26, 142, 24, 16, 4, "#d8922a")
            self.shape(snap, -26, 147, 52, 40, 5, "#d8922a")
            return
        self.shape(snap, -26, 155, 52, 33, 5, "#ffc04d")
        if done:
            snap.save()
            self.move(snap, 17, 183)
            snap.scale(settle(done), settle(done))
            self.shape(snap, -9, -9, 18, 18, 9, "#2f9e63")
            self.move(snap, -1.5, 4.5, 45)  # vinkje: kort en lang streepje vanuit de punt
            self.shape(snap, -6.5, -1.25, 7.75, 2.5, 1.25, "#ffffff")
            self.shape(snap, -1.25, -11, 2.5, 12.25, 1.25, "#ffffff")
            snap.restore()

    def draw_sieve(self, snap, t):
        p = progress(t, 0.1, 0.5)
        snap.save()
        self.move(snap, 0, 70 * (1 - settle(p)))
        snap.push_opacity(ease_out(p))
        self.shape(snap, 90, 50, 36, 12, 6, "#8a4b2a")
        bounds = Graphene.Rect().init(12, 56, 92, 42)
        flat, curve = Graphene.Size().init(0, 0), Graphene.Size().init(46, 42)
        bowl = Gsk.RoundedRect()
        bowl.init(bounds, flat, flat, curve, curve)
        snap.push_rounded_clip(bowl)
        snap.append_color(rgba("#2c7a86"), bounds)
        snap.append_color(rgba("#38929f"), Graphene.Rect().init(12, 56, 92, 15))
        for x, y in [(x, 70) for x in range(30, 87, 14)] + [(x, 81) for x in range(37, 80, 14)]:
            self.shape(snap, x - 3.4, y - 3.4, 6.8, 6.8, 3.4, "#17454d")
        snap.pop()
        self.shape(snap, 6, 49, 104, 13, 6.5, "#56b9c6")
        snap.pop()
        snap.restore()

    def draw_name(self, snap, t):
        p = ease_out(progress(t, 2.7, 0.45))
        if p == 0:
            return
        layout = self.create_pango_layout("QuickDelete")
        font = Pango.FontDescription("Sans Bold")
        font.set_absolute_size(22 * Pango.SCALE)
        layout.set_font_description(font)
        snap.push_opacity(p)
        self.move(snap, 58 - layout.get_pixel_size()[0] / 2, 196 + 10 * (1 - p))
        snap.append_layout(layout, rgba("#ffffff"))
        snap.pop()


def rgba(text: str) -> Gdk.RGBA:
    color = Gdk.RGBA()
    color.parse(text)
    return color


# --- Uitleg ------------------------------------------------------------------

class Lesson:
    """De stand van het oefenrondje; elke stap wacht op één soort actie."""

    STEPS = ["next", "mark", "undo", "done"]
    PHOTOS = 5

    def __init__(self):
        self.step = 0
        self.current = 0
        self.marked: list[int] = []
        self.trashed: list[int] = []

    def do(self, action: str) -> bool:
        if self.step == len(self.STEPS) or action != self.STEPS[self.step]:
            return False
        if action == "next":
            self.current += 1
        elif action == "mark":
            self.marked.append(self.current)
            self.current += 1
            if len(self.marked) < 2:
                return True
        elif action == "undo":
            self.current = self.marked.pop()
        else:
            self.trashed, self.marked = self.marked, []
        self.step += 1
        return True


class Practice(Drawing):
    """Een rijtje voorbeeldfoto's dat vloeiend naar de stand van de les beweegt."""

    COLORS = [
        ("#6cc3f2", "#ffe07a", "#2f8f63"),
        ("#ffb84d", "#fff1c9", "#e8743b"),
        ("#c9b6f2", "#fff1c9", "#7a5bb5"),
        ("#ffd1dc", "#ffffff", "#d9688a"),
        ("#9fe0c5", "#fff6c9", "#3c8c9e"),
    ]

    def __init__(self):
        super().__init__(css_classes=["practice"], overflow=Gtk.Overflow.HIDDEN,
                         width_request=600, height_request=300)
        self.last = 0.0
        self.show_lesson(Lesson())
        self.add_tick_callback(self.tick)

    def show_lesson(self, lesson):
        self.lesson = lesson
        self.values = self.targets()

    def targets(self) -> list[list[float]]:
        """Per foto x, y, grootte, hoek en hoe duidelijk de tag is; daarna de hoogte en het deksel van de bak."""
        lesson = self.lesson
        row = [i for i in range(lesson.PHOTOS) if i not in lesson.trashed]
        here = row.index(lesson.current) if lesson.current in row else 0
        binning = lesson.step >= 3  # maak ruimte voor de prullenbak
        result = []
        for i in range(lesson.PHOTOS):
            if i in lesson.trashed:
                result.append([0, 118, 0.3, 200, 1])
                continue
            offset = row.index(i) - here
            result.append([offset * 74, 36 if binning else 66, 1.0 if offset or binning else 1.6, offset * 4, float(i in lesson.marked)])
        result.append([0 if binning else 110, float(lesson.step == 4)])
        return result

    def tick(self, _widget, clock):
        now = clock.get_frame_time() / 1e6
        part = 1 - math.exp(-7 * min(now - self.last, 0.1))
        if not Gtk.Settings.get_default().props.gtk_enable_animations:
            part = 1
        self.last = now
        for values, targets in zip(self.values, self.targets()):
            for i, target in enumerate(targets):
                values[i] += (target - values[i]) * part
        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def do_snapshot(self, snap):
        scale = min(self.get_width() / 290, self.get_height() / 145)
        snap.translate(Graphene.Point().init(self.get_width() / 2, 0))
        snap.scale(scale, scale)
        *photos, (bin_y, closed) = self.values
        trashed = self.lesson.trashed
        # Hoe dichter bij het midden, hoe later getekend.
        for i in sorted(set(range(len(photos))) - set(trashed), key=lambda i: -abs(photos[i][0])):
            self.draw_card(snap, i, *photos[i])
        for front in (False, True):
            snap.save()
            self.move(snap, 0, bin_y - 48)
            self.draw_bin(snap, closed, front)
            snap.restore()
            if not front:
                for i in trashed:
                    self.draw_card(snap, i, *photos[i])

    def draw_card(self, snap, i, x, y, size, angle, tag):
        snap.save()
        self.move(snap, x, y, angle)
        snap.scale(size, size)
        snap.push_opacity(1 - 0.5 * tag)
        self.draw_photo(snap, self.COLORS[i])
        snap.pop()
        if tag > 0.01:
            layout = self.create_pango_layout("verwijderd")
            font = Pango.FontDescription("Sans Bold")
            font.set_absolute_size(6 * Pango.SCALE)
            layout.set_font_description(font)
            width, height = layout.get_pixel_size()
            snap.push_opacity(min(tag, 1))
            snap.rotate(-8)
            self.shape(snap, -width / 2 - 4, -height / 2 - 2, width + 8, height + 4, 3, "#d9434e", shadow=True)
            snap.translate(Graphene.Point().init(-width / 2, -height / 2))
            snap.append_layout(layout, rgba("#ffffff"))
            snap.pop()
        snap.restore()


class Help(Gtk.Window):
    # titel, uitleg, knop, actie
    PAGES = [
        ("Blader door je foto's", "Dit zijn oefenfoto's, dus probeer maar raak.\nDruk op het pijltje naar rechts.",
         "→", "next"),
        ("Weg ermee", "Niet mooi? Markeer er twee met Delete.\nEr wordt nog niets weggegooid.", "Delete", "mark"),
        ("Toch bewaren?", "Geen zorgen, je kunt altijd terug.\nHaal de laatste markering weg.", "Ctrl + Z", "undo"),
        ("Klaar met kiezen", "Pas nu gaan de gemarkeerde foto's echt weg,\nsamen met hun CR2-bestand.",
         "Uitgezocht (1)", "done"),
    ]

    def __init__(self, parent):
        super().__init__(transient_for=parent, modal=True, resizable=False, title="Zo werkt het",
                         destroy_with_parent=True)
        self.set_titlebar(Gtk.HeaderBar())
        self.practice = Practice()
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT, transition_duration=300)
        for i, (title, text, label, action) in enumerate(self.PAGES):
            button = self.button(label, lambda action=action: self.do(action))
            button.add_css_class("suggested-action" if action == "done" else "key")
            self.add_page(i, title, text, button)
        start = self.button("Aan de slag", self.close)
        start.add_css_class("suggested-action")
        self.add_page(len(self.PAGES), "Je snapt het!",
                      "Per ongeluk iets weggegooid?\nJe vindt het terug in de prullenbak van je computer.",
                      self.button("Nog een keer", self.restart), start)

        self.dots = [Gtk.Box(css_classes=["dot"], valign=Gtk.Align.CENTER) for _ in self.PAGES]
        dots = Gtk.Box(spacing=7, halign=Gtk.Align.CENTER, margin_top=18)
        for dot in self.dots:
            dots.append(dot)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for child in (self.practice, dots, self.stack):
            body.append(child)
        self.set_child(body)

        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)
        self.restart()

    @staticmethod
    def button(label, action):
        button = Gtk.Button(label=label)
        button.connect("clicked", lambda _b: action())
        return button

    def add_page(self, index, title, text, *buttons):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, css_classes=["lesson"])
        page.append(Gtk.Label(label=title, css_classes=["title-1"]))
        page.append(Gtk.Label(label=text, justify=Gtk.Justification.CENTER))
        row = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER, margin_top=8)
        for button in buttons:
            row.append(button)
        page.append(row)
        self.stack.add_named(page, str(index))

    def restart(self):
        self.lesson = Lesson()
        self.practice.show_lesson(self.lesson)
        self.update()

    def do(self, action):
        if self.lesson.do(action):
            self.update()

    def update(self):
        self.stack.set_visible_child_name(str(self.lesson.step))
        for i, dot in enumerate(self.dots):
            dot.set_css_classes(["dot", "on"] if i <= self.lesson.step else ["dot"])

    def on_key(self, _controller, key, _code, state):
        if key == Gdk.KEY_Escape:
            self.close()
        elif state & Gdk.ModifierType.CONTROL_MASK and key in (Gdk.KEY_z, Gdk.KEY_Z):
            self.do("undo")
        elif key == Gdk.KEY_Right:
            self.do("next")
        elif key in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete):
            self.do("mark")
        else:
            return False
        return True


# --- Venster -----------------------------------------------------------------

class Photo(GObject.Object):
    marked = GObject.Property(type=bool, default=False)
    thumb = GObject.Property(type=Gdk.Paintable)

    def __init__(self, path: Path, marked: bool):
        super().__init__(marked=marked)
        self.path = path
        self.name = path.name
        self.thumb_requested = False


class Row(Gtk.Box):
    def __init__(self):
        super().__init__(spacing=10, margin_top=4, margin_bottom=4)
        self.picture = Gtk.Picture(width_request=72, height_request=54, can_shrink=True)
        self.label = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.tag = Gtk.Label(label="verwijderd", valign=Gtk.Align.CENTER, css_classes=["tag"])
        for child in (self.picture, self.label, self.tag):
            self.append(child)
        self.photo = None
        self.handlers = []

    def bind(self, photo: Photo):
        self.photo = photo
        self.handlers = [photo.connect("notify", self.update)]
        self.label.set_text(photo.name)
        self.update()

    def unbind(self):
        for handler in self.handlers:
            self.photo.disconnect(handler)
        self.photo, self.handlers = None, []

    def update(self, *_):
        self.picture.set_paintable(self.photo.thumb)
        self.tag.set_visible(self.photo.marked)
        self.picture.set_css_classes(["marked"] if self.photo.marked else [])


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="QuickDelete", default_width=1280, default_height=820)
        self.folder: Path | None = None
        self.history: list[Photo] = []
        self.textures: dict[Photo, Gdk.Texture | None] = {}  # None = kon niet laden
        self.loading: set[Photo] = set()
        self.wanted: list[Photo] = []
        self.photo_pool = ThreadPoolExecutor(2)
        self.thumb_pool = ThreadPoolExecutor(2)

        self.store = Gio.ListStore(item_type=Photo)
        self.selection = Gtk.SingleSelection(model=self.store)
        self.selection.connect("notify::selected-item", lambda *_: self.refresh())

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", lambda _f, item: item.set_child(Row()))
        factory.connect("bind", self.on_bind)
        factory.connect("unbind", lambda _f, item: item.get_child().unbind())
        self.list = Gtk.ListView(model=self.selection, factory=factory)
        side = Gtk.ScrolledWindow(child=self.list, width_request=320, hscrollbar_policy=Gtk.PolicyType.NEVER)

        self.picture = Gtk.Picture(hexpand=True, vexpand=True)
        self.message = Gtk.Label(justify=Gtk.Justification.CENTER)
        self.big_tag = Gtk.Label(label="Verwijderd", halign=Gtk.Align.START, valign=Gtk.Align.START,
                                 css_classes=["tag", "big-tag"])
        stage = Gtk.Overlay(child=self.picture, css_classes=["stage"])
        stage.add_overlay(self.message)
        stage.add_overlay(self.big_tag)

        self.toast_label = Gtk.Label(css_classes=["toast"])
        self.toast = Gtk.Revealer(child=self.toast_label, halign=Gtk.Align.CENTER, valign=Gtk.Align.END,
                                  can_target=False, transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        self.toast_timer = 0
        stage.add_overlay(self.toast)

        body = Gtk.Box()
        body.append(side)
        body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        body.append(stage)
        self.root = Gtk.Overlay(child=body)
        self.set_child(self.root)
        self.splash = None

        def button(label, tooltip, action):
            widget = Gtk.Button(label=label, tooltip_text=tooltip)
            widget.connect("clicked", lambda _b: action())
            return widget

        self.title_label = Gtk.Label(css_classes=["title"], ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.count_label = Gtk.Label(css_classes=["subtitle"])
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        titles.append(self.title_label)
        titles.append(self.count_label)
        self.mark_button = button("Verwijderen", "Markeren of markering weghalen (Delete)", self.toggle_mark)
        self.done_button = button("Uitgezocht", "Gemarkeerde foto's naar de prullenbak", self.confirm_done)
        self.done_button.add_css_class("suggested-action")
        header = Gtk.HeaderBar(title_widget=titles)
        header.pack_start(button("Map kiezen", "Een andere fotomap openen", self.choose_folder))
        help_button = Gtk.Button(label="?", tooltip_text="Zo werkt het (F1)", css_classes=["circular", "help"])
        help_button.connect("clicked", lambda _b: self.show_help())
        header.pack_start(help_button)
        header.pack_end(self.done_button)
        header.pack_end(self.mark_button)
        self.set_titlebar(header)

        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)
        self.refresh()

    # Map openen

    def start(self):
        """Eerst het grote venster en de animatie, daarna de mapkiezer. Een toets of klik slaat hem over."""
        if Gtk.Settings.get_default().props.gtk_enable_animations:
            self.splash = Splash(self.choose_folder)
            self.root.add_overlay(self.splash)
        else:
            GLib.timeout_add(400, self.choose_folder)  # geef het venster tijd om in beeld te komen

    def choose_folder(self):
        if self.splash:
            self.root.remove_overlay(self.splash)
            self.splash = None
        start = self.folder or GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES) or Path.home()
        dialog = Gtk.FileDialog(title="Kies de map met foto's", initial_folder=Gio.File.new_for_path(str(start)))
        dialog.select_folder(self, None, self.on_folder_chosen)

    def on_folder_chosen(self, dialog, result):
        try:
            path = dialog.select_folder_finish(result).get_path()
        except GLib.Error as e:
            if not e.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self.show_error("Map kiezen mislukt", e.message)
            return
        if path:
            self.open_folder(Path(path))
        else:
            self.show_error("Deze map kan niet", "Kies een map op je eigen computer of een aangekoppelde schijf.")

    def open_folder(self, folder: Path):
        try:
            names = list_images(folder)
        except OSError as e:
            return self.show_error("Map openen mislukt", str(e))
        marks = load_marks(folder)
        self.folder = folder
        self.history.clear()
        self.textures.clear()
        self.store.splice(0, len(self.store), [Photo(folder / n, n in marks) for n in names])
        self.refresh()
        if names:
            self.go_to(0)

    # Tonen

    def refresh(self):
        photo = self.selection.get_selected_item()
        marked = sum(p.marked for p in self.store)
        self.title_label.set_text(photo.name if photo else "QuickDelete")
        self.count_label.set_text(
            f"{self.selection.get_selected() + 1} van {len(self.store)} · {marked} verwijderd" if photo else "")
        self.count_label.set_visible(photo is not None)  # een lege regel duwt de titel omhoog
        self.done_button.set_label(f"Uitgezocht ({marked})" if marked else "Uitgezocht")
        self.done_button.set_sensitive(marked > 0)
        self.mark_button.set_sensitive(photo is not None)
        self.mark_button.set_label("Ongedaan maken" if photo and photo.marked else "Verwijderen")
        if photo and not photo.marked:
            self.mark_button.add_css_class("destructive-action")
        else:
            self.mark_button.remove_css_class("destructive-action")
        self.big_tag.set_visible(bool(photo and photo.marked))
        self.picture.set_css_classes(["marked"] if photo and photo.marked else [])
        if photo:
            self.preload()
            # Tot de grote foto er is, toon de thumbnail.
            self.picture.set_paintable(self.textures.get(photo) or photo.thumb)
            failed = photo in self.textures and self.textures[photo] is None
            self.message.set_text("Deze foto kan niet geladen worden." if failed else "")
        else:
            self.picture.set_paintable(None)
            self.message.set_text("Geen foto's in deze map." if self.folder else "Kies een map met foto's.")

    def preload(self):
        """Laad de huidige foto en zijn buren; vergeet de rest."""
        here = self.selection.get_selected()
        self.wanted = [self.store[i] for i in (here, here + 1, here - 1, here + 2) if 0 <= i < len(self.store)]
        self.textures = {p: t for p, t in self.textures.items() if p in self.wanted}
        for photo in self.wanted:
            if photo not in self.textures and photo not in self.loading:
                self.loading.add(photo)
                self.photo_pool.submit(self.load_photo, photo)

    def load_photo(self, photo):
        texture = None
        skipped = photo not in self.wanted  # al voorbij gebladerd
        if not skipped:
            try:
                texture = load_scaled(photo.path, MAX_SIZE)
            except Exception as e:  # een kapotte foto mag de app niet stoppen
                print(f"{photo.path}: {e}", file=sys.stderr)
        GLib.idle_add(self.on_photo_loaded, photo, texture, skipped)

    def on_photo_loaded(self, photo, texture, skipped):
        self.loading.discard(photo)
        if photo in self.wanted:
            if not skipped:
                self.textures[photo] = texture
            self.refresh()

    def on_bind(self, _factory, item):
        photo = item.get_item()
        item.get_child().bind(photo)
        if not photo.thumb_requested:
            photo.thumb_requested = True
            self.thumb_pool.submit(self.load_thumb, photo)

    def load_thumb(self, photo):
        try:
            texture = load_thumbnail(photo.path)
        except Exception as e:
            print(f"{photo.path}: {e}", file=sys.stderr)
            return
        GLib.idle_add(photo.set_property, "thumb", texture)

    # Bladeren en markeren

    def go_to(self, index):
        self.list.scroll_to(index, Gtk.ListScrollFlags.SELECT | Gtk.ListScrollFlags.FOCUS, None)

    def step(self, delta):
        if len(self.store):
            self.go_to((self.selection.get_selected() + delta) % len(self.store))

    def on_key(self, _controller, key, _code, state):
        if self.splash:
            self.choose_folder()
            return True
        if state & Gdk.ModifierType.CONTROL_MASK:
            if key in (Gdk.KEY_z, Gdk.KEY_Z):
                self.undo()
                return True
            return False
        if key == Gdk.KEY_F1:
            self.show_help()
        elif key in (Gdk.KEY_Left, Gdk.KEY_Up):
            self.step(-1)
        elif key in (Gdk.KEY_Right, Gdk.KEY_Down):
            self.step(1)
        elif key in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete):
            self.toggle_mark()
        else:
            return False
        return True

    def set_marked(self, photo, marked):
        photo.marked = marked
        if photo in self.history:
            self.history.remove(photo)
        if marked:
            self.history.append(photo)
        self.store_marks()
        self.refresh()

    def store_marks(self):
        try:
            save_marks(self.folder, {p.name for p in self.store if p.marked})
        except OSError as e:
            self.show_error("Markeringen bewaren mislukt", str(e))

    def toggle_mark(self):
        photo = self.selection.get_selected_item()
        if not photo:
            return
        self.set_marked(photo, not photo.marked)
        if photo.marked and self.selection.get_selected() + 1 < len(self.store):
            self.step(1)

    def undo(self):
        """Haal de markering van deze foto weg, of anders van de laatst gemarkeerde."""
        photo = self.selection.get_selected_item()
        if not (photo and photo.marked):
            if not self.history:
                return
            photo = self.history[-1]
        self.set_marked(photo, False)
        self.go_to(self.store.find(photo)[1])

    # Uitgezocht

    def confirm_done(self):
        marked = {p.name for p in self.store if p.marked}
        kept = {p.name for p in self.store} - marked
        raws = {raw for name in marked for raw in raw_files(self.folder, name, kept)}
        dialog = Gtk.AlertDialog(
            message="Gemarkeerde foto's naar de prullenbak?",
            detail=f"Foto's: {len(marked)}\nBijbehorende CR2-bestanden: {len(raws)}",
            buttons=["Annuleren", "Naar prullenbak"], cancel_button=0, default_button=0)
        dialog.choose(self, None, self.on_done_answer)

    def on_done_answer(self, dialog, result):
        try:
            if dialog.choose_finish(result) != 1:
                return
        except GLib.Error:
            return  # dialoog gesloten
        marked = {p.name for p in self.store if p.marked}
        try:
            done, errors = trash_photos(self.folder, marked, move_to_trash)
        except OSError as e:
            return self.show_error("Weggooien mislukt", str(e))
        here = self.selection.get_selected()
        # Blijf bij dezelfde foto, of bij de eerstvolgende die over is.
        before = sum(self.store[i].name not in done for i in range(here))
        left = [p for p in self.store if p.name not in done]
        self.history = [p for p in self.history if p.name not in done]
        self.store.splice(0, len(self.store), left)
        self.store_marks()
        self.refresh()
        if left:
            self.go_to(min(before, len(left) - 1))
        if done:
            amount = "1 foto staat" if len(done) == 1 else f"{len(done)} foto's staan"
            self.show_toast(f"{amount} nu in de prullenbak")
        if errors:
            self.show_error(f"{len(errors)} foto(s) konden niet naar de prullenbak",
                            "Ze staan er nog en blijven gemarkeerd.\n\n" + "\n".join(errors[:8]))

    def show_help(self):
        if not self.splash:  # anders komt de mapkiezer er straks overheen
            Help(self).present()

    def show_toast(self, text):
        if self.toast_timer:
            GLib.source_remove(self.toast_timer)
        self.toast_label.set_text(text)
        self.toast.set_reveal_child(True)
        self.toast_timer = GLib.timeout_add_seconds(6, self.hide_toast)

    def hide_toast(self):
        self.toast_timer = 0
        self.toast.set_reveal_child(False)
        return GLib.SOURCE_REMOVE

    def show_error(self, message, detail):
        Gtk.AlertDialog(message=message, detail=detail).show(self)


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="nl.danielmosss.FotosUitzoeken")

    def do_activate(self):
        if self.props.active_window:
            return self.props.active_window.present()
        Gtk.Settings.get_default().props.gtk_application_prefer_dark_theme = True
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS, -1)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        window = Window(self)
        window.maximize()
        window.present()
        window.start()


if __name__ == "__main__":
    sys.exit(App().run(sys.argv))
