"""The result of one run. The host writes it, an agent never does."""

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

# "failed": the agent ran but gave nothing usable. "error": the infrastructure failed,
# so the same step can be repeated later.
Status = Literal["ok", "failed", "rejected", "timeout", "limit", "error"]


class Usage(BaseModel):
    """What one run used. None means that the agent did not report it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cost_usd: float | None
    # With the cached tokens.
    input_tokens: int | None
    output_tokens: int | None
    # The used share, 0..1, of each limit window of the subscription.
    limits: dict[str, float]
    # When each window of `limits` resets, in UTC. A window without an entry has an
    # unknown time. The default is for records from before this field.
    limit_resets: dict[str, datetime] = {}


class Artifact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: str
    role: str
    base_ref: str
    status: Status
    branch: str | None
    commits: list[str]
    changed_paths: list[str]
    summary: str
    started_at: datetime
    duration_s: float
    peak_memory_mb: int | None
    # The defaults are for artifacts from before these fields.
    # When the reached limit resets, in UTC.
    resets_at: datetime | None = None
    usage: Usage | None = None
    # Why the sandbox is still there. Artifacts from before this field have no such key.
    cleanup_error: str | None = None
    # What really ran. A role file can change later, so nobody can learn it from there.
    agent: str | None = None
    model: str | None = None
    effort: str | None = None
    # Only for a shell role, its task is a command.
    command: str | None = None
    # The commit that the agent got, and the tip of `branch`.
    input_sha: str | None = None
    output_sha: str | None = None
    # The CPU time, and the time in which at least one process waited for a CPU. Both
    # are of the whole sandbox with its start, in microseconds.
    cpu_time_us: int | None = None
    cpu_wait_us: int | None = None

    def save(self, folder: Path) -> None:
        # A crash in the middle must not leave a half of the file.
        draft = folder / "artifact.json.tmp"
        draft.write_text(self.model_dump_json(indent=2) + "\n")
        draft.replace(folder / "artifact.json")
