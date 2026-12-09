"""讓測試能 import ``pr_autopilot``（位於 scripts/）與同目錄的 fakes／harness。"""

import sys
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
for _path in (_TESTS.parent, _TESTS):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
