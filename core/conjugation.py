"""Lecture et présentation des conjugaisons françaises au format Verbiste.

Ce module ne dépend que de la bibliothèque standard, et non de GTK.
"""

from bisect import bisect_left
from pathlib import Path
import unicodedata
import xml.etree.ElementTree as ET


_TENSES = {
    ("infinitive", "infinitive-present"): ("Infinitif — Présent", 1),
    ("indicative", "present"): ("Indicatif — Présent", 6),
    ("indicative", "imperfect"): ("Indicatif — Imparfait", 6),
    ("indicative", "future"): ("Indicatif — Futur simple", 6),
    ("indicative", "simple-past"): ("Indicatif — Passé simple", 6),
    ("conditional", "present"): ("Conditionnel — Présent", 6),
    ("subjunctive", "present"): ("Subjonctif — Présent", 6),
    ("subjunctive", "imperfect"): ("Subjonctif — Imparfait", 6),
    ("imperative", "imperative-present"): ("Impératif — Présent", 3),
    ("participle", "present-participle"): ("Participe — Présent", 1),
    ("participle", "past-participle"): ("Participe — Passé", 4),
}
_PRONOUNS = ("je", "tu", "il/elle", "nous", "vous", "ils/elles")
_SUBJUNCTIVE = ("que je", "que tu", "qu'il/elle", "que nous", "que vous", "qu'ils/elles")
_IMPERATIVE = ("tu", "nous", "vous")
_PAST_PARTICIPLE = ("masculin singulier", "masculin pluriel",
                    "féminin singulier", "féminin pluriel")


def _key(text):
    return "".join(character for character in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(character))


def _read_xml(path, root_name):
    try:
        root = ET.parse(path).getroot()
    except OSError as error:
        raise OSError(f"Impossible de lire {path} : {error.strerror or error}") from error
    except (ET.ParseError, ValueError) as error:
        raise ValueError(f"XML invalide dans {path} : {error}") from error
    if root.tag != root_name:
        raise ValueError(f"XML invalide dans {path} : racine {root_name!r} attendue")
    return root


def _invalid(path, detail):
    raise ValueError(f"Données invalides dans {path} : {detail}")


def _templates(path):
    root = _read_xml(path, "conjugation-fr")
    templates = {}
    for template in root:
        name = template.get("name", "").strip()
        if template.tag != "template" or name.count(":") != 1 or name in templates:
            _invalid(path, f"modèle absent, mal nommé ou répété : {name!r}")
        sections = []
        seen = set()
        for mode in template:
            for tense in mode:
                kind = (mode.tag, tense.tag)
                if kind not in _TENSES or kind in seen:
                    _invalid(path, f"temps inconnu ou répété {kind!r} dans {name!r}")
                seen.add(kind)
                title, count = _TENSES[kind]
                if len(tense) != count or any(person.tag != "p" for person in tense):
                    _invalid(path, f"nombre de cases incorrect pour {name!r}, {title}")
                rows = []
                for person in tense:
                    if any(form.tag != "i" or len(form) for form in person):
                        _invalid(path, f"forme incorrecte pour {name!r}, {title}")
                    # <p/> est une case absente ; <i/> est une terminaison vide.
                    rows.append(tuple((form.text or "").strip() for form in person))
                sections.append((kind, title, rows))
        if not sections:
            _invalid(path, f"modèle vide : {name!r}")
        templates[name] = sections
    if not templates:
        _invalid(path, "aucun modèle")
    return templates


def _elides(form, aspirate_h):
    initial = _key(form[:1])
    return bool(initial and (initial in "aeiouy" or (initial == "h" and not aspirate_h)))


def _format_form(kind, index, form, aspirate_h):
    mode, tense = kind
    if mode in ("indicative", "conditional", "subjunctive"):
        pronouns = _SUBJUNCTIVE if mode == "subjunctive" else _PRONOUNS
        pronoun = pronouns[index]
        if index == 0 and form != "—" and _elides(form, aspirate_h):
            pronoun = "que j'" if mode == "subjunctive" else "j'"
            return pronoun + form
        return f"{pronoun} {form}"
    if mode == "imperative":
        return f"{form} ({_IMPERATIVE[index]})"
    if tense == "past-participle":
        return f"{_PAST_PARTICIPLE[index]} : {form}"
    return form


class Conjugations:
    """Charge les deux fichiers XML d'un répertoire de données Verbiste.

    Les données illisibles lèvent OSError ; un XML ou des données incohérentes
    lèvent ValueError avec le fichier et le motif. Les modèles multiples d'un
    infinitif sont conservés dans l'ordre du fichier des verbes.
    """

    def __init__(self, directory):
        directory = Path(directory)
        template_path = directory / "conjugation-fr.xml"
        verbs_path = directory / "verbs-fr.xml"
        self._templates = _templates(template_path)
        root = _read_xml(verbs_path, "verbs-fr")
        self._verbs = {}
        for entry in root:
            infinitives = entry.findall("i")
            names = entry.findall("t")
            if (entry.tag != "v" or len(infinitives) != 1 or len(names) != 1
                    or any(child.tag not in ("i", "t", "aspirate-h") for child in entry)
                    or len(entry.findall("aspirate-h")) > 1):
                _invalid(verbs_path, "entrée de verbe incorrecte")
            word = (infinitives[0].text or "").strip()
            name = (names[0].text or "").strip()
            if not word or name not in self._templates:
                _invalid(verbs_path, f"infinitif ou modèle inconnu : {word!r}, {name!r}")
            suffix = name.split(":", 1)[1]
            if not word.endswith(suffix):
                _invalid(verbs_path, f"{word!r} ne se termine pas par {suffix!r} (modèle {name!r})")
            stem = word[:-len(suffix)] if suffix else word
            self._verbs.setdefault(word, []).append((name, stem, entry.find("aspirate-h") is not None))
        if not self._verbs:
            _invalid(verbs_path, "aucun verbe")
        self.words = sorted(self._verbs, key=lambda word: (_key(word), word))
        self._keys = [_key(word) for word in self.words]

    def search(self, query, limit):
        """Cherche par préfixe sans casse ni accents, avec un résultat supplémentaire.

        Une requête vide correspond à tous les mots. Une limite négative est
        invalide ; une limite nulle peut renvoyer un résultat supplémentaire.
        """
        if limit < 0:
            raise ValueError("La limite doit être positive ou nulle")
        key = _key(query.strip())
        start = bisect_left(self._keys, key)
        result = []
        for index in range(start, min(len(self.words), start + limit + 1)):
            if not self._keys[index].startswith(key):
                break
            result.append(self.words[index])
        return result

    def conjugate(self, word):
        """Renvoie les couples (titre, lignes), ou [] si l'infinitif est inconnu.

        La recherche du verbe est exacte. Les variantes sont séparées par « / » ;
        une case vide est représentée par « — ». L'ordre est celui des XML.
        """
        entries = self._verbs.get(word, ())
        result = []
        for number, (name, stem, aspirate_h) in enumerate(entries, 1):
            for kind, title, rows in self._templates[name]:
                if len(entries) > 1:
                    title = f"{title} [modèle {number} : {name}]"
                lines = []
                for index, endings in enumerate(rows):
                    forms = [stem + ending for ending in endings] if endings else ["—"]
                    lines.append(" / ".join(_format_form(kind, index, form, aspirate_h)
                                            for form in forms))
                result.append((title, lines))
        return result