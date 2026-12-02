import pytest

from demetra.settings import SEARCH
from demetra.tools.utils import resolve_limit


class TestResolveLimit:
    @pytest.mark.parametrize("bad", [None, "abc", [], {}, object()])
    def test_falls_back_on_unusable_values(self, bad):
        assert resolve_limit({"limit": bad}) == SEARCH["default_limit"]

    def test_passes_through_a_valid_value(self):
        assert resolve_limit({"limit": 12}) == 12
