import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi import Path as PathParam
from redis.exceptions import RedisError

from demetra.library.models import (
    Chat,
    CreateChat,
    CreateChatAnswer,
    CreateChatMessage,
    UpdateChat,
    UserResponse,
)
from demetra.services.auth import get_current_user_dep
from demetra.services.persistence.database import (
    claim_session_for_rerun,
    claim_session_for_resume,
    claim_session_for_run,
    create_chat,
    get_chat,
    get_project_by_id,
    get_session_state,
    is_project_ready,
    list_chat_messages,
    list_chats,
    post_chat_answer,
    post_chat_message,
    search_projects_by_name,
    update_chat,
    update_session_step,
)
from demetra.services.persistence.queue import enqueue_workflow


router = APIRouter(prefix="/api/v1/chats")

TASK_ID_PATTERN = r"^CH-\d+$"

MAX_TAGS = 20

RESUMABLE_MESSAGE_STEPS = ("awaiting_input", "timed_out")


def _normalize_tags(tags: list[str]) -> list[str]:
    """Normalize chat tags for storage.

    Args:
        tags: The raw tags from the request.

    Returns:
        list[str]: Stripped, de-duplicated tags (case preserved, first
            occurrence wins), capped at :data:`MAX_TAGS`.
    """
    normalized: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        cleaned = tag.strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(cleaned)
        if len(normalized) >= MAX_TAGS:
            break
    return normalized


async def _assert_unique_project_name(project_name: str) -> None:
    """Reject an enqueue whose project name does not resolve to one project.

    The workflow resolves a project by name and exits without a context when
    two projects share the name, and a claimed session would be stranded at
    ``initial`` or ``build`` with no rerunnable step. The check runs before
    any claim, so a rejected enqueue leaves the session claimable.

    Args:
        project_name: The name the workflow would be enqueued with.

    Raises:
        HTTPException: 409 when more than one project carries the name.
    """
    matches = await search_projects_by_name(name=project_name)
    if len(matches) > 1:
        raise HTTPException(status_code=409, detail="Project name is ambiguous")


async def _enqueue(project_name: str, task_id: str) -> None:
    """Enqueue a workflow run, surfacing broker failures as HTTP errors.

    A failed enqueue leaves the session at ``failed`` so the UI offers a
    re-run; otherwise the chat would sit at ``initial`` with no recovery
    action.

    Args:
        project_name: The name of the project the task belongs to.
        task_id: The chat task id.

    Raises:
        HTTPException: 503 when the queue broker is unreachable.
    """
    try:
        await asyncio.to_thread(
            enqueue_workflow,
            project_name=project_name,
            task_id=task_id,
        )
    except (RedisError, OSError, RuntimeError) as e:
        await update_session_step(task_id=task_id, step="failed")
        raise HTTPException(status_code=503, detail="Failed to enqueue workflow") from e


@router.get("", response_model=list[Chat])
async def list_chats_endpoint(
    user: UserResponse = Depends(get_current_user_dep),
    tag: str | None = Query(default=None),
) -> list[Chat]:
    """List chat-mode tasks for the authenticated user.

    Args:
        user: The authenticated user.
        tag: Optional tag filter.

    Returns:
        list[Chat]: The user's chats, newest first.
    """
    return await list_chats(user_id=user.id, tag=tag)


@router.post("", response_model=Chat, status_code=201)
async def create_chat_endpoint(
    request: CreateChat,
    user: UserResponse = Depends(get_current_user_dep),
) -> Chat:
    """Create a chat-mode task in the draft state.

    Creates the chat record and its pending session atomically. The session
    starts in the ``draft`` step and no workflow is enqueued: the chat is only
    started once the user presses Run, which lets them edit the title,
    description and tags first.

    Args:
        request: The chat title, description, project and tags.
        user: The authenticated user.

    Returns:
        Chat: The created draft chat.

    Raises:
        HTTPException: 400 for an empty title or an unready project, 404 when
            the project is not owned, 409 when the project name is ambiguous.
    """
    title = request.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Title cannot be empty")

    project = await get_project_by_id(project_id=request.project_id, user_id=user.id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if not is_project_ready(project=project):
        raise HTTPException(status_code=400, detail="Project is not ready")
    await _assert_unique_project_name(project_name=project["name"])

    return await create_chat(
        user_id=user.id,
        project_id=project["id"],
        title=title,
        description=request.description.strip(),
        tags=_normalize_tags(request.tags),
    )


@router.patch("/{task_id}", response_model=Chat)
async def update_chat_endpoint(
    task_id: Annotated[str, PathParam(pattern=TASK_ID_PATTERN)],
    request: UpdateChat,
    user: UserResponse = Depends(get_current_user_dep),
) -> Chat:
    """Update the editable fields of a draft chat.

    Only chats still in the ``draft`` step can be edited, so a running chat's
    title and description cannot change underneath the workflow. Supplied
    fields are written; omitted fields keep their current value.

    Args:
        task_id: The chat task id.
        request: The fields to update.
        user: The authenticated user.

    Returns:
        Chat: The updated chat.

    Raises:
        HTTPException: 400 for an empty title, 404 when the chat is absent or
            not owned, 409 when the chat is no longer a draft.
    """
    chat = await get_chat(task_id=task_id, user_id=user.id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")

    session = await get_session_state(task_id=task_id, user_id=user.id)
    if session is None or session.step != "draft":
        raise HTTPException(status_code=409, detail="Chat can only be edited while it is a draft")

    title = request.title.strip() if request.title is not None else None
    if title is not None and not title:
        raise HTTPException(status_code=400, detail="Title cannot be empty")

    updated = await update_chat(
        task_id=task_id,
        user_id=user.id,
        title=title,
        description=request.description.strip() if request.description is not None else None,
        tags=_normalize_tags(request.tags) if request.tags is not None else None,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return updated


@router.get("/{task_id}", response_model=dict)
async def get_chat_endpoint(
    task_id: Annotated[str, PathParam(pattern=TASK_ID_PATTERN)],
    user: UserResponse = Depends(get_current_user_dep),
) -> dict:
    """Return a chat and its message thread.

    Args:
        task_id: The chat task id.
        user: The authenticated user.

    Returns:
        dict: The chat under ``chat``, its thread under ``messages`` and the
            current pipeline state under ``session``.

    Raises:
        HTTPException: 404 when the chat is absent or not owned.
    """
    chat = await get_chat(task_id=task_id, user_id=user.id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return {
        "chat": chat,
        "messages": await list_chat_messages(task_id=task_id),
        "session": await get_session_state(task_id=task_id, user_id=user.id),
    }


@router.post("/{task_id}/run", response_model=dict)
async def run_chat_endpoint(
    task_id: Annotated[str, PathParam(pattern=TASK_ID_PATTERN)],
    user: UserResponse = Depends(get_current_user_dep),
) -> dict:
    """Start a draft chat's first workflow run.

    The claim moves the session out of ``draft`` atomically, so only one Run
    request can start a workflow; a chat that already started is rejected. The
    project is validated before the claim, so a rejected request leaves the
    chat editable.

    Args:
        task_id: The chat task id.
        user: The authenticated user.

    Returns:
        dict: ``started`` is True once the run was enqueued.

    Raises:
        HTTPException: 400 when the project is not ready, 404 when the chat or
            its project is absent or not owned, 409 when the chat is not a
            draft or the project name is ambiguous, 503 when enqueueing fails.
    """
    chat = await get_chat(task_id=task_id, user_id=user.id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    project = await get_project_by_id(project_id=chat.project_id or "", user_id=user.id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if not is_project_ready(project=project):
        raise HTTPException(status_code=400, detail="Project is not ready")
    await _assert_unique_project_name(project_name=project["name"])
    if not await claim_session_for_run(task_id=task_id):
        raise HTTPException(status_code=409, detail="Chat cannot be run")
    await _enqueue(project_name=project["name"], task_id=task_id)
    return {"started": True}


@router.post("/{task_id}/rerun", response_model=dict)
async def rerun_chat_endpoint(
    task_id: Annotated[str, PathParam(pattern=TASK_ID_PATTERN)],
    user: UserResponse = Depends(get_current_user_dep),
) -> dict:
    """Re-enqueue a stopped chat-mode session without resetting its run state.

    The recorded build plan, posted flag and run-attempt counter are kept, so
    the workflow resumes the previous run (`main.py` skips the plan step when a
    plan exists) instead of re-planning from scratch. A plan that was never
    posted — or a posted flag without plan content — is not approved: the plan
    agent stopped with open questions before the plan reached the thread, so
    that session restarts at ``initial`` with the plan cleared instead.
    ``failed``, ``awaiting_input`` and ``timed_out`` sessions are rerunnable;
    the claim moves the step atomically, so a second request cannot start an
    overlapping run, and the step write clears the timeout marker.

    Args:
        task_id: The chat task id.
        user: The authenticated user.

    Returns:
        dict: ``resumed`` is True once the run was enqueued.

    Raises:
        HTTPException: 400 when the project is not ready, 404 when the chat or
            its project is absent or not owned, 409 when the chat is still
            running, already completed or the project name is ambiguous,
            503 when enqueueing fails.
    """
    chat = await get_chat(task_id=task_id, user_id=user.id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    project = await get_project_by_id(project_id=chat.project_id or "", user_id=user.id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if not is_project_ready(project=project):
        raise HTTPException(status_code=400, detail="Project is not ready")
    await _assert_unique_project_name(project_name=project["name"])
    if not await claim_session_for_rerun(task_id=task_id):
        raise HTTPException(status_code=409, detail="Chat cannot be rerun")
    await _enqueue(project_name=project["name"], task_id=task_id)
    return {"resumed": True}


@router.post("/{task_id}/messages", response_model=dict, status_code=201)
async def create_chat_message_endpoint(
    task_id: Annotated[str, PathParam(pattern=TASK_ID_PATTERN)],
    request: CreateChatMessage,
    user: UserResponse = Depends(get_current_user_dep),
) -> dict:
    """Append a user reply to a chat thread.

    When the session is waiting for input or parked because its run timed out,
    the reply also resumes the workflow so the plan step re-runs with the
    updated thread as its context.

    Args:
        task_id: The chat task id.
        request: The reply body.
        user: The authenticated user.

    Returns:
        dict: The stored message under ``message`` and whether a workflow run
            was resumed under ``resumed``.

    Raises:
        HTTPException: 400 for an empty body, 404 when the chat is absent or
            not owned, 409 when the project name is ambiguous only before the
            message is saved — a name that turns ambiguous after the save
            keeps the reply with ``resumed`` set to false, 503 when
            enqueueing fails.
    """
    chat = await get_chat(task_id=task_id, user_id=user.id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")

    body = request.body.strip()
    if not body:
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    project = await get_project_by_id(project_id=chat.project_id or "", user_id=user.id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")

    # The uniqueness check must precede the save: once the message is stored,
    # an ambiguous name can no longer fail the request, so it is validated
    # only when the session state says a resume will follow the save. Sessions
    # outside that window skip the check here and re-read their step after the
    # save below.
    session = await get_session_state(task_id=task_id, user_id=user.id)
    will_resume = session is not None and session.step in RESUMABLE_MESSAGE_STEPS
    if will_resume:
        await _assert_unique_project_name(project_name=project["name"])

    message = await post_chat_message(task_id=task_id, body=body, author_id=user.id, is_system=False, kind="message")
    if message is None:
        raise HTTPException(status_code=404, detail="Chat not found")

    resumed = False
    if will_resume:
        resumed = await claim_session_for_resume(task_id=task_id, allowed_steps=RESUMABLE_MESSAGE_STEPS)
    else:
        # The session may have entered the awaiting step between the pre-save
        # read and now. A saved reply is never rejected, so a late resume that
        # finds an ambiguous name stays a success with resumed set to false.
        latest = await get_session_state(task_id=task_id, user_id=user.id)
        if latest is not None and latest.step in RESUMABLE_MESSAGE_STEPS:
            matches = await search_projects_by_name(name=project["name"])
            if len(matches) <= 1:
                resumed = await claim_session_for_resume(task_id=task_id, allowed_steps=RESUMABLE_MESSAGE_STEPS)
    if resumed:
        await _enqueue(project_name=project["name"], task_id=task_id)

    return {"message": message, "resumed": resumed}


@router.post("/{task_id}/questions/{question_id}/answer", response_model=dict, status_code=201)
async def create_chat_answer_endpoint(
    task_id: Annotated[str, PathParam(pattern=TASK_ID_PATTERN)],
    question_id: str,
    request: CreateChatAnswer,
    user: UserResponse = Depends(get_current_user_dep),
) -> dict:
    """Answer one plan question without starting a workflow run.

    The answer is stored as a message linked to the question so the plan step
    can compile the pairs in their original order when the user explicitly
    re-runs the chat. Saving an answer never claims the session or enqueues a
    job.

    Args:
        task_id: The chat task id.
        question_id: The id of the question message being answered.
        request: The answer body.
        user: The authenticated user.

    Returns:
        dict: The stored answer under ``message``.

    Raises:
        HTTPException: 400 for an empty body, 404 when the chat is absent, not
            owned, or the question is not on that chat.
    """
    chat = await get_chat(task_id=task_id, user_id=user.id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")

    body = request.body.strip()
    if not body:
        raise HTTPException(status_code=400, detail="Answer cannot be empty")

    message = await post_chat_answer(
        task_id=task_id,
        question_id=question_id,
        body=body,
        author_id=user.id,
    )
    if message is None:
        raise HTTPException(status_code=404, detail="Question not found")

    return {"message": message}
