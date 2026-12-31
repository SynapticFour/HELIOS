"""Seals every finished run of a Ferrum without being asked for each one.

A run counts as sealed when its report lies in the folder. There is no other memory: after a stop
the next round finds what is missing, and a deleted report is written again, with its new time of
signing.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from helios.core.audit_record import AuditRecord
from helios.core.persist import SigningRequiredError
from helios.export.json_export import export_json
from helios.integrations.ferrum import FINISHED_STATES, FerrumClient, FerrumError, parse_time

logger = logging.getLogger("helios.ferrum_watch")
_PAGE = 200
# Ferrum first says that a run has ended and then lists its results. A record that is written in
# between would lack them. So a run has to have ended a while ago, or in an earlier round.
_SETTLE = timedelta(seconds=60)


@dataclass(frozen=True, slots=True)
class FinishedRun:
    """What the list of runs says about one that has ended."""

    run_id: str
    started: datetime | None
    ended: datetime | None


def finished_runs(client: FerrumClient) -> Iterator[FinishedRun]:
    """All runs that Ferrum shows to this account and that have ended, newest first."""
    token, seen = "", set()
    while True:
        page = f"&page_token={token}" if token else ""
        answer = client.get(f"/ga4gh/wes/v1/runs?page_size={_PAGE}{page}")
        runs = answer.get("runs") if isinstance(answer, dict) else None
        if not isinstance(runs, list):
            raise FerrumError("Ferrum's list of runs cannot be read")
        for run in runs:
            run_id = str(run.get("run_id") or "")
            # New runs shift the pages while they are read, so an id can come twice.
            if run_id and run_id not in seen and run.get("state") in FINISHED_STATES:
                seen.add(run_id)
                yield FinishedRun(
                    run_id, parse_time(run.get("start_time")), parse_time(run.get("end_time"))
                )
        following = str(answer.get("next_page_token") or "")
        if not following or following == token:
            return
        token = following


def report_path(folder: Path, run_id: str) -> Path:
    """Where the report of a run lies. The id comes from the other side, so it is not a path."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", run_id):
        raise FerrumError(f"{run_id!r} cannot name a file")
    return folder / f"{run_id}.json"


@dataclass(slots=True)
class Round:
    """What one round did."""

    sealed: int = 0
    not_sealed: int = 0
    waiting: int = 0


class FerrumWatcher:
    """One round after another. A run that cannot be sealed does not stop the others."""

    def __init__(
        self,
        folder: Path,
        seal: Callable[[FerrumClient, str], AuditRecord],
        since: datetime | None = None,
    ) -> None:
        self.folder, self.seal, self.since = folder, seal, since
        self._seen_ended: set[str] = set()
        self._told: dict[str, str] = {}

    def round(self, client: FerrumClient, now: datetime | None = None) -> Round:
        """Seal what is missing."""
        now = now or datetime.now(UTC)
        done = Round()
        self.folder.mkdir(parents=True, exist_ok=True)
        for run in list(finished_runs(client)):
            if self.since and run.ended and run.ended < self.since:
                continue
            if run.started is None and run.ended is None:
                done.waiting += 1  # Ferrum noticed the end just now, the times come next.
                continue
            if run.started is None:
                self._tell(run.run_id, "it was refused and never started, so there is no record")
                continue
            try:
                target = report_path(self.folder, run.run_id)
                if target.exists():
                    continue
                if not self._settled(run, now):
                    done.waiting += 1
                    continue
                record = self.seal(client, run.run_id)
                part = target.with_name(f".{target.name}.part")
                export_json(record, part)
                os.replace(part, target)
            except SigningRequiredError:
                raise  # Without a key no run can be sealed. That is for the operator.
            except (FerrumError, OSError, ValueError) as exc:
                done.not_sealed += 1
                self._tell(run.run_id, str(exc))
                continue
            self._told.pop(run.run_id, None)
            self._seen_ended.discard(run.run_id)
            done.sealed += 1
            failed = [check.check_id for check in record.checks if check.status == "fail"]
            logger.info(
                "run %s sealed: %s%s",
                run.run_id,
                target,
                f" (checks failed: {', '.join(failed)})" if failed else "",
            )
        return done

    def _tell(self, run_id: str, reason: str) -> None:
        if self._told.get(run_id) != reason:  # once, not in every round
            logger.warning("run %s is not sealed: %s", run_id, reason)
            self._told[run_id] = reason

    def _settled(self, run: FinishedRun, now: datetime) -> bool:
        if run.ended is None or now - run.ended >= _SETTLE or run.run_id in self._seen_ended:
            return True
        self._seen_ended.add(run.run_id)
        return False
