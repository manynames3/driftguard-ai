"""Exercise the plan boundary without a model, credentials or a provider download."""
from copy import deepcopy
import json
from unittest.mock import MagicMock

import github
import pytest

import driftguard as dg
from demo_scenarios import DEMO_SCENARIOS
from remediation import decide, prepare


@pytest.fixture
def case():
    fixture = deepcopy(DEMO_SCENARIOS["correction"])
    return dict(plan=fixture["plan"], address=fixture["address"],
                baseline=fixture["aws_event"]["detail"]["expected"],
                path="main.tf", source=fixture["source"])


@pytest.mark.parametrize("key,expected", [("reconcile", "reconcile"), ("replacement", "block")])
def test_no_proposal_skips_all_side_effects(key, expected, monkeypatch):
    for name in ("invoke_structured_llm", "run_terraform_command", "pull_request_node"):
        monkeypatch.setattr(dg, name, lambda *a, **kw: pytest.fail("unexpected side effect"))
    f = DEMO_SCENARIOS[key]
    decision = prepare(f["plan"], f["address"], f["aws_event"]["detail"]["expected"])
    state = dg.run_driftguard("", decision=decision, dry_run=False)
    assert state["strategy"] == expected and not state.get("proposed_hcl")


def test_ambiguous_and_sensitive_actions(case):
    plan, addr, baseline = case["plan"], case["address"], case["baseline"]
    change = plan["resource_changes"][0]["change"]
    assert decide(plan, addr, baseline, emergency=True) == "approval"
    assert decide(plan, "other", baseline) == "investigate"
    change["actions"] = ["create"]
    assert decide(plan, addr, baseline) == "import_review"
    change["actions"] = ["no-op"]
    change["after"] = baseline
    assert decide(plan, addr, baseline) == "investigate"
    change["before"] = baseline
    assert decide(plan, addr, baseline) == "no_change"
    change["after_unknown"] = {"block_public_acls": True}
    assert decide(plan, addr, baseline) == "investigate"
    plan["resource_changes"].append({"address": "other", "change": {"actions": ["forget"]}})
    assert decide(plan, addr, baseline, True) == "block"


@pytest.mark.parametrize("edit", ["var.flag", "true", "false\n  count = 2", "false\n  lifecycle {}"])
def test_rejects_dynamic_or_stale_literals(case, edit):
    case["source"] = case["source"].replace("= false", "= " + edit, 1)
    assert prepare(**case)["strategy"] == "investigate"


def test_only_guarded_fields_change(case):
    source = 'resource "aws_db_instance" "orders" {\n  identifier = "private"\n  publicly_accessible = true\n}\n'
    case.update(source=source, address="aws_db_instance.orders", baseline={"publicly_accessible": False})
    item = case["plan"]["resource_changes"][0]
    item["address"] = case["address"]
    item["change"]["before"] = item["change"]["after"] = {"publicly_accessible": True}
    result = prepare(**case)
    assert result["target_hcl"] == source.replace("= true", "= false")
    assert "private" not in result["patch"]
    case["source"] *= 2
    assert prepare(**case)["strategy"] == "investigate"


@pytest.mark.parametrize("stale", [True, False])
def test_patch_only_updates_matching_base(case, stale, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/example")
    monkeypatch.setenv("GITHUB_TOKEN", "fake")
    monkeypatch.setenv("DRIFTGUARD_DISABLE_PR_CREATION", "false")
    client = MagicMock()
    monkeypatch.setattr(github, "Github", client)
    repo = client.return_value.get_repo.return_value
    repo.get_git_ref.return_value.object.sha = "base"
    repo.get_contents.return_value = MagicMock(type="file", sha="blob",
        decoded_content=b"changed" if stale else case["source"].encode())
    decision = prepare(**case)
    state = dg.pull_request_node(dict(decision, proposed_hcl=decision["target_hcl"],
                                      dry_run=False, is_valid=True, is_policy_compliant=True))
    repo.get_contents.assert_called_once_with("main.tf", ref="base")
    repo.create_file.assert_not_called()
    if stale:
        assert state["pr_error"]
        repo.create_git_ref.assert_not_called()
        repo.update_file.assert_not_called()
    else:
        assert repo.update_file.call_args.kwargs["content"] == decision["target_hcl"]
        assert repo.update_file.call_args.kwargs["sha"] == "blob"
        assert repo.create_pull.call_args.kwargs["draft"]


def test_cli_and_bounded_retry(case, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "plan.json").write_text(json.dumps(case["plan"]))
    (tmp_path / "main.tf").write_text(case["source"])
    monkeypatch.setattr(dg.shutil, "which", lambda _: "terraform")
    ok = dg.TerraformCommandResult(command="test", returncode=0, stdout="OK")
    command = MagicMock(return_value=ok)
    monkeypatch.setattr(dg, "run_terraform_command", command)
    assert dg.main(["--plan-json", "plan.json", "--address", case["address"], "--source", "main.tf",
                    "--baseline", json.dumps(case["baseline"]), "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["patch"] and "target_hcl" not in output and "proposed_hcl" not in output
    assert (tmp_path / "main.tf").read_text() == case["source"]
    decision = dict(prepare(**case), first_draft=DEMO_SCENARIOS["correction"]["first_draft"])
    for error in ("provider failure", "missing_control"):
        command.side_effect = [ok, dg.TerraformCommandResult(command="test", returncode=1, stderr=error), ok, ok]
        state = dg.run_driftguard("", decision=decision, max_correction_attempts=2)
        assert bool(state.get("pr_preview_body")) == (error == "missing_control")
        if error == "missing_control":
            assert state["failed_checks"] == [error]
