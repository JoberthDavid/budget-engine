"""Data-base e referência no padrão das telas e relatórios: "jan/2017"."""

from datetime import date

MONTHS = ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")


def month_year(value) -> str:
    """date, datetime, '2017-01-01' ou '2017-01' → 'jan/2017'.

    Vazio vira ''; texto em outro formato volta como veio.
    """
    if value is None or value == "":
        return ""
    if isinstance(value, date):
        return f"{MONTHS[value.month - 1]}/{value.year}"
    text = str(value).strip()
    if len(text) >= 7 and text[4] == "-" and text[:4].isdigit() and text[5:7].isdigit():
        month = int(text[5:7])
        if 1 <= month <= 12:
            return f"{MONTHS[month - 1]}/{text[:4]}"
    return text
