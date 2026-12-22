"""ACC 独立 API Agent 的上下文预算与压缩（从 minimal-agent-runtime/app/agent/context.py 移植，纯标准库）。

策略（顺序固定）：
1. 按每条 user 消息切成 turn，assistant tool_calls 与其 tool 结果不会拆开；
2. 从新到旧保留 turn，直到消息数或 token 预算用尽；最新一轮永远完整保留；
3. 被挤掉的旧轮压成每条一行的规则摘要，不额外调用模型；
4. 保留轮里的超长 tool 结果截断；
5. 发给模型前去掉 reasoning/reasoning_content 字段（持久化里保留，便于排查）。

只生成“发给模型的消息副本”，不修改持久化的 transcript。
"""
from __future__ import annotations

import os
import re

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_MESSAGE_OVERHEAD_TOKENS = 4


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk
    return cjk + (other + 3) // 4


def _clip(text, limit: int) -> str:
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    if limit <= 3:
        return collapsed[:limit]
    return collapsed[: limit - 3] + "..."


def _strip_reasoning(message: dict) -> dict:
    return {k: v for k, v in message.items() if k not in ("reasoning", "reasoning_content")}


def _group_turns(history: list) -> list:
    turns: list = []
    current: list = []
    for message in history:
        if message.get("role") == "user":
            if current:
                turns.append(current)
            current = [message]
        elif current:
            current.append(message)
    if current:
        turns.append(current)
    return turns


def _message_tokens(message: dict) -> int:
    parts = [str(message.get("content") or "")]
    for call in message.get("tool_calls") or []:
        function = call.get("function", {}) if isinstance(call, dict) else {}
        parts.append(str(function.get("name", "")))
        parts.append(str(function.get("arguments", "")))
    return estimate_tokens("\n".join(parts)) + _MESSAGE_OVERHEAD_TOKENS


def _truncate_tool_content(messages: list, max_chars: int) -> tuple[list, int]:
    truncated = 0
    result = []
    for message in messages:
        if message.get("role") == "tool":
            content = str(message.get("content") or "")
            if len(content) > max_chars:
                trimmed = dict(message)
                trimmed["content"] = content[:max_chars] + "... [truncated]"
                result.append(trimmed)
                truncated += 1
                continue
        result.append(message)
    return result, truncated


def _summarize_turns(turns: list, summary_max_chars: int) -> str | None:
    lines = []
    for turn in turns:
        user_text = ""
        assistant_text = ""
        tool_notes: list = []
        for message in turn:
            role = message.get("role")
            content = str(message.get("content") or "")
            if role == "user":
                user_text = _clip(content, 120)
            elif role == "assistant":
                for call in message.get("tool_calls") or []:
                    function = call.get("function", {}) if isinstance(call, dict) else {}
                    tool_notes.append(
                        f"{function.get('name')}({_clip(str(function.get('arguments') or ''), 60)})"
                    )
                if content.strip():
                    assistant_text = _clip(content, 140)
            elif role == "tool":
                tool_notes.append(f"result: {_clip(content, 100)}")
        parts = []
        if user_text:
            parts.append(f"User: {user_text}")
        if assistant_text:
            parts.append(f"Assistant: {assistant_text}")
        if tool_notes:
            parts.append("Tools: " + "; ".join(tool_notes))
        if parts:
            lines.append("- " + " | ".join(parts))
    if not lines:
        return None

    header = "以下为较早轮次的压缩摘要（为控制上下文预算已省略原始消息）："
    budget = max(summary_max_chars - len(header) - 2, 0)
    kept: list = []
    clipped = False
    for line in reversed(lines):
        if len(line) + 1 > budget:
            if not kept and budget > 8:
                kept.append(line[: budget - 4] + "...")
                clipped = True
            break
        kept.append(line)
        budget -= len(line) + 1
    kept.reverse()
    if not clipped and len(kept) < len(lines):
        kept.insert(0, "- ...")
    return header + "\n" + "\n".join(kept)


def config_from_env() -> dict:
    def _int(name: str, default: int) -> int:
        try:
            value = int(os.environ.get(name, str(default)))
        except (TypeError, ValueError):
            return default
        return max(1, value)
    return {
        "max_messages": _int("ACC_AGENT_MAX_CONTEXT_MESSAGES", 20),
        "max_tokens": _int("ACC_AGENT_MAX_CONTEXT_TOKENS", 3000),
        "max_tool_content_chars": _int("ACC_AGENT_MAX_TOOL_RESULT_CHARS", 1200),
        "summary_max_chars": _int("ACC_AGENT_SUMMARY_MAX_CHARS", 1200),
    }


def build_context(system_prompt: str, history: list, *, max_messages: int = 20, max_tokens: int = 3000,
                  max_tool_content_chars: int = 1200, summary_max_chars: int = 1200) -> tuple[list, dict]:
    """返回 (model_messages, stats)。不修改传入的 history。"""
    if max_messages < 1:
        raise ValueError("max_messages 必须大于 0")
    if max_tokens < 1:
        raise ValueError("max_tokens 必须大于 0")
    cleaned = [_strip_reasoning(m) for m in history]
    turns = _group_turns(cleaned)
    fixed_tokens = estimate_tokens(system_prompt) + _MESSAGE_OVERHEAD_TOKENS
    history_budget = max(max_tokens - fixed_tokens, 0)

    selected_turns: list = []
    selected_count = 0
    selected_tokens = 0
    older_turns: list = []
    for index in range(len(turns) - 1, -1, -1):
        turn = turns[index]
        is_newest = index == len(turns) - 1
        turn_count = len(turn)
        turn_tokens = sum(_message_tokens(m) for m in turn)
        fits_messages = selected_count + turn_count <= max_messages
        fits_tokens = selected_tokens + turn_tokens <= history_budget
        if not is_newest and (not fits_messages or not fits_tokens):
            older_turns = turns[: index + 1]
            break
        selected_turns.append(turn)
        selected_count += turn_count
        selected_tokens += turn_tokens
    selected_turns.reverse()

    summary = _summarize_turns(older_turns, summary_max_chars) if older_turns else None
    dropped_messages = sum(len(t) for t in older_turns)
    selected_messages = [m for t in selected_turns for m in t]
    selected_messages, truncated = _truncate_tool_content(selected_messages, max_tool_content_chars)

    messages = [{"role": "system", "content": system_prompt}]
    if summary:
        messages.append({"role": "system", "content": summary})
    messages.extend(selected_messages)
    stats = {
        "message_count": len(messages),
        "history_count": len(selected_messages),
        "dropped_messages": dropped_messages,
        "summarized_turns": len(older_turns),
        "truncated_messages": truncated,
        "token_estimate": sum(_message_tokens(m) for m in messages),
        "compressed": bool(older_turns) or truncated > 0,
    }
    return messages, stats