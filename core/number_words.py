"""Écriture des nombres entiers en français (orthographe traditionnelle)."""

MAX_DIGITS = 18

UNITS = ("zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept",
         "huit", "neuf", "dix", "onze", "douze", "treize", "quatorze",
         "quinze", "seize")
TENS = ("", "", "vingt", "trente", "quarante", "cinquante", "soixante")
SCALES = ("", "mille", "million", "milliard", "billion", "billiard")


def _under_hundred(number, final=True):
    if number < 17:
        return UNITS[number]
    if number < 20:
        return "dix-" + UNITS[number - 10]
    if number < 70:
        tens, unit = divmod(number, 10)
        if unit == 1:
            return TENS[tens] + " et un"
        return TENS[tens] + ("-" + UNITS[unit] if unit else "")
    if number < 80:
        return "soixante et onze" if number == 71 else "soixante-" + _under_hundred(number - 60)
    if number == 80:
        return "quatre-vingts" if final else "quatre-vingt"
    return "quatre-vingt-" + _under_hundred(number - 80)


def _under_thousand(number, final=True):
    hundreds, remainder = divmod(number, 100)
    if not hundreds:
        return _under_hundred(remainder, final)
    prefix = "cent" if hundreds == 1 else UNITS[hundreds] + " cent"
    if not remainder:
        return prefix + ("s" if hundreds > 1 and final else "")
    return prefix + " " + _under_hundred(remainder, final)


def en_lettres(value):
    """Convertit une chaîne de 1 à 18 chiffres ASCII en lettres françaises.

    Les zéros initiaux sont acceptés. Une valeur invalide lève ValueError.
    """
    if (not isinstance(value, str) or not value or len(value) > MAX_DIGITS
            or not value.isascii() or not value.isdigit()):
        raise ValueError(f"Saisissez de 1 à {MAX_DIGITS} chiffres.")
    number = int(value)
    if not number:
        return "zéro"
    groups = []
    index = 0
    while number:
        number, group = divmod(number, 1000)
        if group:
            scale = SCALES[index]
            if index == 1 and group == 1:
                words = scale
            else:
                words = _under_thousand(group, final=index != 1)
                if scale:
                    words += " " + scale + ("s" if index > 1 and group > 1 else "")
            groups.append(words)
        index += 1
    return " ".join(reversed(groups))