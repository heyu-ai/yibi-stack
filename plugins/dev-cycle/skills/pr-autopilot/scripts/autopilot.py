#!/usr/bin/env python3
"""PR autopilot 的入口：不論從哪個目錄、經過哪個 symlink 呼叫，都能 import 同目錄的套件。"""

import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from pr_autopilot.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
