from realty.extraction.cadastral import find_cadastral_numbers, find_object_numbers


def test_plain_number():
    text = "Продаётся квартира, кадастровый номер 52:18:0060123:456, собственник."
    assert find_object_numbers(text) == ["52:18:0060123:456"]


def test_spaces_around_colons():
    assert find_object_numbers("КН 52 : 18 : 0060123 : 456") == ["52:18:0060123:456"]


def test_letter_o_instead_of_zero():
    assert find_object_numbers("кад. номер 52:18:OO6O123:456") == ["52:18:0060123:456"]
    assert find_object_numbers("кад. номер 52:18:ОО6О123:456") == ["52:18:0060123:456"]


def test_without_colons_needs_keyword():
    assert find_object_numbers("Кадастровый номер участка 52 18 0060123 456") == [
        "52:18:0060123:456"
    ]
    assert find_object_numbers("к/н 52-18-0060123-456") == ["52:18:0060123:456"]
    # Без ключевого слова такая запись не номер (например, набор чисел).
    assert find_object_numbers("Звоните 52 18 0060123 456") == []


def test_other_region_ignored():
    assert find_object_numbers("кадастровый номер 77:01:0001001:1234") == []


def test_several_numbers_and_duplicates():
    text = (
        "Дом 52:20:0100005:310 на участке 52:20:0100005:118. "
        "Повторю номер дома: 52:20:0100005:310"
    )
    assert find_object_numbers(text) == ["52:20:0100005:310", "52:20:0100005:118"]


def test_quarter_only():
    found = find_cadastral_numbers("Участок в кадастровом квартале 52:26:0060015")
    assert [(f.value, f.is_quarter) for f in found] == [("52:26:0060015", True)]


def test_quarter_hidden_when_object_found():
    text = "Квартал 52:26:0060015, номер участка 52:26:0060015:77"
    found = find_cadastral_numbers(text)
    assert [f.value for f in found] == ["52:26:0060015:77"]


def test_leading_zeros_in_object_number_are_dropped():
    assert find_object_numbers("кн 52:18:0060123:0456") == ["52:18:0060123:456"]


def test_phone_and_prices_not_matched():
    text = "Цена 5 200 000 руб. Тел. 8 (831) 123-45-67. Площадь 52:18 кв.м"
    assert find_cadastral_numbers(text) == []


def test_empty():
    assert find_cadastral_numbers(None) == []
    assert find_cadastral_numbers("") == []
