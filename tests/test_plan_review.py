import json

import pytest

from plan_review import review


def plan(actions, unknown=None):
    address = 'module.web.aws_security_group.admin["primary"]'
    safe, changed = {"rule": "private-value"}, {"rule": "changed-value"}
    return {
        "format_version": "1.2",
        "resource_drift": [{"address": address, "change": {
            "actions": ["update"], "before": safe, "after": changed}}],
        "resource_changes": [{"address": address, "change": {
            "actions": actions, "before": changed, "after": safe, "after_unknown": unknown}}],
    }


def test_exact_restore_does_not_emit_values():
    rows = review(plan(["update"]))
    assert rows[0]["review"].startswith("Plan restores")
    assert "private-value" not in json.dumps(rows)
    assert "changed-value" not in json.dumps(rows)


def test_same_resource_in_another_module_is_not_a_match():
    data = plan(["update"])
    data["resource_changes"][0]["address"] = "module.other.aws_security_group.admin"
    rows = review(data)
    assert len(rows) == 2 and all("restores" not in r["review"] for r in rows)


def test_destructive_and_uncertain_outputs_do_not_suggest_reconciliation():
    assert review(plan(["create", "delete"]))[0]["review"].startswith("STOP")
    assert "restores" not in review(plan(["update"], {"rule": True}))[0]["review"]
    assert "without a planned fix" in review(plan(["no-op"]))[0]["review"]


@pytest.mark.parametrize("bad", [{"errored": True}, {"complete": False}, {"resource_changes": None}])
def test_refuse_incomplete_plans(bad):
    with pytest.raises(ValueError):
        review({**plan(["update"]), **bad})
