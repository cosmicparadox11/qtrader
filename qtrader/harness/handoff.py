"""The handoff file and the checks it must pass. A file that fails any check is not handed over."""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Literal

import psycopg
import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from qtrader.harness.reports import REPORTS
from qtrader.tools import bars as price_history


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Either stored prices (market, symbol, interval, bar count) or a stored page the agent was shown.
    source: str = Field(pattern=r"^(bars:[A-Z_]+:[A-Z0-9&._-]+:1d:\d+|page:[a-z_]+)$")
    as_of: AwareDatetime
    hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class Handoff(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    task_id: str = Field(pattern=r"^T-\d{4}-\d{4,}$")
    from_role: str = Field(alias="from", pattern=r"^[a-z][a-z-]*$")
    to_role: str = Field(alias="to", pattern=r"^[a-z][a-z-]*$")
    status: Literal["ready", "blocked", "needs_decision"]
    output: str | None
    evidence: list[Evidence]
    done_check: str = Field(pattern=r"^(pass|fail: .+)$")
    as_of: AwareDatetime
    expires_at: AwareDatetime
    confidence: float | None = Field(ge=0, le=1)
    open_questions: list[str] | Literal["none"]

    @model_validator(mode="after")
    def _complete(self) -> Handoff:
        if self.expires_at <= self.as_of:
            raise ValueError("expires_at must be after as_of")
        if self.status == "blocked":
            if self.done_check == "pass" or self.open_questions == "none":
                raise ValueError("a blocked handoff must say what failed and what is needed")
            return self
        if not self.evidence:
            raise ValueError("no evidence means no handoff")
        if self.output is None or self.confidence is None:
            raise ValueError("a finished handoff needs an output and a confidence")
        if self.done_check != "pass":
            raise ValueError("a finished handoff must pass its own check")
        if any(e.as_of > self.as_of for e in self.evidence):
            raise ValueError("evidence is newer than as_of, so the analysis used data from the future")
        return self

    def to_yaml(self) -> str:
        return yaml.safe_dump(
            self.model_dump(by_alias=True, mode="json"), sort_keys=False, allow_unicode=True
        )


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _explain(error: ValidationError, what: str) -> list[str]:
    found = []
    for item in error.errors():
        place = ".".join(str(part) for part in item["loc"]) or "file"
        found.append(f"{what}: {place}: {item['msg'].removeprefix('Value error, ')}")
    return found


def check_handoff(
    path: Path, root: Path, now: datetime, connection: psycopg.Connection | None = None
) -> list[str]:
    """Every problem with this handoff. An empty list means it may be passed on.

    With a database connection it also checks that the evidence still matches the stored prices, and that
    neither file changed after it was registered.
    """
    try:
        content = path.read_bytes()
        handoff = Handoff.model_validate(yaml.safe_load(content))
    except OSError as error:
        return [f"handoff cannot be read: {error.strerror}"]
    except yaml.YAMLError as error:
        return [f"handoff is not valid YAML: {str(error).splitlines()[0]}"]
    except ValidationError as error:
        return _explain(error, "handoff")

    problems = []
    if handoff.as_of > now:
        problems.append("as_of is in the future")
    if handoff.expires_at <= now:
        problems.append(f"expired at {handoff.expires_at.isoformat()}")

    output = None
    if handoff.output is not None:
        output, found = _read_output(handoff, root)
        problems += found
    if connection is not None:
        problems += _check_evidence(handoff, connection)
        published = path.resolve().is_relative_to((root / "handoffs").resolve())
        problems += _check_registration(handoff, content, output, connection, published)
    return problems


def _read_output(handoff: Handoff, root: Path) -> tuple[bytes | None, list[str]]:
    relative = PurePosixPath(handoff.output)
    folder = (root / "runs" / handoff.task_id).resolve()
    target = (root / relative).resolve()
    if relative.is_absolute() or not target.is_relative_to(folder):
        return None, [f"output must be inside runs/{handoff.task_id}/"]
    if not target.is_file():
        return None, [f"output {handoff.output} does not exist"]
    content = target.read_bytes()
    report_type = REPORTS.get(handoff.from_role)
    if report_type is None:
        return content, [f"no report format is defined for {handoff.from_role}"]
    try:
        report = report_type.model_validate_json(content)
    except ValidationError as error:
        return content, _explain(error, "output")
    problems = report.problems()
    if report.task_id != handoff.task_id:
        problems.append(f"output belongs to {report.task_id}, not {handoff.task_id}")
    if report.as_of != handoff.as_of:
        problems.append("output and handoff disagree on as_of")
    if report.view.confidence != handoff.confidence:
        problems.append("output and handoff disagree on confidence")
    if report.view.status != handoff.status:
        problems.append("output and handoff disagree on status")
    prefixes = (f"bars:{report.market}:{report.symbol}:", "page:")
    if not all(e.source.startswith(prefixes) for e in handoff.evidence):
        problems.append(f"the evidence is not about {report.symbol}")
    return content, problems


def _check_evidence(handoff: Handoff, connection: psycopg.Connection) -> list[str]:
    problems = []
    for item in handoff.evidence:
        if item.source.startswith("page:"):
            digest = item.hash.removeprefix("sha256:")
            page = connection.execute(
                "SELECT name, content FROM desk.pages WHERE sha256 = %s", (digest,)
            ).fetchone()
            if page is None or f"page:{page['name']}" != item.source:
                problems.append(f"evidence {item.source} is not among the stored pages")
            elif sha256(page["content"].encode()) != digest:
                problems.append(f"evidence {item.source} was changed after it was stored")
            continue
        _, market, symbol, _, count = item.source.split(":")
        try:
            instrument = price_history.find_instrument(connection, market, symbol)
        except price_history.DataProblem as problem:
            problems.append(str(problem))
            continue
        history = price_history.load_bars(connection, instrument["id"], item.as_of, int(count))
        if price_history.fingerprint(history) != item.hash:
            problems.append(f"evidence {item.source} does not match the stored prices")
    return problems


def _check_registration(
    handoff: Handoff, content: bytes, output: bytes | None, connection: psycopg.Connection, published: bool
) -> list[str]:
    row = connection.execute(
        "SELECT sha256, output_sha256 FROM desk.handoffs WHERE task_id = %s AND from_role = %s",
        (handoff.task_id, handoff.from_role),
    ).fetchone()
    if row is None:
        return ["the harness never registered this handoff"] if published else []
    problems = []
    if row["sha256"] != sha256(content):
        problems.append("the handoff file was changed after it was registered")
    if output is not None and row["output_sha256"] != sha256(output):
        problems.append("the output file was changed after it was registered")
    return problems
