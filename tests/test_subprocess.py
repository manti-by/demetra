import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import demetra.services.runtime.subprocess as subprocess_module
from demetra.library.exceptions import StreamLineLimitError
from demetra.library.models import SessionEnvironment
from demetra.services.runtime.subprocess import (
    _enable_child_subreaper,
    _ProcessHandle,
    _quiesce_process_tree,
    _read_proc_process_table,
    _stop_captured_process,
    _sweep_tracked_descendants,
    build_subprocess_env,
    collect_descendant_processes,
    filter_os_env,
    live_process_groups,
    run_command,
    run_command_to_file,
    signal_process_groups,
    terminate_process_tree,
)


def _make_mock_process(
    stdout_lines: list[bytes] | None = None,
    stderr_lines: list[bytes] | None = None,
    exit_code: int = 0,
) -> MagicMock:
    mock_stdout = AsyncMock()
    mock_stdout.readline = AsyncMock(side_effect=(stdout_lines or []) + [b""])
    mock_stderr = AsyncMock()
    mock_stderr.readline = AsyncMock(side_effect=(stderr_lines or []) + [b""])
    mock_process = MagicMock()
    mock_process.stdout = mock_stdout
    mock_process.stderr = mock_stderr
    mock_process.kill = MagicMock()
    mock_process.terminate = MagicMock()
    mock_process.returncode = None
    mock_process.wait = AsyncMock(return_value=exit_code)
    return mock_process


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def _wait_until_gone(pid: int, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid=pid):
            return True
        await asyncio.sleep(0.05)
    return not _pid_alive(pid=pid)


async def _read_first_line(process: asyncio.subprocess.Process) -> str:
    assert process.stdout is not None
    return (await process.stdout.readline()).decode().strip()


def _process_state(pid: int) -> str:
    """Return the state letter of a process, ``T`` while it is stopped."""
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        return stat_path.read_text().rsplit(")", 1)[1].split()[0]
    completed = subprocess.run(["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return completed.stdout.strip()


async def _wait_until_stopped(pid: int, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _process_state(pid).startswith("T"):
            return True
        await asyncio.sleep(0.05)
    return False


DETACHED_CHILD_SCRIPT = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)\n"
    "print(child.pid, flush=True)\n"
    "time.sleep(120)\n"
)

STUBBORN_SCRIPT = (
    "import signal, sys, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print('ready', flush=True)\n"
    "time.sleep(120)\n"
)

STUBBORN_DETACHED_CHILD_SCRIPT = (
    "import signal, subprocess, sys, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)\n"
    "print(child.pid, flush=True)\n"
    "time.sleep(120)\n"
)

EXITED_ROOT_SCRIPT = (
    "import subprocess, sys\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
    "print(child.pid, flush=True)\n"
)

SPAWNING_ROOT_SCRIPT = (
    "import signal, subprocess, sys, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print('ready', flush=True)\n"
    "time.sleep(0.2)\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)\n"
    "print(child.pid, flush=True)\n"
    "time.sleep(120)\n"
)

STUBBORN_CHILD_SCRIPT = (
    "import signal, sys, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print('ready', flush=True)\n"
    "time.sleep(120)\n"
)

STUBBORN_ROOT_WITH_CHILD_SCRIPT = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)\n"
    "print(child.pid, flush=True)\n"
    "time.sleep(120)\n"
)


class TestSubprocessService:
    @pytest.fixture
    def mock_live_stream(self):
        with patch("demetra.services.runtime.subprocess.live_stream", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture
    def mock_subprocess_exec(self):
        with patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.mark.asyncio
    async def test_run_command_asks_the_process_to_stop_when_cancelled(self, mock_subprocess_exec):
        started = asyncio.Event()

        async def block_forever(stream, result=None, disable_stdio=False):
            started.set()
            await asyncio.Event().wait()

        mock_process = _make_mock_process()
        mock_subprocess_exec.return_value = mock_process

        with patch("demetra.services.runtime.subprocess.live_stream", side_effect=block_forever):
            task = asyncio.ensure_future(run_command(["cmd"], Path("/test")))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        mock_process.terminate.assert_called_once()
        mock_process.wait.assert_awaited()

    @pytest.mark.asyncio
    async def test_run_command_kills_a_cancelled_process_that_ignores_sigterm(self, mock_subprocess_exec):
        started = asyncio.Event()

        async def block_forever(stream, result=None, disable_stdio=False):
            started.set()
            await asyncio.Event().wait()

        async def never_exits():
            await asyncio.Event().wait()

        mock_process = _make_mock_process()
        mock_process.wait = AsyncMock(side_effect=never_exits)
        mock_subprocess_exec.return_value = mock_process

        with (
            patch("demetra.services.runtime.subprocess.live_stream", side_effect=block_forever),
            patch("demetra.services.runtime.subprocess.TERMINATION_GRACE_PERIOD", 0.01),
        ):
            task = asyncio.ensure_future(run_command(["cmd"], Path("/test")))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        mock_process.terminate.assert_called_once()
        mock_process.kill.assert_called_once()

    @pytest.mark.asyncio
    async def test_run_command_pipes_stdin_input(self, mock_subprocess_exec, mock_live_stream):

        mock_stdin = MagicMock()
        mock_stdin.write = MagicMock()
        mock_stdin.drain = AsyncMock()
        mock_stdin.close = MagicMock()
        mock_stdin.wait_closed = AsyncMock()
        mock_process = _make_mock_process()
        mock_process.stdin = mock_stdin
        mock_subprocess_exec.return_value = mock_process

        await run_command(["cmd"], Path("/test"), input_text="long task")

        call_kwargs = mock_subprocess_exec.call_args.kwargs
        assert call_kwargs["stdin"] == asyncio.subprocess.PIPE
        mock_stdin.write.assert_called_once_with(data=b"long task")
        mock_stdin.close.assert_called_once()
        mock_stdin.wait_closed.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_command_stdin_connection_reset_still_returns_exit_code(
        self, mock_subprocess_exec, mock_live_stream
    ):

        mock_stdin = MagicMock()
        mock_stdin.write = MagicMock(side_effect=ConnectionResetError)
        mock_stdin.drain = AsyncMock()
        mock_stdin.close = MagicMock()
        mock_stdin.wait_closed = AsyncMock()
        mock_process = _make_mock_process(exit_code=0)
        mock_process.stdin = mock_stdin
        mock_subprocess_exec.return_value = mock_process

        exit_code, _, _ = await run_command(["cmd"], Path("/test"), input_text="task")

        assert exit_code == 0
        mock_stdin.close.assert_called_once()
        mock_stdin.wait_closed.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_command_environment_does_not_override_parent_env(self, mock_subprocess_exec, mock_live_stream):

        mock_process = _make_mock_process()
        mock_subprocess_exec.return_value = mock_process

        await run_command(
            ["cmd"],
            Path("/test"),
            environment=SessionEnvironment(project_environment={"MY_VAR": "my_val"}, user_environment={}),
        )

        call_kwargs = mock_subprocess_exec.call_args.kwargs
        merged_env = call_kwargs["env"]
        assert merged_env["MY_VAR"] == "my_val"
        assert "PATH" in merged_env
        assert merged_env["PATH"] == os.environ["PATH"]

    @pytest.mark.asyncio
    async def test_run_command_starts_the_child_in_its_own_session(self, mock_subprocess_exec, mock_live_stream):
        mock_process = _make_mock_process()
        mock_subprocess_exec.return_value = mock_process

        await run_command(["cmd"], Path("/test"))

        assert mock_subprocess_exec.call_args.kwargs["start_new_session"] is True

    @pytest.mark.asyncio
    async def test_run_command_handles_timeout(self, mock_subprocess_exec):
        async def timeout_stream(*args, **kwargs):
            raise TimeoutError

        mock_process = _make_mock_process()
        mock_subprocess_exec.return_value = mock_process

        with patch("demetra.services.runtime.subprocess.live_stream", side_effect=timeout_stream):
            exit_code, _stdout, stderr = await run_command(["cmd"], Path("/test"), timeout=1)

        assert exit_code == -1
        assert "timed out" in stderr.lower()
        mock_process.terminate.assert_called_once()

    @pytest.mark.asyncio
    async def test_run_command_reaps_the_process_when_a_line_exceeds_the_budget(self, mock_subprocess_exec):
        async def oversized_stream(*args, **kwargs):
            raise StreamLineLimitError("Stream line exceeded the 1000 byte budget")

        mock_process = _make_mock_process()
        mock_subprocess_exec.return_value = mock_process

        with patch("demetra.services.runtime.subprocess.live_stream", side_effect=oversized_stream):
            exit_code, _stdout, stderr = await run_command(["cmd"], Path("/test"))

        assert exit_code == -1
        assert "budget" in stderr
        mock_process.terminate.assert_called_once()
        mock_process.wait.assert_awaited()

    @pytest.mark.asyncio
    async def test_run_command_bounds_stream_drain_and_closes_pipes_on_line_limit(self, mock_subprocess_exec):
        mock_process = _make_mock_process()
        mock_stdin = MagicMock(spec=asyncio.StreamWriter)
        mock_stdin.drain = AsyncMock()
        mock_stdin.wait_closed = AsyncMock()
        mock_process.stdin = mock_stdin
        pipe_transports = {fd: MagicMock(spec=asyncio.BaseTransport) for fd in (0, 1, 2)}
        mock_transport = MagicMock(spec=asyncio.SubprocessTransport)
        mock_transport.get_pipe_transport.side_effect = lambda *, fd: pipe_transports[fd]
        mock_process._transport = mock_transport
        mock_subprocess_exec.return_value = mock_process

        async def mixed_streams(stream, result: list[str] | None = None, disable_stdio: bool = False):
            assert result is not None
            if stream is mock_process.stdout:
                result.append("partial stdout")
                raise StreamLineLimitError("Stream line exceeded the 1000 byte budget")
            result.append("partial stderr")
            await asyncio.Event().wait()

        with (
            patch("demetra.services.runtime.subprocess.live_stream", side_effect=mixed_streams),
            patch("demetra.services.runtime.subprocess.TERMINATION_CONFIRM_TIMEOUT", 0.02),
        ):
            exit_code, stdout, stderr = await run_command(
                command=["cmd"], target_path=Path("/test"), input_text="payload"
            )

        assert exit_code == -1
        assert stdout == "partial stdout"
        assert "partial stderr" in stderr
        assert "budget" in stderr
        mock_stdin.close.assert_called()
        mock_transport.close.assert_called_once()
        for pipe_transport in pipe_transports.values():
            pipe_transport.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_run_command_raises_on_missing_stdout(self, mock_subprocess_exec):
        mock_process = _make_mock_process()
        mock_process.stdout = None
        mock_process.stderr = None
        mock_subprocess_exec.return_value = mock_process

        with pytest.raises(AttributeError, match="stdout/stderr is None"):
            await run_command(["cmd"], Path("/test"))
        mock_process.terminate.assert_called_once()


class TestCapturedOutput:
    """The captured streams reproduce the child's output verbatim.

    The reader yields newline-terminated lines, so the captured stdout must
    not gain a blank line between them: a caller that parses the output line
    by line would count the blank lines as entries.
    """

    @pytest.mark.asyncio
    async def test_the_captured_stdout_has_no_blank_lines_between_the_lines(self, tmp_path):
        exit_code, stdout, _ = await run_command(
            command=["sh", "-c", "printf 'one\\ntwo\\nthree\\n'"],
            target_path=tmp_path,
            disable_stdio=True,
        )

        assert exit_code == 0
        assert stdout == "one\ntwo\nthree\n"
        assert stdout.splitlines() == ["one", "two", "three"]

    @pytest.mark.asyncio
    async def test_the_captured_stderr_has_no_blank_lines_between_the_lines(self, tmp_path):
        exit_code, _, stderr = await run_command(
            command=["sh", "-c", "printf 'one\\ntwo\\n' >&2"],
            target_path=tmp_path,
            disable_stdio=True,
        )

        assert exit_code == 0
        assert stderr.splitlines() == ["one", "two"]


class TestSubprocessToFile:
    """Regression tests for `run_command_to_file`.

    The `opencode export` subcommand truncates output to the OS pipe buffer (64KB)
    when stdout is a PIPE. This helper redirects stdout to a temp file and reads
    it back, so the full payload survives. Tests must prove stdout is NOT a PIPE.
    """

    @pytest.fixture
    def mock_live_stream(self):
        with patch("demetra.services.runtime.subprocess.live_stream", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.fixture
    def mock_subprocess_exec(self):
        with patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock:
            yield mock

    @pytest.mark.asyncio
    async def test_stdout_is_not_a_pipe(self, mock_subprocess_exec, mock_live_stream, tmp_path):
        mock_process = _make_mock_process()
        mock_process.stderr = MagicMock()
        mock_subprocess_exec.return_value = mock_process

        await run_command_to_file(["cmd"], tmp_path)

        call_kwargs = mock_subprocess_exec.call_args.kwargs
        assert call_kwargs["stdout"] is not asyncio.subprocess.PIPE
        assert hasattr(call_kwargs["stdout"], "write")

    @pytest.mark.asyncio
    async def test_forwards_environment_and_cwd(self, mock_subprocess_exec, mock_live_stream, tmp_path):
        mock_process = _make_mock_process()
        mock_process.stderr = MagicMock()
        mock_subprocess_exec.return_value = mock_process

        await run_command_to_file(
            ["cmd"],
            tmp_path,
            environment=SessionEnvironment(project_environment={"CUSTOM_KEY": "custom_value"}, user_environment={}),
        )

        call_kwargs = mock_subprocess_exec.call_args.kwargs
        assert call_kwargs["cwd"] == tmp_path
        assert call_kwargs["env"]["CUSTOM_KEY"] == "custom_value"
        assert call_kwargs["env"]["PWD"] == str(tmp_path)

    @pytest.mark.asyncio
    async def test_starts_the_child_in_its_own_session(self, mock_subprocess_exec, mock_live_stream, tmp_path):
        mock_process = _make_mock_process()
        mock_process.stderr = MagicMock()
        mock_subprocess_exec.return_value = mock_process

        await run_command_to_file(["cmd"], tmp_path)

        assert mock_subprocess_exec.call_args.kwargs["start_new_session"] is True

    @pytest.mark.asyncio
    async def test_returns_timeout_exit_code(self, mock_subprocess_exec, mock_live_stream, tmp_path):
        async def timeout_stream(*args, **kwargs):
            raise TimeoutError

        mock_process = _make_mock_process()
        mock_process.stderr = MagicMock()
        mock_subprocess_exec.return_value = mock_process

        with patch("demetra.services.runtime.subprocess.live_stream", side_effect=timeout_stream):
            exit_code, _stdout, stderr = await run_command_to_file(["cmd"], tmp_path, timeout=1)

        assert exit_code == -1
        assert "timed out" in stderr.lower()
        mock_process.terminate.assert_called_once()

    @pytest.mark.asyncio
    async def test_raises_on_missing_stderr(self, mock_subprocess_exec, mock_live_stream, tmp_path):
        mock_process = _make_mock_process()
        mock_process.stderr = None
        mock_subprocess_exec.return_value = mock_process

        with pytest.raises(AttributeError, match="stderr is None"):
            await run_command_to_file(["cmd"], tmp_path)
        mock_process.terminate.assert_called_once()


class TestProcessTreeCleanup:
    """Covers the cleanup that has to reach processes started outside the agent's group."""

    def test_collect_descendant_processes_walks_the_whole_tree(self):
        table = [
            (100, 1, 100),
            (200, 100, 200),
            (300, 200, 300),
            (400, 200, 200),
            (500, 1, 500),
        ]

        with patch("demetra.services.runtime.subprocess.read_process_table", return_value=table):
            pids, pgids = collect_descendant_processes(root_pid=100)

        assert pids == {200, 300, 400}
        assert pgids == {200, 300}

    def test_collect_descendant_processes_ignores_a_non_process_id(self):
        with patch("demetra.services.runtime.subprocess.read_process_table") as read_table:
            pids, pgids = collect_descendant_processes(root_pid=MagicMock())

        assert pids == set()
        assert pgids == set()
        read_table.assert_not_called()

    def test_signal_process_groups_skips_a_group_without_a_captured_pid(self):
        table = [(300, 1, 300), (900, 1, 900)]

        with (
            patch("demetra.services.runtime.subprocess.read_process_table", return_value=table),
            patch("demetra.services.runtime.subprocess.os.killpg") as killpg,
        ):
            signal_process_groups(pids={300, 400}, pgids={300, 400}, sig=9)

        killpg.assert_called_once_with(300, 9)

    def test_live_process_groups_reports_only_populated_groups(self):
        table = [(300, 1, 300)]

        with patch("demetra.services.runtime.subprocess.read_process_table", return_value=table):
            groups = live_process_groups(pids={300, 400}, pgids={300, 400})

        assert groups == {300}

    @pytest.mark.asyncio
    async def test_terminate_process_tree_kills_a_detached_grandchild_group(self):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            DETACHED_CHILD_SCRIPT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        child_pid = int(await _read_first_line(process=process))
        assert _pid_alive(pid=child_pid)

        await terminate_process_tree(process=process, grace_period=0.1)

        assert await _wait_until_gone(pid=child_pid)
        assert process.returncode is not None

    @pytest.mark.asyncio
    async def test_terminate_process_tree_kills_a_process_that_ignores_sigterm(self):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            STUBBORN_SCRIPT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        await _read_first_line(process=process)

        await terminate_process_tree(process=process, grace_period=0.1)

        assert process.returncode is not None

    @pytest.mark.asyncio
    async def test_terminate_process_tree_stops_everything_before_a_cancellation_propagates(self):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            STUBBORN_DETACHED_CHILD_SCRIPT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        child_pid = int(await _read_first_line(process=process))

        cleanup = asyncio.ensure_future(terminate_process_tree(process=process))
        await asyncio.sleep(0.1)
        cleanup.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cleanup

        assert await _wait_until_gone(pid=child_pid)
        assert process.returncode is not None

    @pytest.mark.asyncio
    async def test_terminate_process_tree_kills_a_child_that_outlived_the_root(self):
        """A child that holds the pipes open keeps the root's group alive."""
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            EXITED_ROOT_SCRIPT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        child_pid = int(await _read_first_line(process=process))
        await process.wait()

        await terminate_process_tree(process=process, grace_period=0.1)

        assert await _wait_until_gone(pid=child_pid)

    @pytest.mark.asyncio
    async def test_terminate_process_tree_kills_a_child_started_during_the_grace_period(self):
        """A root that ignores SIGTERM can still start a child while it waits."""
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            SPAWNING_ROOT_SCRIPT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )

        assert await _read_first_line(process=process) == "ready"

        cleanup = asyncio.ensure_future(terminate_process_tree(process=process, grace_period=0.5))
        child_pid = int(await _read_first_line(process=process))
        await cleanup

        assert await _wait_until_gone(pid=child_pid)
        assert process.returncode is not None

    @pytest.mark.asyncio
    async def test_the_quiesce_stops_the_descendants_so_they_cannot_fork(self):
        """A stopped descendant cannot start a child of its own."""
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            STUBBORN_ROOT_WITH_CHILD_SCRIPT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        child_pid = int(await _read_first_line(process=process))

        pids, _pgids = _quiesce_process_tree(pids={child_pid}, pgids=set(), root_pid=process.pid)

        assert pids == {child_pid}
        assert await _wait_until_stopped(pid=child_pid)

        os.kill(child_pid, signal.SIGKILL)
        os.kill(process.pid, signal.SIGKILL)
        await process.wait()

    @pytest.mark.asyncio
    async def test_the_fresh_scan_is_skipped_when_the_root_exited(self):
        """A reaped root's pid can already belong to another process."""
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            EXITED_ROOT_SCRIPT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        child_pid = int(await _read_first_line(process=process))
        await process.wait()

        with patch(
            "demetra.services.runtime.subprocess.collect_descendant_processes",
            wraps=collect_descendant_processes,
        ) as mock_scan:
            await terminate_process_tree(process=process, grace_period=0.1)

        assert mock_scan.call_count == 1
        assert await _wait_until_gone(pid=child_pid)

    @pytest.mark.asyncio
    async def test_the_fresh_scan_runs_while_the_root_is_alive(self):
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            STUBBORN_SCRIPT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        await _read_first_line(process=process)

        with patch(
            "demetra.services.runtime.subprocess.collect_descendant_processes",
            wraps=collect_descendant_processes,
        ) as mock_scan:
            await terminate_process_tree(process=process, grace_period=0.1)

        assert mock_scan.call_count > 1
        assert process.returncode is not None

    def test_read_proc_process_table_decodes_invalid_utf8_in_command_name(self, tmp_path):
        proc_dir = tmp_path / "4242"
        proc_dir.mkdir()
        (proc_dir / "stat").write_bytes(b"4242 (bad\xff\xfe) S 100 4242 4242 0 -1\n")

        assert _read_proc_process_table(proc_root=tmp_path) == [(4242, 100, 4242)]

    @pytest.mark.asyncio
    async def test_quiesce_process_tree_does_not_stop_a_recycled_pid(self):
        bystander = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            STUBBORN_SCRIPT,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        await _read_first_line(process=bystander)
        try:
            handles = {bystander.pid: _ProcessHandle(pid=bystander.pid, identity="stale-identity", pidfd=None)}
            with patch(
                "demetra.services.runtime.subprocess.collect_descendant_processes",
                return_value=(set(), set()),
            ):
                pids, _pgids = _quiesce_process_tree(
                    pids={bystander.pid}, pgids=set(), root_pid=999999, handles=handles
                )

            assert bystander.pid not in pids
            assert not _process_state(pid=bystander.pid).startswith("T")
        finally:
            os.kill(bystander.pid, signal.SIGKILL)
            await bystander.wait()

    def test_stop_captured_process_uses_pidfd_without_signalling_recycled_pid(self):
        handle = _ProcessHandle(pid=1234, identity="100", pidfd=9)
        fake_send = MagicMock(side_effect=ProcessLookupError)

        with (
            patch.object(signal, "pidfd_send_signal", fake_send, create=True),
            patch("demetra.services.runtime.subprocess.os.kill") as mock_kill,
        ):
            stopped = _stop_captured_process(handle=handle)

        assert stopped is False
        fake_send.assert_called_once_with(9, signal.SIGSTOP)
        mock_kill.assert_not_called()


class TestSubreaperDescendantReaping:
    """Covers worker-side tracking and identity-checked reaping of orphaned descendants."""

    @pytest.fixture(autouse=True)
    async def isolate_tracking_state(self):
        original_subreaper_pid = subprocess_module._SUBREAPER_PID
        original_owner_pid = subprocess_module._TRACKED_OWNER_PID
        original_descendants = dict(subprocess_module._TRACKED_DESCENDANTS)
        original_pgids = set(subprocess_module._TRACKED_PGIDS)
        subprocess_module._TRACKED_DESCENDANTS.clear()
        subprocess_module._TRACKED_PGIDS.clear()
        yield
        task = subprocess_module._REAPER_TASK
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        subprocess_module._REAPER_TASK = None
        subprocess_module._REAPER_LOOP = None
        subprocess_module._REAPER_WAKE_EVENT = None
        subprocess_module._TRACKED_DESCENDANTS.clear()
        subprocess_module._TRACKED_DESCENDANTS.update(original_descendants)
        subprocess_module._TRACKED_PGIDS.clear()
        subprocess_module._TRACKED_PGIDS.update(original_pgids)
        subprocess_module._SUBREAPER_PID = original_subreaper_pid
        subprocess_module._TRACKED_OWNER_PID = original_owner_pid

    def test_enable_child_subreaper_accounts_for_platform_and_prctl_result(self, monkeypatch):
        monkeypatch.setattr(subprocess_module, "_SUBREAPER_PID", None)
        monkeypatch.setattr(subprocess_module.sys, "platform", "darwin")
        assert _enable_child_subreaper() is False

        monkeypatch.setattr(subprocess_module.sys, "platform", "linux")
        failing_libc = MagicMock()
        failing_libc.prctl.return_value = -1
        with patch("demetra.services.runtime.subprocess.ctypes.CDLL", return_value=failing_libc):
            assert _enable_child_subreaper() is False
            assert subprocess_module._SUBREAPER_PID is None

        succeeding_libc = MagicMock()
        succeeding_libc.prctl.return_value = 0
        with patch("demetra.services.runtime.subprocess.ctypes.CDLL", return_value=succeeding_libc):
            assert _enable_child_subreaper() is True
            assert subprocess_module._SUBREAPER_PID == os.getpid()
            assert _enable_child_subreaper() is True
            assert succeeding_libc.prctl.call_count == 1

            with patch("demetra.services.runtime.subprocess.os.getpid", return_value=os.getpid() + 1000):
                assert _enable_child_subreaper() is True
                assert succeeding_libc.prctl.call_count == 2

    def test_sweep_waits_only_for_matching_identities_and_never_uses_unrestricted_wait(self):
        subprocess_module._TRACKED_OWNER_PID = os.getpid()
        subprocess_module._TRACKED_DESCENDANTS.update(
            {
                4100: "orig-4100",
                4200: "orig-4200",
                4300: "orig-4300",
            }
        )
        current_identities = {
            4100: "reused-by-rq-horse",
            4300: "orig-4300",
        }

        def fake_identity(pid: int) -> str | None:
            return current_identities.get(pid)

        with (
            patch("demetra.services.runtime.subprocess.read_process_table", return_value=[]),
            patch("demetra.services.runtime.subprocess._read_process_identity", side_effect=fake_identity),
            patch("demetra.services.runtime.subprocess.os.waitpid", return_value=(4300, 0)) as mock_waitpid,
        ):
            still_pending = _sweep_tracked_descendants()

        assert still_pending is False
        mock_waitpid.assert_called_once_with(4300, os.WNOHANG)
        assert subprocess_module._TRACKED_DESCENDANTS == {}

    def test_sweep_retains_descendant_with_living_parent_until_reparented(self):
        subprocess_module._TRACKED_OWNER_PID = os.getpid()
        subprocess_module._TRACKED_DESCENDANTS[5100] = "id-5100"

        with (
            patch("demetra.services.runtime.subprocess.read_process_table", return_value=[]),
            patch("demetra.services.runtime.subprocess._read_process_identity", return_value="id-5100"),
            patch("demetra.services.runtime.subprocess.os.waitpid", side_effect=ChildProcessError) as first_wait,
        ):
            assert _sweep_tracked_descendants() is True
            first_wait.assert_called_once_with(5100, os.WNOHANG)

        assert subprocess_module._TRACKED_DESCENDANTS == {5100: "id-5100"}

        with (
            patch("demetra.services.runtime.subprocess.read_process_table", return_value=[]),
            patch("demetra.services.runtime.subprocess._read_process_identity", return_value="id-5100"),
            patch("demetra.services.runtime.subprocess.os.waitpid", return_value=(5100, 0)) as second_wait,
        ):
            assert _sweep_tracked_descendants() is False
            second_wait.assert_called_once_with(5100, os.WNOHANG)

        assert subprocess_module._TRACKED_DESCENDANTS == {}

    @pytest.mark.asyncio
    async def test_run_command_skips_descendant_tracking_when_subreaper_is_unavailable(self, tmp_path):
        with (
            patch("demetra.services.runtime.subprocess._enable_child_subreaper", return_value=False),
            patch("demetra.services.runtime.subprocess._start_call_descendant_tracker") as mock_start_tracker,
        ):
            exit_code, stdout, _stderr = await run_command(
                command=[sys.executable, "-c", "print('ok')"],
                target_path=tmp_path,
                disable_stdio=True,
            )

        assert exit_code == 0
        assert stdout.strip() == "ok"
        mock_start_tracker.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_command_tracks_and_reaps_descendant_after_successful_exit(self, tmp_path):
        reap_polls: list[int] = []
        ready_to_reap = False

        def controlled_waitpid_nohang(pid: int) -> int:
            reap_polls.append(pid)
            assert pid > 0
            if ready_to_reap:
                return pid
            return 0

        bystander = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import time; time.sleep(0.15)",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        spawn_detached_script = (
            "import subprocess, sys, time\n"
            "child = subprocess.Popen("
            "[sys.executable, '-c', 'import time; time.sleep(2.0)'], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, "
            "start_new_session=True"
            ")\n"
            "print(child.pid, flush=True)\n"
            "time.sleep(0.15)\n"
        )
        target_descendant_pid: int | None = None
        try:
            with (
                patch("demetra.services.runtime.subprocess._enable_child_subreaper", return_value=True),
                patch("demetra.services.runtime.subprocess._waitpid_nohang", side_effect=controlled_waitpid_nohang),
            ):
                exit_code, stdout, _stderr = await run_command(
                    command=[sys.executable, "-c", spawn_detached_script],
                    target_path=tmp_path,
                    disable_stdio=True,
                )
                assert exit_code == 0
                target_descendant_pid = int(stdout.strip())
                assert target_descendant_pid in subprocess_module._TRACKED_DESCENDANTS
                assert bystander.pid not in subprocess_module._TRACKED_DESCENDANTS

                ready_to_reap = True
                deadline = time.monotonic() + 1.0
                while target_descendant_pid in subprocess_module._TRACKED_DESCENDANTS and time.monotonic() < deadline:
                    await asyncio.sleep(0.02)

                assert target_descendant_pid not in subprocess_module._TRACKED_DESCENDANTS
                assert target_descendant_pid in reap_polls
                assert bystander.pid not in reap_polls
                assert await bystander.wait() == 0
        finally:
            if target_descendant_pid is not None and _pid_alive(pid=target_descendant_pid):
                try:
                    os.kill(target_descendant_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if sys.platform == "linux":
                    try:
                        os.waitpid(target_descendant_pid, 0)
                    except ChildProcessError:
                        pass
            if bystander.returncode is None:
                bystander.kill()
                await bystander.wait()

    @pytest.mark.skipif(sys.platform != "linux", reason="PR_SET_CHILD_SUBREAPER is Linux-only")
    @pytest.mark.asyncio
    async def test_linux_subreaper_reaps_real_orphaned_descendant_after_run_command(self, tmp_path):
        spawn_detached_script = (
            "import subprocess, sys, time\n"
            "child = subprocess.Popen("
            "[sys.executable, '-c', 'import time; time.sleep(0.25)'], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, "
            "start_new_session=True"
            ")\n"
            "print(child.pid, flush=True)\n"
            "time.sleep(0.1)\n"
        )
        exit_code, stdout, _stderr = await run_command(
            command=[sys.executable, "-c", spawn_detached_script],
            target_path=tmp_path,
            disable_stdio=True,
        )

        assert exit_code == 0
        descendant_pid = int(stdout.strip())
        assert await _wait_until_gone(pid=descendant_pid, timeout=2.0)
        assert descendant_pid not in subprocess_module._TRACKED_DESCENDANTS

    @pytest.mark.asyncio
    async def test_terminate_process_tree_preserves_reap_descendants_when_subreaper_enabled(self):
        mock_process = _make_mock_process()
        mock_process.pid = 999999
        mock_process.returncode = 0

        with (
            patch("demetra.services.runtime.subprocess._enable_child_subreaper", return_value=True),
            patch("demetra.services.runtime.subprocess.collect_descendant_processes", return_value=(set(), set())),
            patch("demetra.services.runtime.subprocess._reap_descendants", new_callable=AsyncMock) as mock_reap,
        ):
            await terminate_process_tree(process=mock_process, grace_period=0.01)

        mock_reap.assert_awaited_once()


class TestFilterOsEnv:
    def test_accepts_allowlisted_keys(self, monkeypatch):
        monkeypatch.setenv("PATH", "/usr/bin:/bin")
        monkeypatch.setenv("HOME", "/home/user")
        monkeypatch.setenv("GITHUB_TOKEN", "secret-token")

        filtered = filter_os_env()

        assert filtered["PATH"] == "/usr/bin:/bin"
        assert filtered["HOME"] == "/home/user"
        assert "GITHUB_TOKEN" not in filtered

    def test_rejects_non_listed_keys(self, monkeypatch):
        monkeypatch.setenv("SOME_RANDOM_VAR", "value")
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "akid")

        filtered = filter_os_env()

        assert "SOME_RANDOM_VAR" not in filtered
        assert "AWS_ACCESS_KEY_ID" not in filtered

    def test_project_optin_tokens_forwarded_only_for_that_project(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "token-a")
        monkeypatch.setenv("AWS_PROFILE", "prod")
        monkeypatch.setattr(
            "demetra.services.runtime.subprocess.OS_ENV_PROJECT_OPTINS",
            {"project-a": ["GITHUB_TOKEN"]},
        )

        project_a_env = filter_os_env(project_id="project-a")
        project_b_env = filter_os_env(project_id="project-b")
        no_project_env = filter_os_env()

        assert project_a_env.get("GITHUB_TOKEN") == "token-a"
        assert "GITHUB_TOKEN" not in project_b_env
        assert "GITHUB_TOKEN" not in no_project_env
        assert "AWS_PROFILE" not in project_a_env


class TestBuildSubprocessEnv:
    def test_merge_order_os_user_project(self, monkeypatch):
        monkeypatch.setenv("SHARED", "os-value")
        monkeypatch.setenv("PROJECT_ONLY", "os-project-value")

        merged = build_subprocess_env(
            environment=SessionEnvironment(
                user_environment={"SHARED": "user-value", "USER_ONLY": "user-only"},
                project_environment={"PROJECT_ONLY": "project-value"},
            ),
            target_path=Path("/work"),
        )

        assert merged["SHARED"] == "user-value"
        assert merged["USER_ONLY"] == "user-only"
        assert merged["PROJECT_ONLY"] == "project-value"
        assert merged["PWD"] == "/work"

    def test_derived_tracing_vars_are_forwarded_without_extra_arguments(self, monkeypatch):
        monkeypatch.setattr(
            "demetra.settings.LANGSMITH",
            {
                "tracing": True,
                "endpoint": "https://langsmith.example",
                "api_key": "key-1",
                "project": "settings-project",
            },
        )
        environment = SessionEnvironment(
            user_environment={},
            project_environment={"LANGSMITH_TRACING": "false"},
        )

        merged = build_subprocess_env(environment=environment)

        # Both tracing consumers are set from settings; the project layer values
        # are ignored so every subprocess uses the one platform configuration.
        # The shared platform key is not part of the defaults, so a subprocess
        # running project code never sees it.
        assert merged["LANGSMITH_TRACING"] == "true"
        assert merged["TRACE_TO_LANGSMITH"] == "true"
        assert merged["LANGSMITH_ENDPOINT"] == "https://langsmith.example"
        assert merged["LANGSMITH_PROJECT"] == "settings-project"
        assert "LANGSMITH_API_KEY" not in merged

    def test_forward_tracing_adds_the_platform_api_key(self, monkeypatch):
        monkeypatch.setattr(
            "demetra.settings.LANGSMITH",
            {
                "tracing": True,
                "endpoint": "https://langsmith.example",
                "api_key": "key-1",
                "project": "settings-project",
            },
        )
        environment = SessionEnvironment(
            user_environment={},
            project_environment={"LANGSMITH_API_KEY": "project-key"},
        )

        merged = build_subprocess_env(environment=environment, forward_tracing=True)

        assert merged["LANGSMITH_TRACING"] == "true"
        assert merged["LANGSMITH_API_KEY"] == "key-1"

    def test_forward_tracing_omits_the_api_key_when_tracing_is_off(self, monkeypatch):
        monkeypatch.setattr(
            "demetra.settings.LANGSMITH",
            {
                "tracing": False,
                "endpoint": "https://langsmith.example",
                "api_key": "key-1",
                "project": "settings-project",
            },
        )
        environment = SessionEnvironment(user_environment={}, project_environment={})

        merged = build_subprocess_env(environment=environment, forward_tracing=True)

        assert "LANGSMITH_API_KEY" not in merged

    def test_project_optins_apply_in_builder(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "token-a")
        monkeypatch.setattr(
            "demetra.services.runtime.subprocess.OS_ENV_PROJECT_OPTINS",
            {"project-a": ["GITHUB_TOKEN"]},
        )

        merged = build_subprocess_env(project_id="project-a")

        assert merged.get("GITHUB_TOKEN") == "token-a"

    def test_retains_docker_host_alongside_session_environment(self, monkeypatch):
        monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin")
        monkeypatch.setenv("HOME", "/home/demetra")
        monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")

        merged = build_subprocess_env(
            environment=SessionEnvironment(
                project_environment={},
                user_environment={
                    "DEMETRA_IMAGE": "mantiby/demetra:abc",
                    "DEPLOY_HOST_CHECKOUT": "/srv/checkout",
                    "WORKER_STOP_GRACE_PERIOD": "14460s",
                },
            )
        )

        assert merged["PATH"] == "/usr/local/bin:/usr/bin"
        assert merged["HOME"] == "/home/demetra"
        assert merged["DOCKER_HOST"] == "unix:///var/run/docker.sock"
        assert merged["DEMETRA_IMAGE"] == "mantiby/demetra:abc"
        assert merged["DEPLOY_HOST_CHECKOUT"] == "/srv/checkout"
        assert merged["WORKER_STOP_GRACE_PERIOD"] == "14460s"
