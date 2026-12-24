#!/usr/bin/env python3
"""松果 CAM 桌面入口。只在用户点击后显示菜单。"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.umask(0o077)
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

if __name__ == "__main__":
    from xiaosong.menu import main

    raise SystemExit(main())
