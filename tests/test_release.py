"""Release gates that must work without AWS, a model key or a GitHub write."""
import json
import subprocess
from unittest.mock import MagicMock

import github
import pytest

import driftguard as dg
import lambda_function as api
from demo_scenarios import DEMO_SCENARIOS


@pytest.mark.parametrize("key", ["s3", "security-group", "rds"])
def test_every_mock_graph_matches_its_requested_fixture(monkeypatch, key):
    monkeypatch.setenv("DRIFTGUARD_MOCK_LLM", "true")
    monkeypatch.setattr(dg, "run_terraform_command", lambda *a, **kw:
                        dg.TerraformCommandResult(command="test", returncode=0, stdout="OK"))
    fixture = DEMO_SCENARIOS[key]
    state = dg.run_driftguard(fixture["issue_description"], fixture["aws_event"])
    assert state["proposed_hcl"] == fixture["terraform_hcl"].strip()
    assert state["impact_summary"] == fixture["impact_summary"]
    assert state["pr_preview_body"] and state["dry_run"]


def test_failed_retry_does_not_revalidate_old_hcl(monkeypatch):
    attempts = []

    def model(schema, messages):
        if schema is dg.TerraformRemediation:
            attempts.append(messages)
            if len(attempts) > 1:
                raise RuntimeError("Model unavailable")
        return dg.mock_structured_response(schema, messages)

    command = MagicMock(return_value=dg.TerraformCommandResult(
        command="terraform init", returncode=1, stderr="token=private-value"))
    monkeypatch.setattr(dg, "invoke_structured_llm", model)
    monkeypatch.setattr(dg, "run_terraform_command", command)
    state = dg.run_driftguard("S3 public bucket")
    assert len(attempts) == 2 and "private-value" not in str(attempts[1])
    assert command.call_count == 1
    assert state["terminal_error"] and not state.get("pr_preview_body")


@pytest.mark.parametrize("block", ['backend "s3" {}', 'cloud {}', 'module "demo" {}', 'provisioner "local-exec" {}'])
def test_unsupported_hcl_never_reaches_init(monkeypatch, block):
    monkeypatch.setattr(dg, "run_terraform_command", lambda *a, **kw: pytest.fail("unexpected subprocess"))
    state = dg.validate_node({"proposed_hcl": block})
    assert not state["is_valid"] and "standalone" in state["validation_errors"]


def test_command_timeout_and_environment_boundary(monkeypatch):
    for key in ["AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN", "OPENAI_API_KEY", "TF_CLI_ARGS"]:
        monkeypatch.setenv(key, "must-not-pass")

    def timeout(command, **options):
        assert "must-not-pass" not in options["env"].values()
        assert options["env"]["HOME"] == options["cwd"]
        assert "-backend=false" in command and "-get=false" in command
        raise subprocess.TimeoutExpired(command, 10, output=b"partial\xff")

    monkeypatch.setattr(subprocess, "run", timeout)
    state = dg.validate_node({"proposed_hcl": "terraform {}"})
    assert state["validation_terminal_error"] and "timed out" in state["validation_errors"]
    assert "partial" in state["validation_output"]
    assert "validation passed" not in dg.format_run_summary({"should_remediate": False})


def test_cli_defaults_to_preview():
    parser = dg.build_arg_parser()
    assert parser.parse_args(["--issue", "S3"]).dry_run
    assert not parser.parse_args(["--issue", "S3", "--create-pr"]).dry_run


def test_unrecognized_prepared_fixture_is_rejected_without_install(monkeypatch):
    monkeypatch.setenv("DRIFTGUARD_PREPARED_DEMO", "1")
    monkeypatch.setattr(dg, "run_terraform_command", lambda *a, **kw: pytest.fail("unexpected subprocess"))
    state = dg.validate_node({"proposed_hcl": "terraform {}"})
    assert state["validation_terminal_error"] and not state["is_valid"]


def test_provider_cache_publishes_only_complete_extractions(tmp_path, monkeypatch):
    import gzip
    from pathlib import Path

    root = tmp_path / "image"
    root.mkdir()
    archive = root / "terraform-provider-aws_v6.75.0_x5.gz"
    archive.write_bytes(gzip.compress(b"complete")[:-5])
    monkeypatch.setattr(dg, "Path", lambda p: root if p == "/opt/initialized/.terraform" else Path(p))
    monkeypatch.setattr(dg.tempfile, "gettempdir", lambda: str(tmp_path))
    with pytest.raises(EOFError):
        dg.prepared_provider_dir()
    binary = tmp_path / "driftguard-provider" / archive.stem
    assert not binary.exists()
    archive.write_bytes(gzip.compress(b"complete"))
    assert dg.prepared_provider_dir() == binary.parent
    assert binary.read_bytes() == b"complete" and binary.stat().st_mode & 0o100
    archive.write_bytes(b"not read on a warm invocation")
    assert dg.prepared_provider_dir() == binary.parent


@pytest.mark.parametrize("exists", [True, False])
def test_live_path_only_creates_new_files_in_draft_pr(monkeypatch, exists):
    monkeypatch.setenv("DRIFTGUARD_DISABLE_PR_CREATION", "false")
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/example")
    monkeypatch.setenv("GITHUB_TOKEN", "fake")
    monkeypatch.setenv("GITHUB_TERRAFORM_FILE_PATH", "proposal/main.tf")
    client = MagicMock()
    monkeypatch.setattr(github, "Github", client)
    repo = client.return_value.get_repo.return_value
    repo.get_git_ref.return_value.object.sha = "base"
    if not exists:
        repo.get_contents.side_effect = github.GithubException(404, {}, {})
    result = dg.pull_request_node({"dry_run": False, "is_valid": True, "is_policy_compliant": True,
                                   "proposed_hcl": "terraform {}", "issue_description": "private-finding"})
    repo.get_contents.assert_called_once_with("proposal/main.tf", ref="base")
    repo.update_file.assert_not_called()
    if exists:
        assert "already exists" in result["pr_error"]
        repo.create_git_ref.assert_not_called()
        repo.create_pull.assert_not_called()
    else:
        assert not result.get("pr_error")
        assert "private-finding" not in result["pr_branch"]
        assert repo.create_file.call_args.kwargs["content"] == "terraform {}"
        assert repo.create_pull.call_args.kwargs["draft"] is True


@pytest.mark.parametrize("body", [{}, {"scenario": "s3", "create_pr": "false"},
                                  {"scenario": "s3", "hcl": "terraform {}"}])
def test_api_rejects_ambiguous_requests(monkeypatch, body):
    monkeypatch.setattr(api, "run_driftguard", lambda **kw: pytest.fail("unexpected run"))
    assert api.handler({"body": json.dumps(body)}, None)["statusCode"] == 400


def test_admin_secret_does_not_survive_warm_invocations(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("DEMO_ADMIN_KEY", "test-key")
    monkeypatch.setenv("GITHUB_TOKEN_PARAMETER_NAME", "test-parameter")
    monkeypatch.setattr(api, "_get_ssm_parameter", lambda _: "test-token")
    monkeypatch.setattr(api, "run_driftguard", MagicMock(side_effect=RuntimeError("private detail")))
    event = {"headers": {"x-driftguard-demo-key": "test-key"},
             "body": json.dumps({"scenario": "s3", "create_pr": True})}
    result = api.handler(event, None)
    assert result["statusCode"] == 500
    assert "private detail" not in result["body"]
    assert "GITHUB_TOKEN" not in api.os.environ


@pytest.mark.parametrize("busy", ["workers", "daily", ""])
def test_hosted_validation_limits(monkeypatch, busy):
    import boto3

    class Conflict(Exception):
        pass

    table = MagicMock()
    table.meta.client.exceptions.ConditionalCheckFailedException = Conflict
    monkeypatch.setattr(boto3, "resource", lambda *a, **kw: MagicMock(Table=lambda _: table))
    monkeypatch.setenv("RUNS_TABLE_NAME", "isolated-test")
    monkeypatch.setenv("DEMO_DAILY_LIMIT", "100")
    if busy == "workers":
        table.put_item.side_effect = Conflict
    if busy == "daily":
        table.update_item.side_effect = [Conflict, None]
    run = MagicMock(return_value={})
    monkeypatch.setattr(api, "run_driftguard", run)
    response = api.handler({"body": json.dumps({"scenario": "s3"})}, None)
    assert response["statusCode"] == (429 if busy else 200)
    assert run.call_count == (0 if busy else 1)
    if busy == "workers":
        assert table.put_item.call_count == 2
    else:
        assert table.update_item.call_args.kwargs["ConditionExpression"] == "holder = :owner"
