"""Lecture des dictionnaires StarDict et recherche dans leur index en cache.

Ce module ne dépend que de la bibliothèque standard. Préparer l'index dans un
thread de travail, puis construire et utiliser Dictionary dans le même thread :
la connexion SQLite appartient au thread qui crée l'objet.
"""

import gzip
import hashlib
import os
from pathlib import Path
import sqlite3
import struct
import unicodedata
import uuid
import zlib


def search_key(word):
    """Ignore la casse et les accents pour faciliter la recherche."""
    return "".join(c for c in unicodedata.normalize("NFKD", word.casefold())
                   if not unicodedata.combining(c))


def read_info(path):
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    if not lines or not lines[0].startswith("StarDict's dict ifo file"):
        raise ValueError("Le fichier .ifo n'est pas un fichier valide.")
    return dict(line.split("=", 1) for line in lines[1:] if "=" in line)


def dictionary_files(directory):
    """Retourne les tuples (fichiers, métadonnées, nom) des dictionnaires complets."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    dictionaries = []
    for ifo in sorted(directory.rglob("*.ifo")):
        prefix = ifo.with_suffix("")
        idx = Path(str(prefix) + ".idx")
        data = next((p for p in (Path(str(prefix) + ".dict.dz"),
                                  Path(str(prefix) + ".dict")) if p.is_file()), None)
        if idx.is_file() and data:
            try:
                info = read_info(ifo)
            except (OSError, UnicodeError, ValueError):
                continue
            files = (ifo, idx, data, Path(str(prefix) + ".syn"))
            name = info.get("bookname") or ifo.parent.name
            dictionaries.append((files, info, name))
    return dictionaries


class DictData:
    """Accès direct aux blocs dictzip, sans décompresser tout le dictionnaire."""

    def __init__(self, path):
        self.path = Path(path)
        self.file = open(self.path, "rb")
        self.compressed = self.path.name.endswith(".dz")
        self.chunk_size = None
        self.chunk_offsets = []
        self.chunk_lengths = []
        self.cached_chunk = None
        self.cached_data = None
        if self.compressed:
            try:
                self._read_header()
            except Exception:
                self.file.close()
                raise

    def _read_header(self):
        header = self.file.read(10)
        if len(header) != 10 or header[:3] != b"\x1f\x8b\x08":
            raise ValueError("Fichier .dict.dz invalide.")
        flags = header[3]
        extra = b""
        if flags & 4:
            raw_length = self.file.read(2)
            if len(raw_length) != 2:
                raise ValueError("En-tête dictzip incomplet.")
            extra = self.file.read(struct.unpack("<H", raw_length)[0])
        position = 0
        while position + 4 <= len(extra):
            name = extra[position:position + 2]
            length = struct.unpack_from("<H", extra, position + 2)[0]
            field = extra[position + 4:position + 4 + length]
            if len(field) != length:
                raise ValueError("En-tête dictzip incomplet.")
            if name == b"RA" and len(field) >= 6:
                version, self.chunk_size, count = struct.unpack_from("<HHH", field)
                if version != 1 or not self.chunk_size or len(field) != 6 + 2 * count:
                    raise ValueError("Index dictzip non pris en charge.")
                self.chunk_lengths = struct.unpack_from(f"<{count}H", field, 6)
            position += 4 + length
        for flag in (8, 16):
            if flags & flag:
                while True:
                    char = self.file.read(1)
                    if not char:
                        raise ValueError("En-tête gzip incomplet.")
                    if char == b"\0":
                        break
        if flags & 2:
            self.file.read(2)
        offset = self.file.tell()
        for length in self.chunk_lengths:
            self.chunk_offsets.append(offset)
            offset += length

    def read(self, offset, size):
        if offset < 0 or size < 0:
            raise ValueError("Position de définition invalide.")
        if not size:
            return b""
        if not self.compressed:
            self.file.seek(offset)
            result = self.file.read(size)
        elif not self.chunk_size:
            with gzip.open(self.path, "rb") as stream:
                stream.seek(offset)
                result = stream.read(size)
        else:
            first, last = offset // self.chunk_size, (offset + size - 1) // self.chunk_size
            if last >= len(self.chunk_offsets):
                raise ValueError("La définition dépasse les données du dictionnaire.")
            pieces = []
            for number in range(first, last + 1):
                if self.cached_chunk != number:
                    self.file.seek(self.chunk_offsets[number])
                    packed = self.file.read(self.chunk_lengths[number])
                    self.cached_data = zlib.decompressobj(-zlib.MAX_WBITS).decompress(packed)
                    self.cached_chunk = number
                pieces.append(self.cached_data)
            start = offset - first * self.chunk_size
            result = b"".join(pieces)[start:start + size]
        if len(result) != size:
            raise ValueError("Données de définition incomplètes.")
        return result

    def close(self):
        self.file.close()


def index_records(path, offset_bits):
    data = path.read_bytes()
    pos = 0
    fmt = ">QI" if offset_bits == "64" else ">II"
    length = struct.calcsize(fmt)
    while pos < len(data):
        end = data.find(b"\0", pos)
        if end < 0 or end + 1 + length > len(data):
            raise ValueError("Index .idx incomplet ou invalide.")
        word = data[pos:end].decode("utf-8")
        offset, size = struct.unpack_from(fmt, data, end + 1)
        yield word, offset, size
        pos = end + 1 + length


def synonym_records(path):
    if not path.is_file():
        return
    data = path.read_bytes()
    pos = 0
    while pos < len(data):
        end = data.find(b"\0", pos)
        if end < 0 or end + 5 > len(data):
            raise ValueError("Index .syn incomplet ou invalide.")
        word = data[pos:end].decode("utf-8")
        number = struct.unpack_from(">I", data, end + 1)[0]
        yield word, number + 1
        pos = end + 5


def cache_path(files, cache_home):
    """Identifie les fichiers, même si le point de montage AppImage change."""
    signature = []
    appdir = os.environ.get("APPDIR")
    appdir = Path(appdir).resolve() if appdir and Path(appdir).is_absolute() else None
    for path in files:
        if path.exists():
            stat = path.stat()
            resolved = path.resolve()
            try:
                identity = f"AppImage:{resolved.relative_to(appdir)}" if appdir else str(resolved)
            except ValueError:
                identity = str(resolved)
            signature.append(f"{identity}:{stat.st_size}:{stat.st_mtime_ns}")
    digest = hashlib.sha256("\n".join(signature).encode()).hexdigest()[:24]
    return Path(cache_home) / "dictFR" / f"index-{digest}.sqlite3"


def prepare_index(files, info, cache_home, on_cache_miss=None):
    """Prépare l'index en cache et renvoie son chemin, sans connexion persistante.

    Cette fonction peut être exécutée dans un thread différent de Dictionary.
    Le rappel optionnel est appelé dans ce thread avant une construction.
    """
    destination = cache_path(files, cache_home)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file():
        return destination
    if on_cache_miss is not None:
        on_cache_miss()
    temporary = destination.with_name(destination.name + "." + uuid.uuid4().hex + ".tmp")
    connection = None
    try:
        connection = sqlite3.connect(temporary)
        connection.executescript("""
            PRAGMA journal_mode=OFF;
            PRAGMA synchronous=OFF;
            CREATE TABLE entries (id INTEGER PRIMARY KEY, offset INTEGER NOT NULL, size INTEGER NOT NULL);
            CREATE TABLE words (key TEXT NOT NULL, word TEXT NOT NULL, entry_id INTEGER NOT NULL);
        """)
        batch = []
        for number, (word, offset, size) in enumerate(index_records(files[1], info.get("idxoffsetbits", "32")), 1):
            batch.append((number, offset, size, search_key(word), word))
            if len(batch) >= 10000:
                insert_entries(connection, batch)
                batch.clear()
        if batch:
            insert_entries(connection, batch)
        synonyms = []
        for word, entry_id in synonym_records(files[3]):
            synonyms.append((search_key(word), word, entry_id))
            if len(synonyms) >= 10000:
                connection.executemany("INSERT INTO words VALUES (?, ?, ?)", synonyms)
                synonyms.clear()
        if synonyms:
            connection.executemany("INSERT INTO words VALUES (?, ?, ?)", synonyms)
        connection.execute("CREATE INDEX words_key ON words (key, word)")
        connection.commit()
        connection.close()
        connection = None
        os.replace(temporary, destination)
        return destination
    finally:
        if connection is not None:
            connection.close()
        temporary.unlink(missing_ok=True)


def insert_entries(connection, batch):
    connection.executemany("INSERT INTO entries VALUES (?, ?, ?)",
                           ((n, offset, size) for n, offset, size, _, _ in batch))
    connection.executemany("INSERT INTO words VALUES (?, ?, ?)",
                           ((key, word, n) for n, _, _, key, word in batch))


def definition_fields(data, sequence):
    """Extrait les champs textuels ; ignore les champs binaires."""
    fields = []
    pos = 0
    types = iter(sequence) if sequence else None
    while pos < len(data):
        if types is None:
            kind = chr(data[pos])
            pos += 1
            last = False
        else:
            try:
                kind = next(types)
            except StopIteration:
                break
            last = len(fields) == len(sequence) - 1
        if last:
            value = data[pos:]
            pos = len(data)
        elif kind.islower():
            end = data.find(b"\0", pos)
            if end < 0:
                raise ValueError("Champ texte incomplet.")
            value, pos = data[pos:end], end + 1
        else:
            if pos + 4 > len(data):
                raise ValueError("Champ binaire incomplet.")
            length = struct.unpack_from(">I", data, pos)[0]
            pos += 4
            if pos + length > len(data):
                raise ValueError("Champ binaire incomplet.")
            value, pos = data[pos:pos + length], pos + length
        fields.append((kind, value.decode("utf-8", "replace") if kind.islower() else ""))
    return fields


class Dictionary:
    """Dictionnaire ouvert sur un index préparé, à utiliser dans son thread créateur.

    search renvoie jusqu'à limit + 1 couples (mot, identifiant), le résultat
    supplémentaire permettant de signaler une liste tronquée. lookup_exact
    renvoie un tel couple ou None ; definition renvoie les couples (type, texte)
    et lève ValueError si l'identifiant est absent. close est idempotent.
    """

    def __init__(self, files, info, index_path):
        self.info = info
        self._db = None
        self._data = None
        try:
            self._db = sqlite3.connect(index_path)
            self._data = DictData(files[2])
        except BaseException:
            self.close()
            raise

    def search(self, query, limit):
        if limit < 0:
            raise ValueError("La limite doit être positive ou nulle")
        key = search_key(query.strip())
        return self._db.execute(
            "SELECT word, entry_id FROM words WHERE key >= ? AND key < ? "
            "ORDER BY key, word LIMIT ?", (key, key + chr(0x10ffff), limit + 1)).fetchall()

    def lookup_exact(self, word):
        key = search_key(word)
        match = self._db.execute(
            "SELECT word, entry_id FROM words WHERE key = ? ORDER BY (word = ?) DESC, word LIMIT 1",
            (key, word)).fetchone()
        if not match:
            prefix = key + ","
            match = self._db.execute(
                "SELECT word, entry_id FROM words WHERE key >= ? AND key < ? "
                "ORDER BY key, word LIMIT 1", (prefix, prefix + chr(0x10ffff))).fetchone()
        return match

    def definition(self, entry_id):
        row = self._db.execute("SELECT offset, size FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            raise ValueError("Cette entrée du dictionnaire est introuvable.")
        return definition_fields(self._data.read(*row), self.info.get("sametypesequence", ""))

    def close(self):
        try:
            if self._data is not None:
                self._data.close()
        finally:
            self._data = None
            if self._db is not None:
                try:
                    self._db.close()
                finally:
                    self._db = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
