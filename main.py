import argparse
import asyncio
import logging.config
import sys

from sqlalchemy.exc import SQLAlchemyError

from demetra.library.exceptions import (
    AgentFailureError,
    AgentNetworkError,
    AutoCancelledError,
    AwaitingInputError,
    BuildError,
    DemetraError,
    EnvironmentConfigError,
    InfiniteLoopError,
    LinearError,
    PrDescriptionError,
    PullRequestError,
    ReviewError,
    UserCancelledError,
    WikiError,
)
from demetra.services.agents.opencode import verify_opencode_cli
from demetra.services.auth import reset_password_cli
from demetra.services.auth.allowlist import allowlist_cli
from demetra.services.auth.waitlist import waitlist_cli
from demetra.services.linear import sync_cli, update_ticket_status
from demetra.services.persistence.database import (
    init_db,
    mark_session_posted,
    update_session_is_research,
    upsert_pending_session,
)
from demetra.services.runtime.tui import print_heading, print_message
from demetra.services.runtime.utils import setup_session_logging
from demetra.settings import (
    DEFAULT_USER_ID,
    LOGGING,
    MAX_ATTEMPTS,
)
from demetra.workflows.build import run_build_step
from demetra.workflows.cleanup import cleanup_workflow, commit_and_push
from demetra.workflows.failure import (
    process_agent_failure,
    process_agent_network_failure,
    process_build_failure,
    process_pr_description_failure,
    process_pr_failure,
    process_wiki_failure,
)
from demetra.workflows.fasttrack import resolve_fasttrack
from demetra.workflows.notifications import notify_message
from demetra.workflows.plan import run_plan_step
from demetra.workflows.research import is_research_ticket, run_research_step
from demetra.workflows.setup import setup_workflow


logging.config.dictConfig(LOGGING)
logger = logging.getLogger(__name__)

parser = argparse.ArgumentParser(prog="demetra", description="Run implementation workflow.", add_help=True)
parser.add_argument("-p", "--project-name", help="Project name to run workflow on", type=str)
parser.add_argument("-t", "--task-id", help="Specific Linear task ID to run", type=str)
parser.add_argument(
    "--auto", help="Automatic mode - post questions and exit", action=argparse.BooleanOptionalAction, default=True
)
parser.add_argument(
    "--plan-loop",
    help="Loop between plan and resolve agents instead of posting questions to Linear",
    action=argparse.BooleanOptionalAction,
    default=False,
)
parser.add_argument(
    "--resetpass",
    help="Reset a user's password interactively",
    action="store_true",
)

parser.add_argument(
    "--allowlist",
    help="Allowlist management sub-action: add, remove, list, seed-existing",
    choices=["add", "remove", "list", "seed-existing"],
    default=None,
)
parser.add_argument("--type", help="Allowlist entry type (email or github_username)", default=None)
parser.add_argument("--value", help="Allowlist entry value", default=None)
parser.add_argument("--note", help="Optional note for the allowlist entry", default=None)
parser.add_argument("--dry-run", help="Report seed-existing counts without writing", action="store_true")

parser.add_argument(
    "--waitlist",
    help="Waitlist management sub-action: list, approve, remove",
    choices=["list", "approve", "remove"],
    default=None,
)
parser.add_argument("--waitlist-entry-id", help="Waitlist entry id for approve/remove", default=None)
parser.add_argument("--waitlist-status", help="Optional status filter for waitlist list", default=None)
parser.add_argument("--approved-by", help="Optional admin user id recorded on waitlist approve", default=None)

parser.add_argument(
    "--linear-sync",
    help="Mirror the linked Linear projects and their comments into the local task store",
    action="store_true",
)


async def main(project_name: str, auto_mode: bool = True, plan_loop: bool = False, task_id: str | None = None) -> int:
    """Run the implementation workflow and return its process exit code.

    Returns 0 when the workflow (or research step) completed successfully or
    ended in a terminal ``awaiting_input`` state (questions posted, PR/review
    failure, etc.), and a non-zero code when it failed and should be retried.
    A non-zero exit lets the watcher's run-attempt accounting bound retries.
    """
    await init_db()
    await print_heading()

    print_message("Running workflow", style="heading")
    context = await setup_workflow(project_name=project_name, auto_mode=auto_mode, task_id=task_id)
    if not context:
        return 1

    context.plan_loop = plan_loop

    if not context.task.user_id and DEFAULT_USER_ID:
        context.task.user_id = DEFAULT_USER_ID

    await setup_session_logging(task_id=context.task.id)

    is_success = False
    should_update_linear_status = True
    failure_step = "failed"
    failure_message: str | None = None
    try:
        await verify_opencode_cli(target_path=context.worktree_path, environment=context.environment)

        if not context.session:
            context.session = await upsert_pending_session(
                task_id=context.task.id,
                session_id=None,
                project_id=context.project.id,
                user_id=context.task.user_id or DEFAULT_USER_ID,
                name=context.task.full_title,
                linear_link=context.task.url,
                kind=context.task.kind,
            )

        await update_session_is_research(task_id=context.task.id, is_research=context.is_research)

        if not context.is_chat:
            try:
                state_id = context.environment.linear_state("in_progress")
            except EnvironmentConfigError as e:
                raise LinearError("Linear state 'in_progress' is not configured") from e
            await update_ticket_status(task_id=context.task.id, state_id=state_id)

        if is_research_ticket(context=context):
            report = await run_research_step(context=context)
            if report is None:
                return 1
            # Research is read-only: no branch or PR to keep, and git_cleanup
            # skips git work for research contexts.
            is_success = True
            should_update_linear_status = False
            return 0

        await resolve_fasttrack(context=context)

        # A saved plan is only build-ready once it reached the ticket: a plan
        # saved before its questions were answered (a resolve or extraction
        # failure) must be replanned rather than built from.
        if not context.session or not context.session.build_plan or not context.session.posted_to_linear:
            if not await run_plan_step(context=context):
                return 1

        if not context.session:
            print_message("Empty session, exiting.", style="error")
            return 1

        if not context.session.build_plan:
            print_message("Empty build plan, exiting.", style="error")
            return 1

        if not context.session.posted_to_linear:
            if await notify_message(context=context, body=context.session.build_plan, kind="plan"):
                await mark_session_posted(task_id=context.task.id)

        build_plan = context.session.build_plan
        commit_retries = MAX_ATTEMPTS["build"]
        while commit_retries:
            await run_build_step(build_plan=build_plan, context=context)

            if await commit_and_push(context=context):
                break

            build_plan = (
                "The previous build attempt produced no staged changes. "
                "You MUST implement the required changes and stage them using `git add`.\n\n"
                f"Original plan:\n{build_plan}"
            )
            commit_retries -= 1
        else:
            raise InfiniteLoopError("Build agent repeatedly produced no changes")

        is_success = True

    except InfiniteLoopError as e:
        print_message("Infinite loop detected, exiting.", style="error")
        failure_message = str(e) or None

    except UserCancelledError as e:
        print_message("User cancelled, exiting the workflow.", style="error")
        failure_message = str(e) or None

    except AutoCancelledError as e:
        print_message("User cancelled, exiting the workflow.", style="error")
        failure_step, should_update_linear_status = "awaiting_input", False
        failure_message = str(e) or None

    except AwaitingInputError as e:
        print_message(f"{e}. Move the ticket to Awaiting Input manually.", style="error")
        failure_step, should_update_linear_status = "awaiting_input", False
        failure_message = str(e) or None

    except PrDescriptionError as e:
        await process_pr_description_failure(context=context, error=e)
        failure_step, should_update_linear_status = "awaiting_input", False
        failure_message = str(e) or None

    except PullRequestError as e:
        await process_pr_failure(context=context, error=e)
        failure_step, should_update_linear_status = "awaiting_input", False
        failure_message = str(e) or None

    except ReviewError as e:
        await process_pr_failure(context=context, error=e)
        failure_step, should_update_linear_status = "awaiting_input", False
        failure_message = str(e) or None

    except WikiError as e:
        await process_wiki_failure(context=context, error=e)
        failure_step, should_update_linear_status = "awaiting_input", False
        failure_message = str(e) or None

    except BuildError as e:
        await process_build_failure(context=context, error=e)
        failure_step, should_update_linear_status = "awaiting_input", False
        failure_message = str(e) or None

    except AgentNetworkError as e:
        await process_agent_network_failure(context=context, error=e)
        failure_step, should_update_linear_status = "awaiting_input", False
        failure_message = str(e) or None

    except AgentFailureError as e:
        failure_step, should_update_linear_status = "awaiting_input", False
        failure_message = str(e) or None
        try:
            await process_agent_failure(context=context, error=e)
        except (OSError, KeyError, LinearError, EnvironmentConfigError, SQLAlchemyError) as report_error:
            print_message(f"Failed to report agent failure: {report_error}", style="error")

    except DemetraError as e:
        print_message(f"Workflow error: {e}", style="error")
        failure_message = str(e) or None

    except ValueError as e:
        print_message(f"Configuration error: {e}", style="error")
        failure_message = str(e) or None

    except OSError as e:
        print_message(f"OS Error: {e}", style="error")
        failure_message = str(e) or None

    except RuntimeError as e:
        print_message(f"Runtime Error: {e}", style="error")
        failure_message = str(e) or None

    finally:
        # Only run cleanup if we successfully created a context (which means worktree was created)
        if context:
            await cleanup_workflow(
                context=context,
                is_success=is_success,
                should_update_linear_status=should_update_linear_status,
                failure_step=failure_step,
                failure_message=failure_message,
            )

    return 0 if is_success or failure_step == "awaiting_input" else 1


if __name__ == "__main__":
    args = parser.parse_args()

    if args.resetpass:
        sys.exit(asyncio.run(reset_password_cli()))
    elif args.allowlist:
        sys.exit(
            asyncio.run(
                allowlist_cli(
                    action=args.allowlist,
                    entry_type=args.type,
                    value=args.value,
                    note=args.note,
                    dry_run=args.dry_run,
                )
            )
        )
    elif args.waitlist:
        sys.exit(
            asyncio.run(
                waitlist_cli(
                    action=args.waitlist,
                    entry_id=args.waitlist_entry_id,
                    status=args.waitlist_status,
                    approved_by=args.approved_by,
                )
            )
        )
    elif args.linear_sync:
        sys.exit(asyncio.run(sync_cli(dry_run=args.dry_run)))
    else:
        sys.exit(
            asyncio.run(
                main(
                    project_name=args.project_name,
                    auto_mode=args.auto,
                    plan_loop=args.plan_loop,
                    task_id=args.task_id,
                )
            )
        )
