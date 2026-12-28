"""Widget map options share coercion between grid, preview and canvas."""

import pytest
from werkzeug.exceptions import BadRequest

from app.page_routes import _coerce_cell_option


def test_map_empty_overrides_default_and_unicode_round_trips() -> None:
    field = {"name": "symbols", "type": "map", "default": {"blue": "★"}}
    assert _coerce_cell_option(field, None, {}) == {"blue": "★"}
    assert _coerce_cell_option(field, "{}", {}) == {}
    assert _coerce_cell_option(field, '{" navy ":"💼 | ⌛"}', {}) == {"navy": "💼 | ⌛"}


@pytest.mark.parametrize(
    "raw", ['{"a":"a"," a":"b"}', '{"":"v"}', "[]", '{"a":42}', '{"a":{}}', "null", "{"]
)
def test_map_rejects_malformed_or_duplicate_entries(raw: str) -> None:
    with pytest.raises(BadRequest):
        _coerce_cell_option({"name": "symbols", "type": "map"}, raw, {})
