"""Regression: tables whose column mixes bool/int/str (e.g. settings values) must not break Arrow conversion."""
import pyarrow as pa
import pytest

pytest.importorskip("streamlit")
from studioos.dashboard.components.ui import _uniform_columns  # noqa: E402


def test_mixed_type_columns_become_text_and_convert_cleanly():
    rows = [{"setting": "a", "value": True}, {"setting": "b", "value": "execution disabled (x)"}, {"setting": "c", "value": 5},
            {"setting": "d", "value": None}]
    fixed = _uniform_columns(rows)
    assert [r["value"] for r in fixed] == ["True", "execution disabled (x)", "5", None]
    pa.Table.from_pylist(fixed)                                                       # raised ArrowInvalid before the fix
    with pytest.raises(pa.ArrowInvalid):
        pa.Table.from_pylist(rows)


def test_uniform_and_numeric_columns_are_left_alone():
    rows = [{"n": 1, "f": 1.5, "s": "x"}, {"n": 2, "f": 2, "s": "y"}]
    assert _uniform_columns(rows) == rows
    mixed_numeric = [{"v": 1}, {"v": 2.5}]
    assert _uniform_columns(mixed_numeric) == mixed_numeric
