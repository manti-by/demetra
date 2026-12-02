from pathlib import Path
from typing import get_args

from faker import Faker

from demetra.library.models import (
    Context,
    Environment,
    LinearTask,
    Message,
    Project,
    Session,
    SessionHistory,
    StepType,
    is_sensitive_key,
)


fake = Faker()


def make_message(body: str, index: int = 0) -> Message:
    """Build a context message for a task.

    Args:
        body: The message body.
        index: The message index, used for the synthetic id.

    Returns:
        Message: The built message.
    """
    return Message(
        id=f"msg-{index}",
        task_id="task-1",
        body=body,
        created_at="2026-01-01T00:00:00Z",
        source="linear",
        kind="comment",
    )


def make_context(session: Session | None) -> Context:
    """Build a workflow context for a task.

    Args:
        session: The session to attach, if any.

    Returns:
        Context: The built context.
    """
    return Context(
        project=Project(
            id="project-1",
            user_id="user-1",
            linear_project_id="linear-project-1",
            name="demetra",
            state="active",
            repository_url="https://github.com/test/demetra",
            repository_name="demetra",
            repository_owner="test",
            local_path=Path("/tmp/demetra"),
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        ),
        auto_mode=False,
        task=LinearTask(
            id="task-1",
            identifier="MNT-123",
            title="Test task",
            description="description",
            priority=1,
            created_at="2026-01-01T00:00:00Z",
        ),
        branch_name="feature/test",
        worktree_path=Path("/tmp/worktree"),
        session=session,
    )


class TestModels:
    def test_linear_issue_text_without_comments(self, linear_task: LinearTask):
        text = linear_task.text

        assert linear_task.title in text
        assert linear_task.description in text
        assert "Comments:" not in text

    def test_linear_issue_text_with_comments(self, linear_task: LinearTask):
        linear_task.messages = [make_message(fake.sentence(), 0), make_message(fake.sentence(), 1)]
        text = linear_task.text

        assert linear_task.title in text
        assert "Comments:" in text
        assert linear_task.message_bodies[0] in text
        assert linear_task.message_bodies[1] in text

    def test_linear_issue_slug_generates_correctly(self, linear_task: LinearTask):
        slug = linear_task.slug

        assert linear_task.identifier.lower() in slug.lower()
        title_for_slug = linear_task.title.lower().rstrip(".").replace(" ", "-")
        assert title_for_slug in slug.lower()

    def test_linear_issue_default_messages_is_empty_list(self, linear_task: LinearTask):
        assert linear_task.messages == []
        assert linear_task.message_bodies == []

    def test_linear_issue_default_tags_is_empty_list(self, linear_task: LinearTask):
        assert linear_task.tags == []

    def test_linear_issue_tags_stores_names_only(self, linear_task: LinearTask):
        linear_task.tags = ["bug", "frontend", "high-priority"]
        assert len(linear_task.tags) == 3
        assert "bug" in linear_task.tags
        assert "frontend" in linear_task.tags
        assert all(isinstance(tag, str) for tag in linear_task.tags)

    def test_linear_issue_fields_are_accessible(self, linear_task: LinearTask):
        linear_task.messages = [make_message(fake.sentence())]
        linear_task.tags = ["bug"]

        assert linear_task.id
        assert linear_task.identifier
        assert linear_task.title
        assert linear_task.description
        assert linear_task.priority
        assert linear_task.created_at
        assert linear_task.messages
        assert linear_task.tags


class TestEnvironment:
    def test_environment_dataclass_has_required_fields(self):
        env = Environment(project_id="proj-123", key="MY_KEY", value="my_value")

        assert env.project_id == "proj-123"
        assert env.key == "MY_KEY"
        assert env.value == "my_value"

    def test_environment_defaults_to_project_scope(self):
        env = Environment(key="MY_KEY", value="my_value")

        assert env.scope == "project"
        assert env.project_id is None
        assert env.user_id is None
        assert env.type == "text"

    def test_environment_supports_user_scope(self):
        env = Environment(key="SHARED_KEY", value="v", user_id="user-1", scope="user")

        assert env.user_id == "user-1"
        assert env.scope == "user"
        assert env.project_id is None


class TestIsSensitiveKey:
    def test_matches_token_suffix(self):
        assert is_sensitive_key("GITHUB_TOKEN") is True
        assert is_sensitive_key("API_TOKEN") is True
        assert is_sensitive_key("JWT_ACCESS_TOKEN") is True

    def test_matches_secret(self):
        assert is_sensitive_key("CLIENT_SECRET") is True
        assert is_sensitive_key("secret_key") is True

    def test_matches_key_suffix(self):
        assert is_sensitive_key("STRIPE_API_KEY") is True
        assert is_sensitive_key("access_key_id") is True

    def test_matches_password(self):
        assert is_sensitive_key("DB_PASSWORD") is True
        assert is_sensitive_key("password") is True

    def test_matches_standalone_and_dotted_keys(self):
        assert is_sensitive_key("TOKEN") is True
        assert is_sensitive_key("MY.API_KEY") is True

    def test_does_not_match_plain_keys(self):
        assert is_sensitive_key("DATABASE_URL") is False
        assert is_sensitive_key("LOG_LEVEL") is False
        assert is_sensitive_key("PORT") is False
        assert is_sensitive_key("DEBUG") is False

    def test_does_not_match_partial_words(self):
        assert is_sensitive_key("KEYBOARD_LAYOUT") is False
        assert is_sensitive_key("MONKEY_BUSINESS") is False
        assert is_sensitive_key("TOKENIZATION") is False
        assert is_sensitive_key("PASSWORDLESS") is False
        assert is_sensitive_key("KEYSTORE") is False
        assert is_sensitive_key("KEYNOTE") is False

    def test_matches_concatenated_names_closing_at_end(self):
        assert is_sensitive_key("STRIPEAPIKEY") is True
        assert is_sensitive_key("CLIENTPASSWORD") is True
        assert is_sensitive_key("MYAPIKEY") is True
        assert is_sensitive_key("JWTACCESSTOKEN") is True


class TestProjectEnvironment:
    def test_project_environment_returns_empty_dict_by_default(self):
        project = Project(
            id="proj-1",
            user_id="usr-1",
            linear_project_id=None,
            name="test-project",
            state="active",
            repository_url="https://github.com/owner/repo",
            repository_name="repo",
            repository_owner="owner",
            local_path=Path("/tmp/test"),
            created_at="2026-01-01T00:00:00",
            updated_at="2026-01-01T00:00:00",
        )

        assert project.environment == {}

    def test_project_environment_returns_set_values(self):
        project = Project(
            id="proj-1",
            user_id="usr-1",
            linear_project_id=None,
            name="test-project",
            state="active",
            repository_url="https://github.com/owner/repo",
            repository_name="repo",
            repository_owner="owner",
            local_path=Path("/tmp/test"),
            created_at="2026-01-01T00:00:00",
            updated_at="2026-01-01T00:00:00",
        )
        project.environment = {"API_KEY": "secret123", "DB_URL": "postgres://localhost"}

        assert project.environment == {"API_KEY": "secret123", "DB_URL": "postgres://localhost"}

    def test_project_environment_is_cached(self):
        project = Project(
            id="proj-1",
            user_id="usr-1",
            linear_project_id=None,
            name="test-project",
            state="active",
            repository_url="https://github.com/owner/repo",
            repository_name="repo",
            repository_owner="owner",
            local_path=Path("/tmp/test"),
            created_at="2026-01-01T00:00:00",
            updated_at="2026-01-01T00:00:00",
        )
        project.environment = {"KEY": "value1"}
        env1 = project.environment
        env2 = project.environment

        assert env1 is env2
        assert env1 == {"KEY": "value1"}


class TestContextRunId:
    def test_run_id_is_generated_per_context(self):
        first = make_context(None)
        second = make_context(None)

        assert first.run_id
        assert first.run_id != second.run_id


class TestContextSessionId:
    def test_empty_session_id_is_treated_as_absent(self):
        session = Session(
            task_id="task-1",
            session_id="",
            build_plan="plan",
            posted_to_linear=False,
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )

        assert make_context(session).session_id is None

    def test_non_empty_session_id_is_returned(self):
        session = Session(
            task_id="task-1",
            session_id="ses_abc123",
            build_plan="plan",
            posted_to_linear=False,
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )

        assert make_context(session).session_id == "ses_abc123"

    def test_missing_session_is_absent(self):
        assert make_context(None).session_id is None


class TestStepType:
    def test_validate_is_part_of_step_vocabulary(self):
        assert "validate" in get_args(StepType)

    def test_validate_sits_between_build_and_review(self):
        steps = list(get_args(StepType))
        assert steps.index("validate") == steps.index("build") + 1
        assert steps.index("review") == steps.index("validate") + 1


class TestSessionHistory:
    def test_session_history_dataclass_has_required_fields(self):
        history = SessionHistory(
            id="hist-001",
            session_id="ses_abc123",
            step="build",
            length=12345,
            created_at="2026-06-30T12:00:00+00:00",
        )
        assert history.id == "hist-001"
        assert history.session_id == "ses_abc123"
        assert history.step == "build"
        assert history.length == 12345
        assert history.created_at == "2026-06-30T12:00:00+00:00"
        assert isinstance(history.length, int)

    def test_session_history_default_length_is_none(self):
        history = SessionHistory(
            id="hist-002",
            session_id="ses_def456",
            step="plan",
            created_at="2026-06-30T12:00:00+00:00",
        )
        assert history.length is None
