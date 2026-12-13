"""计算进度与中断（ADR-0235，对标清单 H7）。

计算模块在长循环里调 `tick(i, n, text)`；没装钩子时几乎不花时间（只看一个线程局部变量）。界面用 `reporting(hook)` 装钩子：
钩子拿到 (0–1 的进度或 None, 说明)，可以刷新进度条、处理界面事件；用户点了“取消”，钩子抛 `Cancelled`，计算从当前循环退出。
`Cancelled` 不是 ValueError：各模块“坏输入 → 计算失败”的捕获不会把它吞掉，一直抛到界面；CAM 工作台的撤销步骤（ADR-0234）随之整步撤回。

钩子按线程装（threading.local）：后台线程里的计算只报给那个线程装的钩子。
"""

from __future__ import annotations

import contextlib
import threading
import time

_local = threading.local()
MIN_INTERVAL_S = 0.05            # 两次调用钩子至少隔这么久（循环很密时不拖慢计算）


class Cancelled(Exception):
    """用户取消了计算"""


@contextlib.contextmanager
def reporting(hook):
    """在这个线程里装进度钩子 hook(frac, text)；可以嵌套，退出时恢复外层的"""
    old = getattr(_local, "state", None)
    _local.state = {"hook": hook, "t": 0.0, "stage": None, "span": (0.0, 1.0)}
    try:
        yield
    finally:
        _local.state = old


@contextlib.contextmanager
def stage(text: str, lo: float = 0.0, hi: float = 1.0):
    """一个阶段：里面的 tick 进度换算到 [lo, hi] 区间，说明前面加上阶段名"""
    st = getattr(_local, "state", None)
    if st is None:
        yield
        return
    old = st["stage"], st["span"]
    a, b = st["span"]
    st["stage"], st["span"] = text, (a + (b - a) * lo, a + (b - a) * hi)
    try:
        _call(st, 0.0, None, force=True)
        yield
    finally:
        st["stage"], st["span"] = old


def _call(st, frac, text, force=False):
    now = time.monotonic()
    if not force and now - st["t"] < MIN_INTERVAL_S:
        return
    st["t"] = now
    a, b = st["span"]
    f = None if frac is None else a + (b - a) * min(max(frac, 0.0), 1.0)
    parts = [x for x in (st["stage"], text) if x]
    st["hook"](f, "：".join(parts))


def tick(i: int | None = None, n: int | None = None, text: str | None = None) -> None:
    """长循环里每一步调一次：第 i 步（共 n 步）。钩子可能抛 Cancelled"""
    st = getattr(_local, "state", None)
    if st is None:
        return
    _call(st, (i / n) if (i is not None and n) else None, text)


def active() -> bool:
    return getattr(_local, "state", None) is not None
