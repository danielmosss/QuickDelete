#!/usr/bin/python3
"""Fotozeef: markeer JPEG/PNG + Canon CR2 paren en gooi ze pas aan het eind weg."""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

EXTENSIONS = {".jpg", ".jpeg", ".png"}
MARKS_FILE = ".foto-uitzoeken.json"
MAX_SIZE = 2560  # grootste zijde waarop een foto wordt getoond
CSS = """
.tag { background: #c43a43; color: white; border-radius: 5px; padding: 1px 7px; font-size: 0.85em; }
.big-tag { font-size: 1.2em; font-weight: bold; padding: 6px 14px; margin: 16px; }
.marked { opacity: 0.4; }
.stage { background: #111418; }
"""


# --- Bestanden ---------------------------------------------------------------

def list_images(folder: Path) -> list[str]:
    return sorted((p.name for p in folder.iterdir()
                   if p.is_file() and p.suffix.lower() in EXTENSIONS), reverse=True)


def load_marks(folder: Path) -> set[str]:
    try:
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
        super().__init__(application=app, title="Fotozeef", default_width=1280, default_height=820)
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

        body = Gtk.Box()
        body.append(side)
        body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        body.append(stage)
        self.set_child(body)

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
        header.pack_start(button("←", "Vorige foto (←)", lambda: self.step(-1)))
        header.pack_start(button("→", "Volgende foto (→)", lambda: self.step(1)))
        header.pack_end(self.done_button)
        header.pack_end(self.mark_button)
        self.set_titlebar(header)

        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)
        self.refresh()

    # Map openen

    def choose_folder(self):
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
        self.title_label.set_text(photo.name if photo else "Fotozeef")
        self.count_label.set_text(
            f"{self.selection.get_selected() + 1} van {len(self.store)} · {marked} verwijderd" if photo else "")
        self.done_button.set_label(f"Uitgezocht ({marked})" if marked else "Uitgezocht")
        self.done_button.set_sensitive(marked > 0)
        self.mark_button.set_sensitive(photo is not None)
        self.mark_button.set_label("Ongedaan maken" if photo and photo.marked else "Verwijderen")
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
        if state & Gdk.ModifierType.CONTROL_MASK:
            if key in (Gdk.KEY_z, Gdk.KEY_Z):
                self.undo()
                return True
            return False
        if key in (Gdk.KEY_Left, Gdk.KEY_Up):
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
            done, errors = trash_photos(self.folder, marked, lambda p: Gio.File.new_for_path(str(p)).trash())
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
        if errors:
            self.show_error(f"{len(errors)} foto(s) konden niet naar de prullenbak",
                            "Ze staan er nog en blijven gemarkeerd.\n\n" + "\n".join(errors[:8]))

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
        window.choose_folder()


if __name__ == "__main__":
    sys.exit(App().run(sys.argv))
