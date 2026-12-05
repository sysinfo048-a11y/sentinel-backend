"""Runtime-tunable policy. The settings screen writes here; the detector and the
collector read here. Defaults come from env so a fresh deploy behaves the same.
"""
from config import settings

SENSITIVITY_THRESHOLD = {"strict": 70.0, "standard": 75.0, "relaxed": 85.0}


class Runtime:
    def __init__(self) -> None:
        self.auto_approve: bool = False          # autonomous mode
        self.require_approval: bool = True       # human gate for high-risk actions
        self.sensitivity: str = "standard"
        self.mem_warn_pct: float = float(settings.mem_warn_pct)

    def set_sensitivity(self, value: str) -> None:
        if value not in SENSITIVITY_THRESHOLD:
            return
        self.sensitivity = value
        self.mem_warn_pct = SENSITIVITY_THRESHOLD[value]

    @property
    def autonomous(self) -> bool:
        """Auto-execute only when autonomous mode is on AND the human gate is off."""
        return self.auto_approve and not self.require_approval


runtime = Runtime()
