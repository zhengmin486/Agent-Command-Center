#!/usr/bin/env python3
"""ACC v0.5 本地桌面执行器（运行在 PC 上，只有通过 ACC 审批才执行白名单动作）。

设计：
- 复用开源库，不自己写底层输入：
  - pywinauto（BSD-3-Clause）：Windows UI 自动化 / 鼠标键盘；
  - Pillow（HPND）：桌面截图；
  - pywin32（PSF）：剪贴板。
- 不执行任意 shell / 可执行文件；只支持固定白名单：
  desktop.screenshot / desktop.click / desktop.type_text / desktop.press_key
- 所有动作参数必须已写入 approvals.payload 并参与动作指纹；执行前由 acc.py 校验。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

ALLOWED_ACTIONS = ("desktop.screenshot", "desktop.click", "desktop.type_text", "desktop.press_key")


def _screen_size():
    from PIL import ImageGrab
    return ImageGrab.grab().size


def _need_int(payload, key):
    v = payload.get(key)
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError(f"参数 {key} 必须是整数。")
    return v


def _screenshot(payload, workdir: Path, run_id: str):
    from PIL import ImageGrab
    w, h = _screen_size()
    region = payload.get("region")
    if region is not None:
        if not (isinstance(region, list) and len(region) == 4 and all(isinstance(x, int) and not isinstance(x, bool) for x in region)):
            raise ValueError("region 必须是 [left, top, right, bottom] 四个整数。")
        left, top, right, bottom = region
        if not (0 <= left < right <= w and 0 <= top < bottom <= h):
            raise ValueError(f"region 超出屏幕范围 {w}x{h}。")
        img = ImageGrab.grab(bbox=(left, top, right, bottom))
    else:
        img = ImageGrab.grab()
    out_path = workdir / f"{run_id}-screenshot.png"
    img.save(out_path)
    return {
        "result": {"width": img.width, "height": img.height, "screen": [w, h], "region": region},
        "output_path": str(out_path),
    }


def _click(payload, workdir: Path, run_id: str):
    from pywinauto import mouse
    w, h = _screen_size()
    x = _need_int(payload, "x")
    y = _need_int(payload, "y")
    if not (0 <= x < w and 0 <= y < h):
        raise ValueError(f"点击坐标 ({x},{y}) 超出屏幕范围 {w}x{h}。")
    button = payload.get("button", "left")
    if button not in ("left", "right", "middle"):
        raise ValueError("button 只能是 left / right / middle。")
    double = bool(payload.get("double", False))
    if double:
        mouse.double_click(button=button, coords=(x, y))
    else:
        mouse.click(button=button, coords=(x, y))
    return {"result": {"x": x, "y": y, "button": button, "double": double}}


def _set_clipboard_text(text: str):
    import win32clipboard
    import win32con
    last = None
    for _ in range(10):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
                return
            finally:
                win32clipboard.CloseClipboard()
        except Exception as e:  # 剪贴板可能被其它进程短暂占用
            last = e
            time.sleep(0.05)
    raise RuntimeError(f"设置剪贴板失败：{last}")


def _get_clipboard_text():
    import win32clipboard
    import win32con
    try:
        win32clipboard.OpenClipboard()
        try:
            return win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        return None


def _type_text(payload, workdir: Path, run_id: str):
    from pywinauto.keyboard import send_keys
    text = payload.get("text")
    if not isinstance(text, str):
        raise ValueError("text 必须是字符串。")
    if len(text) > 2000:
        raise ValueError("text 过长（最多 2000 字符）。")
    old = _get_clipboard_text()
    _set_clipboard_text(text)
    try:
        send_keys("^v", pause=0.02)
        time.sleep(0.25)
    finally:
        if old is not None:
            try:
                _set_clipboard_text(old)
            except Exception:
                pass
    return {"result": {"chars": len(text)}}


def _press_key(payload, workdir: Path, run_id: str):
    from pywinauto.keyboard import send_keys
    keys = payload.get("keys")
    if not isinstance(keys, str) or not (1 <= len(keys) <= 128):
        raise ValueError("keys 必须是 1–128 字符的 pywinauto 按键串（例如 '{ENTER}' 或 '^s'）。")
    send_keys(keys)
    return {"result": {"keys": keys}}


def execute(action: str, payload: dict, workdir: str = ".", run_id: str = "run"):
    """执行一个已通过 ACC 审批的 desktop.* 动作；返回 {result, output_path?}。"""
    if action not in ALLOWED_ACTIONS:
        raise ValueError(f"不允许的动作：{action}")
    if not isinstance(payload, dict):
        raise ValueError("payload 必须是 JSON 对象。")
    out_dir = Path(workdir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if action == "desktop.screenshot":
        return _screenshot(payload, out_dir, run_id)
    if action == "desktop.click":
        return _click(payload, out_dir, run_id)
    if action == "desktop.type_text":
        return _type_text(payload, out_dir, run_id)
    if action == "desktop.press_key":
        return _press_key(payload, out_dir, run_id)
    raise ValueError(f"未实现的动作：{action}")


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 4:
        print("用法：python acc_executor.py <action> '<payload-json>' <out-dir>", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(execute(sys.argv[1], json.loads(sys.argv[2]), sys.argv[3]), ensure_ascii=False, indent=2))