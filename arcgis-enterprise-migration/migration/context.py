"""What every step receives from the runner."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List

from .config import Config
from .state import RunState


@dataclass
class StepContext:
    cfg: Config
    state: RunState
    logger: logging.Logger
    run_id: str
    dry_run: bool = False
    force: bool = False           # redo items that already finished
    only: List[str] = field(default_factory=list)  # glob filters on item ids

    def should_skip(self, step: str, item_id: str) -> bool:
        """True when an earlier run already finished this item."""
        return (not self.force) and self.state.is_finished_ok(step, item_id)
