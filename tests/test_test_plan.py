from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import SQLAlchemyError

from demetra.library.exceptions import LinearError
from demetra.workflows.test_plan import _post_test_plan


class TestPostTestPlan:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("error", [LinearError("linear down"), SQLAlchemyError("write failed")])
    async def test_delivery_failure_keeps_the_plan_and_leaves_the_posted_marker_unset(self, error):
        context = MagicMock()
        context.session.test_plan_posted = False

        with (
            patch("demetra.workflows.test_plan._test_plan_comment_exists", new_callable=AsyncMock, return_value=False),
            patch("demetra.workflows.test_plan.notify_message", new_callable=AsyncMock, side_effect=error),
            patch("demetra.workflows.test_plan._mark_test_plan_posted", new_callable=AsyncMock) as mark,
        ):
            await _post_test_plan(context=context, test_plan="## Test plan")

        mark.assert_not_awaited()
