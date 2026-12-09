"""Поиск кадастровых номеров в тексте объявления.

Ищем номера только в «Описании» и «Дополнительной информации» объявления.
Поле «Адрес» сюда не передаётся: по решению заказчика оно ни на что не влияет.

Формат кадастрового номера: АА:ВВ:ССССССС:КК
    АА       — код региона (Нижегородская область = 52)
    ВВ       — код района
    СССССС(С)— номер кадастрового квартала (6 или 7 цифр)
    КК       — номер объекта в квартале (1–7 цифр)

Номер без последней части (АА:ВВ:ССССССС) — это кадастровый квартал,
а не объект. Кварталы тоже собираем: они дают примерное место на карте.

Что умеем распознавать:
    52:18:0060123:456         — обычная запись
    52 : 18 : 0060123 : 456   — с пробелами вокруг двоеточий
    52:18:OO6O123:456         — буква «О» (рус. или лат.) вместо нуля
    52 18 0060123 456         — без двоеточий, но только рядом со словами
    52-18-0060123-456           «кадастровый», «кад. номер», «КН», «к/н»
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Коды регионов, номера которых принимаем. На пилоте — только Нижегородская область.
DEFAULT_REGIONS: frozenset[str] = frozenset({"52"})

# Буквы, похожие на ноль: русская и латинская «о» в обоих регистрах.
_ZERO_LIKE = "OoОо"

# Слова, после которых номер можно записать без двоеточий.
_KEYWORD = re.compile(
    r"(кадастров\w*|кад\.?\s*№|кад\.?\s*номер\w*|\bк\s*/\s*н\b|\bкн\b)",
    re.IGNORECASE,
)

# Строгая запись: части разделены двоеточиями (вокруг могут быть пробелы).
_STRICT = re.compile(
    r"(?<![\d:])"
    r"(\d{2})\s*:\s*(\d{2})\s*:\s*(\d{6,7})"
    r"(?:\s*:\s*(\d{1,7}))?"
    r"(?![\d:])"
)

# Свободная запись (пробелы, дефисы, точки) — только рядом с ключевым словом.
_LOOSE = re.compile(
    r"(?<!\d)"
    r"(\d{2})[\s.\-]+(\d{2})[\s.\-]+(\d{6,7})"
    r"(?:[\s.\-]+(\d{1,7}))?"
    r"(?!\d)"
)

# Сколько символов после ключевого слова просматривать для свободной записи.
_KEYWORD_WINDOW = 60


@dataclass(frozen=True)
class CadastralFinding:
    """Один найденный номер."""

    value: str  # нормализованный вид: «52:18:0060123:456» или квартал «52:18:0060123»
    is_quarter: bool  # True — это кадастровый квартал, а не объект
    method: str  # «strict» (с двоеточиями) или «keyword» (рядом с ключевым словом)
    start: int  # позиция в исходном тексте — для подсветки и отладки

    @property
    def region(self) -> str:
        return self.value[:2]

    @property
    def quarter(self) -> str:
        """Кадастровый квартал, в котором находится объект."""
        return ":".join(self.value.split(":")[:3])


def _replace_zero_like(text: str) -> str:
    """Заменяет «О» на «0» там, где она стоит внутри цифровой записи.

    Длина текста не меняется, поэтому позиции совпадений остаются верными.
    """
    chars = list(text)
    digitish = set("0123456789:" + _ZERO_LIKE)
    for i, ch in enumerate(chars):
        if ch not in _ZERO_LIKE:
            continue
        # Соседи слева и справа (пропускаем другие «О» в серии вроде «ОО6»).
        left = i - 1
        while left >= 0 and chars[left] in _ZERO_LIKE:
            left -= 1
        right = i + 1
        while right < len(chars) and chars[right] in _ZERO_LIKE:
            right += 1
        left_ok = left >= 0 and chars[left] in digitish
        right_ok = right < len(chars) and chars[right] in digitish
        if left_ok and right_ok:
            chars[i] = "0"
    return "".join(chars)


def _build(parts: tuple[str | None, ...]) -> tuple[str, bool]:
    region, district, quarter, obj = parts
    if obj is None:
        return f"{region}:{district}:{quarter}", True
    return f"{region}:{district}:{quarter}:{int(obj)}", False


def _is_valid(region: str, district: str, obj: str | None, regions: frozenset[str]) -> bool:
    if region not in regions:
        return False
    if district == "00":
        return False
    if obj is not None and int(obj) == 0:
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
    taken_spans: list[tuple[int, int]] = []

    def add(match: re.Match[str], method: str) -> None:
        region, district, quarter, obj = match.groups()
        if not _is_valid(region, district, obj, regions):
            return
        value, is_quarter = _build((region, district, quarter, obj))
        taken_spans.append(match.span())
        if value not in found:
            found[value] = CadastralFinding(value, is_quarter, method, match.start())

    for m in _STRICT.finditer(prepared):
        add(m, "strict")

    for kw in _KEYWORD.finditer(prepared):
        window_start = kw.end()
        window = prepared[window_start : window_start + _KEYWORD_WINDOW]
        for m in _LOOSE.finditer(window):
            start, end = m.start() + window_start, m.end() + window_start
            # Пропускаем то, что уже нашли строгим поиском.
            if any(s <= start < e for s, e in taken_spans):
                continue
            shifted = _LOOSE.match(prepared, start, end)
            if shifted:
                add(shifted, "keyword")

    # Если номер объекта найден, отдельный квартал того же номера уже не нужен.
    object_quarters = {f.quarter for f in found.values() if not f.is_quarter}
    result = [
        f for f in found.values() if not (f.is_quarter and f.value in object_quarters)
    ]
    return sorted(result, key=lambda f: f.start)


def find_object_numbers(
    text: str | None, regions: frozenset[str] = DEFAULT_REGIONS
) -> list[str]:
    """Только номера объектов (без кварталов), в нормализованном виде."""
    return [f.value for f in find_cadastral_numbers(text, regions) if not f.is_quarter]
