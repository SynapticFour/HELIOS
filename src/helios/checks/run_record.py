"""Does the record say what a reader needs to follow the run?"""

from __future__ import annotations

from helios.checks.base import BaseCheck
from helios.core.audit_record import CheckResult
from helios.core.run_context import RunContext

# Without these nobody can say what was computed from what.
ESSENTIAL = {"inputs", "workflow", "outputs", "integrity"}


class RunRecordCheck(BaseCheck):
    """Fail if inputs, workflow or results are not named, warn for the rest."""

    check_id = "RUN-RECORD-001"
    name = "The record is complete"
    description = (
        "The run finished, and the record names its inputs, workflow, engine version, "
        "containers and results."
    )
    severity = "error"
    standards = ["RO-Crate-Workflow-Run-0.5"]

    def run(self, context: RunContext) -> CheckResult:
        """Judge the gaps that were noted while the run was read."""
        evidence = {
            "inputs": str(len(context.inputs) + len(context.reported_inputs)),
            "outputs": str(
                len(context.artifacts)
                + len(context.reported_outputs)
                + len(context.fetched_outputs)
            ),
            "workflow_files": str(len(context.workflow.files) if context.workflow else 0),
            "containers": str(len(context.container_refs)),
        }
        missing = [gap.what for gap in context.gaps]
        if missing:
            evidence["missing"] = ", ".join(missing)
        if context.run_state == "failed":
            code = "" if context.exit_code is None else f" with exit code {context.exit_code}"
            return self._result("fail", f"The run failed{code}. Its files are no result.", evidence)
        essential = [what for what in missing if what in ESSENTIAL]
        if essential:
            return self._result("fail", f"Not in the record: {', '.join(essential)}.", evidence)
        if missing:
            return self._result("warn", f"Not in the record: {', '.join(missing)}.", evidence)
        return self._result(
            "pass", "Inputs, workflow, engine, software and results are named.", evidence
        )

    def _result(self, status: str, message: str, evidence: dict[str, str]) -> CheckResult:
        return CheckResult.model_validate(
            {
                "check_id": self.check_id,
                "status": status,
                "message": message,
                "evidence": evidence,
            }
        )
