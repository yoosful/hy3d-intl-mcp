import importlib
import importlib.util
import json
from unittest.mock import Mock

import pytest


def module(name):
    assert importlib.util.find_spec("hy3d_intl." + name) is not None, f"{name} is not implemented"
    return importlib.import_module("hy3d_intl." + name)


def test_cli_requires_model():
    cli = module("cli")
    with pytest.raises(SystemExit) as exc:
        cli.main(["generate", "--prompt", "chair"])
    assert exc.value.code == 2


def test_cli_default_is_credential_free_preview(monkeypatch, capsys):
    cli = module("cli")
    monkeypatch.delenv("TENCENTCLOUD_SECRET_ID", raising=False)
    monkeypatch.delenv("TENCENTCLOUD_SECRET_KEY", raising=False)
    assert cli.main(["generate", "--model", "3.1", "--prompt", "chair"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["live_api_called"] is False
    assert result["request"]["Model"] == "3.1"


def test_cli_execute_records_provider_receipt_without_prompt(tmp_path, monkeypatch, capsys):
    cli = module("cli")
    path = tmp_path / "receipt.json"
    fake = Mock()
    fake.submit.return_value = {
        "provider_response": {"JobId": "j1", "RequestId": "r1"},
        "request_evidence": {"requested_model": "3.1"},
    }
    monkeypatch.setattr(cli, "GlobalClient", lambda config: fake)
    assert (
        cli.main(
            [
                "generate",
                "--model",
                "3.1",
                "--prompt",
                "private chair prompt",
                "--execute",
                "--receipt",
                str(path),
            ]
        )
        == 0
    )
    assert fake.submit.call_count == 1
    assert fake.submit.call_args.args[0]["Model"] == "3.1"
    assert "private chair prompt" not in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(capsys.readouterr().out)["provider_response"]["JobId"] == "j1"


def test_cli_refuses_existing_receipt_before_submission(tmp_path, monkeypatch, capsys):
    cli = module("cli")
    path = tmp_path / "receipt.json"
    path.write_text("original")
    client = Mock()
    monkeypatch.setattr(cli, "GlobalClient", client)
    assert (
        cli.main(
            ["generate", "--model", "3.1", "--prompt", "chair", "--execute", "--receipt", str(path)]
        )
        == 1
    )
    assert client.call_count == 0
    assert path.read_text() == "original"
    assert "exists" in capsys.readouterr().err


def test_cli_execute_requires_receipt(capsys):
    cli = module("cli")
    assert cli.main(["generate", "--model", "3.1", "--prompt", "chair", "--execute"]) == 1
    assert "receipt" in capsys.readouterr().err


def test_cli_api_failure_is_nonzero_and_recorded(tmp_path, monkeypatch, capsys):
    cli = module("cli")
    core = importlib.import_module("hy3d_intl.core")
    fake = Mock()
    fake.submit.side_effect = core.APIError("TimeoutError", "timed out")
    monkeypatch.setattr(cli, "GlobalClient", lambda config: fake)
    path = tmp_path / "failed-receipt.json"
    assert (
        cli.main(
            ["generate", "--model", "3.1", "--prompt", "chair", "--execute", "--receipt", str(path)]
        )
        == 1
    )
    record = json.loads(path.read_text())
    assert record["error"]["code"] == "TimeoutError"
    assert record["request_evidence"]["requested_model"] == "3.1"
    assert "request" not in record
    assert "do not resubmit" in capsys.readouterr().err.lower()


def test_cli_failed_job_returns_nonzero(monkeypatch, capsys):
    cli = module("cli")
    fake = Mock()
    fake.query.return_value = {"provider_response": {"Status": "FAIL", "ErrorCode": "bad"}}
    monkeypatch.setattr(cli, "GlobalClient", lambda config: fake)
    assert cli.main(["query", "job-1"]) == 1
    assert json.loads(capsys.readouterr().out)["provider_response"]["Status"] == "FAIL"


def test_mcp_preview_has_explicit_model_and_no_live_call():
    server = module("server")
    result = server.hy3d_preview_generation(model="3.1", prompt="chair")
    assert result["request"]["Model"] == "3.1"
    assert result["live_api_called"] is False


def test_mcp_submit_errors_propagate(monkeypatch):
    server = module("server")
    core = importlib.import_module("hy3d_intl.core")
    fake = Mock()
    fake.submit.side_effect = core.APIError("AuthFailure", "denied")
    monkeypatch.setattr(server, "GlobalClient", lambda: fake)
    with pytest.raises(core.APIError, match="AuthFailure"):
        from functools import partial

        import anyio

        anyio.run(partial(server.hy3d_submit_generation, model="3.1", prompt="chair"))
    assert fake.submit.call_count == 1


def test_mcp_schema_model_required_and_english():
    import anyio

    server = module("server")
    tools = anyio.run(server.mcp.list_tools)
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == {
        "hy3d_list_capabilities",
        "hy3d_list_models",
        "hy3d_check_config",
        "hy3d_preview_generation",
        "hy3d_submit_generation",
        "hy3d_query_job",
        "hy3d_wait_job",
    }
    for name in ["hy3d_preview_generation", "hy3d_submit_generation"]:
        schema = by_name[name].inputSchema
        assert "model" in schema["required"]
        assert schema["properties"]["model"]["enum"] == ["3.0", "3.1"]
    assert by_name["hy3d_submit_generation"].annotations.idempotentHint is False
    assert by_name["hy3d_query_job"].annotations.readOnlyHint is True
    assert not any(
        "\u4e00" <= ch <= "\u9fff"
        for ch in json.dumps([t.model_dump() for t in tools], ensure_ascii=False)
    )


@pytest.mark.parametrize("failure", ["write", "flush", "fsync", "replace", "interrupt"])
def test_accepted_job_survives_receipt_persistence_failure(failure, tmp_path, monkeypatch, capsys):
    cli = module("cli")
    fake = Mock()
    fake.submit.return_value = {
        "provider_response": {"JobId": "accepted-job", "RequestId": "accepted-request"},
        "request_evidence": {"requested_model": "3.1"},
    }
    monkeypatch.setattr(cli, "GlobalClient", lambda config: fake)
    if failure in {"write", "flush", "interrupt"}:
        original = cli._write_receipt
        count = 0

        def fail_second_write(stream, result):
            nonlocal count
            count += 1
            if count == 2:
                if failure == "flush":

                    class FlushFailure:
                        def write(self, text):
                            return stream.write(text)

                        def flush(self):
                            raise OSError("flush unavailable")

                    return original(FlushFailure(), result)
                raise KeyboardInterrupt() if failure == "interrupt" else OSError("disk unavailable")
            return original(stream, result)

        monkeypatch.setattr(cli, "_write_receipt", fail_second_write)
    elif failure == "fsync":
        original = cli.os.fsync
        count = 0

        def fail_second_sync(fd):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError("sync unavailable")
            return original(fd)

        monkeypatch.setattr(cli.os, "fsync", fail_second_sync)
    else:
        monkeypatch.setattr(cli.os, "replace", Mock(side_effect=OSError("replace unavailable")))
    path = tmp_path / "receipt.json"
    assert (
        cli.main(
            ["generate", "--model", "3.1", "--prompt", "chair", "--execute", "--receipt", str(path)]
        )
        == 1
    )
    output = capsys.readouterr()
    assert "accepted-job" in output.out
    assert "accepted-request" in output.out
    assert "do not resubmit" in output.err.lower()
    assert json.loads(path.read_text())["attempt_state"] == "prepared_not_confirmed_submitted"
    assert fake.submit.call_count == 1


def test_failure_receipt_does_not_store_input_echo(tmp_path, monkeypatch, capsys):
    cli = module("cli")
    core = importlib.import_module("hy3d_intl.core")
    fake = Mock()
    fake.submit.side_effect = core.APIError(
        "ClientNetworkError", "failure for private-prompt-marker"
    )
    monkeypatch.setattr(cli, "GlobalClient", lambda config: fake)
    path = tmp_path / "failure.json"
    assert (
        cli.main(
            [
                "generate",
                "--model",
                "3.1",
                "--prompt",
                "private-prompt-marker",
                "--execute",
                "--receipt",
                str(path),
            ]
        )
        == 1
    )
    assert "private-prompt-marker" not in path.read_text()


def test_mcp_live_tools_are_async():
    import inspect

    server = module("server")
    for name in ["hy3d_submit_generation", "hy3d_query_job", "hy3d_wait_job"]:
        assert inspect.iscoroutinefunction(getattr(server, name))


def test_mcp_wait_does_not_block_other_tasks(monkeypatch):
    import time

    import anyio

    server = module("server")
    ticks = []
    observations = []

    class SlowClient:
        def query(self, job_id):
            time.sleep(0.06)
            observations.append(len(ticks))
            return {"provider_response": {"Status": "DONE"}}

        def wait(self, *args, **kwargs):
            return self.query("j1")

    monkeypatch.setattr(server, "GlobalClient", SlowClient)

    async def run():
        async def ticker():
            for _ in range(4):
                await anyio.sleep(0.005)
                ticks.append(1)

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(ticker)
            await server.mcp.call_tool("hy3d_wait_job", {"job_id": "j1"})

    anyio.run(run)
    assert observations[0] > 0, "SDK calls must not block the MCP event loop"


def test_mcp_wait_cancellation_stops_further_queries(monkeypatch):
    import anyio

    server = module("server")
    fake = Mock()
    fake.query.return_value = {"provider_response": {"Status": "RUN"}}
    monkeypatch.setattr(server, "GlobalClient", lambda: fake)

    async def run():
        with anyio.move_on_after(0.04) as scope:
            await server.hy3d_wait_job("j1", max_queries=3, interval_seconds=1)
        assert scope.cancel_called is True

    anyio.run(run)
    assert fake.query.call_count == 1
    assert fake.submit.call_count == 0
