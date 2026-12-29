"""Nextflow observer bridge for HELIOS auditing.

Python lifecycle hooks (`onFlowCreate`, `onFlowComplete`, `onFlowError`) that a
custom process can call after a Nextflow run. This is not a Nextflow Groovy
plugin: `plugins { id 'nf-helios' }` will not load this module. Wire it from
your own observer, or use `helios run --pipeline nextflow`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from helios.config import load_config
from helios.integrations.local_run import record_run
from helios.integrations.sources import clean_text, clean_value


@dataclass(slots=True)
class _PluginState:
    """In-memory lifecycle state for a single plugin session."""

    start_time: datetime | None = None
    # Any mirrors Nextflow runtime parameter value types.
    parameters: dict[str, Any] = field(default_factory=dict)
    failed: bool = False
    error_message: str | None = None


_SESSIONS: dict[str, _PluginState] = {}


def _session_key(session: Any) -> str:
    return str(getattr(session, "workDir", "default"))


def _state_for(session: Any) -> _PluginState:
    key = _session_key(session)
    return _SESSIONS.setdefault(key, _PluginState())


def _drop_session(session: Any) -> None:
    _SESSIONS.pop(_session_key(session), None)


def onFlowCreate(session: Any) -> None:
    """Record run start and capture Nextflow session parameters."""
    state = _SESSIONS[_session_key(session)] = _PluginState()
    state.start_time = datetime.now(UTC)
    params = getattr(session, "params", {}) or {}
    if isinstance(params, dict):
        state.parameters = params
    else:
        state.parameters = {"raw_params": str(params)}


def onFlowComplete(session: Any) -> None:
    """Generate the audit record. Nextflow also calls this after an error.

    The record of a failed run says that it failed.
    """
    try:
        _generate_audit(session=session)
    finally:
        _drop_session(session)


def onFlowError(session: Any, error: Exception) -> None:
    """Remember the error for the record that ``onFlowComplete`` writes."""
    state = _state_for(session)
    state.failed = True
    state.error_message = str(error)


def _generate_audit(session: Any) -> None:
    state = _state_for(session)
    work_dir = Path(str(getattr(session, "workDir", ".")))
    output_dir = Path(str(getattr(session, "outputDir", ".")))
    parameters = clean_value(state.parameters)
    extra = dict(parameters) if isinstance(parameters, dict) else {}
    if state.error_message:
        extra["error"] = clean_text(state.error_message)
    record_run(
        "nextflow",
        work_dir,
        output_dir,
        load_config(),
        start_time=state.start_time or datetime.now(UTC),
        exit_code=1 if state.failed else 0,
        extra_parameters=extra,
    )
