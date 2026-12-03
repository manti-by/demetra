import hashlib
import hmac
import json
import logging
import re
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

from demetra.library import MERGE_COMMAND_PATTERN, REBASE_COMMAND_PATTERN
from demetra.library.constants import CODERABBIT_AUTHOR_LOGINS
from demetra.library.models import SessionEnvironment
from demetra.services.persistence.database import get_session_by_pr_link
from demetra.services.persistence.queue import queue
from demetra.services.runtime.subprocess import run_command
from demetra.settings import BASE_PATH, GITHUB


logger = logging.getLogger(__name__)

REVIEW_THREAD_ID_PATTERN = re.compile(r"^[A-Za-z0-9_=-]+$")
COMMENT_ID_PATTERN = re.compile(r"^\d+$")
FULL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

RESOLVE_REVIEW_THREAD_QUERY = (
    "mutation($threadId:ID!){resolveReviewThread(input:{threadId:$threadId}){thread{id isResolved}}}"
)
REACTION_TIMEOUT = 30

PR_STATE_MERGED = "MERGED"


def _thread_comments(thread: dict) -> list[dict]:
    """Return the comment nodes of a review thread as plain dicts.

    Args:
        thread: A review thread from the GitHub GraphQL API.

    Returns:
        list[dict]: The comment nodes, or an empty list when absent.
    """
    comments = thread.get("comments", {})
    nodes = comments.get("nodes", []) if isinstance(comments, dict) else comments
    if not isinstance(nodes, list):
        return []
    return [comment for comment in nodes if isinstance(comment, dict)]


def verify_signature(payload_body: bytes, signature_header: str | None) -> bool:
    """Verify a GitHub webhook payload against its HMAC-SHA256 signature.

    Args:
        payload_body: The raw webhook request body.
        signature_header: The ``X-Hub-Signature-256`` header value.

    Returns:
        bool: True when the signature matches the configured webhook secret.
    """
    secret = GITHUB.get("webhook", {}).get("secret")
    if not secret:
        logger.warning("Webhook secret is not configured — rejecting all webhooks")
        return False

    if not signature_header or not signature_header.startswith("sha256="):
        return False

    signature = signature_header.split("=", maxsplit=1)[1]
    expected_digest = hmac.new(key=secret.encode(), msg=payload_body, digestmod=hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected_digest)


GITHUB_HOSTS = {"github.com", "www.github.com"}


def extract_pr_link(stdout: str) -> str | None:
    """Extract the PR URL from a command output line.

    Args:
        stdout: The command output to scan.

    Returns:
        str | None: The first GitHub pull request URL found, or None.
    """
    for line in stdout.splitlines():
        candidate = line.strip().split(maxsplit=1)[0] if line.strip() else ""
        parsed = urlparse(candidate)
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in GITHUB_HOSTS:
            continue
        if "pull" in parsed.path.split("/"):
            return candidate
    return None


def _pull_request_number(*, pr_link: str) -> int | None:
    """Return the number of a GitHub pull request URL.

    Args:
        pr_link: The pull request URL to inspect.

    Returns:
        int | None: The pull request number, or None when the URL does not
            point at a GitHub pull request.
    """
    parsed = urlparse(pr_link)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in GITHUB_HOSTS:
        return None
    parts = parsed.path.strip("/").split("/")
    if len(parts) < 4 or parts[2] != "pull" or not parts[3].isdigit():
        return None
    return int(parts[3])


async def get_pr_info(
    pr_number: int,
    full_name: str,
    target_path: Path,
    environment: SessionEnvironment | None = None,
    project_id: str | None = None,
) -> tuple[str, str] | None:
    """Fetch the head and base branch names of a pull request.

    Args:
        pr_number: The pull request number.
        full_name: The repository full name, e.g. ``"owner/repo"``.
        target_path: Directory to run the GitHub CLI in.
        environment: The resolved session environment forwarded to the subprocess.
        project_id: Optional project id used for OS env opt-in tokens.

    Returns:
        tuple[str, str] | None: The head and base branch names, or None on
            failure.
    """
    pr_cmd = [
        str(GITHUB["path"]),
        "pr",
        "view",
        str(pr_number),
        "--json",
        "headRefName,baseRefName",
        "-R",
        full_name,
    ]
    exit_code, stdout, stderr = await run_command(
        command=pr_cmd, target_path=target_path, environment=environment, project_id=project_id
    )
    if exit_code != 0:
        logger.error(f"Failed to get PR info for PR #{pr_number}: {stderr.strip()}")
        return None

    try:
        pr_data = json.loads(stdout)
        return pr_data["headRefName"], pr_data["baseRefName"]
    except (ValueError, KeyError) as e:
        logger.error(f"Failed to parse PR info for PR #{pr_number}: {e}")
        return None


async def get_merged_pr_urls(*, full_name: str, pr_links: Sequence[str], target_path: Path) -> list[str]:
    """Fetch which of the given pull requests of a repository were merged.

    Used by the status listener to detect that an opened pull request landed
    even when its ticket was not moved to Done. The candidates are read by
    number in one GraphQL query, so a pull request older than the latest page
    of the repository's merged history is still found and the read cost follows
    the repository rather than the size of that history. A failed read yields an
    empty list: the listener leaves the sessions alone and retries on the next
    poll.

    Args:
        full_name: The repository full name, e.g. ``"owner/repo"``.
        pr_links: The pull request URLs recorded by the candidate sessions.
        target_path: Directory to run the GitHub CLI in.

    Returns:
        list[str]: The URLs of the candidate pull requests that are merged,
            empty when the read failed.
    """
    numbers = sorted({number for link in pr_links if (number := _pull_request_number(pr_link=link)) is not None})
    if not numbers:
        return []
    try:
        owner, repository = full_name.split("/", 1)
    except ValueError as e:
        raise RuntimeError(f"Invalid full_name for merged pull requests: {full_name!r}") from e

    selection = " ".join(f"pr{index}:pullRequest(number:{number}){{url state}}" for index, number in enumerate(numbers))
    query = f"query($owner:String!,$name:String!){{repository(owner:$owner,name:$name){{{selection}}}}}"
    command = [
        str(GITHUB["path"]),
        "api",
        "graphql",
        "-f",
        f"query={query}",
        "-f",
        f"owner={owner}",
        "-f",
        f"name={repository}",
    ]
    exit_code, stdout, stderr = await run_command(command=command, target_path=target_path, disable_stdio=True)
    if exit_code != 0:
        logger.error(f"Failed to read the merged pull requests of {full_name}: {stderr.strip()}")
        return []

    try:
        payload = json.loads(stdout) if stdout.strip() else {}
        pull_requests = payload["data"]["repository"]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        logger.error(f"Failed to parse merged pull requests of {full_name}: {e}")
        return []
    if not isinstance(pull_requests, dict):
        return []
    return [
        pull_request["url"]
        for pull_request in pull_requests.values()
        if isinstance(pull_request, dict) and pull_request.get("state") == PR_STATE_MERGED and pull_request.get("url")
    ]


async def get_unresolved_review_threads(
    pr_number: int,
    full_name: str,
    target_path: Path,
    environment: SessionEnvironment | None = None,
    project_id: str | None = None,
) -> list[dict]:
    """Fetch unresolved review threads for a pull request via the GitHub CLI.

    Uses ``gh api graphql`` to query ``reviewThreads``. The GraphQL connection
    has no ``isResolved`` filter, so resolved threads are discarded here after
    the query returns. Returns threads from any author, both inline and
    general review comments. General review bodies come from ``latestReviews``,
    which holds each reviewer's most recent submission, so a reviewer who has
    since approved or dismissed their request no longer surfaces as
    actionable.

    Args:
        pr_number: The pull request number.
        full_name: The repository full name, e.g. ``"owner/repo"``.
        target_path: Directory to run the GitHub CLI in.
        environment: The resolved session environment forwarded to the subprocess.
        project_id: Optional project id used for OS env opt-in tokens.

    Returns:
        list[dict]: Unresolved review threads, each with its comment nodes.
    """
    try:
        owner, repo = full_name.split("/", 1)
    except ValueError as e:
        raise RuntimeError(f"Invalid full_name for review threads: {full_name!r}") from e

    query = (
        "query($owner:String!,$name:String!,$pr:Int!){"
        "repository(owner:$owner,name:$name){"
        "pullRequest(number:$pr){"
        "reviewThreads(first:100){pageInfo{hasNextPage} nodes{id isResolved isOutdated path line comments(first:100){pageInfo{hasNextPage} nodes{id body path diffHunk line originalLine author{login} createdAt}}}"
        "} latestReviews(first:100){pageInfo{hasNextPage} nodes{body author{login} createdAt state}}"
        "}}}"
    )

    command = [
        str(GITHUB["path"]),
        "api",
        "graphql",
        "-f",
        f"query={query}",
        "-f",
        f"owner={owner}",
        "-f",
        f"name={repo}",
        "-F",
        f"pr={pr_number}",
    ]
    exit_code, stdout, stderr = await run_command(
        command=command, target_path=target_path, environment=environment, project_id=project_id, disable_stdio=True
    )
    if exit_code != 0:
        raise RuntimeError(f"Failed to fetch review threads for PR #{pr_number}: {stderr.strip()[:500]}")

    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, ValueError) as e:
        raise RuntimeError(f"Failed to parse review threads for PR #{pr_number}: {e}") from e

    try:
        pr_data = data["data"]["repository"]["pullRequest"]
        rt = pr_data["reviewThreads"]
        nodes = rt["nodes"]
    except (KeyError, TypeError) as e:
        raise RuntimeError(f"Unexpected review threads payload for PR #{pr_number}: {e}") from e

    if rt.get("pageInfo", {}).get("hasNextPage"):
        raise RuntimeError(f"Review threads truncated at 100 for PR #{pr_number}; pagination required")
    for thread in nodes:
        comments = thread.get("comments", {})
        if isinstance(comments, dict) and comments.get("pageInfo", {}).get("hasNextPage"):
            raise RuntimeError(f"Comments truncated at 100 for a thread on PR #{pr_number}; pagination required")

    latest_reviews_data = pr_data.get("latestReviews", {})
    if isinstance(latest_reviews_data, dict) and latest_reviews_data.get("pageInfo", {}).get("hasNextPage"):
        raise RuntimeError(f"Latest reviews truncated at 100 for PR #{pr_number}; pagination required")

    unresolved: list[dict] = []
    for thread in nodes:
        if not isinstance(thread, dict):
            continue
        if thread.get("isResolved"):
            continue
        unresolved.append(thread)

    # General (non-inline) review bodies are not in reviewThreads; surface them as pseudo-threads
    # so Request-Changes summaries without inline comments are not silently ignored.
    # latestReviews already collapses submissions to each reviewer's current state,
    # so the CHANGES_REQUESTED filter only matches currently actionable feedback.
    try:
        reviews = latest_reviews_data.get("nodes", []) if isinstance(latest_reviews_data, dict) else []
        for review in reviews:
            if not isinstance(review, dict):
                continue
            if review.get("state") != "CHANGES_REQUESTED":
                continue
            body = (review.get("body") or "").strip()
            if not body:
                continue
            unresolved.append(
                {
                    "isResolved": False,
                    "path": "",
                    "line": None,
                    "isOutdated": False,
                    "comments": {"nodes": [review]},
                }
            )
    except (KeyError, TypeError):
        logger.warning(f"Failed to process general reviews for PR #{pr_number}", exc_info=True)

    return unresolved


async def get_coderabbit_comments(
    pr_number: int,
    full_name: str,
    target_path: Path,
    environment: SessionEnvironment | None = None,
    project_id: str | None = None,
) -> list[dict]:
    """Collect every unresolved CodeRabbit comment on a pull request.

    Reuses the unresolved-thread query so a single listener notification can be
    turned into one batch of comments instead of one workflow per comment.

    Args:
        pr_number: The pull request number.
        full_name: The repository full name, e.g. ``"owner/repo"``.
        target_path: Directory to run the GitHub CLI in.
        environment: The resolved session environment forwarded to the subprocess.
        project_id: Optional project id used for OS env opt-in tokens.

    Returns:
        list[dict]: One record per CodeRabbit comment with its thread id, body,
            path, line, diff hunk and author login.

    Raises:
        RuntimeError: When the review threads cannot be fetched.
    """
    threads = await get_unresolved_review_threads(
        pr_number=pr_number,
        full_name=full_name,
        target_path=target_path,
        environment=environment,
        project_id=project_id,
    )

    comments: list[dict] = []
    for thread in threads:
        thread_id = thread.get("id")
        for comment in _thread_comments(thread=thread):
            author = comment.get("author")
            login = author.get("login", "") if isinstance(author, dict) else ""
            if login.casefold() not in CODERABBIT_AUTHOR_LOGINS:
                continue
            comments.append(
                {
                    "thread_id": str(thread_id or ""),
                    "comment_id": str(comment.get("id") or ""),
                    "body": (comment.get("body") or "").strip(),
                    "path": thread.get("path") or comment.get("path") or "",
                    "line": comment.get("line") or thread.get("line"),
                    "diff_hunk": (comment.get("diffHunk") or "").strip(),
                    "author": login,
                }
            )
    return comments


async def resolve_review_threads(
    thread_ids: list[str],
    target_path: Path,
    environment: SessionEnvironment | None = None,
    project_id: str | None = None,
) -> int:
    """Resolve review threads on GitHub after their findings were pushed.

    The GraphQL mutation resolves one thread per call, so a malformed id only
    skips that thread instead of failing the whole batch.

    Args:
        thread_ids: The GitHub node ids of the threads to resolve.
        target_path: Directory to run the GitHub CLI in.
        environment: The resolved session environment forwarded to the subprocess.
        project_id: Optional project id used for OS env opt-in tokens.

    Returns:
        int: The number of threads GitHub confirmed as resolved.
    """
    resolved = 0
    for thread_id in thread_ids:
        if not isinstance(thread_id, str) or not REVIEW_THREAD_ID_PATTERN.fullmatch(thread_id):
            logger.warning(f"Skipping invalid review thread id: {thread_id!r}")
            continue
        command = [
            str(GITHUB["path"]),
            "api",
            "graphql",
            "-f",
            f"query={RESOLVE_REVIEW_THREAD_QUERY}",
            "-f",
            f"threadId={thread_id}",
        ]
        exit_code, stdout, stderr = await run_command(
            command=command, target_path=target_path, environment=environment, project_id=project_id, disable_stdio=True
        )
        if exit_code != 0:
            logger.error(f"Failed to resolve review thread {thread_id}: {stderr.strip()[:500]}")
            continue
        try:
            data = json.loads(stdout)
            thread = data["data"]["resolveReviewThread"]["thread"]
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            logger.error(f"Failed to parse resolve thread response for {thread_id}: {e}")
            continue
        if thread.get("isResolved"):
            resolved += 1
        else:
            logger.warning(f"GitHub did not resolve review thread {thread_id}")
    return resolved


async def create_pull_request(
    target_path: Path,
    branch_name: str,
    title: str,
    base: str = "master",
    body: str | None = None,
    environment: SessionEnvironment | None = None,
    project_id: str | None = None,
) -> tuple[int, str, str]:
    """Create a pull request for a branch using the GitHub CLI.

    Args:
        target_path: Directory to run the GitHub CLI in.
        branch_name: The head branch of the pull request.
        title: The pull request title.
        base: The base branch, defaulting to ``"master"``.
        body: Optional pull request body.
        environment: The resolved session environment forwarded to the subprocess.
        project_id: Optional project id used for OS env opt-in tokens.

    Returns:
        tuple[int, str, str]: Exit code, stdout and stderr of the command.
    """
    cmd = [
        str(GITHUB["path"]),
        "pr",
        "create",
        "--title",
        title,
        "--base",
        base,
        "--head",
        branch_name,
        "--assignee",
        "demetra-ai",
        "--reviewer",
        "manti-by",
    ]
    if body:
        cmd.extend(["--body", body])
    return await run_command(command=cmd, target_path=target_path, environment=environment, project_id=project_id)


async def pr_comment(
    pr_number: int,
    full_name: str,
    body: str,
    target_path: Path,
    environment: SessionEnvironment | None = None,
    project_id: str | None = None,
) -> bool:
    """Post a comment on a GitHub pull request using the GitHub CLI.

    Args:
        pr_number: The pull request number.
        full_name: The repository full name, e.g. ``"owner/repo"``.
        body: The comment body.
        target_path: Directory to run the GitHub CLI in.
        environment: The resolved session environment forwarded to the subprocess.
        project_id: Optional project id used for OS env opt-in tokens.

    Returns:
        bool: True when the comment was posted successfully.
    """
    cmd = [
        str(GITHUB["path"]),
        "pr",
        "comment",
        str(pr_number),
        "--body",
        body,
        "-R",
        full_name,
    ]
    exit_code, _, stderr = await run_command(
        command=cmd, target_path=target_path, environment=environment, project_id=project_id
    )
    if exit_code != 0:
        logger.error(f"Failed to comment on PR #{pr_number}: {stderr.strip()[:500]}")
        return False
    return True


async def react_to_comment(
    comment_id: str,
    full_name: str,
    target_path: Path,
    environment: SessionEnvironment | None = None,
    project_id: str | None = None,
) -> bool:
    """Add an eyes reaction to a GitHub comment using the GitHub CLI.

    Args:
        comment_id: The numeric id of the comment to react to.
        full_name: The repository full name, e.g. ``"owner/repo"``.
        target_path: Directory to run the GitHub CLI in.
        environment: The resolved session environment forwarded to the subprocess.
        project_id: Optional project id used for OS env opt-in tokens.

    Returns:
        bool: True when the reaction was added successfully.
    """
    if not COMMENT_ID_PATTERN.fullmatch(comment_id):
        logger.warning(f"Skipping reaction for invalid GitHub comment id: {comment_id!r}")
        return False
    if not FULL_NAME_PATTERN.fullmatch(full_name):
        logger.warning(f"Skipping reaction for invalid repository name: {full_name!r}")
        return False
    command = [
        str(GITHUB["path"]),
        "api",
        "--method",
        "POST",
        "-f",
        "content=eyes",
        f"repos/{full_name}/issues/comments/{comment_id}/reactions",
    ]
    try:
        exit_code, _, stderr = await run_command(
            command=command,
            target_path=target_path,
            environment=environment,
            project_id=project_id,
            disable_stdio=True,
            timeout=REACTION_TIMEOUT,
        )
    except (OSError, RuntimeError) as e:
        logger.warning(f"Failed to react to GitHub comment {comment_id}: {e}")
        return False
    if exit_code != 0:
        logger.warning(f"Failed to react to GitHub comment {comment_id}: {stderr.strip()[:500]}")
        return False
    return True


async def clone_repo(repo_url: str, parent_path: Path, target_path: Path) -> dict:
    """Clone a repository into the target path if it does not exist yet.

    Args:
        repo_url: The repository clone URL.
        parent_path: Directory to run the GitHub CLI in.
        target_path: Destination directory for the clone.

    Returns:
        dict: ``{"cloned": False}`` when the target already exists, otherwise
            ``{"cloned": True}``.

    Raises:
        RuntimeError: When the clone fails.
    """
    if target_path.exists():
        return {"cloned": False}
    cmd = [str(GITHUB["path"]), "repo", "clone", repo_url, str(target_path)]
    exit_code, _, stderr = await run_command(command=cmd, target_path=parent_path)
    if exit_code != 0:
        raise RuntimeError(f"Failed to clone repository: {stderr}")
    return {"cloned": True}


async def _is_pr_authorization(payload: dict) -> bool:
    """Check whether a comment author is authorized to trigger PR actions.

    The author is authorized when they own the repository or hold write/admin
    collaborator permission on it.

    Args:
        payload: The GitHub webhook payload.

    Returns:
        bool: True when the comment author is authorized.
    """
    comment = payload.get("comment", {})
    repository = payload.get("repository", {})

    repo_owner = repository.get("owner", {}).get("login", "")
    repo_name = repository.get("name", "")
    comment_author = comment.get("user", {}).get("login", "")

    if repo_owner and comment_author and repo_owner == comment_author:
        return True

    if not repo_owner or not repo_name or not comment_author:
        return False

    token = GITHUB.get("token")
    if not token:
        return False

    url = f"https://api.github.com/repos/{repo_owner}/{repo_name}/collaborators/{comment_author}/permission"

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                url,
                timeout=aiohttp.ClientTimeout(total=10),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            ) as response:
                if response.status != 200:
                    return False
                data = await response.json()
                permission = data.get("permission", "")
                return permission in ("write", "admin")
    except (aiohttp.ClientError, TimeoutError):
        return False


async def webhook_rebase_handler(payload: dict) -> dict:
    """Handle a GitHub webhook payload for merge/rebase commands on PR comments.

    Authorizes the comment author, looks up the session for the PR, and
    enqueues the matching merge or rebase workflow when the comment body
    contains the recognized command.

    Args:
        payload: The GitHub webhook payload.

    Returns:
        dict: A result describing the action taken or the reason it was
            ignored.
    """
    comment = payload.get("comment", {})
    body = comment.get("body", "")
    if not body:
        return {"action": "ignored", "reason": "no comment body"}

    issue = payload.get("issue", {})
    if not issue.get("pull_request"):
        return {"action": "ignored", "reason": "not a PR comment"}

    if not await _is_pr_authorization(payload=payload):
        return {"action": "ignored", "reason": "unauthorized user"}

    repo = payload.get("repository", {})
    full_name = repo.get("full_name", "")
    pr_number = issue.get("number")
    if not full_name or not pr_number:
        return {"action": "ignored", "reason": "missing repo info or PR number"}

    pr_link = f"https://github.com/{full_name}/pull/{pr_number}"
    comment_id = str(comment.get("id") or "")

    if MERGE_COMMAND_PATTERN.search(body):
        from demetra.workflows.merge import run_merge_workflow  # noqa: PLC0415

        session = await get_session_by_pr_link(pr_link=pr_link)
        if not session or not session.project_id:
            return {"action": "ignored", "reason": "no session found"}
        try:
            await react_to_comment(comment_id=comment_id, full_name=full_name, target_path=BASE_PATH)
        except (OSError, RuntimeError) as e:
            logger.warning(f"Failed to react to the triggering comment for PR #{pr_number}: {e}")
        queue.enqueue(
            run_merge_workflow,
            task_id=session.task_id,
            project_id=session.project_id,
            pr_number=pr_number,
            full_name=full_name,
        )
        return {"action": "enqueued_merge", "pr_number": pr_number, "repository": full_name}

    if REBASE_COMMAND_PATTERN.search(body):
        from demetra.workflows.rebase import run_rebase_workflow  # noqa: PLC0415

        session = await get_session_by_pr_link(pr_link=pr_link)
        if not session or not session.project_id:
            return {"action": "ignored", "reason": "no session found"}
        try:
            await react_to_comment(comment_id=comment_id, full_name=full_name, target_path=BASE_PATH)
        except (OSError, RuntimeError) as e:
            logger.warning(f"Failed to react to the triggering comment for PR #{pr_number}: {e}")
        queue.enqueue(
            run_rebase_workflow,
            task_id=session.task_id,
            project_id=session.project_id,
            pr_number=pr_number,
            full_name=full_name,
        )
        return {"action": "enqueued_rebase", "pr_number": pr_number, "repository": full_name}

    return {"action": "ignored", "reason": "no recognized command"}
