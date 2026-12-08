from demetra.services.quality.errors import MAX_ERROR_ENTRIES, parse_pytest_errors, parse_ruff_errors


PYTEST_REPORT = """\
============================= test session starts ==============================
collected 3 items

tests/test_a.py .F                                                       [ 66%]
tests/test_b.py E                                                        [100%]

==================================== ERRORS ====================================
_________________________ ERROR at setup of TestB.test_c _______________________
tests/test_b.py:9: in setup
    raise RuntimeError("db down")
E   RuntimeError: db down
=================================== FAILURES ===================================
___________________________ TestA.test_b ___________________________
tests/test_a.py:12: in test_b
    assert add(1, 2) == 4
E   assert 3 == 4
E    +  where 3 = add(1, 2)
=========================== short test summary info ============================
FAILED tests/test_a.py::TestA::test_b - assert 3 == 4
ERROR tests/test_b.py::TestB::test_c - RuntimeError: db down
========================= 1 failed, 1 passed, 1 error in 0.10s =================
"""


class TestParseRuffErrors:
    def test_extracts_one_entry_per_violation(self):
        output = (
            "app/main.py:10:5: F401 [*] `os` imported but unused\n"
            "app/util.py:3:1: E501 Line too long (130 > 120)\n"
            "Found 2 errors.\n"
        )

        assert parse_ruff_errors(output=output) == [
            "app/main.py:10:5: F401 [*] `os` imported but unused",
            "app/util.py:3:1: E501 Line too long (130 > 120)",
        ]

    def test_returns_nothing_for_unrecognized_output(self):
        assert parse_ruff_errors(output="error: failed to parse pyproject.toml") == []

    def test_deduplicates_and_caps_the_entries(self):
        lines = [f"app/f{i}.py:1:1: F401 unused" for i in range(MAX_ERROR_ENTRIES + 5)]

        entries = parse_ruff_errors(output="\n".join([lines[0], *lines]))

        assert len(entries) == MAX_ERROR_ENTRIES + 1
        assert entries[-1].startswith("5 more errors omitted")

    def test_keeps_a_diagnostic_with_a_space_in_the_path(self):
        output = "space dir/file.py:1:8: F401 [*] `os` imported but unused\n"

        assert parse_ruff_errors(output=output) == ["space dir/file.py:1:8: F401 [*] `os` imported but unused"]

    def test_keeps_the_invalid_syntax_diagnostic(self):
        output = "broken.py:1:12: invalid-syntax: Expected a parameter or the end of the parameter list\n"

        assert parse_ruff_errors(output=output) == [
            "broken.py:1:12: invalid-syntax: Expected a parameter or the end of the parameter list"
        ]

    def test_keeps_every_diagnostic_of_a_mixed_report(self):
        output = (
            "broken.py:1:12: invalid-syntax: Expected a parameter\n"
            "space dir/file.py:1:8: F401 [*] `os` imported but unused\n"
        )

        assert len(parse_ruff_errors(output=output)) == 2


class TestParsePytestErrors:
    def test_combines_summary_ids_with_traceback_detail(self):
        assert parse_pytest_errors(output=PYTEST_REPORT) == [
            "tests/test_a.py::TestA::test_b - assert 3 == 4 +  where 3 = add(1, 2) (at tests/test_a.py:12)",
            "tests/test_b.py::TestB::test_c - RuntimeError: db down (at tests/test_b.py:9)",
        ]

    def test_falls_back_to_the_summary_message_without_a_block(self):
        output = "FAILED tests/test_a.py::test_x - AssertionError: boom\n"

        assert parse_pytest_errors(output=output) == ["tests/test_a.py::test_x - AssertionError: boom"]

    def test_collection_error_without_message_keeps_the_id(self):
        assert parse_pytest_errors(output="ERROR tests/test_a.py\n") == ["tests/test_a.py"]

    def test_returns_nothing_for_unrecognized_output(self):
        assert parse_pytest_errors(output="Traceback (most recent call last):\n  boom") == []

    def test_same_named_tests_in_different_modules_keep_their_own_detail(self):
        output = """\
=================================== FAILURES ===================================
____________________________________ test_x ____________________________________
tests/test_a.py:5: in test_x
    assert 1 == 2
E   assert 1 == 2
____________________________________ test_x ____________________________________
tests/test_b.py:8: in test_x
    raise ValueError("bad")
E   ValueError: bad
=========================== short test summary info ============================
FAILED tests/test_a.py::test_x - assert 1 == 2
FAILED tests/test_b.py::test_x - ValueError: bad
"""

        assert parse_pytest_errors(output=output) == [
            "tests/test_a.py::test_x - assert 1 == 2 (at tests/test_a.py:5)",
            "tests/test_b.py::test_x - ValueError: bad (at tests/test_b.py:8)",
        ]

    def test_summary_node_id_may_contain_spaces(self):
        output = (
            "FAILED tests/test_a.py::test_x[hello world] - AssertionError: boom\nERROR tests/test_a.py::test_y[a b]\n"
        )

        assert parse_pytest_errors(output=output) == [
            "tests/test_a.py::test_x[hello world] - AssertionError: boom",
            "tests/test_a.py::test_y[a b]",
        ]

    def test_collection_error_keeps_the_captured_import_error(self):
        output = """\
==================================== ERRORS ====================================
____________________ ERROR collecting tests/test_a.py ____________________
tests/test_a.py:1: in <module>
    import missing
E   ModuleNotFoundError: No module named 'missing'
=========================== short test summary info ============================
ERROR tests/test_a.py
"""

        assert parse_pytest_errors(output=output) == [
            "tests/test_a.py - ModuleNotFoundError: No module named 'missing' (at tests/test_a.py:1)"
        ]

    def test_parametrized_ids_keep_their_dots(self):
        output = """\
=================================== FAILURES ===================================
______________________ TestA.test_b[1.5] ______________________
tests/test_a.py:12: in test_b
    assert False
E   assert False
=========================== short test summary info ============================
FAILED tests/test_a.py::TestA::test_b[1.5] - assert False
"""

        assert parse_pytest_errors(output=output) == [
            "tests/test_a.py::TestA::test_b[1.5] - assert False (at tests/test_a.py:12)"
        ]

    def test_captured_output_before_the_summary_does_not_hide_the_failure(self):
        diagnostics = "\n".join(f"ERROR diagnostic_{index}" for index in range(MAX_ERROR_ENTRIES))
        output = f"""\
=================================== FAILURES ===================================
__________________________________ test_noisy __________________________________
tests/test_a.py:7: in test_noisy
    assert False, "boom"
E   AssertionError: boom
E   assert False
----------------------------- Captured stdout call -----------------------------
{diagnostics}
=========================== short test summary info ============================
FAILED tests/test_a.py::test_noisy - AssertionError: boom
"""

        assert parse_pytest_errors(output=output) == [
            "tests/test_a.py::test_noisy - AssertionError: boom assert False (at tests/test_a.py:7)"
        ]

    def test_collection_syntax_error_keeps_the_exception_message(self):
        output = """\
=================================== ERRORS ====================================
____________________ ERROR collecting tests/test_broken.py ____________________
tests/test_broken.py:1: in <module>
    def broken(:
E     File "/tmp/tests/test_broken.py", line 1
E       def broken(:
E                  ^
E   SyntaxError: invalid syntax
=========================== short test summary info ============================
ERROR tests/test_broken.py
"""

        entries = parse_pytest_errors(output=output)

        assert len(entries) == 1
        assert entries[0].startswith("tests/test_broken.py - SyntaxError: invalid syntax")

    def test_parameter_id_may_hold_the_message_separator(self):
        output = """\
=================================== FAILURES ===================================
______________________ TestParser.test_parse[empty - input] ______________________
tests/test_parser.py:5: in test_parse
    assert parse("") == "x"
E   assert "" == "x"
=========================== short test summary info ============================
FAILED tests/test_parser.py::TestParser::test_parse[empty - input] - AssertionError: boom
"""

        assert parse_pytest_errors(output=output) == [
            'tests/test_parser.py::TestParser::test_parse[empty - input] - assert "" == "x" (at tests/test_parser.py:5)'
        ]

    def test_the_block_kind_follows_the_summary_status(self):
        output = """\
=================================== ERRORS ====================================
_________________________ ERROR at teardown of test_x __________________________
tests/test_a.py:20: in test_x
    raise RuntimeError("db down")
E   RuntimeError: db down
=================================== FAILURES ===================================
____________________________________ test_x ____________________________________
tests/test_a.py:5: in test_x
    assert 1 == 2
E   assert 1 == 2
=========================== short test summary info ============================
FAILED tests/test_a.py::test_x - assert 1 == 2
ERROR tests/test_a.py::test_x - RuntimeError: db down
"""

        assert parse_pytest_errors(output=output) == [
            "tests/test_a.py::test_x - assert 1 == 2 (at tests/test_a.py:5)",
            "tests/test_a.py::test_x - RuntimeError: db down (at tests/test_a.py:20)",
        ]

    def test_the_last_short_summary_section_wins(self):
        captured = "\n".join(f"ERROR diagnostic_{index}" for index in range(MAX_ERROR_ENTRIES))
        output = f"""\
=========================== short test summary info ============================
FAILED tests/test_a.py::test_captured - AssertionError: boom
----------------------------- Captured stdout call -----------------------------
=========================== short test summary info ============================
{captured}
=========================== short test summary info ============================
FAILED tests/test_a.py::test_real - AssertionError: boom
"""

        assert parse_pytest_errors(output=output) == ["tests/test_a.py::test_real - AssertionError: boom"]
