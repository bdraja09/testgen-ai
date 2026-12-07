from datetime import date, datetime
import csv
import re

import pytest

from testgen.data_materializer import ABSENT, materialize_body, materialize_value
from testgen.loader import load_requirements
from testgen.models import ValueSpec


CSV_LENGTH_BOUNDS = [
    ("PC-001", 1, 30), ("PC-002", 1, 30), ("PC-003", 1, 255),
    ("PC-004", 1, 80), ("PC-007", 1, 30), ("PC-009", 1, 255),
    ("PC-011", 1, 30), ("PC-012", 1, 80), ("PC-013", 1, 80),
    ("PC-014", 1, 80), ("PC-015", 1, 80),
]


@pytest.mark.parametrize("req_id,minimum,maximum", CSV_LENGTH_BOUNDS)
def test_csv_string_length_boundaries_are_exact(req_id, minimum, maximum):
    requirements = {item.requirement_id: item for item in load_requirements("data/exigences_petclinic_brouillon.csv")}
    source = requirements[req_id].original_requirement
    assert re.search(rf"{minimum}.*{maximum} caracteres", source) or (minimum == 1 and re.search(rf"1.*{maximum} caract", source))
    lengths = (minimum - 1, minimum, minimum + 1, maximum - 1, maximum, maximum + 1)
    for length in lengths:
        actual = materialize_value({"kind": "string", "length": length, "charset": "letters"})
        assert len(actual) == length, f"{req_id}: demande={length}, obtenu={len(actual)}"


def test_string_charsets_words_and_invalid_character_keep_exact_length():
    samples = {
        "letters": ("a", 23), "digits": ("0", 21), "mixed": ("a", 22),
        "accents": ("\u00e9", 17), "apostrophe": ("'", 9),
        "hyphen": ("-", 9), "space": (" ", 9),
    }
    for charset, (required_char, length) in samples.items():
        result = materialize_value(ValueSpec(kind="string", length=length, charset=charset))
        assert len(result) == length
        assert required_char in result
    words = materialize_value({"kind": "string", "length": 11, "charset": "letters", "words": 3})
    assert len(words) == 11 and len(words.split(" ")) == 3
    injected = materialize_value({"kind": "string", "length": 8, "charset": "letters", "forbidden_char": "!", "position": 3})
    assert len(injected) == 8 and injected[3] == "!"
    assert materialize_value({"kind": "string", "length": 0, "charset": "empty"}) == ""
    assert materialize_value({"kind": "string", "length": 7, "charset": "only_spaces"}) == " " * 7


def test_csv_numeric_and_date_boundaries_are_source_backed():
    requirement_map = {item.requirement_id: item for item in load_requirements("data/exigences_petclinic_brouillon.csv")}
    page_source = requirement_map["PC-006"].original_requirement
    assert re.search(r"commence . 0", page_source)
    assert "entre 1 et 100" in page_source
    for value in (-1, 0, 1):
        assert materialize_value({"kind": "literal", "value": value}) == value
    for value in (0, 1, 2, 99, 100, 101):
        assert materialize_value({"kind": "literal", "value": value}) == value
    date_source = requirement_map["PC-008"].original_requirement
    assert "50 ans" in date_source


def test_csv_exact_phone_and_role_boundaries():
    requirement_map = {item.requirement_id: item for item in load_requirements("data/exigences_petclinic_brouillon.csv")}
    assert "exactement 10 chiffres" in requirement_map["PC-005"].original_requirement
    for count in (9, 10, 11):
        phone = materialize_value({"kind": "phone", "digits": count})
        assert len(phone) == count and sum(ch.isdigit() for ch in phone) == count
    decorated = materialize_value({"kind": "phone", "digits": 10, "non_digit_char": "-", "position": 3})
    assert len(decorated) == 11 and sum(ch.isdigit() for ch in decorated) == 10 and decorated[3] == "-"

    assert re.search(r"1.*74", requirement_map["PC-016"].original_requirement)
    for length in (6, 7, 8, 79, 80, 81):
        role = materialize_value({"kind": "role", "length": length, "pattern": "uppercase_alnum_underscore"})
        assert len(role) == length
        assert re.fullmatch(r"ROLE_[A-Z][A-Z0-9_]*", role)


def test_date_offsets_today_boundaries_years_leap_day_and_format():
    reference = date(2024, 3, 1)
    assert materialize_value({"kind": "date", "offset_days": 0}, reference_date=reference) == "2024-03-01"
    assert materialize_value({"kind": "date", "offset_days": 1}, reference_date=reference) == "2024-03-02"
    assert materialize_value({"kind": "date", "offset_days": -1}, reference_date=reference) == "2024-02-29"
    assert materialize_value({"kind": "date", "offset_years": -50}, reference_date=reference) == "1974-03-01"
    assert materialize_value({"kind": "date", "offset_years": -50, "offset_days": -1}, reference_date=reference) == "1974-02-28"
    assert materialize_value({"kind": "date", "offset_years": -1}, reference_date=date(2024, 2, 29)) == "2023-02-28"
    assert materialize_value({"kind": "date", "offset_days": 1, "format": "%d/%m/%Y"}, reference_date=datetime(2024, 3, 1, 9)) == "02/03/2024"


def test_absent_null_literal_and_body_mapping():
    assert materialize_value({"kind": "absent"}) is ABSENT
    assert materialize_value({"kind": "null"}) is None
    literal = {"nested": [1, 2]}
    returned = materialize_value({"kind": "literal", "value": literal})
    assert returned == literal and returned is not literal
    body = materialize_body({"a": {"kind": "absent"}, "b": {"kind": "null"}, "c": {"kind": "literal", "value": "x"}})
    assert body == {"b": None, "c": "x"}


def test_nested_object_array_materialization_and_exact_leaf_paths():
    spec = {"kind": "object", "fields": {
        "roles": {"kind": "array", "length": 1, "items": {"kind": "object", "fields": {
            "name": {"kind": "role", "length": 8}
        }}}
    }}
    assert materialize_value(spec) == {"roles": [{"name": "ROLE_AB0"}]}
    assert len(materialize_value(spec)["roles"][0]["name"]) == 8


@pytest.mark.parametrize("spec", [
    {"kind": "object"},
    {"kind": "object", "fields": []},
    {"kind": "array", "length": 1},
    {"kind": "array", "length": -1, "items": {"kind": "string", "length": 1}},
    {"kind": "array", "length": 2, "items": {"kind": "absent"}},
])
def test_nested_incoherent_specs_raise_value_error(spec):
    with pytest.raises(ValueError, match=".+"):
        materialize_value(spec)


@pytest.mark.parametrize("spec", [
    {"kind": "string", "length": -1},
    {"kind": "string", "length": 3, "charset": "unknown"},
    {"kind": "string", "length": 3, "charset": "empty"},
    {"kind": "string", "length": 3, "words": 3},
    {"kind": "string", "length": 3, "forbidden_char": "!"},
    {"kind": "string", "length": 3, "forbidden_char": "a", "position": 0},
    {"kind": "phone", "digits": 0},
    {"kind": "phone", "digits": 2, "non_digit_char": "1"},
    {"kind": "role", "length": 5},
    {"kind": "role", "length": 8, "pattern": "anything"},
    {"kind": "date", "offset_days": True},
    {"kind": "date", "relative_to": "launch_day"},
    {"kind": "literal"},
    {"kind": "unknown"},
    {"kind": "string", "length": 2, "mystery": 1},
])
def test_incoherent_specifications_raise_clear_value_error(spec):
    with pytest.raises(ValueError, match=".+"):
        materialize_value(spec)


def test_pydantic_value_spec_rejects_boolean_lengths():
    with pytest.raises(ValueError, match=".+"):
        ValueSpec(kind="string", length=True)


def test_materializer_accepts_model_dump_with_null_optional_fields():
    serialized = ValueSpec(kind="string", length=4, charset="letters").model_dump(mode="json")
    assert materialize_value(serialized) == "abcd"
