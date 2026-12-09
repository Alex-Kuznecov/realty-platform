"""Поиск кадастровых номеров в тексте объявления.

Ищем номера только в «Описании» и «Дополнительной информации» объявления.
Поле «Адрес» сюда не передаётся: по решению заказчика оно ни на что не влияет.

Формат кадастрового номера: АА:ВВ:ССССССС:КК
    АА        — код региона (Нижегородская область = 52)
    ВВ        — код района
    СССССС(С) — номер кадастрового квартала (6 или 7 цифр)
    КК        — номер объекта в квартале (1–7 цифр)

Номер без последней части (АА:ВВ:ССССССС) — это кадастровый квартал,
а не объект. Кварталы тоже собираем: они дают примерное место на карте.

Распознаются все сочетания искажений:
    разделитель «:» или «;» (а также «：»), в любой комбинации;
    любое число пробелов вокруг разделителей (обычные, табуляция,
        неразрывные и узкие пробелы);
    буква «О»/«о» (русская или латинская) вместо нуля;
    запись совсем без двоеточий — через пробелы, дефисы, точки, косую
        черту или подчёркивание.

Правило надёжности: запись без двоеточий (или с одним двоеточием)
принимается, только если рядом стоит слово «кадастровый», «кад. номер»,
«КН» или «к/н». Иначе это может быть телефон, цена или другие числа.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Коды регионов, номера которых принимаем. На пилоте — только Нижегородская область.
DEFAULT_REGIONS: frozenset[str] = frozenset({"52"})

# Буквы, похожие на ноль: русская и латинская «о» в обоих регистрах.
_ZERO_LIKE = "OoОо"

# Горизонтальные пробелы: обычный, табуляция, неразрывный, узкие.
_SP = r"[ \t    ]"
_SP_CHARS = " \t    "

# Разделители-«двоеточия»: двоеточие, точка с запятой, полноширинное двоеточие.
_COLON_CHARS = ":;："
# Прочие разделители, допустимые только рядом с ключевым словом.
_OTHER_SEP_CHARS = ".-–—_/"

# Один разделитель между частями номера: «двоеточие» или другой знак
# с любым числом пробелов вокруг, либо просто пробелы.
_SEP = (
    rf"(?:{_SP}*[{re.escape(_COLON_CHARS)}]{_SP}*"
    rf"|{_SP}*[{re.escape(_OTHER_SEP_CHARS)}]{_SP}*"
    rf"|{_SP}+)"
)

_CANDIDATE = re.compile(
    rf"(?<![\d{re.escape(_COLON_CHARS)}])"
    rf"(\d{{2}})({_SEP})(\d{{2}})({_SEP})(\d{{6,7}})"
    rf"(?:({_SEP})(\d{{1,7}}))?"
    rf"(?!\d)"
)

# Слова, рядом с которыми допустимы записи без двоеточий.
_KEYWORD = re.compile(
    r"(кадастров\w*|кад\.?\s*№|кад\.?\s*номер\w*|\bк\s*/\s*н\b|\bкн\b)",
    re.IGNORECASE,
)
# Сколько символов до и после номера искать ключевое слово.
_KEYWORD_BEFORE = 60
_KEYWORD_AFTER = 30


@dataclass(frozen=True)
class CadastralFinding:
    """Один найденный номер."""

    value: str  # нормализованный вид: «52:18:0060123:456» или квартал «52:18:0060123»
    is_quarter: bool  # True — кадастровый квартал, а не объект
    method: str  # «colons» (записан с двоеточиями) или «keyword» (опознан по ключевому слову)
    start: int  # позиция в исходном тексте

    @property
    def region(self) -> str:
        return self.value[:2]

    @property
    def quarter(self) -> str:
        """Кадастровый квартал, в котором находится объект."""
        return ":".join(self.value.split(":")[:3])


def _replace_zero_like(text: str) -> str:
    """Заменяет «О» на «0», если она стоит внутри цифровой записи.

    «О» считается нулём, если по обе стороны от серии таких букв
    (через пробелы) стоят цифры или разделители номера. Длина текста
    не меняется, поэтому позиции совпадений остаются верными.
    """
    chars = list(text)
    numberish = set("0123456789" + _COLON_CHARS + _OTHER_SEP_CHARS)
    n = len(chars)
    i = 0
    while i < n:
        if chars[i] not in _ZERO_LIKE:
            i += 1
            continue
        # Серия подряд идущих «О».
        j = i
        while j < n and chars[j] in _ZERO_LIKE:
            j += 1
        # Ближайший значимый символ слева и справа (пробелы пропускаем).
        left = i - 1
        while left >= 0 and chars[left] in _SP_CHARS:
            left -= 1
        right = j
        while right < n and chars[right] in _SP_CHARS:
            right += 1
        left_ok = left >= 0 and chars[left] in numberish
        right_ok = right < n and chars[right] in numberish
        # Хотя бы с одной стороны должна быть цифра вплотную или через
        # разделитель — иначе это может быть предлог «о» между числами.
        touching_digit = (i > 0 and chars[i - 1].isdigit()) or (j < n and chars[j].isdigit())
        if left_ok and right_ok and (touching_digit or _has_colon_near(chars, left, right)):
            for k in range(i, j):
                chars[k] = "0"
        i = j
    return "".join(chars)


def _has_colon_near(chars: list[str], left: int, right: int) -> bool:
    return (left >= 0 and chars[left] in _COLON_CHARS) or (
        right < len(chars) and chars[right] in _COLON_CHARS
    )


def _is_colon(sep: str | None) -> bool:
    return sep is not None and any(c in _COLON_CHARS for c in sep)


def _is_blank(sep: str | None) -> bool:
    return sep is not None and sep.strip(_SP_CHARS) == ""


def _keyword_near(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - _KEYWORD_BEFORE) : start]
    after = text[end : end + _KEYWORD_AFTER]
    return bool(_KEYWORD.search(before) or _KEYWORD.search(after))


def _interpret(match: re.Match[str], keyword: bool) -> tuple[str, bool, str] | None:
    """Решает, что означает найденная запись: объект, квартал или ничего.

    Возвращает (номер, это_квартал, способ) или None.
    """
    region, s1, district, s2, quarter, s3, obj = match.groups()
    colons = sum(_is_colon(s) for s in (s1, s2, s3))

    if obj is not None:
        if keyword or colons == 3:
            return f"{region}:{district}:{quarter}:{int(obj)}", False, "keyword" if keyword and colons < 3 else "colons"
        if colons == 2:
            # «52:18:0060123 456» без ключевого слова: число после пробела
            # может быть чем угодно (например, «5 соток»). Берём только квартал.
            if _is_blank(s3):
                return f"{region}:{district}:{quarter}", True, "colons"
            return f"{region}:{district}:{quarter}:{int(obj)}", False, "colons"
        return None

    # Квартал (три части).
    if keyword or colons == 2:
        return f"{region}:{district}:{quarter}", True, "keyword" if keyword and colons < 2 else "colons"
    return None


def _is_valid(value: str, regions: frozenset[str]) -> bool:
    parts = value.split(":")
    if parts[0] not in regions:
        return False
    if parts[1] == "00":
        return False
    if len(parts) == 4 and int(parts[3]) == 0:
        return False
    return True


def find_cadastral_numbers(
    text: str | None,
    regions: frozenset[str] = DEFAULT_REGIONS,
) -> list[CadastralFinding]:
    """Находит кадастровые номера и кварталы в тексте.

    Возвращает список без повторов в порядке появления в тексте.
    Номера других регионов отбрасываются (по умолчанию принимаем только 52).
    """
    if not text:
        return []

    prepared = _replace_zero_like(text)
    found: dict[str, CadastralFinding] = {}

    for m in _CANDIDATE.finditer(prepared):
        result = _interpret(m, _keyword_near(prepared, m.start(), m.end()))
        if result is None:
            continue
        value, is_quarter, method = result
        if not _is_valid(value, regions):
            continue
        if value not in found:
            found[value] = CadastralFinding(value, is_quarter, method, m.start())

    # Если номер объекта найден, отдельный квартал того же номера уже не нужен.
    object_quarters = {f.quarter for f in found.values() if not f.is_quarter}
    result = [f for f in found.values() if not (f.is_quarter and f.value in object_quarters)]
    return sorted(result, key=lambda f: f.start)


def find_object_numbers(text: str | None, regions: frozenset[str] = DEFAULT_REGIONS) -> list[str]:
    """Только номера объектов (без кварталов), в нормализованном виде."""
    return [f.value for f in find_cadastral_numbers(text, regions) if not f.is_quarter]
