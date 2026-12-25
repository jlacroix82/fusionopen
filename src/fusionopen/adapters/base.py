from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..config import Config, Worker


@dataclass
class Result:
    worker: str
    ok: bool
    output: str
    rate_limited: bool = False
    exit_code: int | None = None
    meta: dict = field(default_factory=dict)
    trace_id: int | None = None


def run_worker(cfg: Config, worker: Worker, prompt: str, workdir: Path | None,
               readonly: bool = False) -> Result:
    if worker.type == "cli" and worker.transport == "acp":
        from .acp_client import run_acp
        return run_acp(worker, prompt, workdir, readonly=readonly)
    if worker.type == "cli":
        from .cli_agent import run_cli
        return run_cli(worker, prompt, workdir, readonly=readonly)
    from .api_model import complete
    return complete(cfg, worker, prompt)
