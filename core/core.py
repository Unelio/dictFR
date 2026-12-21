#!/usr/bin/env python3
"""Interface GTK 3 pour les dictionnaires, les conjugaisons et les nombres."""

from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import threading
import uuid

from conjugation import Conjugations
from dictionary import Dictionary, dictionary_files, prepare_index, search_key
from number_words import MAX_DIGITS, en_lettres

try:
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango
except (ImportError, ValueError) as error:
    print("GTK 3 et les liaisons Python de PyGObject sont nécessaires :", error,
          file=sys.stderr)
    sys.exit(1)


BASE = Path(__file__).resolve().parent.parent
DICTIONARY_DIR = BASE / "data" / "dict"
CONJUGATION_DIR = BASE / "data" / "conj"
VERSION_FILE = BASE / "VERSION"
CREDITS_FILE = BASE / "CREDITS"
ICON_PATHS = tuple(directory / "dictFR.png" for directory in (
    BASE, Path("/usr/share/pixmaps"), Path("/usr/local/share/pixmaps"),
    Path("/usr/share/dictFR"), Path("/usr/local/share/dictFR")))
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
CACHE_HOME = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
FAVORITES_FILE = DATA_HOME / "dictFR" / "favorites.json"
WINDOW_FILE = CONFIG_HOME / "dictFR" / "window.json"
DICTIONARY_FILE = CONFIG_HOME / "dictFR" / "dict.json"
DISPLAY_FILE = CONFIG_HOME / "dictFR" / "display.json"
PREFERENCES_FILE = CONFIG_HOME / "dictFR" / "preferences.json"
RESULT_LIMIT = 100
MIN_WINDOW_WIDTH = 800
MIN_WINDOW_HEIGHT = 500
CONJUGATION_CATEGORIES = ("Infinitif", "Indicatif", "Conditionnel", "Subjonctif",
                          "Impératif", "Participe")


def load_version():
    """Lit la version de l'application depuis son fichier dédié."""
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as error:
        print(f"Impossible de lire la version de dictFR : {error}", file=sys.stderr)
        return ""


def load_app_icon():
    """Charge la première icône utilisable, sans dépasser 128 pixels."""
    for path in ICON_PATHS:
        if path.is_file():
            try:
                return GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), 128, 128, True)
            except GLib.Error as error:
                print(f"Impossible de charger l'icône {path} : {error}", file=sys.stderr)
    return None


def add_about_spacing(dialog):
    """Ajuste l'espacement de la description sans modifier son texte."""
    def find_description(widget):
        if isinstance(widget, Gtk.Label) and widget.get_text() == dialog.get_comments():
            widget.set_margin_top(widget.get_margin_top() + 12)
            parent = widget.get_parent()
            while parent is not None and not isinstance(parent, Gtk.Stack):
                parent = parent.get_parent()
            if parent is not None:
                parent.set_vhomogeneous(False)
                parent.set_size_request(parent.get_size_request().width, -1)
            return True
        if isinstance(widget, Gtk.Container):
            return any(find_description(child) for child in widget.get_children())
        return False

    find_description(dialog.get_content_area())


def dictionary_label(info):
    name = info.get("bookname") or "Dictionnaire"
    date = info.get("date", "").strip()
    return f"{name} ({date})" if date else name


def word_count_label(info):
    count = info.get("wordcount", "").strip()
    if not count.isascii() or not count.isdigit():
        return "Nombre de mots : indisponible"
    return f"Nombre de mots : {int(count):,}".replace(",", "\u202f")


class DefinitionHTML(HTMLParser):
    """Rend les champs HTML, Pango ou XDXF dans un Gtk.TextBuffer."""

    def __init__(self, buffer, kind="h", colors=False):
        super().__init__(convert_charrefs=True)
        self.buffer = buffer
        self.kind = kind
        self.colors = colors
        self.styles = []
        self.color_stack = []
        self.lists = []
        self.hidden = 0

    def tag_colors(self, tag, attrs):
        """Récupère les couleurs explicites, sans interpréter les feuilles CSS."""
        attributes = dict(attrs)
        foreground = attributes.get("foreground")
        background = attributes.get("background")
        if tag == "font":
            foreground = attributes.get("color") or foreground
        elif tag == "c":
            foreground = attributes.get("c") or foreground
        for declaration in (attributes.get("style") or "").split(";"):
            name, separator, value = declaration.partition(":")
            if separator and name.strip().lower() == "color":
                foreground = value.strip()
            elif separator and name.strip().lower() == "background-color":
                background = value.strip()
        result = {}
        for name, value in (("foreground", foreground), ("background", background)):
            rgba = Gdk.RGBA()
            if value and rgba.parse(value.strip()):
                result[name] = rgba
        return result

    def color_tag(self, name, rgba):
        identifier = f"definition-{name}-{rgba.to_string()}"
        if self.buffer.get_tag_table().lookup(identifier) is None:
            self.buffer.create_tag(identifier, **{name + "_rgba": rgba})
        return identifier

    def tail(self, count):
        end = self.buffer.get_end_iter()
        start = end.copy()
        start.backward_chars(count)
        return self.buffer.get_text(start, end, True)

    def newline(self, count=1):
        text = self.tail(count)
        if text:
            trailing = len(text) - len(text.rstrip("\n"))
            self.buffer.insert(self.buffer.get_end_iter(), "\n" * max(0, count - trailing))

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.hidden += 1
            return
        if self.hidden:
            return
        if self.colors and tag not in ("br", "hr", "img"):
            self.color_stack.append((tag, self.tag_colors(tag, attrs)))
        if tag in ("p", "div", "blockquote"):
            self.newline(2)
        elif tag in ("br", "hr"):
            self.newline()
        elif tag in ("ul", "ol"):
            self.newline()
            self.lists.append([tag, 0])
        elif tag == "li":
            self.newline()
            prefix = "• "
            if self.lists:
                self.lists[-1][1] += 1
                if self.lists[-1][0] == "ol":
                    prefix = str(self.lists[-1][1]) + ". "
            self.buffer.insert(self.buffer.get_end_iter(), "  " * max(0, len(self.lists) - 1) + prefix)
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.newline(2)
            self.styles.append((tag, ["heading"]))
        elif tag in ("b", "strong", "i", "em", "a", "code", "sup", "sub",
                     "big", "small", "u", "tt", "k", "pos", "abr", "ex", "kref"):
            if tag == "pos" and self.tail(1) and not self.tail(1).isspace():
                self.buffer.insert(self.buffer.get_end_iter(), " ")
            style = {"b": "bold", "strong": "bold", "i": "italic", "em": "italic",
                     "a": "link", "code": "code", "sup": "small", "sub": "small",
                     "big": "heading", "small": "small", "u": "underline", "tt": "code",
                     "k": "bold", "pos": "italic", "abr": "italic", "ex": "italic",
                     "kref": "link"}[tag]
            self.styles.append((tag, [style]))
        elif tag == "span":
            attributes = dict(attrs)
            styles = []
            if attributes.get("weight") in ("bold", "heavy", "ultrabold", "semibold"):
                styles.append("bold")
            if attributes.get("style") in ("italic", "oblique"):
                styles.append("italic")
            if attributes.get("underline") not in (None, "none", "false"):
                styles.append("underline")
            self.styles.append((tag, styles))
        elif tag == "img":
            alt = dict(attrs).get("alt", "")
            if alt:
                self.handle_data(alt)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in ("br", "hr", "img"):
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self.hidden:
            self.hidden -= 1
            return
        if self.hidden:
            return
        if self.colors:
            for index in range(len(self.color_stack) - 1, -1, -1):
                if self.color_stack[index][0] == tag:
                    del self.color_stack[index]
                    break
        if tag in ("ul", "ol") and self.lists:
            self.lists.pop()
            self.newline()
        elif tag in ("p", "div", "li", "blockquote") or tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.newline()
        for index in range(len(self.styles) - 1, -1, -1):
            if self.styles[index][0] == tag:
                del self.styles[index]
                break

    def handle_data(self, text):
        if self.hidden or not text:
            return
        if self.kind == "h":
            # En HTML, les blancs se regroupent, mais l'espace entre deux balises
            # doit rester présent. Les espaces insécables ne sont pas modifiés.
            text = re.sub(r"[ \t\r\n\f]+", " ", text)
            if text.startswith(" ") and self.tail(1) in ("", " ", "\n", "\t", "\r"):
                text = text[1:]
        else:
            # Les champs Pango et XDXF utilisent souvent les retours à la ligne
            # comme seuls séparateurs entre sens, citations et paragraphes.
            text = text.replace("\r\n", "\n").replace("\r", "\n")
        if not text:
            return
        iterator = self.buffer.get_end_iter()
        tags = list(dict.fromkeys(style for _, styles in self.styles for style in styles))
        colors = {}
        for _, values in self.color_stack:
            colors.update(values)
        tags.extend(self.color_tag(name, rgba) for name, rgba in colors.items())
        if tags:
            self.buffer.insert_with_tags_by_name(iterator, text, *tags)
        else:
            self.buffer.insert(iterator, text)


def join_pango_sense_numbers(text):
    """Rattache les numéros de sens isolés au texte Pango qui les suit."""
    return re.sub(r"(<b>[ \t]*\d+°[ \t]*</b>)[ \t]*\r?\n[ \t]*(?=<span(?:\s|>))",
                  r"\1 ", text)


def compact_xdxf_paragraphs(buffer, start_offset):
    """Évite les lignes vides excessives dans les articles XDXF."""
    start = buffer.get_iter_at_offset(start_offset)
    text = buffer.get_text(start, buffer.get_end_iter(), True)
    for match in reversed(list(re.finditer(r"\n(?:[ \t]*\n)+", text))):
        start = buffer.get_iter_at_offset(start_offset + match.start() + 1)
        end = buffer.get_iter_at_offset(start_offset + match.end())
        buffer.delete(start, end)


def remove_unspecified_dates(buffer):
    """Retire la mention et ajuste les espaces sans modifier les styles voisins."""
    text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
    pattern = r"[^\S\r\n]*(?:\(Date à préciser\)[^\S\r\n]*)+"
    for match in reversed(list(re.finditer(pattern, text))):
        before = text[match.start() - 1] if match.start() else ""
        after = text[match.end()] if match.end() < len(text) else ""
        has_space = match.group() != "(Date à préciser)"
        separator = (has_space and before and after and
                     before not in "\r\n([{«" and after not in "\r\n.,;:!?)]}»")
        start = buffer.get_iter_at_offset(match.start())
        end = buffer.get_iter_at_offset(match.end())
        buffer.delete(start, end)
        if separator:
            buffer.insert(buffer.get_iter_at_offset(match.start()), " ")


def load_favorites():
    try:
        with FAVORITES_FILE.open(encoding="utf-8") as stream:
            data = json.load(stream)
        if isinstance(data, list):
            return list(dict.fromkeys(word.lower() for word in data
                                      if isinstance(word, str) and word))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        print(f"Impossible de lire les favoris : {error}", file=sys.stderr)
    return []


def read_favorites_export(path):
    """Lit un export de favoris et refuse les fichiers de format incorrect."""
    with path.open(encoding="utf-8") as stream:
        data = json.load(stream)
    if not isinstance(data, list) or any(not isinstance(word, str) or not word.strip()
                                         for word in data):
        raise ValueError("Le fichier doit contenir une liste de mots non vides.")
    return list(dict.fromkeys(word.strip().lower() for word in data))


def save_favorites(favorites, path=None):
    path = FAVORITES_FILE if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(favorites, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def load_window_settings():
    default = (1050, 700, False)
    try:
        with WINDOW_FILE.open(encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            return default
        width, height = data.get("width"), data.get("height")
        if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
            return default
        return width, height, data.get("maximized") is True
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as error:
        print(f"Impossible de lire les dimensions de la fenêtre : {error}", file=sys.stderr)
        return default


def save_window_settings(width, height, maximized):
    WINDOW_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = WINDOW_FILE.with_name(WINDOW_FILE.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump({"width": width, "height": height, "maximized": maximized}, stream, indent=2)
        os.replace(temporary, WINDOW_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def load_dictionary_selection():
    try:
        with DICTIONARY_FILE.open(encoding="utf-8") as stream:
            data = json.load(stream)
        if isinstance(data, dict) and isinstance(data.get("dictionnaire"), str):
            return data["dictionnaire"]
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        print(f"Impossible de lire le dictionnaire sélectionné : {error}", file=sys.stderr)
    return None


def save_dictionary_selection(path):
    DICTIONARY_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = DICTIONARY_FILE.with_name(DICTIONARY_FILE.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump({"dictionnaire": str(path)}, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, DICTIONARY_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def load_display_mode():
    try:
        with DISPLAY_FILE.open(encoding="utf-8") as stream:
            data = json.load(stream)
        if isinstance(data, dict) and data.get("mode") in ("dictionary", "conjugation", "numbers"):
            return data["mode"]
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        print(f"Impossible de lire l'affichage sélectionné : {error}", file=sys.stderr)
    return "dictionary"


def save_display_mode(mode):
    DISPLAY_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = DISPLAY_FILE.with_name(DISPLAY_FILE.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump({"mode": mode}, stream, indent=2)
        os.replace(temporary, DISPLAY_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def load_dictionary_colors():
    try:
        with PREFERENCES_FILE.open(encoding="utf-8") as stream:
            data = json.load(stream)
        if isinstance(data, dict) and type(data.get("dictionary_colors")) is bool:
            return data["dictionary_colors"]
    except FileNotFoundError:
        return True
    except (OSError, ValueError, UnicodeError) as error:
        print(f"Impossible de lire les préférences : {error}", file=sys.stderr)
    return False


def load_startup_mode():
    try:
        with PREFERENCES_FILE.open(encoding="utf-8") as stream:
            data = json.load(stream)
        if isinstance(data, dict) and data.get("startup_mode") in (
                "last", "dictionary", "conjugation", "numbers"):
            return data["startup_mode"]
    except FileNotFoundError:
        pass
    except (OSError, ValueError, UnicodeError) as error:
        print(f"Impossible de lire les préférences : {error}", file=sys.stderr)
    return "dictionary"


def save_preference(key, value):
    try:
        with PREFERENCES_FILE.open(encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            data = {}
    except FileNotFoundError:
        # L'absence du fichier active les couleurs par défaut ; conserver ce
        # comportement si une autre préférence crée le fichier en premier.
        data = {"dictionary_colors": True} if key != "dictionary_colors" else {}
    except (ValueError, UnicodeError):
        data = {}
    data[key] = value
    PREFERENCES_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = PREFERENCES_FILE.with_name(PREFERENCES_FILE.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
        os.replace(temporary, PREFERENCES_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def save_dictionary_colors(enabled):
    save_preference("dictionary_colors", enabled)


def save_startup_mode(mode):
    save_preference("startup_mode", mode)


class DictionaryWindow(Gtk.Window):
    def __init__(self):
        super().__init__(title="Dictionnaire")
        self.app_icon = load_app_icon()
        if self.app_icon is not None:
            self.set_icon(self.app_icon)
        width, height, self.window_maximized = load_window_settings()
        width = max(width, MIN_WINDOW_WIDTH)
        height = max(height, MIN_WINDOW_HEIGHT)
        self.window_size = (width, height)
        self.set_size_request(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        self.set_default_size(width, height)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.connect("configure-event", self.on_configure)
        self.connect("window-state-event", self.on_window_state)
        self.connect("destroy", self.on_destroy)
        if self.window_maximized:
            self.maximize()
        self.dictionary = None
        self.info = {}
        self.favorites = load_favorites()
        self.current_word = None
        self.current_entry = None
        self.lookup_query = None
        self.lookup_word = None
        self.search_timer = None
        self.closed = False
        self.load_generation = 0
        self.mode = "dictionary"
        self.mode_queries = {"dictionary": "", "conjugation": "", "numbers": ""}
        self.conjugations = None
        self.conjugation_generation = 0
        self.dictionaries = {}
        self.last_dictionary = load_dictionary_selection()
        self.startup_mode = load_startup_mode()
        self.initial_mode = load_display_mode() if self.startup_mode == "last" else self.startup_mode
        self.dictionary_colors = load_dictionary_colors()
        self.build_ui()
        self.refresh_favorites()
        if self.initial_mode == "dictionary":
            self.refresh_dictionaries()
        self.discovery_timer = GLib.timeout_add_seconds(3, self.refresh_dictionaries)

    def restore_display_mode(self):
        if self.initial_mode == "conjugation":
            self.conjugation_mode_item.set_active(True)
        elif self.initial_mode == "numbers":
            self.numbers_mode_item.set_active(True)
        else:
            try:
                save_display_mode("dictionary")
            except OSError as error:
                print(f"Impossible d'enregistrer l'affichage sélectionné : {error}", file=sys.stderr)

    def build_ui(self):
        css = Gtk.CssProvider()
        css.load_from_data(b"""
            .sidebar-title { font-weight: bold; }
            .hint { font-size: 0.9em; }
            .results row, .sidebar row { padding: 7px 10px; }
            .conjugation-word { font-weight: bold; font-size: 1.15em; }
            .conjugation-category { font-weight: bold; font-size: 1.08em; }
            .conjugation-tense { font-weight: bold; }
        """)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(layout)
        layout.pack_start(self.menu_bar(), False, False, 0)
        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        layout.pack_start(root, True, True, 0)
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        layout.pack_end(footer, False, False, 0)
        footer.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)
        self.footer_label = Gtk.Label(label=word_count_label({}), xalign=0)
        self.footer_label.get_style_context().add_class("hint")
        self.footer_label.set_margin_start(16)
        self.footer_label.set_margin_top(6)
        self.footer_label.set_margin_bottom(6)
        footer.pack_start(self.footer_label, False, False, 0)
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sidebar.set_size_request(200, -1)
        sidebar.get_style_context().add_class("sidebar")
        sidebar.set_margin_top(14)
        sidebar.set_margin_bottom(14)
        sidebar.set_margin_end(14)
        root.pack_end(sidebar, False, False, 0)
        root.pack_end(self.spaced_separator(), False, False, 0)
        heading = Gtk.Label(label="★  Favoris", xalign=0)
        heading.get_style_context().add_class("sidebar-title")
        sidebar.pack_start(heading, False, False, 4)
        self.favorites_list = Gtk.ListBox()
        self.favorites_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.favorites_list.connect("row-activated", self.favorite_activated)
        self.favorites_list.connect("button-press-event", self.favorite_context_menu)
        sidebar.pack_start(self.scrolled(self.favorites_list), True, True, 0)

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root.pack_start(main, True, True, 0)
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        toolbar.set_border_width(16)
        main.pack_start(toolbar, False, False, 0)
        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Rechercher un mot…")
        self.search.get_buffer().connect("inserted-text", self.on_search_inserted_text)
        self.search.connect("search-changed", self.on_search_changed)
        self.search.connect("activate", self.on_search_activate)
        self.search.connect("icon-release", self.on_search_icon_release)
        toolbar.pack_start(self.search, True, True, 0)
        self.favorite_button = Gtk.Button(label="☆  Ajouter aux favoris")
        self.favorite_button.set_sensitive(False)
        self.favorite_button.connect("clicked", self.toggle_favorite)
        toolbar.pack_start(self.favorite_button, False, False, 0)
        dictionary_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        dictionary_bar.set_margin_start(16)
        dictionary_bar.set_margin_end(16)
        dictionary_bar.set_margin_bottom(10)
        main.pack_start(dictionary_bar, False, False, 0)
        self.status = Gtk.Label(label="Préparation du dictionnaire…", xalign=0)
        self.status.get_style_context().add_class("hint")
        dictionary_bar.pack_start(self.status, True, True, 0)
        self.dictionary_select = Gtk.ComboBoxText()
        self.dictionary_select.set_tooltip_text("Choisir un dictionnaire")
        self.dictionary_select.connect("changed", self.on_dictionary_changed)
        self.dictionary_select_stack = Gtk.Stack()
        self.dictionary_select_stack.add_named(self.dictionary_select, "dictionary")
        self.dictionary_select_stack.add_named(Gtk.Box(), "conjugation")
        self.dictionary_select_stack.add_named(Gtk.Box(), "numbers")
        self.dictionary_select_stack.set_visible_child_name("dictionary")
        dictionary_bar.pack_end(self.dictionary_select_stack, False, False, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        content.set_margin_start(14)
        content.set_margin_bottom(14)
        main.pack_start(content, True, True, 0)
        self.results = Gtk.ListBox()
        self.results.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.results.connect("row-selected", self.result_selected)
        self.results_scroll = self.scrolled(self.results)
        self.results_scroll.set_size_request(210, -1)
        self.results_scroll.get_style_context().add_class("results")
        content.pack_start(self.results_scroll, False, False, 0)
        self.results_separator = self.spaced_separator()
        content.pack_start(self.results_separator, False, False, 0)
        self.text = Gtk.TextView()
        self.text.set_editable(False)
        self.text.set_cursor_visible(False)
        self.text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.text.set_left_margin(20)
        self.text.set_right_margin(20)
        self.text.set_top_margin(8)
        self.text.set_pixels_below_lines(3)
        self.buffer = self.text.get_buffer()
        self.buffer.create_tag("bold", weight=Pango.Weight.BOLD)
        self.buffer.create_tag("italic", style=Pango.Style.ITALIC)
        self.buffer.create_tag("heading", weight=Pango.Weight.BOLD, scale=1.15)
        self.buffer.create_tag("link", underline=Pango.Underline.SINGLE)
        self.buffer.create_tag("underline", underline=Pango.Underline.SINGLE)
        self.buffer.create_tag("code", family="monospace")
        self.buffer.create_tag("small", scale=0.85)
        self.buffer.set_text("Saisissez un mot pour consulter sa définition.")
        self.detail_stack = Gtk.Stack()
        self.detail_stack.set_hhomogeneous(False)
        self.detail_stack.set_vhomogeneous(False)
        self.detail_stack.add_named(self.scrolled(self.text), "text")
        self.conjugation_view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.conjugation_view.set_margin_start(20)
        self.conjugation_view.set_margin_end(20)
        self.conjugation_view.set_margin_top(8)
        self.conjugation_view.set_margin_bottom(12)
        self.conjugation_scroll = self.scrolled(self.conjugation_view)
        self.detail_stack.add_named(self.conjugation_scroll, "conjugation")
        self.detail_stack.set_visible_child_name("text")
        self.buffer.connect("changed", lambda buffer: self.detail_stack.set_visible_child_name("text"))
        content.pack_start(self.detail_stack, True, True, 0)

    def menu_bar(self):
        bar = Gtk.MenuBar()
        file_item = Gtk.MenuItem.new_with_mnemonic("_Fichier")
        file_menu = Gtk.Menu()
        quit_item = Gtk.MenuItem.new_with_mnemonic("_Quitter")
        quit_item.connect("activate", lambda item: self.close())
        accelerators = Gtk.AccelGroup()
        self.add_accel_group(accelerators)
        quit_item.add_accelerator("activate", accelerators, Gdk.KEY_q,
                                  Gdk.ModifierType.CONTROL_MASK, Gtk.AccelFlags.VISIBLE)
        file_menu.append(quit_item)
        file_item.set_submenu(file_menu)
        bar.append(file_item)

        view_item = Gtk.MenuItem.new_with_mnemonic("_Affichage")
        view_menu = Gtk.Menu()
        self.dictionary_mode_item = Gtk.RadioMenuItem.new_with_label(None, "Dictionnaire")
        self.conjugation_mode_item = Gtk.RadioMenuItem.new_with_label_from_widget(
            self.dictionary_mode_item, "Conjugaison")
        self.numbers_mode_item = Gtk.RadioMenuItem.new_with_label_from_widget(
            self.dictionary_mode_item, "Nombres")
        self.dictionary_mode_item.connect("toggled", self.on_mode_toggled, "dictionary")
        self.conjugation_mode_item.connect("toggled", self.on_mode_toggled, "conjugation")
        self.numbers_mode_item.connect("toggled", self.on_mode_toggled, "numbers")
        view_menu.append(self.dictionary_mode_item)
        view_menu.append(self.conjugation_mode_item)
        view_menu.append(self.numbers_mode_item)
        view_item.set_submenu(view_menu)
        bar.append(view_item)

        preferences_item = Gtk.MenuItem.new_with_mnemonic("_Préférences")
        preferences_menu = Gtk.Menu()
        settings_item = Gtk.MenuItem.new_with_mnemonic("_Préférences")
        settings_item.connect("activate", self.show_preferences)
        preferences_menu.append(settings_item)
        preferences_item.set_submenu(preferences_menu)
        bar.append(preferences_item)

        help_item = Gtk.MenuItem.new_with_mnemonic("_Aide")
        help_menu = Gtk.Menu()
        credits_item = Gtk.MenuItem.new_with_mnemonic("_Crédits")
        credits_item.connect("activate", self.show_credits)
        help_menu.append(credits_item)
        help_menu.append(Gtk.SeparatorMenuItem())
        about_item = Gtk.MenuItem.new_with_mnemonic("À _propos")
        about_item.connect("activate", self.show_about)
        help_menu.append(about_item)
        help_item.set_submenu(help_menu)
        bar.append(help_item)
        return bar

    def show_preferences(self, item):
        dialog = Gtk.Dialog(title="Préférences", transient_for=self, modal=True)
        dialog.add_button("Fermer", Gtk.ResponseType.CLOSE)
        dialog.set_default_size(400, -1)
        if self.app_icon is not None:
            dialog.set_icon(self.app_icon)
        content = dialog.get_content_area()
        content.set_border_width(18)
        content.set_spacing(12)
        appearance_label = Gtk.Label(label="Affichage", xalign=0)
        appearance_label.get_style_context().add_class("sidebar-title")
        content.pack_start(appearance_label, False, False, 0)
        startup_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        startup_label = Gtk.Label(label="Affichage au démarrage", xalign=0)
        startup_row.pack_start(startup_label, True, True, 0)
        startup_select = Gtk.ComboBoxText()
        for identifier, text in (("last", "Dernier écran utilisé"),
                                 ("numbers", "Nombres"),
                                 ("dictionary", "Dictionnaires"),
                                 ("conjugation", "Conjugaison")):
            startup_select.append(identifier, text)
        startup_select.set_active_id(self.startup_mode)
        startup_select.get_accessible().set_name("Affichage au démarrage")
        startup_select.connect("changed", self.on_startup_mode_changed)
        startup_row.pack_end(startup_select, False, False, 0)
        content.pack_start(startup_row, False, False, 0)
        color_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        color_label = Gtk.Label(label="Afficher les couleurs des dictionnaires", xalign=0)
        color_label.set_line_wrap(True)
        color_row.pack_start(color_label, True, True, 0)
        color_switch = Gtk.Switch()
        color_switch.set_valign(Gtk.Align.CENTER)
        color_switch.set_active(self.dictionary_colors)
        color_switch.get_accessible().set_name("Afficher les couleurs des dictionnaires")
        color_switch.connect("notify::active", self.on_dictionary_colors_changed)
        color_row.pack_end(color_switch, False, False, 0)
        content.pack_start(color_row, False, False, 0)
        content.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)
        label = Gtk.Label(label="Favoris", xalign=0)
        label.get_style_context().add_class("sidebar-title")
        content.pack_start(label, False, False, 0)
        description = Gtk.Label(label="Importez ou exportez vos favoris au format JSON.", xalign=0)
        description.set_line_wrap(True)
        content.pack_start(description, False, False, 0)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        import_button = Gtk.Button(label="Importer les favoris…")
        import_button.connect("clicked", self.import_favorites, dialog)
        buttons.pack_start(import_button, False, False, 0)
        export_button = Gtk.Button(label="Exporter les favoris…")
        export_button.connect("clicked", self.export_favorites, dialog)
        buttons.pack_start(export_button, False, False, 0)
        content.pack_start(buttons, False, False, 0)
        dialog.show_all()
        dialog.set_focus(None)
        dialog.run()
        dialog.destroy()

    def on_startup_mode_changed(self, combo):
        mode = combo.get_active_id()
        if mode is None or mode == self.startup_mode:
            return
        try:
            save_startup_mode(mode)
        except OSError as error:
            combo.handler_block_by_func(self.on_startup_mode_changed)
            combo.set_active_id(self.startup_mode)
            combo.handler_unblock_by_func(self.on_startup_mode_changed)
            self.show_error(f"Impossible d'enregistrer les préférences : {error}", combo.get_toplevel())
            return
        self.startup_mode = mode

    def on_dictionary_colors_changed(self, switch, parameter):
        enabled = switch.get_active()
        if enabled == self.dictionary_colors:
            return
        try:
            save_dictionary_colors(enabled)
        except OSError as error:
            switch.handler_block_by_func(self.on_dictionary_colors_changed)
            switch.set_active(self.dictionary_colors)
            switch.handler_unblock_by_func(self.on_dictionary_colors_changed)
            self.show_error(f"Impossible d'enregistrer les préférences : {error}", switch.get_toplevel())
            return
        self.dictionary_colors = enabled
        if self.mode == "dictionary" and self.dictionary is not None and self.current_word is not None:
            self.show_definition(self.current_word, self.current_entry)

    def choose_favorites_file(self, parent, export=False):
        action = Gtk.FileChooserAction.SAVE if export else Gtk.FileChooserAction.OPEN
        dialog = Gtk.FileChooserDialog(title="Exporter les favoris" if export else "Importer les favoris",
                                       transient_for=parent, action=action)
        dialog.add_buttons("Annuler", Gtk.ResponseType.CANCEL,
                           "Enregistrer" if export else "Ouvrir", Gtk.ResponseType.ACCEPT)
        if export:
            dialog.set_do_overwrite_confirmation(True)
            dialog.set_current_name("favoris.json")
        file_filter = Gtk.FileFilter()
        file_filter.set_name("Fichiers JSON")
        file_filter.add_pattern("*.json")
        dialog.add_filter(file_filter)
        try:
            return Path(dialog.get_filename()) if dialog.run() == Gtk.ResponseType.ACCEPT else None
        finally:
            dialog.destroy()

    def import_favorites(self, button, parent):
        path = self.choose_favorites_file(parent)
        if path is None:
            return
        try:
            imported = read_favorites_export(path)
            updated = list(dict.fromkeys(self.favorites + imported))
            save_favorites(updated)
        except (OSError, ValueError, UnicodeError) as error:
            self.show_error(f"Impossible d'importer les favoris : {error}", parent)
            return
        count = len(updated) - len(self.favorites)
        self.favorites = updated
        self.refresh_favorites()
        self.show_information(f"{count} favori{'s' if count != 1 else ''} ajouté{'s' if count != 1 else ''}.", parent)

    def export_favorites(self, button, parent):
        path = self.choose_favorites_file(parent, export=True)
        if path is None:
            return
        try:
            save_favorites(self.favorites, path)
        except OSError as error:
            self.show_error(f"Impossible d'exporter les favoris : {error}", parent)
            return
        self.show_information("Favoris exportés avec succès.", parent)

    def show_about(self, item):
        version = load_version()
        name = f"dictFR {version}" if version else "dictFR"
        dialog = Gtk.AboutDialog(transient_for=self, modal=True,
                                 program_name=name,
                                 comments="Dictionnaires, conjugaisons et nombres en français.")
        dialog.set_title("À propos de dictFR")
        if self.app_icon is not None:
            dialog.set_logo(self.app_icon)
        add_about_spacing(dialog)
        dialog.show()
        dialog.set_focus(None)
        dialog.run()
        dialog.destroy()

    def show_credits(self, item):
        dialog = Gtk.Dialog(title="Crédits", transient_for=self, modal=True)
        dialog.add_button("Fermer", Gtk.ResponseType.CLOSE)
        dialog.set_default_size(560, 420)
        if self.app_icon is not None:
            dialog.set_icon(self.app_icon)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        dialog.get_content_area().pack_start(scroll, True, True, 0)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        content.set_border_width(18)
        scroll.add(content)

        def add_text(text, heading=False):
            label = Gtk.Label(label=text, xalign=0)
            label.set_line_wrap(True)
            label.set_selectable(not heading)
            if heading:
                label.get_style_context().add_class("sidebar-title")
            content.pack_start(label, False, False, 0)
            return label

        def add_link(title, url):
            link = Gtk.LinkButton.new_with_label(url, title)
            link.set_halign(Gtk.Align.START)
            content.pack_start(link, False, False, 0)
            return link

        try:
            credits = CREDITS_FILE.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            print(f"Impossible de lire les crédits : {error}", file=sys.stderr)
            add_text("Impossible de lire le fichier CREDITS.")
        else:
            parts = re.split(r"(\n[ \t]*\n(?:[ \t]*\n)*)", credits.strip())
            for index in range(0, len(parts), 2):
                blocks = re.split(r"(?m)^[ \t]*---[ \t]*$", parts[index])
                first_widget = True
                for block_index, block in enumerate(blocks):
                    widgets = []
                    if block_index:
                        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
                        content.pack_start(separator, False, False, 0)
                        widgets.append(separator)
                    paragraph = " ".join(block.splitlines()).strip()
                    link = re.fullmatch(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", paragraph)
                    if paragraph.startswith("# "):
                        widgets.append(add_text(paragraph[2:], heading=True))
                    elif link:
                        widgets.append(add_link(link.group(1), link.group(2)))
                    elif paragraph:
                        widgets.append(add_text(paragraph))
                    if widgets and first_widget:
                        if index:
                            widgets[0].set_margin_top((parts[index - 1].count("\n") - 2) * 10)
                        first_widget = False

        dialog.show_all()
        dialog.run()
        dialog.destroy()

    @staticmethod
    def spaced_separator():
        separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        separator.set_margin_start(5)
        separator.set_margin_end(5)
        return separator

    @staticmethod
    def scrolled(child):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(child)
        return scroll

    def refresh_dictionaries(self):
        """Détecte aussi les dictionnaires ajoutés ou retirés pendant l'utilisation."""
        if self.mode != "dictionary":
            return True
        found = dictionary_files(DICTIONARY_DIR)
        dictionaries = {str(files[0]): (files, info, name)
                        for files, info, name in found}
        if dictionaries == self.dictionaries:
            if not dictionaries and not self.load_generation:
                self.dictionary_select.set_sensitive(False)
                self.status.set_text("Aucun dictionnaire trouvé.")
                self.buffer.set_text("Ajoutez un dictionnaire dans le dossier data/dict.")
            return True
        selected = self.dictionary_select.get_active_id()
        self.dictionaries = dictionaries
        self.dictionary_select.handler_block_by_func(self.on_dictionary_changed)
        self.dictionary_select.remove_all()
        names = [item[2] for item in dictionaries.values()]
        for identifier, (files, info, name) in dictionaries.items():
            if names.count(name) > 1:
                name = f"{name} — {files[0].relative_to(DICTIONARY_DIR)}"
            self.dictionary_select.append(identifier, name)
        preferred = str(DICTIONARY_DIR / self.last_dictionary) if self.last_dictionary else None
        if selected in dictionaries:
            new_selected = selected
        elif selected is None and preferred in dictionaries:
            new_selected = preferred
        else:
            new_selected = next(iter(dictionaries), None)
        if new_selected is not None:
            self.dictionary_select.set_active_id(new_selected)
        self.dictionary_select.handler_unblock_by_func(self.on_dictionary_changed)
        self.dictionary_select.set_sensitive(bool(dictionaries))
        if new_selected != selected:
            self.on_dictionary_changed(self.dictionary_select)
        elif new_selected is not None:
            self.footer_label.set_text(word_count_label(dictionaries[new_selected][1]))
        return True

    def on_dictionary_changed(self, combo):
        self.load_generation += 1
        generation = self.load_generation
        if self.search_timer:
            GLib.source_remove(self.search_timer)
            self.search_timer = None
        for row in self.results.get_children():
            self.results.remove(row)
        self.current_word = self.current_entry = None
        self.update_favorite_button()
        if self.dictionary is not None:
            self.dictionary.close()
            self.dictionary = None
        self.info = {}
        identifier = combo.get_active_id()
        self.footer_label.set_text(word_count_label(
            self.dictionaries[identifier][1] if identifier is not None else {}))
        if identifier is None:
            self.status.set_text("Aucun dictionnaire trouvé.")
            self.buffer.set_text("Ajoutez un dictionnaire dans le dossier data/dict.")
            return
        files, info, name = self.dictionaries[identifier]
        self.last_dictionary = str(files[0].relative_to(DICTIONARY_DIR))
        try:
            save_dictionary_selection(self.last_dictionary)
        except OSError as error:
            print(f"Impossible d'enregistrer le dictionnaire sélectionné : {error}", file=sys.stderr)
        self.status.set_text(dictionary_label(info))
        self.buffer.set_text("")
        threading.Thread(target=self.load_dictionary, args=(generation, files, info, name),
                         daemon=True).start()

    def on_mode_toggled(self, item, mode):
        if not item.get_active() or mode == self.mode:
            return
        self.mode_queries[self.mode] = self.search.get_text()
        self.mode = mode
        try:
            save_display_mode(mode)
        except OSError as error:
            print(f"Impossible d'enregistrer l'affichage sélectionné : {error}", file=sys.stderr)
        self.load_generation += 1
        self.conjugation_generation += 1
        if mode != "dictionary" and self.dictionary is not None:
            self.dictionary.close()
            self.dictionary = None
            self.info = {}
        if self.search_timer:
            GLib.source_remove(self.search_timer)
            self.search_timer = None
        for row in self.results.get_children():
            self.results.remove(row)
        self.current_word = self.current_entry = None
        self.lookup_query = self.lookup_word = None
        self.update_favorite_button()
        self.dictionary_select_stack.set_visible_child_name(mode)
        self.dictionary_select.set_sensitive(mode == "dictionary" and bool(self.dictionaries))
        self.results_scroll.set_visible(mode != "numbers")
        self.results_separator.set_visible(mode != "numbers")
        self.search.set_placeholder_text({"dictionary": "Rechercher un mot…",
                          "conjugation": "Rechercher un infinitif…",
                          "numbers": "Saisir un nombre entier…"}[mode])
        self.set_title({"dictionary": "Dictionnaire", "conjugation": "Conjugaison",
                "numbers": "Nombres"}[mode])
        # Effacer avant de limiter la longueur pour préserver la requête précédente.
        self.search.set_text("")
        self.search.set_max_length(MAX_DIGITS if mode == "numbers" else 0)
        self.search.set_input_purpose(Gtk.InputPurpose.DIGITS if mode == "numbers"
                          else Gtk.InputPurpose.FREE_FORM)
        self.search.set_text(self.mode_queries[mode])
        if mode == "dictionary":
            generation = self.load_generation
            self.refresh_dictionaries()
            if generation == self.load_generation:
                self.on_dictionary_changed(self.dictionary_select)
        elif mode == "numbers":
            self.footer_label.set_text(f"Entiers positifs ou nuls · {MAX_DIGITS} chiffres maximum")
            self.update_results()
        elif self.conjugations is not None:
            self.footer_label.set_text(f"Nombre de verbes : {len(self.conjugations.words):,}".replace(",", "\u202f"))
            self.update_results()
        else:
            self.status.set_text("")
            self.footer_label.set_text("")
            self.buffer.set_text("Saisissez un verbe pour visualiser sa conjugaison.")
            generation = self.conjugation_generation
            threading.Thread(target=self.load_conjugations, args=(generation,), daemon=True).start()
        self.search.grab_focus()

    def load_conjugations(self, generation):
        try:
            data = Conjugations(CONJUGATION_DIR)
        except (OSError, ValueError) as error:
            GLib.idle_add(self.conjugations_ready, generation, None, str(error))
        else:
            GLib.idle_add(self.conjugations_ready, generation, data, None)

    def conjugations_ready(self, generation, data, error):
        if self.closed or self.mode != "conjugation" or generation != self.conjugation_generation:
            return False
        if error:
            self.status.set_text("Impossible de charger les conjugaisons.")
            self.buffer.set_text("Placez les fichiers verbs-fr.xml et conjugation-fr.xml "
                                 f"dans data/conj.\n\n{error}")
            return False
        self.conjugations = data
        self.footer_label.set_text(f"Nombre de verbes : {len(data.words):,}".replace(",", "\u202f"))
        if self.search_timer:
            GLib.source_remove(self.search_timer)
            self.search_timer = None
        self.update_results()
        return False

    def load_dictionary(self, generation, files, info, name):
        try:
            path = prepare_index(files, info, CACHE_HOME, lambda: GLib.idle_add(
                self.show_loading, generation, name))
            GLib.idle_add(self.dictionary_ready, generation, files, info, path)
        except Exception as error:
            GLib.idle_add(self.loading_error, generation, str(error))

    def show_loading(self, generation, name):
        if not self.closed and generation == self.load_generation and self.dictionary is None:
            self.status.set_text(f"Chargement : {name}…")
            self.buffer.set_text("Chargement du dictionnaire…")
        return False

    def dictionary_ready(self, generation, files, info, path):
        if self.closed or generation != self.load_generation:
            return False
        dictionary = None
        try:
            dictionary = Dictionary(files, info, path)
            self.dictionary = dictionary
            self.info = info
            self.status.set_text(dictionary_label(info))
            if self.search_timer:
                GLib.source_remove(self.search_timer)
                self.search_timer = None
            self.update_results()
            query = self.search.get_text().strip()
            if query:
                word = self.lookup_word if query == self.lookup_query else query
                self.lookup_query, self.lookup_word = query, word
                self.lookup_exact(word)
            else:
                self.buffer.set_text("Saisissez un mot pour consulter sa définition.")
            self.search.grab_focus()
        except Exception as error:
            if dictionary is not None:
                dictionary.close()
                if self.dictionary is dictionary:
                    self.dictionary = None
                    self.info = {}
            self.current_word = self.current_entry = None
            self.update_favorite_button()
            self.loading_error(generation, str(error))
        return False

    def loading_error(self, generation, message):
        if not self.closed and generation == self.load_generation:
            self.status.set_text("Impossible de charger le dictionnaire.")
            self.buffer.set_text(message)
        return False

    def on_search_inserted_text(self, buffer, position, text, length):
        if self.mode == "numbers" and (not text.isascii() or not text.isdigit()):
            buffer.delete_text(position, length)

    def on_search_changed(self, entry):
        if self.search_timer:
            GLib.source_remove(self.search_timer)
        self.search_timer = GLib.timeout_add(150, self.update_results)

    def on_search_icon_release(self, entry, icon_pos, event):
        if icon_pos == Gtk.EntryIconPosition.SECONDARY:
            self.current_word = self.current_entry = None
            self.lookup_query = self.lookup_word = None
            self.update_favorite_button()
            self.buffer.set_text({"conjugation": "Saisissez un infinitif pour consulter sa conjugaison.",
                                  "dictionary": "Saisissez un mot pour consulter sa définition.",
                                  "numbers": "Saisissez un nombre entier pour l’écrire en lettres."}[self.mode])
            entry.grab_focus()

    def update_results(self):
        self.search_timer = None
        if self.mode == "numbers":
            return self.update_number_result()
        if self.mode == "conjugation":
            return self.update_verb_results()
        if self.dictionary is None:
            return False
        for row in self.results.get_children():
            self.results.remove(row)
        query = search_key(self.search.get_text().strip())
        if not query:
            self.status.set_text(dictionary_label(self.info))
            self.current_word = self.current_entry = None
            self.lookup_query = self.lookup_word = None
            self.update_favorite_button()
            self.buffer.set_text("Saisissez un mot pour consulter sa définition.")
            return False
        rows = self.dictionary.search(self.search.get_text(), RESULT_LIMIT)
        for word, entry_id in rows[:RESULT_LIMIT]:
            row = Gtk.ListBoxRow()
            row.word, row.entry_id = word, entry_id
            label = Gtk.Label(label=word.lower(), xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            row.add(label)
            self.results.add(row)
        self.results.show_all()
        self.status.set_text("Plus de 100 résultats." if len(rows) > RESULT_LIMIT
                             else "Aucun résultat" if not rows
                             else f"{len(rows)} résultat{'s' if len(rows) > 1 else ''}")
        return False

    def update_number_result(self):
        value = self.search.get_text()
        self.status.set_text("Écriture des nombres en lettres")
        if not value:
            self.buffer.set_text("Saisissez un nombre entier pour l’écrire en lettres.")
        else:
            try:
                words = en_lettres(value)
                self.buffer.set_text("")
                self.buffer.insert_with_tags_by_name(self.buffer.get_end_iter(), value + "\n\n", "heading")
                self.buffer.insert(self.buffer.get_end_iter(), words)
            except ValueError as error:
                self.buffer.set_text(str(error))
        return False

    def update_verb_results(self):
        if self.conjugations is None:
            return False
        for row in self.results.get_children():
            self.results.remove(row)
        query = self.search.get_text().strip()
        if not query:
            self.status.set_text("Conjugaison")
            self.buffer.set_text("Saisissez un verbe pour visualiser sa conjugaison.")
            return False
        words = self.conjugations.search(query, RESULT_LIMIT)
        for word in words[:RESULT_LIMIT]:
            row = Gtk.ListBoxRow()
            row.word = word
            label = Gtk.Label(label=word, xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            row.add(label)
            self.results.add(row)
        self.results.show_all()
        self.status.set_text("Plus de 100 résultats." if len(words) > RESULT_LIMIT
                             else "Aucun résultat" if not words
                             else f"{len(words)} résultat{'s' if len(words) > 1 else ''}")
        if not words:
            self.buffer.set_text("Aucun verbe trouvé.")
        return False

    def on_search_activate(self, entry):
        if self.mode == "numbers":
            if self.search_timer:
                GLib.source_remove(self.search_timer)
                self.search_timer = None
            self.update_results()
            return
        if self.mode == "conjugation":
            if self.conjugations is None:
                return
            if self.search_timer:
                GLib.source_remove(self.search_timer)
                self.search_timer = None
            self.update_results()
            query = entry.get_text().strip()
            if not query:
                return
            rows = self.results.get_children()
            exact = next((row for row in rows if row.word.casefold() == query.casefold()), None)
            if exact is None:
                exact = next((row for row in rows if search_key(row.word) == search_key(query)), None)
            if exact or rows:
                self.results.select_row(exact or rows[0])
            return
        if self.dictionary is None:
            return
        if self.search_timer:
            GLib.source_remove(self.search_timer)
            self.search_timer = None
        self.update_results()
        word = entry.get_text().strip()
        if not word:
            return
        self.lookup_query = self.lookup_word = word
        if not self.lookup_exact(word):
            rows = self.results.get_children()
            if rows:
                self.results.select_row(rows[0])

    def lookup_exact(self, word):
        match = self.dictionary.lookup_exact(word)
        if match:
            self.show_definition(*match)
            return True
        self.current_word = self.current_entry = None
        self.update_favorite_button()
        self.buffer.set_text("Aucune définition trouvée.")
        return False

    def result_selected(self, box, row):
        if row:
            if self.mode == "conjugation":
                self.show_conjugation(row.word)
            elif self.mode == "dictionary":
                self.show_definition(row.word, row.entry_id)

    def show_conjugation(self, word):
        sections = self.conjugations.conjugate(word)
        # Le tampon conserve une représentation textuelle accessible aux autres
        # traitements ; la présentation visible utilise des blocs adaptatifs.
        self.buffer.set_text("")
        self.buffer.insert_with_tags_by_name(self.buffer.get_end_iter(), word.upper() + "\n\n", "heading")
        categories = {name: [] for name in CONJUGATION_CATEGORIES}
        for title, lines in sections:
            self.buffer.insert_with_tags_by_name(self.buffer.get_end_iter(), title + "\n", "bold")
            self.buffer.insert(self.buffer.get_end_iter(), "\n".join(lines) + "\n\n")
            category, _, tense = title.partition(" — ")
            categories.setdefault(category, []).append((tense, lines))

        for child in self.conjugation_view.get_children():
            self.conjugation_view.remove(child)
        heading = Gtk.Label(label=word.upper(), xalign=0)
        heading.get_style_context().add_class("conjugation-word")
        self.conjugation_view.pack_start(heading, False, False, 0)
        for category, tenses in categories.items():
            if not tenses:
                continue
            section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            section.set_margin_top(25)
            label = Gtk.Label(label=category, xalign=0)
            label.get_style_context().add_class("conjugation-category")
            section.pack_start(label, False, False, 0)
            section.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_min_children_per_line(1)
            flow.set_max_children_per_line(4)
            flow.set_column_spacing(20)
            flow.set_row_spacing(12)
            flow.set_homogeneous(False)
            for tense, lines in tenses:
                block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
                title_label = Gtk.Label(label=tense, xalign=0)
                title_label.get_style_context().add_class("conjugation-tense")
                forms = Gtk.Label(label="\n".join(lines), xalign=0, yalign=0)
                for text in (title_label, forms):
                    text.set_line_wrap(True)
                    text.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
                    text.set_max_width_chars(28)
                    text.set_selectable(True)
                    block.pack_start(text, False, False, 0)
                flow.add(block)
            section.pack_start(flow, False, False, 0)
            self.conjugation_view.pack_start(section, False, False, 0)
        self.conjugation_view.show_all()
        self.detail_stack.set_visible_child_name("conjugation")
        self.conjugation_scroll.get_vadjustment().set_value(0)

    def show_definition(self, word, entry_id):
        try:
            fields = self.dictionary.definition(entry_id)
            # Le Littré sépare ses citations par de simples retours à la ligne.
            # Le Wiktionnaire conserve son espacement habituel.
            self.text.set_pixels_below_lines(8 if any(kind == "g" and text
                                                       for kind, text in fields) else 3)
            self.buffer.set_text("")
            for kind, text in fields:
                if not text:
                    continue
                if self.buffer.get_char_count():
                    self.buffer.insert(self.buffer.get_end_iter(), "\n\n")
                if kind in ("h", "g", "x"):
                    start_offset = self.buffer.get_char_count()
                    if kind == "g":
                        text = join_pango_sense_numbers(text)
                    parser = DefinitionHTML(self.buffer, kind, self.dictionary_colors)
                    parser.feed(text)
                    parser.close()
                    if kind == "x":
                        compact_xdxf_paragraphs(self.buffer, start_offset)
                else:
                    self.buffer.insert(self.buffer.get_end_iter(), text)
            remove_unspecified_dates(self.buffer)
            if not self.buffer.get_char_count():
                self.buffer.set_text("Aucune définition textuelle disponible.")
            self.buffer.insert_with_tags_by_name(self.buffer.get_start_iter(), word.upper() + "\n\n", "heading")
            self.current_word, self.current_entry = word, entry_id
            self.lookup_query = self.search.get_text().strip()
            first_form = word.partition(",")[0].strip()
            self.lookup_word = (self.lookup_query if self.lookup_query and
                                search_key(first_form) == search_key(self.lookup_query) else word)
            self.update_favorite_button()
        except Exception as error:
            self.current_word = self.current_entry = None
            self.favorite_button.set_sensitive(False)
            self.buffer.set_text(f"Impossible de lire cette définition : {error}")

    def update_favorite_button(self):
        already = bool(self.current_word) and self.current_word.lower() in self.favorites
        self.favorite_button.set_label("★  Retirer des favoris" if already else "☆  Ajouter aux favoris")
        self.favorite_button.set_sensitive(self.mode == "dictionary" and bool(self.current_word))

    def refresh_favorites(self):
        for row in self.favorites_list.get_children():
            self.favorites_list.remove(row)
        for word in sorted(self.favorites, key=search_key):
            row = Gtk.ListBoxRow()
            row.word = word
            label = Gtk.Label(label=word, xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            row.add(label)
            self.favorites_list.add(row)
        self.favorites_list.show_all()
        self.update_favorite_button()

    def toggle_favorite(self, button):
        word = self.current_word.lower() if self.current_word else None
        if not word:
            return
        if word in self.favorites:
            self.remove_favorite(button, word)
            return
        updated = self.favorites + [word]
        try:
            save_favorites(updated)
        except OSError as error:
            self.show_error(f"Impossible d'enregistrer les favoris : {error}")
            return
        self.favorites = updated
        self.refresh_favorites()

    def favorite_context_menu(self, box, event):
        if event.button != 3:
            return False
        row = box.get_row_at_y(int(event.y))
        if row is None:
            return False
        menu = Gtk.Menu()
        remove = Gtk.MenuItem(label="Supprimer")
        remove.connect("activate", self.remove_favorite, row.word)
        menu.append(remove)
        # GTK désactive le menu avant d'émettre l'activation de l'élément.
        menu.connect("deactivate", lambda widget: GLib.idle_add(widget.destroy))
        menu.show_all()
        menu.popup_at_pointer(event)
        return True

    def remove_favorite(self, item, word):
        updated = [favorite for favorite in self.favorites if favorite != word]
        try:
            save_favorites(updated)
        except OSError as error:
            self.show_error(f"Impossible d'enregistrer les favoris : {error}")
            return
        self.favorites = updated
        self.refresh_favorites()

    def favorite_activated(self, box, row):
        if self.mode != "dictionary":
            self.dictionary_mode_item.set_active(True)
        self.search.set_text(row.word)
        self.on_search_activate(self.search)

    def show_error(self, message, parent=None):
        dialog = Gtk.MessageDialog(transient_for=parent or self, modal=True,
                                   message_type=Gtk.MessageType.ERROR,
                                   buttons=Gtk.ButtonsType.CLOSE, text=message)
        dialog.run()
        dialog.destroy()

    def show_information(self, message, parent=None):
        dialog = Gtk.MessageDialog(transient_for=parent or self, modal=True,
                                   message_type=Gtk.MessageType.INFO,
                                   buttons=Gtk.ButtonsType.CLOSE, text=message)
        dialog.run()
        dialog.destroy()

    def on_configure(self, window, event):
        state = event.window.get_state()
        if not state & (Gdk.WindowState.MAXIMIZED | Gdk.WindowState.FULLSCREEN):
            self.window_size = (event.width, event.height)
        return False

    def on_window_state(self, window, event):
        self.window_maximized = bool(event.new_window_state & Gdk.WindowState.MAXIMIZED)
        return False

    def on_destroy(self, window):
        self.closed = True
        try:
            save_window_settings(*self.window_size, self.window_maximized)
        except OSError as error:
            print(f"Impossible d'enregistrer les dimensions de la fenêtre : {error}", file=sys.stderr)
        if self.search_timer:
            GLib.source_remove(self.search_timer)
        GLib.source_remove(self.discovery_timer)
        if self.dictionary is not None:
            self.dictionary.close()
            self.dictionary = None
        Gtk.main_quit()


def main():
    GLib.set_prgname("dictFR")
    Gdk.set_program_class("DictFR")
    if not Gtk.init_check()[0]:
        print("Impossible d'ouvrir l'interface graphique GTK.", file=sys.stderr)
        return 1
    window = DictionaryWindow()
    window.show_all()
    window.restore_display_mode()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
