"""``python -m shiftbox`` 等价于启动图形入口。"""

from .web import main

if __name__ == "__main__":
    raise SystemExit(main())
