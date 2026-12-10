import csv
from pathlib import Path

from realty.reference.rosreestr_codes import name_of, wall_material_names

FIXTURES = Path(__file__).parent / "fixtures"


def test_codes_with_leading_zero_and_quotes():
    assert name_of("061001005000") == "Из прочих материалов"
    assert name_of('""') is None
    assert name_of("002001003000") == "Помещение"
    assert name_of("141004000000") == "Для ведения гражданами садоводства и огородничества"


def test_several_wall_materials():
    assert wall_material_names("061001001001;061001002000") == ["Кирпичные", "Деревянные"]
    assert wall_material_names("061001999000;061001999000") == ["Иное"]


def test_every_code_in_real_samples_is_known():
    for name in ("rosreestr_deals_v1_2026q2_sample.csv", "rosreestr_deals_v2_2026q3_sample.csv"):
        with open(FIXTURES / name, encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f, delimiter="~"):
                assert name_of(row["realestate_type_code"]), row
                assert name_of(row["purpose_code"]), row
                for part in filter(None, row["wall_material_code"].strip('"').split(";")):
                    assert name_of(part), row
