"""Inspect Terraform plan JSON locally. Never forward plan values to an agent."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any


def changes_by_address(entries: Any) -> dict[str, dict]:
    if not isinstance(entries, list):
        raise ValueError("Expected Terraform resource changes.")
    changes = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("change"), dict):
            raise ValueError("Malformed resource change.")
        address = entry.get("address")
        actions = entry["change"].get("actions")
        if not isinstance(address, str) or not address or address in changes:
            raise ValueError("Missing or ambiguous resource address.")
        if not isinstance(actions, list) or not actions or not all(isinstance(a, str) for a in actions):
            raise ValueError("Missing Terraform actions.")
        changes[address] = entry
    return changes


def review(plan: dict) -> list[dict]:
    """Match refresh drift to planned changes at the exact module/instance address."""
    if not isinstance(plan, dict) or not str(plan.get("format_version", "")).startswith("1."):
        raise ValueError("Expected Terraform show JSON format 1.x.")
    if plan.get("errored") or plan.get("complete") is False or plan.get("deferred_changes"):
        raise ValueError("Cannot review an errored, deferred or incomplete plan.")
    drift = changes_by_address(plan.get("resource_drift", []))
    planned = changes_by_address(plan.get("resource_changes", []))
    rows = []
    for address in sorted(drift.keys() | planned.keys()):
        change = planned.get(address, {}).get("change", {})
        actions = change.get("actions", [])
        observed = drift.get(address, {}).get("change", {})
        if not observed and actions in (["no-op"], ["read"]):
            continue
        if "delete" in actions or "forget" in actions:
            outcome = "STOP: removal or replacement requires review"
        elif not observed:
            outcome = "Planned change without reported drift"
        elif not actions or actions == ["no-op"]:
            outcome = "Drift without a planned fix: inspect lifecycle rules and configuration"
        elif (actions == ["update"] and observed.get("actions") == ["update"]
              and isinstance(observed.get("before"), dict) and observed["before"]
              and observed.get("after") == change.get("before")
              and observed["before"] != observed.get("after")
              and observed["before"] == change.get("after")
              and not change.get("after_unknown") and not change.get("importing")
              and not planned[address].get("previous_address")):
            outcome = "Plan restores prior values: review the existing plan before drafting new HCL"
        else:
            outcome = "Inspect planned values against the intended baseline"
        rows.append({"address": address, "drift": bool(observed), "actions": actions, "review": outcome})
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print the value-free review as JSON.")
    args = parser.parse_args()
    try:
        rows = review(json.load(sys.stdin))
    except (ValueError, RecursionError):
        print("Cannot review this plan. Supply complete terraform show -json output.", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(rows, indent=2))
    elif not rows:
        print("No drift or actionable resource changes reported in this plan.")
    else:
        for row in rows:
            label = "drift" if row["drift"] else "planned"
            print(f"{label}: {json.dumps(row['address'])} | {', '.join(row['actions']) or 'none'} | {row['review']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
