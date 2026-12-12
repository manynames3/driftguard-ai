"""Plan-first routing and conservative edits of literal AWS safety controls."""
from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path
import re

from plan_review import changes_by_address, review


RULES = {
    "aws_s3_bucket_public_access_block": {
        "block_public_acls": True, "block_public_policy": True,
        "ignore_public_acls": True, "restrict_public_buckets": True,
    },
    "aws_db_instance": {"publicly_accessible": False, "deletion_protection": True},
}

REASONS = {
    "block": "The plan removes or replaces infrastructure. Stop and review the destructive actions.",
    "investigate": "Evidence is incomplete or ambiguous. Verify ownership, state and intended values.",
    "import_review": "No matching managed resource. Confirm ownership and assess import before creating anything.",
    "approval": "An emergency change requires explicit owner approval before reconciliation.",
    "reconcile": "Existing Terraform already restores the approved settings. Review the plan; no code change is needed.",
    "no_change": "Observed and planned values already match the approved baseline.",
    "patch": "The configured literals disagree with the approved baseline. Review a targeted change.",
}


def decide(plan: dict, address: str, baseline: dict, emergency: bool = False) -> str:
    """Compare only explicitly approved attributes. Never pass raw plan values to a model."""
    review(plan)  # Reject incomplete plans and ambiguous addresses.
    entries = changes_by_address(plan.get("resource_changes", []))
    if any({"delete", "forget"} & set(e["change"]["actions"]) for e in entries.values()):
        return "block"
    if emergency:
        return "approval"
    item = entries.get(address)
    if item is None:
        return "investigate"
    change = item["change"]
    if change.get("importing") is not None or change["actions"] == ["create"]:
        return "import_review"
    if (not baseline or not isinstance(baseline, dict) or item.get("previous_address")
            or change["actions"] not in (["no-op"], ["update"])
            or item.get("mode", "managed") != "managed"):
        return "investigate"
    before, after = change.get("before"), change.get("after")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return "investigate"
    if change["actions"] == ["no-op"] and before != after:
        return "investigate"
    unknown = change.get("after_unknown", {})
    if not isinstance(unknown, dict) or any(unknown.get(k) for k in baseline):
        return "investigate"
    for key, desired in baseline.items():
        if (type(desired) not in (bool, str, int) or type(before.get(key)) is not type(desired)
                or type(after.get(key)) is not type(desired)):
            return "investigate"
    drift = changes_by_address(plan.get("resource_drift", [])).get(address)
    if drift and drift["change"].get("after") != before:
        return "investigate"
    if all(after[k] == v for k, v in baseline.items()):
        if all(before[k] == v for k, v in baseline.items()):
            return "no_change"
        return "reconcile" if change["actions"] == ["update"] else "investigate"
    return "patch"


def targeted_patch(source: str, path: str, address: str, baseline: dict, planned: dict) -> dict:
    """Edit one root resource. Unsupported syntax fails closed instead of guessing."""
    if not re.fullmatch(r"(?:[\w-]+/)*[\w-]+(?:\.[\w-]+)*\.tf", path, re.ASCII):
        raise ValueError("Expected a repository-relative Terraform source path.")
    match = re.fullmatch(r"(\w+)\.([\w-]+)", address, re.ASCII)
    if not match or match[1] not in RULES:
        raise ValueError("Only unindexed root S3 access blocks and RDS safety flags are supported.")
    rules = RULES[match[1]]
    if not baseline or any(k not in rules or v is not rules[k] for k, v in baseline.items()):
        raise ValueError("Only protective boolean changes are supported.")
    # This intentionally accepts a strict subset of HCL. No interpolated
    # strings, multiline comments or heredocs can disguise a resource boundary.
    if any(token in source for token in ("<<", "/*", "*/", "$" + "{", "%{", "\r")):
        raise ValueError("Complex source requires manual review.")
    lines = source.splitlines(keepends=True)
    header = re.compile(r'^\s*resource\s+"'+re.escape(match[1])+r'"\s+"'+re.escape(match[2])+r'"\s*\{\s*$')
    depth = 0
    inside = found = False
    seen = set()
    for index, line in enumerate(lines):
        code = re.sub(r'"(?:[^"\\]|\\.)*"|#.*|//.*', "", line)
        if '"' in code:
            raise ValueError("Unsupported quoting.")
        if depth == 0 and header.fullmatch(line):
            if found:
                raise ValueError("Ambiguous resource address.")
            inside = found = True
        elif inside and depth == 1:
            if re.match(r"\s*(count|for_each|dynamic|lifecycle)\b", code):
                raise ValueError("Resource has instance or lifecycle semantics.")
            literal = re.fullmatch(r"([ \t]*([a-z_]+)[ \t]*=[ \t]*)(true|false)([ \t]*(?:(?:#|//).*)?\n?)", line)
            if literal and literal[2] in baseline:
                field = literal[2]
                if field in seen or planned.get(field) is not (literal[3] == "true"):
                    raise ValueError("Source and plan do not match.")
                seen.add(field)
                lines[index] = literal[1] + json.dumps(baseline[field]) + literal[4]
        depth += code.count("{") - code.count("}")
        if depth < 0:
            raise ValueError("Unbalanced source.")
        if depth == 0:
            inside = False
    if depth or seen != set(baseline):
        raise ValueError("Expected exactly one direct literal for each baseline attribute.")
    result = "".join(lines)
    if result == source:
        raise ValueError("No change to propose.")
    # Keep unrelated lines (which may contain credentials) out of the review.
    diff = difflib.unified_diff(source.splitlines(True), lines, "a/" + path, "b/" + path, n=0)
    patch = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in diff)
    return {"patch": patch, "source_path": path, "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "target_hcl": result}


def prepare(plan: dict, address: str, baseline: dict, path: str = "", source: str = "",
            emergency: bool = False) -> dict:
    outcome = decide(plan, address, baseline, emergency)
    result = {"strategy": outcome, "decision_reason": REASONS[outcome], "address": address}
    if outcome == "patch":
        try:
            planned = changes_by_address(plan["resource_changes"])[address]["change"]["after"]
            result.update(targeted_patch(source, path, address, baseline, planned))
        except ValueError as error:
            result.update(strategy="investigate", decision_reason=str(error))
    return result


def from_files(plan: Path, address: str, baseline: str, source: Path | None, emergency: bool) -> dict:
    data = json.loads(plan.read_text(encoding="utf-8"))
    approved = json.loads(baseline)
    if not source or decide(data, address, approved, emergency) != "patch":
        return prepare(data, address, approved, emergency=emergency)
    if source.is_absolute() or source.resolve() != Path.cwd() / source or ".." in source.parts:
        raise ValueError("Choose a regular source file under the repository root.")
    if not source.is_file() or source.stat().st_size > 200000:
        raise ValueError("Expected a small regular source file.")
    return prepare(data, address, approved, source.as_posix(), source.read_bytes().decode(), emergency)
