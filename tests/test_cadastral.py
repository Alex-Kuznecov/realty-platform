import pytest

from realty.extraction.cadastral import find_cadastral_numbers, find_object_numbers

N = "52:18:0060123:456"  # ожидаемый нормализованный номер


# ---------- обычные записи ----------


def test_plain_number():
    text = "Продаётся квартира, кадастровый номер 52:18:0060123:456, собственник."
    assert find_object_numbers(text) == [N]


# ---------- пробелы вокруг разделителей: любое количество и вид ----------


@pytest.mark.parametrize(
    "written",
    [
        "52 :18: 0060123 :456",
        "52 : 18 : 0060123 : 456",
        "52  :  18  :  0060123  :  456",  # по два пробела
        "52   :18   :0060123:   456",  # разное количество
        "52\t:\t18\t:\t0060123\t:\t456",  # табуляция
        "52\u00a0:\u00a018\u00a0:\u00a00060123\u00a0:\u00a0456",  # неразрывный пробел
        "52\u202f:\u202f18:0060123:456",  # узкий неразрывный пробел
    ],
)
def test_any_spaces_around_colons(written):
    assert find_object_numbers(f"Объект {written}, торг") == [N]


# ---------- точка с запятой вместо двоеточия ----------


@pytest.mark.parametrize(
    "written",
    [
        "52;18;0060123;456",
        "52 ; 18 ; 0060123 ; 456",
        "52:18;0060123:456",  # двоеточия и точки с запятой вперемешку
        "52;18:0060123;456",
        "52  ;18 :  0060123;   456",  # вперемешку и с пробелами
        "52：18：0060123：456",  # полноширинное двоеточие
    ],
)
def test_semicolon_and_mixed_separators(written):
    assert find_object_numbers(f"Участок {written}") == [N]


# ---------- буква «О» вместо нуля ----------


@pytest.mark.parametrize(
    "written",
    [
        "52:18:OO6O123:456",  # латинская O
        "52:18:ОО6О123:456",  # русская О
        "52:18:оо6о123:456",  # строчные
        "52;18;ОО6О123;456",  # с точкой с запятой
        "52 ; 18 ; ОО6О123 ; 456",  # с пробелами и точкой с запятой
        "52 : 18 : ОО6О123 : 456",  # с пробелами
        "52:18:0060123:4О5",  # О внутри номера объекта… (см. ниже)
    ],
)
def test_letter_o_instead_of_zero(written):
    expected = "52:18:0060123:405" if written.endswith("4О5") else N
    assert find_object_numbers(f"кад. номер {written}") == [expected]


# ---------- без двоеточий: только рядом с ключевым словом ----------


@pytest.mark.parametrize(
    "text",
    [
        "Кадастровый номер участка 52 18 0060123 456",
        "кадастровый номер: 52  18  0060123  456",  # двойные пробелы
        "к/н 52-18-0060123-456",
        "КН 52.18.0060123.456",
        "кад. № 52 - 18 - 0060123 - 456",
        "Кад.номер 52/18/0060123/456",
        "кн 52 18 ОО6О123 456",  # без двоеточий и с О вместо нуля
        "кадастровый 52 18:0060123 456",  # смесь пробелов и двоеточия
        "кадастровый 52 ;18 0060123; 456",  # смесь пробелов и точек с запятой
        "Номер 52 18 0060123 456 — кадастровый",  # ключевое слово после номера
    ],
)
def test_without_colons_with_keyword(text):
    assert find_object_numbers(text) == [N]


def test_without_colons_and_without_keyword_is_ignored():
    assert find_object_numbers("Звоните 52 18 0060123 456") == []
    assert find_object_numbers("Артикул 52-18-0060123-456") == []


# ---------- прочее ----------


def test_other_region_ignored():
    assert find_object_numbers("кадастровый номер 77:01:0001001:1234") == []


def test_several_numbers_and_duplicates():
    text = "Дом 52:20:0100005:310 на участке 52;20;0100005;118. Повторю номер дома: 52 : 20 : 0100005 : 310"
    assert find_object_numbers(text) == ["52:20:0100005:310", "52:20:0100005:118"]


def test_quarter_only():
    found = find_cadastral_numbers("Участок в кадастровом квартале 52:26:0060015")
    assert [(f.value, f.is_quarter) for f in found] == [("52:26:0060015", True)]
    found = find_cadastral_numbers("Квартал 52 ; 26 ; ОО6ОО15, хороший подъезд")
    assert [(f.value, f.is_quarter) for f in found] == [("52:26:0060015", True)]


def test_quarter_followed_by_unrelated_number():
    # «5 соток» после квартала не должно стать номером объекта.
    found = find_cadastral_numbers("Квартал 52:26:0060015 5 соток, свет есть")
    assert [(f.value, f.is_quarter) for f in found] == [("52:26:0060015", True)]


def test_quarter_hidden_when_object_found():
    text = "Квартал 52:26:0060015, номер участка 52:26:0060015:77"
    assert [f.value for f in find_cadastral_numbers(text)] == ["52:26:0060015:77"]


def test_leading_zeros_in_object_number_are_dropped():
    assert find_object_numbers("кн 52:18:0060123:0456") == [N]


def test_phone_prices_and_words_not_matched():
    text = (
        "Цена 5 200 000 руб. Тел. 8 (831) 123-45-67. Площадь 52:18 кв.м. "
        "Дом около парка, о нём 52 отзыва"
    )
    assert find_cadastral_numbers(text) == []


def test_empty():
    assert find_cadastral_numbers(None) == []
    assert find_cadastral_numbers("") == []
