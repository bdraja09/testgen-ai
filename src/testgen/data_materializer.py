from __future__ import annotations

from calendar import monthrange
from copy import deepcopy
from datetime import date, datetime, timedelta
from enum import Enum
from typing import Any, Mapping

from .models import ValueSpec


class _AbsentValue(Enum):
    TOKEN = "absent"


ABSENT = _AbsentValue.TOKEN

_ALLOWED_KEYS = {
    "kind", "length", "charset", "offset_days", "offset_years", "relative_to", "digits",
    "value", "words", "forbidden_char", "non_digit_char", "position", "format", "pattern",
    "fields", "items", "minimum",
}
_CHARSETS = {
    "letters": "abcdefghijklmnopqrstuvwxyz",
    "digits": "0123456789",
    "mixed": "a1b2c3d4e5f6g7h8i9j0",
    "accents": "\u00e9\u00e8\u00ea\u00eb\u00e0\u00e2\u00e4\u00ee\u00ef\u00f4\u00f6\u00f9\u00fb\u00fc\u00e7",
    "apostrophe": "a'b",
    "hyphen": "a-b",
    "space": "a b",
    "only_spaces": " ",
    "empty": "",
}
_ROLE_PATTERNS = {
    None: "uppercase_alnum_underscore",
    "uppercase_alnum_underscore": "uppercase_alnum_underscore",
    "ROLE_[A-Z][A-Z0-9_]*": "uppercase_alnum_underscore",
    "[A-Z][A-Z0-9_]*": "uppercase_alnum_underscore",
}


def _spec_mapping(spec: ValueSpec | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(spec, ValueSpec):
        result = spec.model_dump(exclude_unset=True, exclude_none=True)
        if spec.kind == "literal" and "value" in spec.model_fields_set:
            result["value"] = spec.value
    elif isinstance(spec, Mapping):
        result = {key: value for key, value in spec.items() if value is not None}
        if spec.get("kind") == "literal" and "value" in spec:
            result["value"] = spec["value"]
    else:
        raise ValueError("La spec doit etre un ValueSpec ou un objet de champs.")
    unknown = set(result) - _ALLOWED_KEYS
    if unknown:
        raise ValueError("Champs de spec inconnus : " + ", ".join(sorted(unknown)))
    if not isinstance(result.get("kind"), str) or not result["kind"]:
        raise ValueError("Le champ kind doit etre une chaine non vide.")
    return result


def _integer(value: Any, field: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} doit etre un entier.")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field} doit etre superieur ou egal a {minimum}.")
    return value


def _reject_fields(spec: Mapping[str, Any], allowed: set[str]) -> None:
    unexpected = set(spec) - allowed - {"kind"}
    if unexpected:
        raise ValueError("Champs incompatibles avec kind : " + ", ".join(sorted(unexpected)))


def _repeat(alphabet: str, length: int) -> str:
    if length == 0:
        return ""
    if not alphabet:
        raise ValueError("Le jeu de caracteres ne peut pas produire une valeur non vide.")
    return "".join(alphabet[index % len(alphabet)] for index in range(length))


def _string_value(spec: Mapping[str, Any]) -> str:
    _reject_fields(spec, {"length", "charset", "words", "forbidden_char", "position"})
    if "length" not in spec:
        raise ValueError("length est obligatoire pour kind=string.")
    length = _integer(spec["length"], "length", minimum=0)
    charset = spec.get("charset", "letters")
    if not isinstance(charset, str) or charset not in _CHARSETS:
        raise ValueError("charset doit etre l'un de : " + ", ".join(_CHARSETS))
    if charset == "empty" and length != 0:
        raise ValueError("charset=empty exige length=0.")
    words = spec.get("words")
    if words is not None:
        words = _integer(words, "words", minimum=1)
        if charset in {"only_spaces", "empty"}:
            raise ValueError("words est incompatible avec charset=only_spaces ou empty.")
        if length < 2 * words - 1:
            raise ValueError("length est trop court pour le nombre de mots demande.")
        content_length = length - (words - 1)
        base = "\u00e9\u00e8\u00e0\u00e7" if charset == "accents" else "abcdefghijklmnopqrstuvwxyz"
        q, r = divmod(content_length, words)
        chunks = [_repeat(base, q + (index < r)) for index in range(words)]
        value = " ".join(chunks)
    else:
        value = _repeat(_CHARSETS[charset], length)

    forbidden = spec.get("forbidden_char")
    position = spec.get("position")
    if forbidden is None and position is not None:
        raise ValueError("position exige forbidden_char pour kind=string.")
    if forbidden is not None:
        if not isinstance(forbidden, str) or len(forbidden) != 1:
            raise ValueError("forbidden_char doit contenir exactement un caractere.")
        if position is None:
            raise ValueError("position est obligatoire avec forbidden_char.")
        position = _integer(position, "position", minimum=0)
        if position >= length:
            raise ValueError("position doit etre comprise dans la longueur de la chaine.")
        allowed_chars = set(_CHARSETS[charset])
        if forbidden in allowed_chars:
            raise ValueError("forbidden_char appartient deja au charset choisi.")
        value = value[:position] + forbidden + value[position + 1:]
    if len(value) != length:
        raise ValueError(f"Erreur interne : longueur produite {len(value)}, longueur demandee {length}.")
    return value


def _reference_date(value: date | datetime | str | None) -> date:
    if value is None:
        return date.today()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError("reference_date doit etre une date ISO YYYY-MM-DD.") from None
    raise ValueError("reference_date doit etre date, datetime, ISO ou None.")


def _date_value(spec: Mapping[str, Any], reference_date: date | datetime | str | None) -> str:
    _reject_fields(spec, {"offset_days", "offset_years", "relative_to", "format"})
    relative_to = spec.get("relative_to", "today")
    if relative_to != "today":
        raise ValueError("relative_to doit valoir 'today'.")
    days = _integer(spec.get("offset_days", 0), "offset_days")
    years = _integer(spec.get("offset_years", 0), "offset_years")
    fmt = spec.get("format", "%Y-%m-%d")
    if not isinstance(fmt, str) or not fmt:
        raise ValueError("format doit etre une chaine non vide.")
    result = _reference_date(reference_date)
    try:
        if years:
            target_year = result.year + years
            if not 1 <= target_year <= 9999:
                raise ValueError("offset_years depasse les dates representables.")
            target_day = min(result.day, monthrange(target_year, result.month)[1])
            result = date(target_year, result.month, target_day)
        if days:
            result += timedelta(days=days)
        return result.strftime(fmt)
    except (OverflowError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("offset_years"):
            raise
        raise ValueError("Les offsets de date depassent les dates representables.") from None


def _phone_value(spec: Mapping[str, Any]) -> str:
    _reject_fields(spec, {"digits", "non_digit_char", "position"})
    if "digits" not in spec:
        raise ValueError("digits est obligatoire pour kind=phone.")
    digits = _integer(spec["digits"], "digits", minimum=1)
    value = _repeat("0123456789", digits)
    non_digit = spec.get("non_digit_char")
    position = spec.get("position")
    if non_digit is None and position is not None:
        raise ValueError("position exige non_digit_char pour kind=phone.")
    if non_digit is not None:
        if not isinstance(non_digit, str) or len(non_digit) != 1 or non_digit.isdigit():
            raise ValueError("non_digit_char doit etre un unique caractere non numerique.")
        position = digits // 2 if position is None else _integer(position, "position", minimum=0)
        if position > digits:
            raise ValueError("position doit etre entre 0 et digits inclus.")
        value = value[:position] + non_digit + value[position:]
    return value


def _role_value(spec: Mapping[str, Any]) -> str:
    _reject_fields(spec, {"length", "pattern", "charset"})
    if "length" not in spec:
        raise ValueError("length est obligatoire pour kind=role.")
    length = _integer(spec["length"], "length", minimum=6)
    if "pattern" in spec and "charset" in spec:
        raise ValueError("Utilisez pattern ou charset, pas les deux, pour kind=role.")
    pattern = spec.get("pattern", spec.get("charset"))
    if not isinstance(pattern, str) and pattern is not None:
        raise ValueError("pattern doit etre une chaine pour kind=role.")
    if pattern not in _ROLE_PATTERNS:
        raise ValueError("pattern doit etre uppercase_alnum_underscore pour kind=role.")
    suffix_length = length - len("ROLE_")
    suffix = "A" + _repeat("B0_C", suffix_length - 1)
    result = "ROLE_" + suffix
    if len(result) != length:
        raise ValueError("La longueur totale du role est incoherente.")
    return result


def materialize_value(spec: ValueSpec | Mapping[str, Any], *,
                      reference_date: date | datetime | str | None = None) -> Any:
    """Materialize an abstract value deterministically; string positions are zero-based."""
    value_spec = _spec_mapping(spec)
    kind = value_spec["kind"]
    if kind == "string":
        return _string_value(value_spec)
    if kind == "date":
        return _date_value(value_spec, reference_date)
    if kind == "phone":
        return _phone_value(value_spec)
    if kind == "role":
        return _role_value(value_spec)
    if kind == "absent":
        _reject_fields(value_spec, set())
        return ABSENT
    if kind == "null":
        _reject_fields(value_spec, set())
        return None
    if kind == "literal":
        _reject_fields(value_spec, {"value"})
        if "value" not in value_spec:
            raise ValueError("value est obligatoire pour kind=literal, y compris si null est voulu.")
        return deepcopy(value_spec["value"])
    if kind == "object":
        _reject_fields(value_spec, {"fields"})
        fields = value_spec.get("fields")
        if not isinstance(fields, Mapping):
            raise ValueError("fields doit etre un objet champ-vers-ValueSpec pour kind=object.")
        return materialize_body(fields, reference_date=reference_date)
    if kind == "array":
        _reject_fields(value_spec, {"length", "items"})
        if "length" not in value_spec:
            raise ValueError("length est obligatoire pour kind=array.")
        length = _integer(value_spec["length"], "length", minimum=0)
        if "items" not in value_spec:
            raise ValueError("items est obligatoire pour kind=array.")
        item_spec = value_spec["items"]
        if _spec_mapping(item_spec).get("kind") == "absent":
            raise ValueError("items ne peut pas etre kind=absent dans un tableau.")
        return [materialize_value(item_spec, reference_date=reference_date) for _ in range(length)]
    if kind == "integer":
        _reject_fields(value_spec, {"minimum"})
        return _integer(value_spec.get("minimum", 0), "minimum")
    raise ValueError(f"kind non pris en charge : {kind}.")


def materialize_body(body_spec: Mapping[str, ValueSpec | Mapping[str, Any]], *,
                     reference_date: date | datetime | str | None = None) -> dict[str, Any]:
    """Materialize a field-to-spec mapping, omitting fields marked absent."""
    if not isinstance(body_spec, Mapping):
        raise ValueError("body_spec doit etre un objet champ-vers-specification.")
    result: dict[str, Any] = {}
    for field, spec in body_spec.items():
        if not isinstance(field, str) or not field:
            raise ValueError("Les noms de champ de body_spec doivent etre des chaines non vides.")
        materialized = materialize_value(spec, reference_date=reference_date)
        if materialized is not ABSENT:
            result[field] = materialized
    return result
