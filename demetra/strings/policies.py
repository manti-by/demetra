FEEDBACK_POLICY = (
    "\n\nApply only the items listed above."
    "\nDo not re-read files you already read in this session, and do not run the full test suite or the linter:"
    " Demetra reruns both after you finish."
)

BUILD_FIX_POLICY = (
    "\n\nFix the feature code so the failing tests pass."
    "\nDo not re-read files you already read in this session, and do not run the full test suite:"
    " Demetra reruns it after you finish."
    "\nChange feature code only: the tests agent owns the test files and corrects a test that is itself wrong."
)

TESTS_FIX_POLICY = (
    "\n\nThe test suite is failing. Correct a failing test only when the test itself is wrong "
    "(a wrong assertion, a wrong expected value, or a behaviour the ticket never asked for)."
    "\nThe planned tests already exist from an earlier run: apply only the items that concern test files,"
    " or change nothing and say so. Do not re-implement the test plan."
    "\nWhen the feature is wrong, leave the test alone and say so; the feature agent fixes the feature."
    "\nNever weaken, skip or delete a test just to make the suite pass."
)

TESTS_FEEDBACK_POLICY = (
    f"{FEEDBACK_POLICY}"
    "\nThe planned tests already exist from an earlier run: apply only the feedback items that concern test files,"
    " or change nothing and say so. Do not re-implement the test plan."
)
