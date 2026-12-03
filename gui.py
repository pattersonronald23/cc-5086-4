#!/usr/bin/env python3
"""独立图形入口：启动顺序换挡项目的浏览器图形界面。

用法：
    python3 gui.py                 # 默认 127.0.0.1:8765，自动打开浏览器
    python3 gui.py --port 9000 --no-browser
"""

import sys

from shiftbox.web import main

if __name__ == "__main__":
    sys.exit(main())
