from __future__ import annotations

from parser.postprocess import apply_postprocess


def test_trim_and_normalize_spaces():
    assert apply_postprocess("  Nguyễn   Văn A . ", ["trim", "normalize_spaces"]) == "Nguyễn Văn A"


def test_digits_only_extracts_phone():
    assert apply_postprocess(" 079 976 9482 ", ["trim", "digits_only"]) == "0799769482"


def test_uppercase_lowercase_order():
    assert apply_postprocess("Nguyen", ["uppercase", "lowercase"]) == "nguyen"


def test_unknown_operation_is_ignored():
    assert apply_postprocess("abc", ["does_not_exist"]) == "abc"


def test_none_becomes_empty_string():
    assert apply_postprocess(None, ["trim"]) == ""
