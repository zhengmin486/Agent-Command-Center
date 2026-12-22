#!/usr/bin/env python3
"""零安装入口：在仓库根运行 `python -m acc ...`，转发到 prototype/acc.py。"""
import os
import runpy
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
_PROTO = os.path.join(_ROOT, "prototype")
if _PROTO not in sys.path:
    sys.path.insert(0, _PROTO)
runpy.run_path(os.path.join(_PROTO, "acc.py"), run_name="__main__")