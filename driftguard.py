"""
DriftGuard AI

LangGraph workflow for supplied AWS drift findings, Terraform checks and review.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, Literal, Optional, Type, TypedDict

from pydantic import BaseModel, Field

from demo_scenarios import DEMO_SCENARIOS, detect_demo_scenario
from remediation import from_files


DEFAULT_MAX_CORRECTION_ATTEMPTS = 3
DEFAULT_TERRAFORM_INIT_TIMEOUT_SECONDS = 120
DEFAULT_TERRAFORM_VALIDATE_TIMEOUT_SECONDS = 60


class DriftGuardConfigurationError(RuntimeError):
    """Raised when a required runtime configuration value is missing."""


class DriftGuardState(TypedDict, total=False):
    """Mutable state shared by every LangGraph node."""

    # Inputs
    issue_description: str
    aws_event: Dict[str, Any]
    dry_run: bool
    strategy: str
    decision_reason: str
    address: str
    target_hcl: str
    source_path: str
    source_sha256: str
    patch: str
    first_draft: str
    failed_checks: list[str]

    # Triage output
    triage_category: str
    severity: str
    should_remediate: bool
    triage_reason: str

    # Impact analysis output
    impact_summary: str

    # Remediation output
    proposed_hcl: str
    reason_for_fix: str

    # Terraform validation output
    is_valid: bool
    validation_errors: str
    validation_output: str
    validation_terminal_error: bool
    terraform_init_stdout: str
    terraform_init_stderr: str
    terraform_validate_stdout: str
    terraform_validate_stderr: str
    is_policy_compliant: bool
    policy_errors: str
    policy_output: str
    correction_attempts: int
    max_correction_attempts: int

    # GitHub pull request output
    pr_url: str
    pr_branch: str
    pr_error: str
    pr_preview_body: str

    # Operational errors
    llm_error: str
    terminal_error: bool


class TriageDecision(BaseModel):
    """Strict LLM response for drift classification."""

    category: Literal["security", "cost", "compliance", "operational", "unknown"] = Field(
        description="Primary drift category."
    )
    severity: Literal["critical", "high", "medium", "low", "informational"] = Field(
        description="Risk severity if the drift is left unresolved."
    )
    should_remediate: bool = Field(
        description="True when Terraform remediation should be generated."
    )
    reason: str = Field(description="Concise reason for the triage decision.")


class ImpactAnalysis(BaseModel):
    """Strict LLM response for PR-ready cost and security impact analysis."""

    summary_markdown: str = Field(
        description=(
            "Brief Markdown with a security risk summary and an estimated monthly "
            "cost impact. Use clear headings or bullets."
        )
    )


class TerraformRemediation(BaseModel):
    """Strict LLM response for generated remediation code."""

    reason_for_fix: str = Field(
        description="Short explanation of why this Terraform change remediates the drift."
    )
    terraform_hcl: str = Field(
        description="Complete Terraform HCL for main.tf. Do not wrap it in Markdown fences."
    )


class TerraformCommandResult(BaseModel):
    """Normalized subprocess result for Terraform commands."""

    command: str
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    missing_binary: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.missing_binary


def build_llm(provider: Optional[str] = None, model_name: Optional[str] = None) -> Any:
    """
    Build the chat model used by all LLM-backed nodes.

    The provider and model are intentionally environment-driven so production
    deployments can pin approved models without code changes.
    """

    provider = (provider or os.getenv("DRIFTGUARD_LLM_PROVIDER", "openai")).lower()
    model_name = model_name or os.getenv("DRIFTGUARD_LLM_MODEL")
    temperature = float(os.getenv("DRIFTGUARD_LLM_TEMPERATURE", "0"))

    if not model_name:
        raise DriftGuardConfigurationError(
            "Set DRIFTGUARD_LLM_MODEL to the approved OpenAI or Anthropic model name."
        )

    if provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=model_name, temperature=temperature, timeout=60, max_retries=1)

    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(model=model_name, temperature=temperature, timeout=60, max_retries=1)

    raise DriftGuardConfigurationError(
        "DRIFTGUARD_LLM_PROVIDER must be either 'openai' or 'anthropic'."
    )


def invoke_structured_llm(schema: Type[BaseModel], messages: list[Any]) -> BaseModel:
    """Invoke the configured LLM and require a Pydantic-shaped response."""

    if as_bool_env("DRIFTGUARD_MOCK_LLM", default=False):
        return mock_structured_response(schema, messages)

    return build_llm().with_structured_output(schema).invoke(messages)


def mock_structured_response(schema: Type[BaseModel], messages: list[Any]) -> BaseModel:
    """
    Deterministic local demo responses.

    This is intentionally opt-in through DRIFTGUARD_MOCK_LLM or --mock-llm so
    production runs always use a real approved model.
    """

    # Do not let a previous draft or error message change the mock scenario.
    prompt_text = str(messages[-1][1]).split("\n\n", 1)[0]
    scenario = DEMO_SCENARIOS[detect_demo_scenario(prompt_text)]

    if schema is TriageDecision:
        return TriageDecision(
            category=scenario["triage_category"],
            severity=scenario["severity"],
            should_remediate=True,
            reason=scenario["triage_reason"],
        )

    if schema is ImpactAnalysis:
        return ImpactAnalysis(summary_markdown=scenario["impact_summary"])

    if schema is TerraformRemediation:
        return TerraformRemediation(
            reason_for_fix=scenario["reason_for_fix"],
            terraform_hcl=scenario["terraform_hcl"],
        )

    raise DriftGuardConfigurationError(f"No mock response is defined for schema {schema}.")


def strip_markdown_code_fence(text: str) -> str:
    """Protect downstream Terraform CLI calls from accidental fenced output."""

    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped

    lines = stripped.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def as_bool_env(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


SENSITIVE_KEY_RE = re.compile(
    r"(secret|token|password|passwd|api[_-]?key|access[_-]?key|private[_-]?key|session)",
    re.IGNORECASE,
)
AWS_ACCESS_KEY_RE = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")
AWS_ACCOUNT_ID_RE = re.compile(r"\b\d{12}\b")
SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(secret|token|password|api[_-]?key|access[_-]?key)\s*[:=]\s*['\"]?[^'\"\s,}]+"
)


def redact_string(value: str) -> str:
    """Remove common credentials and account identifiers before LLM/API logging."""

    redacted = AWS_ACCESS_KEY_RE.sub("[AWS_ACCESS_KEY_ID]", value)
    redacted = AWS_ACCOUNT_ID_RE.sub("[AWS_ACCOUNT_ID]", redacted)
    redacted = SECRET_ASSIGNMENT_RE.sub(lambda match: f"{match.group(1)}=[REDACTED]", redacted)
    return redacted


def redact_sensitive_data(value: Any) -> Any:
    """Recursively redact sensitive keys and values from events sent to the LLM."""

    if isinstance(value, dict):
        redacted: Dict[str, Any] = {}
        for key, item in value.items():
            if SENSITIVE_KEY_RE.search(str(key)):
                redacted[key] = "[REDACTED]"
            else:
                redacted[key] = redact_sensitive_data(item)
        return redacted

    if isinstance(value, list):
        return [redact_sensitive_data(item) for item in value]

    if isinstance(value, str):
        return redact_string(value)

    return value


def triage_node(state: DriftGuardState) -> DriftGuardState:
    """Classify the drift event and decide whether autonomous remediation is appropriate."""

    issue_description = state.get("issue_description", "").strip()
    redacted_issue_description = redact_string(issue_description)
    redacted_aws_event = redact_sensitive_data(state.get("aws_event", {}))

    if not issue_description:
        return {
            **state,
            "should_remediate": False,
            "triage_category": "unknown",
            "severity": "informational",
            "triage_reason": "No issue_description was provided.",
        }

    try:
        decision = invoke_structured_llm(
            TriageDecision,
            [
                (
                    "system",
                    (
                        "You are a principal cloud security engineer triaging AWS "
                        "infrastructure drift. Decide whether Terraform remediation "
                        "should be generated. Be conservative for destructive or "
                        "ambiguous changes."
                    ),
                ),
                (
                    "human",
                    (
                        f"Issue description:\n{redacted_issue_description}\n\n"
                        f"Redacted AWS event, if available:\n{redacted_aws_event}"
                    ),
                ),
            ],
        )
    except Exception as exc:
        return {
            **state,
            "should_remediate": False,
            "triage_category": "unknown",
            "severity": "informational",
            "triage_reason": "Triage failed before remediation could be attempted.",
            "llm_error": f"Triage LLM failure: {exc}",
            "terminal_error": True,
        }

    typed_decision = TriageDecision.model_validate(decision)
    return {
        **state,
        "triage_category": typed_decision.category,
        "severity": typed_decision.severity,
        "should_remediate": typed_decision.should_remediate,
        "triage_reason": typed_decision.reason,
        "correction_attempts": state.get("correction_attempts", 0),
        "max_correction_attempts": state.get(
            "max_correction_attempts", DEFAULT_MAX_CORRECTION_ATTEMPTS
        ),
    }


def impact_analyzer_node(state: DriftGuardState) -> DriftGuardState:
    """
    Generate a PR-ready cost and security impact summary before remediation.

    This node is intentionally separate from remediation so the PR explains the
    business impact, not just the implementation details.
    """

    redacted_issue_description = redact_string(state.get("issue_description", ""))

    try:
        impact = invoke_structured_llm(
            ImpactAnalysis,
            [
                (
                    "system",
                    (
                        "You are DriftGuard AI's cost and security impact analyst. "
                        "Produce concise Markdown suitable for a GitHub PR. Include "
                        "security risk and estimated monthly cost impact. If exact "
                        "pricing is unknowable from the event, state a defensible "
                        "range or qualitative estimate."
                    ),
                ),
                (
                    "human",
                    (
                        f"Issue description:\n{redacted_issue_description}\n\n"
                        f"Triage category: {state.get('triage_category', 'unknown')}\n"
                        f"Severity: {state.get('severity', 'unknown')}\n"
                        f"Triage reason: {state.get('triage_reason', '')}"
                    ),
                ),
            ],
        )
    except Exception as exc:
        return {
            **state,
            "impact_summary": (
                "- **Security risk:** Impact analysis failed before a model response was returned.\n"
                "- **Estimated monthly cost impact:** Unknown.\n"
                "- **Operational impact:** Manual review is required before remediation."
            ),
            "llm_error": f"Impact analysis LLM failure: {exc}",
        }

    typed_impact = ImpactAnalysis.model_validate(impact)
    return {**state, "impact_summary": typed_impact.summary_markdown.strip()}


def remediate_node(state: DriftGuardState) -> DriftGuardState:
    """
    Draft or correct Terraform remediation HCL.

    On retry, validation_errors and the previous HCL are sent back to the LLM so
    the correction loop is deterministic and bounded by max_correction_attempts.
    """

    correction_attempts = state.get("correction_attempts", 0)
    validation_errors = state.get("validation_errors", "").strip()
    previous_hcl = state.get("proposed_hcl", "").strip()
    redacted_issue_description = redact_string(state.get("issue_description", ""))

    if state.get("strategy") == "patch":
        # Never let free-form generation rewrite unrelated repository code.
        # The synthetic retry fixture alone injects a known invalid first attempt.
        draft = state.get("first_draft") if not correction_attempts else None
        history = state.get("failed_checks", [])
        if validation_errors:
            history = [*history, validation_errors]
        return {**state, "proposed_hcl": draft or state["target_hcl"],
                "reason_for_fix": state["decision_reason"], "validation_errors": "",
                "validation_output": "", "is_valid": False, "is_policy_compliant": False,
                "failed_checks": history}

    try:
        remediation = invoke_structured_llm(
            TerraformRemediation,
            [
                (
                    "system",
                    (
                        "You are a Terraform remediation agent for AWS drift. Return "
                        "complete, syntactically valid HCL for a single main.tf file. "
                        "Prefer least-privilege security controls, explicit provider "
                        "requirements, and safe, non-destructive remediation. Only use "
                        "hashicorp/aws. Omit backend, cloud, provisioner and module blocks. Do not "
                        "invent account-specific identifiers unless they are present "
                        "in the issue description. If policy feedback is supplied, "
                        "remove the unsafe pattern and keep the remediation reviewable."
                    ),
                ),
                (
                    "human",
                    (
                        f"Issue description:\n{redacted_issue_description}\n\n"
                        f"Impact summary:\n{state.get('impact_summary', '')}\n\n"
                        f"Triage reason:\n{state.get('triage_reason', '')}\n\n"
                        f"Correction attempt: {correction_attempts}\n\n"
                        f"Previous Terraform HCL:\n{redact_string(previous_hcl) or 'None'}\n\n"
                        f"Validation or policy errors to fix:\n{redact_string(validation_errors) or 'None'}"
                    ),
                ),
            ],
        )
    except Exception as exc:
        return {
            **state,
            "is_valid": False,
            "validation_errors": "Remediation generation failed before HCL was produced.",
            "validation_terminal_error": True,
            "llm_error": f"Remediation LLM failure: {exc}",
            "terminal_error": True,
        }

    typed_remediation = TerraformRemediation.model_validate(remediation)
    return {
        **state,
        "proposed_hcl": strip_markdown_code_fence(typed_remediation.terraform_hcl),
        "reason_for_fix": typed_remediation.reason_for_fix.strip(),
        "is_valid": False,
        "validation_errors": "",
        "validation_output": "",
        "validation_terminal_error": False,
        "terraform_init_stdout": "",
        "terraform_init_stderr": "",
        "terraform_validate_stdout": "",
        "terraform_validate_stderr": "",
        "is_policy_compliant": False,
        "policy_errors": "",
        "policy_output": "",
    }


def run_terraform_command(
    command: list[str],
    cwd: Path,
    timeout_seconds: int,
) -> TerraformCommandResult:
    """Run Terraform with automation-safe flags and normalized error capture."""

    command_text = " ".join(command)
    plugin_cache_dir = os.getenv("TF_PLUGIN_CACHE_DIR", "").strip()
    # Never forward operator credentials, TF_CLI_ARGS, or the user's CLI config.
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(cwd),
        "TF_CLI_CONFIG_FILE": str(cwd / "validation.tfrc"),
        "CHECKPOINT_DISABLE": "1",
        "TF_IN_AUTOMATION": "1",
        "TF_INPUT": "0",
    }

    try:
        if plugin_cache_dir:
            cache = Path(plugin_cache_dir).resolve()
            cache.mkdir(parents=True, exist_ok=True)
            env["TF_PLUGIN_CACHE_DIR"] = str(cache)
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
        return TerraformCommandResult(
            command=command_text,
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )
    except FileNotFoundError:
        return TerraformCommandResult(
            command=command_text,
            returncode=127,
            stderr="Terraform CLI was not found on PATH. Install terraform before validation.",
            missing_binary=True,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return TerraformCommandResult(
            command=command_text,
            returncode=124,
            stdout=stdout,
            stderr=(
                f"{stderr}\nCommand timed out after {timeout_seconds} seconds: {command_text}"
            ).strip(),
            timed_out=True,
        )
    except OSError as exc:
        return TerraformCommandResult(command=command_text, returncode=126,
                                      stderr=f"Terraform process setup failed: {exc.strerror}")


def write_terraform_sandbox_files(sandbox_dir: Path, proposed_hcl: str) -> None:
    """Only install the official AWS provider. This is not OS-level isolation."""

    (sandbox_dir / "main.tf").write_text(proposed_hcl, encoding="utf-8")

    (sandbox_dir / "validation.tfrc").write_text(
        'provider_installation {\n  direct {\n'
        '    include = ["registry.terraform.io/hashicorp/aws"]\n  }\n}\n',
        encoding="utf-8",
    )


def result_to_log(result: TerraformCommandResult) -> str:
    """Format Terraform command output for state storage and PR rendering."""

    return (
        f"$ {result.command}\n"
        f"exit_code={result.returncode}\n"
        f"stdout:\n{result.stdout.strip() or '<empty>'}\n\n"
        f"stderr:\n{result.stderr.strip() or '<empty>'}"
    )


def prepared_provider_dir() -> Path:
    """Materialize the signed, image-pinned provider once per Lambda worker."""
    root = Path("/opt/initialized/.terraform")
    cache = Path(tempfile.gettempdir()) / "driftguard-provider"
    archive, = root.rglob("terraform-provider-aws_*.gz")
    binary = cache / archive.relative_to(root).with_suffix("")
    if not binary.is_file():
        shutil.copytree(root, cache, ignore=shutil.ignore_patterns("*.gz"), dirs_exist_ok=True)
        partial = binary.with_suffix(".partial")
        with gzip.open(archive, "rb") as source, partial.open("wb") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)
        partial.chmod(0o755)
        partial.replace(binary)
    return cache


def validate_node(state: DriftGuardState) -> DriftGuardState:
    """
    Validate proposed_hcl with the real Terraform CLI in a temporary directory.

    Non-zero stderr/stdout is preserved in validation_errors so the remediation
    node can self-correct HCL defects on the next graph cycle.
    """

    proposed_hcl = state.get("proposed_hcl", "")
    correction_attempts = state.get("correction_attempts", 0)

    unsupported = re.search(r'\b(?:backend|module|provisioner)\s+"|\bcloud\s*\{', proposed_hcl)
    if not proposed_hcl.strip() or unsupported:
        return {
            **state,
            "is_valid": False,
            "validation_errors": ("Only standalone AWS configuration is supported. Remove "
                                  "backend, cloud, module and provisioner blocks."
                                  if unsupported else "No proposed_hcl was generated."),
            "validation_output": "",
            "validation_terminal_error": False,
            "correction_attempts": correction_attempts + 1,
        }

    init_timeout = int(
        os.getenv("TERRAFORM_INIT_TIMEOUT_SECONDS", DEFAULT_TERRAFORM_INIT_TIMEOUT_SECONDS)
    )
    validate_timeout = int(
        os.getenv(
            "TERRAFORM_VALIDATE_TIMEOUT_SECONDS",
            DEFAULT_TERRAFORM_VALIDATE_TIMEOUT_SECONDS,
        )
    )

    with tempfile.TemporaryDirectory(prefix="driftguard-terraform-") as temp_dir:
        sandbox_dir = Path(temp_dir)
        write_terraform_sandbox_files(sandbox_dir, proposed_hcl)

        # Only exact, version-matched demo fixtures can reuse the immutable
        # provider installation. Never run a registry install in the demo worker.
        prepared = os.getenv("DRIFTGUARD_PREPARED_DEMO") == "1"
        if prepared:
            digest = hashlib.sha256(proposed_hcl.strip().encode()).hexdigest()
            prepared_dir = Path("/opt/fixtures") / digest
            if not (prepared_dir / ".terraform.lock.hcl").is_file():
                return {**state, "is_valid": False, "validation_terminal_error": True,
                        "validation_errors": "No initialized fixture for this proposal."}
            (sandbox_dir / ".terraform").symlink_to(prepared_provider_dir())
            shutil.copyfile(prepared_dir / ".terraform.lock.hcl", sandbox_dir / ".terraform.lock.hcl")
            init_result = TerraformCommandResult(
                command="terraform init (image build)", returncode=0,
                stdout="Reused the initialized provider and lock file for this exact fixture.",
            )
        else:
            init_result = run_terraform_command(
                ["terraform", "init", "-backend=false", "-get=false", "-input=false", "-no-color"],
                cwd=sandbox_dir,
                timeout_seconds=init_timeout,
            )

        if not init_result.ok:
            errors = init_result.stderr.strip() or init_result.stdout.strip()
            return {
                **state,
                "is_valid": False,
                "validation_errors": errors,
                "validation_output": result_to_log(init_result),
                "validation_terminal_error": init_result.returncode in {124, 126, 127},
                "terraform_init_stdout": init_result.stdout,
                "terraform_init_stderr": init_result.stderr,
                "correction_attempts": correction_attempts + 1,
            }

        validate_result = run_terraform_command(
            ["terraform", "validate", "-no-color"],
            cwd=sandbox_dir,
            timeout_seconds=validate_timeout,
        )

        init_log = "Image build: " + init_result.stdout if prepared else result_to_log(init_result)
        combined_output = f"{init_log}\n\n{result_to_log(validate_result)}"

        if validate_result.ok:
            return {
                **state,
                "is_valid": True,
                "validation_errors": "",
                "validation_output": combined_output,
                "validation_terminal_error": False,
                "terraform_init_stdout": init_result.stdout,
                "terraform_init_stderr": init_result.stderr,
                "terraform_validate_stdout": validate_result.stdout,
                "terraform_validate_stderr": validate_result.stderr,
            }

        errors = validate_result.stderr.strip() or validate_result.stdout.strip()
        return {
            **state,
            "is_valid": False,
            "validation_errors": errors,
            "validation_output": combined_output,
            "validation_terminal_error": validate_result.missing_binary or validate_result.timed_out,
            "terraform_init_stdout": init_result.stdout,
            "terraform_init_stderr": init_result.stderr,
            "terraform_validate_stdout": validate_result.stdout,
            "terraform_validate_stderr": validate_result.stderr,
            "correction_attempts": correction_attempts + 1,
        }


def collect_policy_violations(hcl: str) -> list[str]:
    """
    Lightweight safety checks for generated remediation HCL.

    This is not a replacement for Checkov/tfsec/tflint in paid deployments, but
    it blocks the most obvious unsafe patterns before DriftGuard opens a PR.
    """

    compact = re.sub(r"\s+", " ", hcl.lower())
    violations: list[str] = []

    if "0.0.0.0/0" in compact and re.search(r"from_port\s*=\s*(22|3389)", compact):
        violations.append("Inbound SSH/RDP from 0.0.0.0/0 is not allowed.")

    if re.search(r"\bacl\s*=\s*\"public-read(?:-write)?\"", compact):
        violations.append("Public S3 ACLs are not allowed in remediation code.")

    for public_access_flag in (
        "block_public_acls",
        "block_public_policy",
        "ignore_public_acls",
        "restrict_public_buckets",
    ):
        if re.search(rf"\b{public_access_flag}\s*=\s*false\b", compact):
            violations.append(f"S3 public access setting {public_access_flag}=false is unsafe.")

    if (
        re.search(r'"effect"\s*:\s*"allow"', compact)
        and re.search(r'"action"\s*:\s*"\*"', compact)
        and re.search(r'"resource"\s*:\s*"\*"', compact)
    ):
        violations.append("IAM policy grants Allow * on Resource *.")

    return violations


def policy_check_node(state: DriftGuardState) -> DriftGuardState:
    """
    Block known-unsafe Terraform patterns after syntax validation.

    Policy errors are passed back through validation_errors so the remediation
    node can self-correct using the same deterministic loop.
    """

    proposed_hcl = state.get("proposed_hcl", "")
    violations = collect_policy_violations(proposed_hcl)

    if not violations:
        return {
            **state,
            "is_policy_compliant": True,
            "policy_errors": "",
            "policy_output": "No built-in DriftGuard policy violations detected.",
        }

    policy_errors = "\n".join(f"- {violation}" for violation in violations)
    return {
        **state,
        "is_valid": False,
        "is_policy_compliant": False,
        "policy_errors": policy_errors,
        "policy_output": policy_errors,
        "validation_errors": f"Policy check failed:\n{policy_errors}",
        "correction_attempts": state.get("correction_attempts", 0) + 1,
    }


def github_config() -> Dict[str, str]:
    """Read and validate GitHub settings used by pull_request_node."""

    required = {
        "GITHUB_TOKEN": os.getenv("GITHUB_TOKEN", ""),
        "GITHUB_REPOSITORY": os.getenv("GITHUB_REPOSITORY", ""),
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise DriftGuardConfigurationError(
            f"Missing required GitHub environment variables: {', '.join(missing)}"
        )

    file_path = os.getenv("GITHUB_TERRAFORM_FILE_PATH", "main.tf")
    if not re.fullmatch(r"(?:[\w-]+/)*[\w-]+(?:\.[\w-]+)*\.tf", file_path, re.ASCII):
        raise DriftGuardConfigurationError("Use a new, relative .tf file path inside the repository.")
    return {
        **required,
        "GITHUB_BASE_BRANCH": os.getenv("GITHUB_BASE_BRANCH", "main"),
        "GITHUB_TERRAFORM_FILE_PATH": file_path,
        "GITHUB_BRANCH_PREFIX": os.getenv("GITHUB_BRANCH_PREFIX", "driftguard/remediate"),
    }


def safe_branch_name(prefix: str) -> str:
    """Keep raw finding details out of branch names and webhook metadata."""
    return f"{prefix.rstrip('/')}/{uuid.uuid4().hex[:12]}"


def markdown_code_block(text: str, language: str = "text") -> str:
    """Render command output safely inside Markdown."""

    safe_text = text.replace("```", "` ` `").strip() or "<empty>"
    return f"```{language}\n{safe_text}\n```"


def build_pull_request_body(state: DriftGuardState) -> str:
    """Keep the validation boundary visible to the reviewer."""

    validate_output = state.get("terraform_validate_stdout") or state.get("validation_output", "")
    return "\n".join(
        [
            "## DriftGuard AI Remediation",
            "",
            ("> Targeted patch. Validate the full module and review a new plan before merging."
             if state.get("patch") else "> Standalone proposal only. Check resource addresses, state and a Terraform plan before merging."),
            "",
            "### Impact Summary",
            "",
            state.get("impact_summary", "_No impact summary generated._").strip(),
            "",
            "### Reason For The Fix",
            "",
            state.get("reason_for_fix", "_No remediation rationale generated._").strip(),
            "",
            "### Triage",
            "",
            "| Field | Value |",
            "| --- | --- |",
            f"| Category | {state.get('triage_category', 'unknown')} |",
            f"| Severity | {state.get('severity', 'unknown')} |",
            f"| Decision | {state.get('triage_reason', '')} |",
            "",
            "### Terraform Validate",
            "",
            markdown_code_block(validate_output),
            "",
            "### Built-In Policy Check",
            "",
            markdown_code_block(
                state.get("policy_output", "Policy check did not run before PR creation.")
            ),
            "",
            "### Changed File",
            "",
            f"`{state.get('source_path') or os.getenv('GITHUB_TERRAFORM_FILE_PATH', 'main.tf')}`",
            "",
            "_Generated by DriftGuard AI after successful local Terraform validation._",
            "",
        ]
    )


def pull_request_node(state: DriftGuardState) -> DriftGuardState:
    """
    Create a branch, commit validated Terraform, and open a GitHub pull request.

    All provider/API failures are returned in state.pr_error so graph execution
    remains observable and can be retried by the caller.
    """

    if state.get("strategy") not in (None, "draft", "patch"):
        return {**state, "pr_error": "The remediation decision does not allow a PR."}
    if state.get("strategy") != "patch" and (state.get("patch") or state.get("source_path")):
        return {**state, "pr_error": "Standalone proposals cannot update repository files."}
    if state.get("strategy") == "patch" and (
        not all(state.get(k) for k in ("patch", "source_path", "source_sha256"))
        or state.get("proposed_hcl") != state.get("target_hcl")
    ):
        return {**state, "pr_error": "The validated file does not match the approved patch."}
    if not state.get("is_valid"):
        return {**state, "pr_error": "pull_request_node skipped because is_valid is False."}

    if not state.get("is_policy_compliant"):
        return {
            **state,
            "pr_error": "pull_request_node skipped because built-in policy checks did not pass.",
        }

    if state.get("llm_error"):
        return {
            **state,
            "pr_error": f"pull_request_node skipped because an upstream LLM step failed: {state['llm_error']}",
        }

    pr_body = build_pull_request_body(state)

    if not state.get("proposed_hcl", "").strip():
        return {**state, "pr_error": "No Terraform proposal to publish."}

    if state.get("dry_run", True) or as_bool_env("DRIFTGUARD_DISABLE_PR_CREATION", default=False):
        return {
            **state,
            "pr_preview_body": pr_body,
            "pr_error": "",
        }

    try:
        try:
            from github import Auth, Github, GithubException
        except ImportError as exc:
            return {
                **state,
                "pr_error": (
                    "PyGithub is not installed. Install dependencies with "
                    "`pip install -r requirements.txt` before creating PRs."
                ),
            }

        config = github_config()
        github_client = Github(auth=Auth.Token(config["GITHUB_TOKEN"]), timeout=10)
        repo = github_client.get_repo(config["GITHUB_REPOSITORY"])

        base_branch = config["GITHUB_BASE_BRANCH"]
        base_ref = repo.get_git_ref(f"heads/{base_branch}")
        branch_name = safe_branch_name(config["GITHUB_BRANCH_PREFIX"])
        file_path = state.get("source_path") or config["GITHUB_TERRAFORM_FILE_PATH"]

        # Check the same immutable revision we branch from. Never update a file
        # from a standalone model response, even if the target changes later.
        existing_sha = None
        try:
            existing = repo.get_contents(file_path, ref=base_ref.object.sha)
        except GithubException as exc:
            if exc.status != 404 or state.get("patch"):
                raise
        else:
            if not state.get("patch"):
                raise DriftGuardConfigurationError(
                    "Target already exists. Choose a new GITHUB_TERRAFORM_FILE_PATH; no branch created."
                )
            if existing.type != "file" or hashlib.sha256(existing.decoded_content).hexdigest() != state["source_sha256"]:
                raise DriftGuardConfigurationError("Source differs from the base commit. Refresh the plan and source.")
            existing_sha = existing.sha

        repo.create_git_ref(ref=f"refs/heads/{branch_name}", sha=base_ref.object.sha)
        state = {**state, "pr_branch": branch_name}
        write = repo.update_file if existing_sha else repo.create_file
        write(
            path=file_path,
            message="DriftGuard AI Terraform remediation",
            content=state["proposed_hcl"],
            branch=branch_name,
            **({"sha": existing_sha} if existing_sha else {}),
        )

        title = f"DriftGuard AI remediation: {state.get('triage_category', 'AWS drift')}"
        pull_request = repo.create_pull(
            title=title,
            body=pr_body,
            head=branch_name,
            base=base_branch,
            draft=True,
        )

        return {
            **state,
            "pr_url": pull_request.html_url,
            "pr_branch": branch_name,
            "pr_error": "",
        }
    except DriftGuardConfigurationError as exc:
        return {**state, "pr_error": str(exc)}
    except Exception:
        return {**state, "pr_error": "GitHub request failed. Check permissions and inspect any created branch before retrying."}


def route_after_triage(state: DriftGuardState) -> Literal["impact_analyzer", "end"]:
    """Only continue autonomous remediation when triage approves it."""

    return "impact_analyzer" if state.get("should_remediate") else "end"


def route_after_validation(state: DriftGuardState) -> Literal["policy_check", "remediate", "end"]:
    """Route syntactically valid HCL to policy checks, invalid HCL to correction, or stop."""

    if state.get("is_valid"):
        return "policy_check"

    if state.get("validation_terminal_error"):
        return "end"
    if state.get("first_draft") and "missing_control" not in state.get("terraform_validate_stderr", ""):
        return "end"

    attempts = state.get("correction_attempts", 0)
    max_attempts = state.get("max_correction_attempts", DEFAULT_MAX_CORRECTION_ATTEMPTS)
    return "remediate" if attempts < max_attempts else "end"


def route_after_policy(state: DriftGuardState) -> Literal["pull_request", "remediate", "end"]:
    """Route policy-compliant HCL to PR creation or send unsafe HCL back for correction."""

    if state.get("is_policy_compliant"):
        return "pull_request"

    attempts = state.get("correction_attempts", 0)
    max_attempts = state.get("max_correction_attempts", DEFAULT_MAX_CORRECTION_ATTEMPTS)
    return "remediate" if attempts < max_attempts else "end"


def decision_node(state: DriftGuardState) -> DriftGuardState:
    """Stop non-code outcomes before sending data to a model or running Terraform."""
    strategy = state.get("strategy", "draft")
    if strategy == "draft":
        return {"strategy": strategy, "decision_reason": "No plan supplied. Standalone proposal only."}
    return {"strategy": strategy, "should_remediate": strategy == "patch",
            "triage_reason": state["decision_reason"], "triage_category": "operational",
            "severity": "high" if strategy == "block" else "informational",
            "impact_summary": state.get("impact_summary") or state["decision_reason"]}


def build_graph() -> Any:
    """Build the production DriftGuard LangGraph state machine."""

    from langgraph.graph import END, StateGraph

    graph = StateGraph(DriftGuardState)

    graph.add_node("decide", decision_node)
    graph.add_node("triage", triage_node)
    graph.add_node("impact_analyzer", impact_analyzer_node)
    graph.add_node("remediate", remediate_node)
    graph.add_node("validate", validate_node)
    graph.add_node("policy_check", policy_check_node)
    graph.add_node("pull_request", pull_request_node)

    graph.set_entry_point("decide")
    graph.add_conditional_edges("decide", lambda s: {"draft": "triage", "patch": "remediate"}.get(s["strategy"], END))
    graph.add_conditional_edges(
        "triage",
        route_after_triage,
        {
            "impact_analyzer": "impact_analyzer",
            "end": END,
        },
    )
    graph.add_conditional_edges("impact_analyzer", lambda s: END if s.get("llm_error") else "remediate")
    graph.add_conditional_edges("remediate", lambda s: END if s.get("terminal_error") else "validate")
    graph.add_conditional_edges(
        "validate",
        route_after_validation,
        {
            "policy_check": "policy_check",
            "remediate": "remediate",
            "end": END,
        },
    )
    graph.add_conditional_edges(
        "policy_check",
        route_after_policy,
        {
            "pull_request": "pull_request",
            "remediate": "remediate",
            "end": END,
        },
    )
    graph.add_edge("pull_request", END)

    return graph.compile()


def run_driftguard(
    issue_description: str,
    aws_event: Optional[Dict[str, Any]] = None,
    max_correction_attempts: int = DEFAULT_MAX_CORRECTION_ATTEMPTS,
    dry_run: bool = True,
    decision: Optional[dict] = None,
) -> DriftGuardState:
    """Convenience entry point for event handlers, CLIs, and tests."""

    if not 1 <= max_correction_attempts <= 5:
        raise ValueError("Maximum validation attempts must be between 1 and 5.")
    app = build_graph()
    if decision and decision.get("strategy") != "draft" and not decision.get("first_draft"):
        max_correction_attempts = 1
    return app.invoke(
        {
            **(decision or {}),
            "issue_description": issue_description,
            "aws_event": aws_event or {},
            "correction_attempts": 0,
            "max_correction_attempts": max_correction_attempts,
            "dry_run": dry_run,
        }
    )


def load_env_file(path: Path) -> None:
    """Load a simple KEY=VALUE env file without overriding existing variables."""

    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def validate_cli_prerequisites(args: argparse.Namespace) -> list[str]:
    """Return actionable setup errors before the agent spends LLM/API calls."""

    errors: list[str] = []

    if shutil.which("terraform") is None:
        errors.append("Terraform CLI was not found on PATH. Install Terraform before running DriftGuard.")

    using_mock_llm = bool(args.mock_llm or as_bool_env("DRIFTGUARD_MOCK_LLM", default=False))
    if not using_mock_llm:
        provider = os.getenv("DRIFTGUARD_LLM_PROVIDER", "openai").lower()
        model_name = os.getenv("DRIFTGUARD_LLM_MODEL", "").strip()

        if not model_name:
            errors.append("DRIFTGUARD_LLM_MODEL is required for non-mock runs.")

        if provider == "openai" and not os.getenv("OPENAI_API_KEY"):
            errors.append("OPENAI_API_KEY is required when DRIFTGUARD_LLM_PROVIDER=openai.")
        elif provider == "anthropic" and not os.getenv("ANTHROPIC_API_KEY"):
            errors.append("ANTHROPIC_API_KEY is required when DRIFTGUARD_LLM_PROVIDER=anthropic.")
        elif provider not in {"openai", "anthropic"}:
            errors.append("DRIFTGUARD_LLM_PROVIDER must be either openai or anthropic.")

    will_create_pr = not args.dry_run and not as_bool_env("DRIFTGUARD_DISABLE_PR_CREATION")
    if will_create_pr:
        missing_github = [
            name
            for name in ("GITHUB_TOKEN", "GITHUB_REPOSITORY")
            if not os.getenv(name, "").strip()
        ]
        if missing_github:
            errors.append(
                "Live PR creation requires: " + ", ".join(missing_github) + ". Use --dry-run for a preview."
            )

        try:
            import github  # noqa: F401
        except ImportError:
            errors.append("PyGithub is not installed. Run `pip install -r requirements.txt`.")

    return errors


def load_event_payload(path: Path) -> tuple[str, Dict[str, Any]]:
    """Load a drift event JSON fixture or production event payload."""

    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Event file must contain a JSON object.")

    issue_description = str(
        payload.get("issue_description")
        or payload.get("detail", {}).get("issue_description")
        or payload.get("description")
        or ""
    ).strip()

    if not issue_description:
        raise ValueError(
            "Event file must include issue_description, detail.issue_description, or description."
        )

    aws_event = payload.get("aws_event", payload)
    if not isinstance(aws_event, dict):
        aws_event = {"raw_event": aws_event}

    return issue_description, aws_event


def format_run_summary(state: DriftGuardState) -> str:
    """Render a readable CLI summary for demos and operator runs."""

    if state.get("strategy") not in (None, "draft", "patch"):
        return f"Decision: {state['strategy']}\n{state['decision_reason']}\nNo Terraform or GitHub writes.\n"
    status = "ready for PR" if state.get("is_valid") and state.get("is_policy_compliant") else "blocked"
    if state.get("pr_url"):
        status = "pull request opened"
    elif state.get("pr_error"):
        status = "PR creation blocked"
    elif state.get("pr_preview_body"):
        status = "dry-run PR preview ready"

    sections = [
        "# DriftGuard AI Run Summary",
        "",
        f"Status: {status}",
        f"Triage: {state.get('severity', 'unknown')} {state.get('triage_category', 'unknown')}",
        f"Self-correction attempts: {state.get('correction_attempts', 0)}",
        "",
        "## Impact Summary",
        state.get("impact_summary", "No impact summary generated.").strip(),
        "",
        "## Fix Rationale",
        state.get("reason_for_fix", "No fix rationale generated.").strip(),
        "",
        "## Terraform Validation",
        state.get("validation_errors") or (
            "Terraform validation passed." if state.get("is_valid") else "Terraform validation did not run."
        ),
        "",
        "## Policy Check",
        state.get("policy_errors") or state.get("policy_output", "Policy check did not run."),
    ]

    if state.get("patch") and state.get("pr_preview_body"):
        sections.extend(["", "## Proposed patch", markdown_code_block(state["patch"], "diff")])
    elif state.get("proposed_hcl") and not state.get("patch"):
        sections.extend(["", "## Proposed Terraform", markdown_code_block(state["proposed_hcl"], "hcl")])
    if state.get("pr_branch"):
        sections.extend(["", "## GitHub branch", state["pr_branch"]])
    if state.get("pr_url"):
        sections.extend(["", "## Pull Request", state["pr_url"]])
    elif state.get("pr_preview_body"):
        sections.extend(["", "## Pull Request Preview", state["pr_preview_body"]])
    elif state.get("pr_error"):
        sections.extend(["", "## Pull Request Error", state["pr_error"]])

    if state.get("llm_error"):
        sections.extend(["", "## LLM Error", state["llm_error"]])

    return "\n".join(sections).strip() + "\n"


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the DriftGuard command-line interface."""

    parser = argparse.ArgumentParser(
        description="Generate, validate, policy-check, and PR Terraform remediation for AWS drift."
    )
    input_group = parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument("--event", type=Path, help="Path to a JSON drift event payload.")
    input_group.add_argument("--issue", help="Plain-English drift issue description.")
    input_group.add_argument("--plan-json", type=Path, help="Local terraform show -json output; no model call.")
    parser.add_argument("--address", help="Exact resource address in the plan.")
    parser.add_argument("--baseline", default="{}", help="Approved attributes as a JSON object.")
    parser.add_argument("--source", type=Path, help="Repository-relative .tf file for a targeted patch.")
    parser.add_argument("--emergency", action="store_true", help="Require explicit owner review.")
    parser.add_argument("--env-file", type=Path, default=Path(".env"), help="Optional env file.")
    publish = parser.add_mutually_exclusive_group()
    publish.add_argument("--dry-run", action="store_true", default=True, help="Preview only (default).")
    publish.add_argument("--create-pr", dest="dry_run", action="store_false",
                         help="Open a draft PR after checks; plan patches require identical base content.")
    parser.add_argument(
        "--mock-llm",
        action="store_true",
        help="Use deterministic local demo responses instead of a live LLM.",
    )
    parser.add_argument(
        "--max-correction-attempts",
        type=int,
        default=DEFAULT_MAX_CORRECTION_ATTEMPTS,
        choices=range(1, 6),
        help="Maximum validation attempts including the initial proposal.",
    )
    parser.add_argument("--json", action="store_true", help="Print the final state as JSON.")
    return parser


def main(argv: Optional[Iterable[str]] = None) -> int:
    """CLI entry point used by `python driftguard.py` and package scripts."""

    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    load_env_file(args.env_file)

    if args.mock_llm:
        os.environ["DRIFTGUARD_MOCK_LLM"] = "true"

    decision = None
    if args.plan_json:
        if not args.address:
            parser.error("--plan-json requires --address")
        try:
            decision = from_files(args.plan_json, args.address, args.baseline, args.source, args.emergency)
        except (ValueError, OSError, RecursionError):
            parser.error("Check the plan, baseline JSON and repository-relative source file.")
        args.mock_llm = True  # Plan mode never invokes a model.
    elif args.source or args.address or args.emergency or args.baseline != "{}":
        parser.error("Plan controls require --plan-json")
    setup_errors = [] if decision and decision["strategy"] != "patch" else validate_cli_prerequisites(args)
    if setup_errors:
        print("DriftGuard preflight failed:", file=sys.stderr)
        for setup_error in setup_errors:
            print(f"- {setup_error}", file=sys.stderr)
        return 2

    try:
        if args.event:
            issue_description, aws_event = load_event_payload(args.event)
        else:
            issue_description, aws_event = args.issue or "", {}

        final_state = run_driftguard(
            issue_description=issue_description,
            aws_event=aws_event,
            max_correction_attempts=args.max_correction_attempts,
            dry_run=args.dry_run,
            decision=decision,
        )
    except Exception as exc:
        print(f"DriftGuard run failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        if decision:
            for key in ("target_hcl", "proposed_hcl", "first_draft"):
                final_state.pop(key, None)
        print(json.dumps(final_state, indent=2, sort_keys=True, default=str))
    else:
        print(format_run_summary(final_state))

    has_blocking_error = bool(
        final_state.get("strategy") in {"block", "approval", "investigate", "import_review"}
        or final_state.get("terminal_error")
        or final_state.get("validation_errors")
        or final_state.get("policy_errors")
        or final_state.get("pr_error")
        or final_state.get("llm_error")
    )
    return 1 if has_blocking_error else 0


__all__ = [
    "DriftGuardState",
    "build_graph",
    "collect_policy_violations",
    "format_run_summary",
    "impact_analyzer_node",
    "main",
    "policy_check_node",
    "pull_request_node",
    "redact_sensitive_data",
    "redact_string",
    "remediate_node",
    "run_driftguard",
    "triage_node",
    "validate_cli_prerequisites",
    "validate_node",
]


if __name__ == "__main__":
    raise SystemExit(main())
