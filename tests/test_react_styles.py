import re
from pathlib import Path


APP_CSS_PATH = Path(__file__).resolve().parents[1] / "react" / "src" / "App.css"


def _rule(selector: str) -> dict[str, str]:
    css = APP_CSS_PATH.read_text()
    match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", css)
    if match is None:
        return {}
    declarations: dict[str, str] = {}
    for part in match.group(1).split(";"):
        name, separator, value = part.partition(":")
        if not separator:
            continue
        declarations[name.strip()] = value.strip()
    return declarations


def _length_px(value: str | None) -> float:
    if not value:
        return float("inf")
    match = re.fullmatch(r"(\d*\.?\d+)(px|rem|em)?", value.strip())
    if match is None:
        return float("inf")
    size = float(match.group(1))
    return size * 16 if match.group(2) in {"rem", "em"} else size


def _border_width(value: str | None) -> float:
    if not value:
        return float("inf")
    first = value.strip().lower().split()[0]
    if first in {"none", "hidden"}:
        return 0
    return _length_px(first)


class TestSessionSearchStyling:
    def test_search_input_has_no_border_and_a_compact_height(self):
        input_rule = _rule(".session-search-input")

        assert "min-height" in input_rule
        assert _length_px(input_rule["min-height"]) < 44
        assert _border_width(input_rule.get("border") or input_rule.get("border-width")) == 0

    def test_search_box_wrapper_draws_no_border(self):
        wrapper_rule = _rule(".session-search")

        border = wrapper_rule.get("border-bottom") or wrapper_rule.get("border-block-end") or wrapper_rule.get("border")

        assert border is None or _border_width(border) == 0
