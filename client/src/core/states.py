"""Состояния ассистента — общие с сервером, живут в пакете ~/robot/protocol."""

from __future__ import annotations

import os
import sys
from pathlib import Path

PROTOCOL_ROOT = Path(os.environ.get("VASYA_ROOT", Path(__file__).resolve().parents[3]))
if str(PROTOCOL_ROOT) not in sys.path:
    sys.path.append(str(PROTOCOL_ROOT))

from protocol.states import AssistantState  # noqa: E402

__all__ = ["AssistantState"]
