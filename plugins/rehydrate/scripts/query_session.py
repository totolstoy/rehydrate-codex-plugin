#!/usr/bin/env python3

"""Produce bounded, safe projections of a Codex session transcript."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any, Iterable, Iterator

if __name__ == "__main__":
    # An installed plugin may be on a read-only volume.
    sys.dont_write_bytecode = True

try:
    if not Path(__file__).with_name("codex_history.py").is_file():
        raise ImportError
    from codex_history import NativeUnavailable, read_turn
except ImportError:
    # Keep the standalone JSONL helper usable in a partial or older installation.
    class NativeUnavailable(Exception):
        pass

    def read_turn(*_args: Any) -> list[dict[str, Any]]:
        raise NativeUnavailable("adapter_unavailable")


VISIBLE_BLOCK_TYPES = {"input_text", "output_text", "text"}
HIDDEN_KEYS = {
    "encrypted_content",
    "reasoning",
    "reasoning_summary",
    "replacement_history",
    "internal_chat_message_metadata_passthrough",
}
SECRET_KEYS = {
    "api_key",
    "apikey",
    "auth",
    "authorization",
    "bearer",
    "cookie",
    "credential",
    "credentials",
    "oauth2_bearer",
    "pass",
    "password",
    "proxy_user",
    "set_cookie",
    "secret",
    "token",
    "userpwd",
    "access_key_id",
}
SECRET_KEY_PARTS = {
    "authorization",
    "bearer",
    "cookie",
    "credential",
    "credentials",
    "pass",
    "passwd",
    "password",
    "secret",
    "token",
    "userpwd",
}
NON_SECRET_KEY_SUFFIXES = {
    "count",
    "enabled",
    "kind",
    "mode",
    "name",
    "status",
    "type",
}
WRAPPER_PREFIXES = (
    "<app-context",
    "<environment_context",
    "<permissions instructions",
    "<plugins_instructions",
    "<rehydrate-trigger",
    "<rehydrate-runtime",
    "<skill>",
    "<recommended_plugins>",
    "<skills_instructions",
)
MAX_OUTPUT_BYTES = 16_000
MAX_SEARCH_TERMS = 8
MAX_TERM_CHARS = 256
MAX_SANITIZE_DEPTH = 64
QUERY_SCRIPT_NAMES = ("query_session.py", "query-session.py")
QUERY_COMMANDS = ("outline", "slice", "search", "show", "recall")
NATIVE_HISTORY_READER = "mcp__codex_app__read_thread"
OUTPUT_CONTROL_CONTRACTS = {
    "recall": {"limit": (1, 12, 32), "preview-chars": (40, 240, 500)},
    "outline": {"limit": (1, 24, 64), "preview-chars": (40, 120, 320)},
    "slice": {"limit": (1, 24, 32), "preview-chars": (40, 240, 500)},
    "search": {"limit": (1, 4, 12), "preview-chars": (40, 160, 400)},
    "show": {"limit": (1, 8, 12), "preview-chars": (80, 1_000, 2_000)},
}
HISTORY_PARSER_RE = re.compile(
    r"(?i)(?:\b(?:awk|bat|cat|findstr|gc|get-content|grep|head|jq|less|more|node|perl"
    r"|python(?:3(?:\.[0-9]+)?)?|rg|ruby|sed|sls|tail|type)\b"
    r"|convertfrom-json|decode_json|json\.loads|json\.parse"
    r"|json(?:document|node)\]\s*::\s*parse|jsonserializer\]\s*::\s*deserialize"
    r"|select-string)"
)
# Leave values unconsumed so nested executable template expressions remain searchable.
JS_COMMAND_FIELD_RE = re.compile(
    r"(?i)(?<![\w$])(?:\"(?:cmd|command|script)\"|'(?:cmd|command|script)'|cmd|command|script)"
    r"\s*(?P<colon>:)\s*"
)
JS_STRING_LITERAL_RE = re.compile(
    r"(?s)\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"
)

ENCRYPTED_RE = re.compile(r"\bgAAAAA[A-Za-z0-9_-]{40,}\b")
PEM_RE = re.compile(
    r"-----BEGIN [^-\r\n]+-----.*?-----END [^-\r\n]+-----",
    re.DOTALL,
)
TOKEN_RES = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[opsu]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[A-Z0-9]{16}\b"),
)
TOKEN_MARKERS = (
    ("sk-", TOKEN_RES[0]),
    ("ghp_", TOKEN_RES[1]),
    ("gho_", TOKEN_RES[1]),
    ("ghs_", TOKEN_RES[1]),
    ("ghu_", TOKEN_RES[1]),
    ("github_pat_", TOKEN_RES[2]),
    ("AKIA", TOKEN_RES[3]),
)
GENERIC_KEY_PATTERN = r"[A-Za-z][A-Za-z0-9_.-]{0,127}"
SECRET_ASSIGN_RE = re.compile(
    rf"""
    (?<![A-Za-z0-9_])
    (?P<prefix>
        (?P<option>--|/|-)?["']?(?P<key>{GENERIC_KEY_PATTERN})["']?
        \s*(?::=|=>|:|=)\s*
    )
    (?:
        (?P<double>"(?:\\.|[^"\\])*")
        |(?P<single>'(?:\\.|[^'\\])*')
        |(?P<scheme>(?:basic|bearer|digest|negotiate)\s+[^\s,;]+)
        |(?P<unquoted>[^\s,;"']+)
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)
USERINFO_ASSIGN_RE = re.compile(
    r"""
    (?<![A-Za-z0-9_])
    (?P<prefix>(?P<option>--|/|-)?["']?(?P<key>user)["']?\s*(?::=|=>|:|=)\s*)
    (?:
        (?P<double>"(?:\\.|[^"\\])*")
        |(?P<single>'(?:\\.|[^'\\])*')
        |(?P<scheme>(?:basic|bearer|digest|negotiate)\s+[^\s,;]+)
        |(?P<unquoted>[^\s,;"']+)
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)
SPACE_SECRET_RE = re.compile(
    rf"""
    (?<!\S)
    (?P<prefix>
        (?P<key>
            (?:[A-Za-z0-9]+[._-])*
            (?:
                api[._-]?key|access[._-]?key(?:[._-]?id)?|auth(?:orization)?|bearer|
                credential(?:s)?|oauth2[._-]?bearer|pass(?:wd|word)?|private[._-]?key|
                secret|token|userpwd
            )
        )
        \s+(?:=>\s*)?
    )
    (?:
        (?P<double>"(?:\\.|[^"\\])*")
        |(?P<single>'(?:\\.|[^'\\])*')
        |(?P<scheme>(?:basic|bearer|digest|negotiate)\s+[^\s,;]+)
        |(?P<unquoted>[^\s,;]+)
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)
CLI_SECRET_RE = re.compile(
    rf"""
    (?<!\S)
    (?P<prefix>(?:--|/|-)(?P<key>{GENERIC_KEY_PATTERN})\s+)
    (?:
        (?P<double>"(?:\\.|[^"\\])*")
        |(?P<single>'(?:\\.|[^'\\])*')
        |(?P<unquoted>[^\s,;]+)
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)
URI_CREDENTIAL_RE = re.compile(
    r"(?i)(?P<scheme>(?:\b[a-z][a-z0-9+.-]*:)?//)[^/@\s]+@"
)
COOKIE_HEADER_RE = re.compile(
    r"(?i)\b(?P<prefix>(?:set-cookie|cookie)\s*:\s*)[^\r\n]+"
)
CLI_COMBINED_SECRET_KEYS = {"oauth2_bearer", "proxy_user", "user", "userpwd"}
CURL_CREDENTIAL_RE = re.compile(
    r"(?<!\S)(?P<prefix>-[uU]\s*)(?P<value>[^\s,;]*:[^\s,;]*)"
)
PASS_KEY_GATE_RE = re.compile(
    r"(?i)(?:^|[^A-Za-z0-9_])(?:[A-Za-z0-9_.-]*[._-])?pass\s*(?:[:=]|\s)"
)
OPAQUE_CELL_HANDLE = r"([A-Za-z0-9][A-Za-z0-9._:-]{0,127})"
CELL_HANDLE_RES = (
    re.compile(rf"(?i)\bcell\s+id\s+{OPAQUE_CELL_HANDLE}\b"),
    re.compile(rf"(?i)[\"']?cell_id[\"']?\s*[:=]\s*[\"']?{OPAQUE_CELL_HANDLE}"),
)
SESSION_HANDLE_RE = re.compile(
    r"(?i)[\"']?session_id[\"']?\s*[:=]\s*[\"']?([0-9]+)(?![A-Za-z0-9_.:-])"
)
SECRET_TEXT_MARKERS = (
    "api-key",
    "api_key",
    "apikey",
    "auth",
    "authorization",
    "bearer",
    "cookie",
    "credential",
    "passwd",
    "password",
    "secret",
    "token",
    "access-key",
    "access_key",
    "accesskey",
    "private-key",
    "private_key",
    "privatekey",
    "userpwd",
)
WHITESPACE_RE = re.compile(r"\s+")
RUNNING_STATUSES = {
    "in_progress",
    "incomplete",
    "paused",
    "pending",
    "processing",
    "queued",
    "requires_action",
    "running",
    "started",
}
FAILED_STATUSES = {
    "aborted",
    "canceled",
    "cancelled",
    "error",
    "failed",
    "failure",
    "rejected",
    "expired",
    "timed_out",
    "timeout",
}
SUCCEEDED_STATUSES = {"success", "succeeded"}


OMITTED = object()


@dataclass
class Record:
    line: int
    timestamp: str
    kind: str
    source: str
    text: str = ""
    role: str = ""
    name: str = ""
    call_id: str = ""
    record_id: str = ""
    turn_id: str = ""
    phase: str = ""
    status: str = ""
    window: int = 0
    aliases: list[int] = field(default_factory=list)
    handles: list[str] = field(default_factory=list)
    query_action: bool = False
    mirror_hash: str = ""
    input_incomplete: bool = False


@dataclass
class LoadedSession:
    records: list[Record]
    malformed_lines: list[int]
    skipped_invalid_utf8: list[int]
    history_end: int | None = None
    target_thread_id: str | None = None

    @property
    def incomplete(self) -> bool:
        return bool(
            self.malformed_lines
            or self.skipped_invalid_utf8
            or any(record.input_incomplete for record in self.records)
        )


class UnionFind:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, value: int) -> int:
        while self.parent[value] != value:
            self.parent[value] = self.parent[self.parent[value]]
            value = self.parent[value]
        return value

    def union(self, left: int, right: int) -> None:
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root != right_root:
            self.parent[right_root] = left_root


def redact_text(text: str) -> str:
    if "gAAAAA" in text:
        text = ENCRYPTED_RE.sub("[REDACTED_ENCRYPTED]", text)
    if "-----BEGIN " in text:
        text = PEM_RE.sub("[REDACTED_PEM]", text)
    for marker, pattern in TOKEN_MARKERS:
        if marker in text:
            text = pattern.sub("[REDACTED_TOKEN]", text)
    if "//" in text and "@" in text:
        text = URI_CREDENTIAL_RE.sub(
            lambda match: f"{match.group('scheme')}[REDACTED]@",
            text,
        )
    if "cookie:" in text.casefold():
        text = COOKIE_HEADER_RE.sub(
            lambda match: f"{match.group('prefix')}[REDACTED]",
            text,
        )
    has_assignment = ":" in text or "=" in text
    has_cli_option = (
        "--" in text
        or " -" in text
        or " /" in text
        or text.startswith(("-", "/"))
    )
    lowered = text.casefold()
    has_curl_secret = "curl" in lowered and CURL_CREDENTIAL_RE.search(text) is not None
    has_pass_key = "pass" in lowered and PASS_KEY_GATE_RE.search(text) is not None
    has_userinfo_assignment = (
        "user" in lowered and has_assignment and ":" in text
    )
    has_combined_cli_secret = any(
        hint in lowered
        for hint in (
            "--oauth2-bearer ",
            "--oauth2-bearer=",
            "--proxy-user ",
            "--proxy-user=",
            "--user ",
            "--user=",
            "--userpwd ",
            "--userpwd=",
            " /user ",
        )
    ) or lowered.startswith("/user ")
    has_secret_marker = any(marker in lowered for marker in SECRET_TEXT_MARKERS)
    has_space_secret = (
        has_secret_marker or has_pass_key
    ) and SPACE_SECRET_RE.search(text) is not None
    if not (
        has_secret_marker
        or has_combined_cli_secret
        or has_curl_secret
        or has_pass_key
        or has_space_secret
        or has_userinfo_assignment
    ):
        return text

    def replacement(match: re.Match[str]) -> str:
        if match.group("double") is not None:
            value = '"[REDACTED]"'
        elif match.group("single") is not None:
            value = "'[REDACTED]'"
        else:
            value = "[REDACTED]"
        return f"{match.group('prefix')}{value}"

    def replace_assignment(match: re.Match[str]) -> str:
        option = match.groupdict().get("option")
        key = normalize_key(match.group("key"))
        raw_value = next(
            (
                match.group(name)
                for name in ("double", "single", "scheme", "unquoted")
                if match.groupdict().get(name) is not None
            ),
            "",
        )
        if not is_secret_key(key) and not (
            option and key in CLI_COMBINED_SECRET_KEYS
        ) and not (key == "user" and ":" in raw_value):
            return match.group(0)
        return replacement(match)

    def replace_cli(match: re.Match[str]) -> str:
        key = normalize_key(match.group("key"))
        if not is_secret_key(key) and key not in CLI_COMBINED_SECRET_KEYS:
            return match.group(0)
        return replacement(match)

    if has_assignment:
        text = SECRET_ASSIGN_RE.sub(replace_assignment, text)
    if has_userinfo_assignment:
        text = USERINFO_ASSIGN_RE.sub(replace_assignment, text)
    if has_cli_option:
        text = CLI_SECRET_RE.sub(replace_cli, text)
    if has_curl_secret:
        text = CURL_CREDENTIAL_RE.sub(
            lambda match: f"{match.group('prefix')}[REDACTED]",
            text,
        )
    if has_space_secret:
        text = SPACE_SECRET_RE.sub(replacement, text)
    return text


def compact_whitespace(text: str) -> str:
    return WHITESPACE_RE.sub(" ", text).strip()


def visible_blocks(value: Any) -> str | None:
    if not isinstance(value, list):
        return None

    saw_block = False
    texts: list[str] = []
    for item in value:
        if not isinstance(item, dict) or "type" not in item:
            continue
        saw_block = True
        raw_block_type = item.get("type")
        if not isinstance(raw_block_type, str):
            continue
        block_type = normalize_key(raw_block_type)
        if block_type not in VISIBLE_BLOCK_TYPES:
            continue
        text = item.get("text")
        if isinstance(text, str):
            texts.append(text)
    return "\n".join(texts) if saw_block else None


def normalize_key(key: Any) -> str:
    raw = str(key)
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", raw)
    return re.sub(r"[^a-z0-9]+", "_", snake.casefold()).strip("_")


def is_secret_key(key: Any) -> bool:
    normalized = normalize_key(key)
    parts = set(normalized.split("_"))
    if parts and normalized.split("_")[-1] in NON_SECRET_KEY_SUFFIXES:
        return False
    return (
        normalized in SECRET_KEYS
        or bool(parts.intersection(SECRET_KEY_PARTS))
        or normalized.endswith("_auth")
        or normalized.endswith(("api_key", "access_key", "access_key_id", "private_key"))
    )


def is_hidden_key(key: Any) -> bool:
    normalized = normalize_key(key)
    parts = set(normalized.split("_"))
    return normalized in HIDDEN_KEYS or bool(parts.intersection({"encrypted", "reasoning"}))


def sanitize_object(
    value: Any,
    *,
    depth: int = 0,
    incomplete: list[bool] | None = None,
) -> Any:
    if depth >= MAX_SANITIZE_DEPTH:
        if incomplete is not None:
            incomplete[0] = True
        return OMITTED
    if isinstance(value, dict):
        type_fields = [item for key, item in value.items() if normalize_key(key) == "type"]
        if type_fields:
            if len(type_fields) != 1:
                return OMITTED
            block_type = type_fields[0]
            content_field_present = any(
                normalize_key(key)
                in {"content", "data", "delta", "message", "payload", "summary", "text"}
                for key in value
            )
            if not isinstance(block_type, str):
                if content_field_present:
                    return OMITTED
            else:
                normalized_type = normalize_key(block_type)
                type_parts = set(normalized_type.split("_"))
                if normalized_type in VISIBLE_BLOCK_TYPES:
                    text_fields = [
                        item for key, item in value.items() if normalize_key(key) == "text"
                    ]
                    if len(text_fields) != 1 or not isinstance(text_fields[0], str):
                        return OMITTED
                    return {"type": normalized_type, "text": text_fields[0]}
                if type_parts.intersection({"encrypted", "reasoning"}) or content_field_present:
                    return OMITTED
        clean: dict[str, Any] = {}
        for key, item in value.items():
            if is_hidden_key(key):
                continue
            if is_secret_key(key):
                clean[str(key)] = "[REDACTED]"
                continue
            clean_item = sanitize_object(
                item,
                depth=depth + 1,
                incomplete=incomplete,
            )
            if clean_item is not OMITTED:
                clean[str(key)] = clean_item
        return clean
    if isinstance(value, list):
        clean_items = [
            sanitize_object(item, depth=depth + 1, incomplete=incomplete) for item in value
        ]
        return [item for item in clean_items if item is not OMITTED]
    if isinstance(value, str):
        return value
    return value


def safe_tool_text(value: Any) -> tuple[str, bool]:
    incomplete = [False]
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(stripped)
            except (json.JSONDecodeError, TypeError):
                return value, False
            except RecursionError:
                return "[structured tool output omitted: nesting limit]", True
            sanitized = sanitize_object(parsed, incomplete=incomplete)
            if sanitized is OMITTED:
                return "[hidden tool-output block omitted]", incomplete[0]
            return (
                json.dumps(sanitized, ensure_ascii=False, separators=(",", ":")),
                incomplete[0],
            )
        return value, False
    block_text = visible_blocks(value)
    if block_text is not None:
        return block_text, False
    sanitized = sanitize_object(value, incomplete=incomplete)
    if sanitized is OMITTED:
        return "[hidden tool-output block omitted]", incomplete[0]
    return (
        json.dumps(sanitized, ensure_ascii=False, separators=(",", ":")),
        incomplete[0],
    )


def mirror_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def metadata_value(payload: dict[str, Any], key: str) -> str:
    metadata = payload.get("internal_chat_message_metadata_passthrough")
    if isinstance(metadata, dict):
        value = metadata.get(key)
        if isinstance(value, str):
            return value
    return ""


def parse_timestamp(value: str) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def extract_handles(text: str) -> list[str]:
    handles: set[str] = set()
    for pattern in CELL_HANDLE_RES:
        handles.update(f"cell:{match}" for match in pattern.findall(text))
    handles.update(f"session:{match}" for match in SESSION_HANDLE_RE.findall(text))
    native = re.search(r"(?m)^Process running with session ID (\d+)\r?$", text)
    if native:
        handles.add(f"session:{native[1]}")
    return sorted(handles)


def root_json_object(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped.startswith("{"):
        return None
    try:
        value = json.loads(stripped)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def normalized_exit_code(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value.strip()):
        return str(int(value))
    return None


def canonical_status(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    normalized = normalize_key(value)
    if normalized in RUNNING_STATUSES:
        return "running"
    if normalized in FAILED_STATUSES:
        return "failed"
    if normalized in SUCCEEDED_STATUSES:
        return "succeeded"
    if normalized == "completed":
        return "completed"
    return ""


def extract_call_status(text: str, payload_status: Any = None) -> str:
    status = canonical_status(payload_status)
    if status:
        return status
    lowered = text.casefold()
    if "script running with cell id" in lowered:
        return "running"
    if SESSION_HANDLE_RE.search(text) and "write_stdin" in lowered:
        return "running"
    return ""


def extract_status(text: str, payload_status: Any = None) -> str:
    envelope = canonical_status(payload_status)
    if envelope in {"failed", "running"}:
        return envelope

    root = root_json_object(text)
    if root is not None:
        exit_code = normalized_exit_code(root.get("exit_code"))
        if exit_code is not None:
            return f"exit:{exit_code}"
        if bool(root.get("error")) or root.get("is_error") is True or root.get("isError") is True:
            return "failed"
        status = canonical_status(root.get("status"))
        if status:
            return status
        if (
            normalized_exit_code(root.get("session_id")) is not None
            and "chunk_id" in root
            and "wall_time_seconds" in root
        ):
            return "running"
        return envelope

    # Native exec_command envelopes carry the process result before the output body.
    # A quoted exit code inside a tool log must not turn a failed command into a success.
    process = re.match(
        r"\A(?:Chunk ID: [^\r\n]*\r?\n)?(?:Wall time: [^\r\n]*\r?\n)?"
        r"Process (?:exited with code (-?\d+)|running with session ID (\d+))(?:\r?\n|$)", text
    )
    if process:
        return f"exit:{process[1]}" if process[1] is not None else "running"
    lowered = text.casefold()
    if "script running with cell id" in lowered:
        return "running"
    if SESSION_HANDLE_RE.search(text) and (
        "write_stdin" in lowered
        or ("chunk_id" in lowered and "wall_time_seconds" in lowered)
    ):
        return "running"
    # A code-mode completion may contain several tool logs. Only accept the
    # exit code when the entire body is one structured process result.
    header, _, body = text.partition("\n")
    script_completed = header.strip().casefold() == "script completed"
    if script_completed:
        process_result = root_json_object(body)
        if process_result is not None:
            exit_code = normalized_exit_code(process_result.get("exit_code"))
            if exit_code is not None:
                return f"exit:{exit_code}"
    if (
        "error:" in lowered
        or "traceback (most recent call last)" in lowered
        or "failed with http" in lowered
        or "command failed" in lowered
    ):
        return "failed"
    if script_completed:
        return "completed"
    return envelope


def looks_like_wrapper(text: str) -> bool:
    return text.lstrip().casefold().startswith(WRAPPER_PREFIXES) or bool(
        re.match(r"\s*<subagent_notification(?:\s[^>]*|)>", text, re.IGNORECASE)
    )


def command_strings(text: str) -> list[str]:
    root = root_json_object(text)
    commands: list[str] = []
    if root is not None:
        for key, value in root.items():
            if normalize_key(key) not in {"cmd", "command", "script"}:
                continue
            if isinstance(value, str):
                commands.append(value)
            elif isinstance(value, list) and all(isinstance(item, str) for item in value):
                commands.append(" ".join(value))
    if "tools.exec_command" in text.casefold():
        code = javascript_code(text)
        if "tools.exec_command" not in code.casefold():
            return commands or [text]
        for match in JS_COMMAND_FIELD_RE.finditer(text):
            if code[match.start("colon")] != ":":
                continue
            value = JS_STRING_LITERAL_RE.match(text, match.end())
            if value is None:
                continue
            literal = value.group()
            if literal.startswith("`"):
                commands.append(literal[1:-1])
                continue
            try:
                parsed = ast.literal_eval(literal)
            except (SyntaxError, ValueError):
                continue
            if isinstance(parsed, str):
                commands.append(parsed)
    return commands or [text]


def is_helper_invocation(command: str) -> bool:
    def basename(token: str) -> str:
        return token.strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].casefold()

    tokenizations: list[list[str]] = []
    for posix in (True, False):
        try:
            tokens = shlex.split(command, posix=posix)
        except ValueError:
            continue
        if tokens and tokens not in tokenizations:
            tokenizations.append(tokens)

    wrappers = {
        "bash",
        "cmd",
        "cmd.exe",
        "command",
        "env",
        "powershell",
        "powershell.exe",
        "pwsh",
        "sh",
        "time",
        "uv",
        "zsh",
    }
    for tokens in tokenizations:
        first = 0
        while first < len(tokens) and re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[first]
        ):
            first += 1
        if first >= len(tokens):
            continue
        script_indexes = [
            index
            for index, token in enumerate(tokens[:-1])
            if basename(token) in QUERY_SCRIPT_NAMES
            and tokens[index + 1].strip("\"'").casefold()
            in QUERY_COMMANDS
        ]
        if not script_indexes:
            continue
        root = basename(tokens[first])
        if root in QUERY_SCRIPT_NAMES and script_indexes[0] == first:
            return True
        if re.fullmatch(r"(?:python(?:3(?:\.[0-9]+)?)?|py)(?:\.exe)?", root):
            return any(index > first for index in script_indexes)
        if root in wrappers:
            if any(
                any(
                    re.fullmatch(
                        r"(?:python(?:3(?:\.[0-9]+)?)?|py)(?:\.exe)?",
                        basename(token),
                    )
                    for token in tokens[first + 1 : index]
                )
                or index == first + 1
                for index in script_indexes
            ):
                return True
            for token in tokens[first + 1 :]:
                nested = token.strip("\"'")
                if nested != command and any(name in nested.casefold() for name in QUERY_SCRIPT_NAMES):
                    if is_helper_invocation(nested):
                        return True
    return False


def has_transcript_reference(text: str) -> bool:
    lowered = text.casefold()
    return any(
        marker in lowered
        for marker in (
            ".codex/sessions/",
            ".codex\\sessions\\",
            "archived_sessions",
            "codex_thread_id",
            "transcript_path",
        )
    ) or ("rollout-" in lowered and ".jsonl" in lowered)


def is_transcript_reader(command: str) -> bool:
    if HISTORY_PARSER_RE.search(command) is None or not has_transcript_reference(command):
        return False

    def basename(token: str) -> str:
        return token.strip("\"'").replace("\\", "/").rsplit("/", 1)[-1].casefold()

    raw_readers = {"bat", "cat", "gc", "get-content", "head", "less", "more", "tail", "type"}
    search_readers = {
        "awk",
        "convertfrom-json",
        "findstr",
        "grep",
        "jq",
        "perl",
        "rg",
        "ruby",
        "sed",
        "select-string",
        "sls",
    }
    interpreters = {
        "node",
        "powershell",
        "powershell.exe",
        "pwsh",
    }
    wrappers = {"bash", "cmd", "cmd.exe", "sh", "zsh"}

    for posix in (True, False):
        try:
            tokens = shlex.split(command, posix=posix)
        except ValueError:
            continue
        first = 0
        while first < len(tokens) and re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[first]
        ):
            first += 1
        if first >= len(tokens):
            continue
        root = basename(tokens[first])
        if re.fullmatch(r"(?:python(?:3(?:\.[0-9]+)?)?|py)(?:\.exe)?", root):
            return True
        if root in interpreters or root in wrappers:
            return True
        if root in raw_readers and any(
            has_transcript_reference(token) for token in tokens[first + 1 :]
        ):
            return True
        if (
            root in search_readers
            and len(tokens) > first + 1
            and not re.search(r"\s", tokens[-1])
            and has_transcript_reference(tokens[-1])
        ):
            return True
    return False


def javascript_code(text: str) -> str:
    # Preserve offsets while masking literals/comments, but retain template expressions.
    code = [" "] * len(text)
    stack: list[int | None] = [0]  # None: template text; positive: interpolation brace depth.
    index = 0
    while index < len(text):
        char = text[index]
        if stack[-1] is None:
            if char == "\\":
                index += 2
                continue
            if char == "`":
                stack.pop()
            elif text.startswith("${", index):
                stack.append(1)
                index += 2
                continue
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            index += 1
            while index < len(text):
                if text[index] == "\\":
                    index += 2
                elif text[index] == quote:
                    index += 1
                    break
                else:
                    index += 1
            continue
        if char == "`":
            stack.append(None)
        elif text.startswith("//", index) or text.startswith("/*", index):
            is_line = text.startswith("//", index)
            end = text.find("\n" if is_line else "*/", index + 2)
            index = len(text) if end < 0 else end + (1 if is_line else 2)
            continue
        elif stack[-1] and char in "{}":
            stack[-1] += 1 if char == "{" else -1
            if stack[-1] == 0:
                stack.pop()
        else:
            code[index] = char
        index += 1
    return "".join(code)


def native_history_invocation(text: str) -> bool:
    # Recognize static tools.NAME(...) calls, not aliases or dynamic property names.
    if NATIVE_HISTORY_READER not in text:
        return False
    return re.search(r"\btools\." + NATIVE_HISTORY_READER + r"\s*\(", javascript_code(text)) is not None


def looks_like_history_query(text: str) -> bool:
    # Only raw patch input is exempt; quoted patch text can accompany a real query.
    if text.lstrip().casefold().startswith("*** begin patch"):
        return False
    if root_json_object(text) is None and native_history_invocation(text):
        return True
    commands = command_strings(text)
    for command in commands:
        lowered = command.casefold()
        if any(name in lowered for name in QUERY_SCRIPT_NAMES) and is_helper_invocation(command):
            return True
        if is_transcript_reader(command):
            return True
    return False


def make_record(
    line_number: int,
    timestamp: str,
    kind: str,
    source: str,
    text: str = "",
    payload: dict[str, Any] | None = None,
    window: int = 0,
    **values: Any,
) -> Record:
    payload = payload or {}
    clean_text = redact_text(text)
    record = Record(
        line=line_number,
        timestamp=timestamp,
        kind=kind,
        source=source,
        text=clean_text,
        record_id=str(payload.get("id", "")),
        turn_id=metadata_value(payload, "turn_id"),
        window=window,
        mirror_hash=mirror_hash(clean_text) if kind in {"user", "assistant"} else "",
        **values,
    )
    record.handles = extract_handles(clean_text)
    record.query_action = kind == "call" and (
        record.name.rsplit(".", 1)[-1] == NATIVE_HISTORY_READER
        or looks_like_history_query(clean_text)
    )
    return record


def parse_response_item(
    line_number: int,
    timestamp: str,
    payload: dict[str, Any],
    window: int,
) -> Record | None:
    payload_type = payload.get("type")
    if payload_type == "message":
        role = str(payload.get("role", ""))
        if role not in {"user", "assistant"}:
            return None
        raw_text = visible_blocks(payload.get("content"))
        if not raw_text or looks_like_wrapper(raw_text):
            return None
        return make_record(
            line_number,
            timestamp,
            role,
            "response_item.message",
            raw_text,
            payload,
            window,
            role=role,
            phase=str(payload.get("phase", "")),
        )
    if payload_type == "agent_message":
        raw_text = visible_blocks(payload.get("content"))
        if not raw_text or looks_like_wrapper(raw_text):
            return None
        return make_record(
            line_number,
            timestamp,
            "assistant",
            "response_item.agent_message",
            raw_text,
            payload,
            window,
            role="assistant",
            name=str(payload.get("author", "")),
            phase="subagent",
        )
    if payload_type in {"function_call", "custom_tool_call"}:
        raw_value = payload.get("arguments") if payload_type == "function_call" else payload.get("input")
        text, input_incomplete = safe_tool_text(raw_value)
        status = extract_call_status(text, payload.get("status"))
        return make_record(
            line_number,
            timestamp,
            "call",
            f"response_item.{payload_type}",
            text,
            payload,
            window,
            name=str(payload.get("name", "")),
            call_id=str(payload.get("call_id", "")),
            status=status,
            input_incomplete=input_incomplete,
        )
    if payload_type in {"function_call_output", "custom_tool_call_output"}:
        text, input_incomplete = safe_tool_text(payload.get("output"))
        status = extract_status(text, payload.get("status"))
        return make_record(
            line_number,
            timestamp,
            "result",
            f"response_item.{payload_type}",
            text,
            payload,
            window,
            call_id=str(payload.get("call_id", "")),
            status=status,
            input_incomplete=input_incomplete,
        )
    return None


def response_item_closes_compaction_mirror(payload: dict[str, Any]) -> bool:
    payload_type = payload.get("type")
    normalized_type = normalize_key(payload_type) if isinstance(payload_type, str) else ""
    if set(normalized_type.split("_")).intersection({"encrypted", "reasoning"}):
        return False
    if normalized_type in {"agent_message", "message"}:
        raw_text = visible_blocks(payload.get("content"))
        if raw_text is None:
            return True
        return bool(raw_text and not looks_like_wrapper(raw_text))
    return True


def closes_compaction_mirror(kind: Any, body: dict[str, Any]) -> bool:
    if kind == "response_item":
        return response_item_closes_compaction_mirror(body)
    if kind == "event_msg" and body.get("type") in ("user_message", "agent_message"):
        text = body.get("message")
        return isinstance(text, str) and bool(text.strip()) and not looks_like_wrapper(text)
    return False


def parse_event_message(
    line_number: int,
    timestamp: str,
    payload: dict[str, Any],
    window: int,
) -> Record | None:
    payload_type = payload.get("type")
    if payload_type not in {"user_message", "agent_message"}:
        return None
    raw_text = payload.get("message")
    if (
        not isinstance(raw_text, str)
        or not raw_text.strip()
        or looks_like_wrapper(raw_text)
    ):
        return None
    role = "user" if payload_type == "user_message" else "assistant"
    return make_record(
        line_number,
        timestamp,
        role,
        f"event_msg.{payload_type}",
        raw_text,
        payload,
        window,
        role=role,
        phase=str(payload.get("phase", "")),
    )


def merge_visible_messages(records: list[Record]) -> list[Record]:
    response_messages = [
        record for record in records if record.source == "response_item.message"
    ]
    event_messages = [record for record in records if record.source.startswith("event_msg.")]
    other_records = [
        record
        for record in records
        if record.source != "response_item.message" and not record.source.startswith("event_msg.")
    ]

    response_by_key: dict[tuple[int, str, str], list[Record]] = {}
    for record in response_messages:
        response_by_key.setdefault(
            (record.window, record.kind, record.mirror_hash), []
        ).append(record)
    event_by_key: dict[tuple[int, str, str], list[Record]] = {}
    for record in event_messages:
        event_by_key.setdefault(
            (record.window, record.kind, record.mirror_hash), []
        ).append(record)

    matched_response_lines: set[int] = set()
    merged: list[Record] = []

    def compatible(response: Record, event: Record) -> bool:
        response_time = parse_timestamp(response.timestamp)
        event_time = parse_timestamp(event.timestamp)
        time_distance = (
            abs(response_time - event_time)
            if response_time is not None and event_time is not None
            else float("inf")
        )
        return time_distance <= 2.0 or abs(response.line - event.line) <= 8

    def merge_pair(response: Record, event: Record) -> None:
        matched_response_lines.add(response.line)
        response.aliases = sorted({response.line, event.line})
        response.source = "response_item+event_msg"
        if not response.phase:
            response.phase = event.phase
        merged.append(response)

    for key, events in event_by_key.items():
        responses = response_by_key.get(key, [])
        response_index = 0
        available_responses: list[Record] = []
        unmatched_events: list[Record] = []
        for event in events:
            while (
                response_index < len(responses)
                and responses[response_index].line < event.line
            ):
                available_responses.append(responses[response_index])
                response_index += 1
            if available_responses and compatible(available_responses[-1], event):
                merge_pair(available_responses.pop(), event)
            else:
                unmatched_events.append(event)

        remaining_responses = available_responses + responses[response_index:]
        response_index = 0
        event_index = 0
        while response_index < len(remaining_responses) and event_index < len(unmatched_events):
            response = remaining_responses[response_index]
            event = unmatched_events[event_index]
            if response.line <= event.line:
                response_index += 1
            elif compatible(response, event):
                merge_pair(response, event)
                response_index += 1
                event_index += 1
            else:
                event.aliases = [event.line]
                merged.append(event)
                event_index += 1
        for event in unmatched_events[event_index:]:
            event.aliases = [event.line]
            merged.append(event)

    for response in response_messages:
        if response.line in matched_response_lines:
            continue
        if looks_like_wrapper(response.text):
            continue
        response.aliases = [response.line]
        response.source = "response_item.message-fallback"
        merged.append(response)

    return sorted(other_records + merged, key=lambda record: record.line)


def remove_synthesized_precompaction_assistant(
    records: list[Record], compaction_summaries: list[tuple[int, int, str]]
) -> list[Record]:
    removed_lines: set[int] = set()
    for boundary_line, prior_window, compacted_message in compaction_summaries:
        candidates = [
            record
            for record in records
            if record.kind == "assistant"
            and record.source != "response_item.agent_message"
            and record.window == prior_window
            and max({record.line, *record.aliases}) < boundary_line
            and record.line not in removed_lines
        ]
        if not candidates:
            continue
        nearest = max(candidates, key=lambda record: max({record.line, *record.aliases}))
        visible_text = nearest.text.strip()
        if visible_text and visible_text in compacted_message:
            removed_lines.add(nearest.line)
    return [record for record in records if record.line not in removed_lines]


@dataclass
class Boundary:
    line: int
    turn_id: str = ""
    # Number of compact markers in this turn, for native forward traversal.
    in_turn: int = 0
    completed: set[str] = field(default_factory=set)
    thread_id: str = ""
    summaries: list[str] = field(default_factory=list)
    latest_turn_id: str = ""


def prior_boundary(target: SessionTarget, *, navigation: bool = False) -> Boundary:
    """Find a structural cutoff. Never parse current tool output as evidence.

    A context_compacted event following a top-level compacted record can be its
    mirror. Use the earlier marker unless real work has intervened. Only native
    navigation needs turn lifecycle metadata. No cutoff means an empty prefix.
    """
    boundary = Boundary(0)
    active = thread_id = latest_turn = ""
    completed: set[str] = set()
    summaries: list[str] = []
    in_turn = 0
    mirror = False
    with closing(target.lines()) as stream:
        for number, raw in enumerate(stream, 1):
            is_marker = b'"compacted"' in raw or b'"context_compacted"' in raw
            lifecycle = navigation and any(key in raw for key in (
                b'"task_started"', b'"task_complete"', b'"turn_aborted"', b'"turn_context"', b'"session_meta"'
            ))
            if not (is_marker or lifecycle or mirror):
                continue
            try:
                item = json.loads(raw)
            except (UnicodeDecodeError, ValueError, RecursionError):
                continue
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            body = item.get("payload")
            if not isinstance(body, dict):
                body = {}
            event = body.get("type") if kind == "event_msg" else None
            if navigation:
                if kind == "session_meta" and isinstance(body.get("id"), str):
                    thread_id = body["id"]
                turn = body.get("turn_id")
                if isinstance(turn, str) and turn:
                    if event == "task_started" or kind == "turn_context":
                        latest_turn = turn
                        if turn != active:
                            active, in_turn = turn, 0
                    elif event in ("task_complete", "turn_aborted"):
                        latest_turn = turn
                        if event == "task_complete":
                            completed.add(turn)
                        if active == turn:
                            active, in_turn = "", 0
            if kind == "compacted" or event == "context_compacted":
                if event == "context_compacted" and mirror:
                    mirror = False
                    continue
                mirror = kind == "compacted"
                in_turn += 1
                if navigation and mirror and isinstance(body.get("message"), str):
                    summaries.append(redact_text(body["message"]).strip())
                boundary = Boundary(number, active, in_turn, set(completed), thread_id, summaries)
            elif mirror and closes_compaction_mirror(kind, body):
                mirror = False
    # An explicitly selected thread can have turns even without a compaction.
    # Keep the cutoff's own turn and completed set intact for prior-only reads.
    boundary.latest_turn_id = latest_turn
    if not boundary.line:
        boundary.thread_id = thread_id
    return boundary


def load_session(target: SessionTarget, *, history_end: int | None = None, outline: bool = False,
                 result_line: int | None = None, recall_turn: str = "") -> LoadedSession:
    """Load the prefix through the cutoff only to suppress a mirrored compact summary."""
    records: list[Record] = []
    malformed: list[int] = []
    invalid: list[int] = []
    window = 0
    active_turn = ""
    mirror = False
    cutoff_confirmed = not history_end
    summaries: list[tuple[int, int, str]] = []
    with closing(target.lines()) as handle:
        for line, raw in enumerate(islice(handle, history_end), 1):
            if not raw.strip():
                continue
            try:
                item = json.loads(raw.decode("utf-8"))
            except UnicodeDecodeError:
                invalid.append(line)
                continue
            except (ValueError, RecursionError):
                malformed.append(line)
                continue
            if not isinstance(item, dict):
                malformed.append(line)
                continue
            kind = item.get("type")
            stamp = str(item.get("timestamp", ""))
            body = item.get("payload")
            if not isinstance(body, dict):
                body = {}
            event = body.get("type") if kind == "event_msg" else None
            if kind == "turn_context" or event == "task_started":
                turn = body.get("turn_id")
                active_turn = turn if isinstance(turn, str) else ""
            elif event in ("task_complete", "turn_aborted"):
                active_turn = ""
            if kind == "compacted" or (kind == "event_msg" and body.get("type") == "context_compacted"):
                if kind == "event_msg" and mirror:
                    mirror = False
                    continue
                mirror = kind == "compacted"
                if line == history_end:
                    cutoff_confirmed = True
                if mirror and not outline and isinstance(body.get("message"), str):
                    summaries.append((line, window, redact_text(body["message"]).strip()))
                window += 1
                if line != history_end:
                    records.append(make_record(
                        line, stamp, "compaction", "compacted" if mirror else "event_msg.context_compacted",
                        payload=body, window=window, status="boundary" if mirror else "boundary-fallback",
                    ))
                continue
            if line == history_end:
                # Never turn a changed or partially rewritten cutoff into evidence.
                return LoadedSession([], [line], [], history_end, target.other_thread)
            if mirror and closes_compaction_mirror(kind, body):
                mirror = False
            record = None
            if kind == "response_item":
                if (recall_turn and body.get("type") in ("function_call_output", "custom_tool_call_output")
                        and (active_turn or metadata_value(body, "turn_id")) != recall_turn):
                    # Keep every call-side query guard and all messages for summary
                    # suppression. Other turns' tool bodies cannot appear in recall.
                    continue
                # A fragment needs the selected result and call-side query guards.
                # Skip sanitizing unrelated long result bodies or building their graph.
                if result_line is not None:
                    if line == result_line or body.get("type") in ("function_call", "custom_tool_call"):
                        record = parse_response_item(line, stamp, body, window)
                elif not outline or (body.get("type") == "message" and body.get("role") == "user"):
                    record = parse_response_item(line, stamp, body, window)
            elif kind == "event_msg" and result_line is None:
                record = parse_event_message(line, stamp, body, window)
            if record is not None:
                # A message can carry an internal model invocation ID. Use the
                # enclosing Codex turn for the user, replies, calls and results.
                if active_turn:
                    record.turn_id = active_turn
                if not outline or record.kind == "user":
                    records.append(record)
    if not cutoff_confirmed:
        return LoadedSession([], [history_end], invalid, history_end, target.other_thread)
    if result_line is not None:
        return LoadedSession(records, malformed, invalid, history_end, target.other_thread)
    records = merge_visible_messages(records)
    if summaries:
        records = remove_synthesized_precompaction_assistant(records, summaries)
    return LoadedSession(records, malformed, invalid, history_end, target.other_thread)


def load_outline(target: SessionTarget, *, history_end: int | None = None) -> LoadedSession:
    return load_session(target, history_end=history_end, outline=True)


THREAD_ID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
ROLLOUT_NAME = re.compile(
    rf".*-(?P<thread>{THREAD_ID.pattern})(?:_(?P<part>{THREAD_ID.pattern}))?\.jsonl(?:\.zst)?"
)


def parse_thread_id(value: str) -> str:
    """Accept a single Codex UUID or deep link, never a filename pattern."""
    value = value.strip().lower()
    if value.startswith("codex://threads/"):
        value = value.removeprefix("codex://threads/").removesuffix("/")
    if not THREAD_ID.fullmatch(value):
        raise ValueError("Expected a Codex thread UUID or codex://threads/<UUID>")
    return value


def matches_rollout(path: Path, thread: str) -> bool:
    # Some Codex rollouts append a second UUID. Only the first identifies the thread.
    match = ROLLOUT_NAME.fullmatch(path.name)
    return match is not None and match["thread"] == thread


def local_rollout(path: Path, thread: str, home: Path) -> bool:
    return (matches_rollout(path, thread)
            and any(path.is_relative_to(home / d) for d in ("sessions", "archived_sessions")))


def segment_lines(path: Path) -> Iterator[bytes]:
    """Stream an original rollout in place, including Codex's compressed pages."""
    if path.suffix != ".zst":
        with path.open("rb") as source:
            yield from source
        return
    try:
        from compression import zstd
    except ImportError:
        zstd = None
    if zstd is not None:
        try:
            with zstd.open(path, "rb") as source:
                yield from source
        except (zstd.ZstdError, EOFError) as exc:
            raise ValueError("Invalid compressed rollout") from exc
        return
    executable = shutil.which("zstd")
    if (not executable or not Path(executable).is_absolute() or Path(executable).resolve().parent == Path.cwd()
            or Path(executable).suffix.lower() in {".cmd", ".bat"}):
        raise ValueError("Compressed history requires Python 3.14+ with compression.zstd or zstd on PATH")
    with subprocess.Popen([executable, "-qdc", "--", str(path)], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        assert process.stdout is not None
        try:
            yield from process.stdout
            if process.wait() != 0:
                raise ValueError("Invalid compressed rollout")
        finally:
            # A header read or a history_base boundary can end before the decoder.
            if process.poll() is None:
                process.kill()


@dataclass(frozen=True)
class RolloutPart:
    path: Path
    end_bytes: int | None = None
    end_ordinal: int | None = None


def part_header(path: Path, thread: str, home: Path) -> tuple[str, dict[str, Any] | None]:
    """Bind a named lookup to its own rollout before projecting any evidence."""
    if not local_rollout(path, thread, home):
        raise ValueError("Selected rollout does not match the requested thread")
    with closing(segment_lines(path)) as stream:
        first = next(stream, b"")
        try:
            header = json.loads(first)
        except (ValueError, RecursionError):
            header = None
    if (not isinstance(header, dict) or header.get("type") != "session_meta"
            or not isinstance(header.get("payload"), dict) or header["payload"].get("id") != thread):
        raise ValueError("Cannot confirm the requested thread from rollout metadata")
    name = ROLLOUT_NAME.fullmatch(path.name)
    assert name is not None
    part_id = name["part"] or thread
    meta = header["payload"]
    # The writer may repeat the logical ID here. history_base names the file part.
    if meta.get("session_id", thread) not in (thread, part_id):
        raise ValueError("Rollout session ID does not match its filename")
    base = meta.get("history_base")
    if base is not None and (
        not isinstance(base, dict) or not isinstance(base.get("thread_id"), str)
        or any(type(base.get(k)) is not int or base[k] <= 0
               for k in ("end_byte_offset", "end_ordinal_exclusive"))
    ):
        raise ValueError("Invalid rollout history_base")
    return part_id, base


def linked_parts(paths: list[Path], thread: str, home: Path) -> tuple[RolloutPart, ...]:
    """Walk only links between verified parts of this thread, never by timestamp."""
    by_id: dict[str, tuple[Path, dict[str, Any] | None]] = {}
    parents: set[str] = set()
    for path in paths:
        part_id, base = part_header(path, thread, home)
        if part_id in by_id:
            raise ValueError(f"Expected one transcript per session part, found {len(paths)} candidates")
        by_id[part_id] = (path, base)
        if base:
            parents.add(base["thread_id"])
    heads = set(by_id) - parents
    if len(heads) != 1 or not parents.issubset(by_id):
        raise ValueError("Missing or ambiguous rollout history for the selected thread")
    part_id = heads.pop()
    parts = []
    end_bytes = end_ordinal = None
    while True:
        if part_id not in by_id:
            raise ValueError("Cyclic rollout history")
        path, base = by_id.pop(part_id)
        parts.append(RolloutPart(path, end_bytes, end_ordinal))
        if base is None:
            break
        part_id = base["thread_id"]
        end_bytes, end_ordinal = base["end_byte_offset"], base["end_ordinal_exclusive"]
    if by_id:
        raise ValueError("Disconnected rollout history")
    return tuple(reversed(parts))


@dataclass(frozen=True)
class SessionTarget:
    parts: tuple[RolloutPart, ...]
    scope: str
    other_thread: str | None = None

    def lines(self) -> Iterator[bytes]:
        # Offsets are local uncompressed bytes. Ordinals span the entire chain.
        ordinal = 0
        for part in self.parts:
            with closing(segment_lines(part.path)) as stream:
                if part.end_bytes is None:
                    yield from stream
                    return
                assert part.end_ordinal is not None
                offset = 0
                for raw in stream:
                    offset += len(raw)
                    ordinal += 1
                    if offset > part.end_bytes or ordinal > part.end_ordinal:
                        raise ValueError("Rollout history ends outside a confirmed record")
                    yield raw
                    if offset == part.end_bytes:
                        break
                if offset != part.end_bytes or ordinal != part.end_ordinal:
                    raise ValueError("Rollout history length does not match history_base")


def resolve_target(args: argparse.Namespace) -> SessionTarget:
    """Only an explicit, distinct ID can change the default recovery scope."""
    current = os.environ.get("CODEX_THREAD_ID", "").strip().lower()
    requested = parse_thread_id(args.session_id) if args.session_id is not None else None
    other = requested if requested != current else None
    if not THREAD_ID.fullmatch(current) and args.scope != "all":
        other = None
    scope = args.scope or ("all" if other else "prior")
    if args.command == "recall":
        if scope == "all" and not other:
            raise ValueError("Full-session recall requires a different explicit --session-id")
        if scope == "prior" and not args.turn_id:
            raise ValueError("Prior-window recall requires --turn-id")
    parts = resolve_transcript(args.transcript, requested or current, linked=bool(other))
    return SessionTarget(parts, scope, other)


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser().resolve()


def resolve_transcript(transcript: str | None, session_id: str | None, *,
                       linked: bool) -> tuple[RolloutPart, ...]:
    if transcript:
        path = Path(transcript).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"Transcript does not exist: {path}")
        return (RolloutPart(path),)

    if not session_id:
        raise ValueError("Provide --transcript or --session-id, or set CODEX_THREAD_ID")
    if not THREAD_ID.fullmatch(session_id):
        raise ValueError("Expected a Codex thread UUID")
    home = codex_home()
    matches: list[Path] = []
    for directory_name in ("sessions", "archived_sessions"):
        directory = home / directory_name
        if directory.is_dir():
            matches.extend(p for p in directory.rglob(f"*-{session_id}*.jsonl*")
                           if (linked or p.suffix == ".jsonl") and matches_rollout(p, session_id) and p.is_file())
    unique_matches = sorted({path.resolve() for path in matches})
    if linked and unique_matches:
        return linked_parts(unique_matches, session_id, home)
    if len(unique_matches) != 1:
        raise ValueError(
            f"Expected one transcript for session {session_id}, found {len(unique_matches)}"
        )
    return (RolloutPart(unique_matches[0]),)


def filter_records(
    records: Iterable[Record],
    args: argparse.Namespace,
    *,
    apply_lines: bool = True,
    apply_turn: bool = True,
) -> list[Record]:
    selected: list[Record] = []
    for record in records:
        if apply_lines and args.before_line is not None and record.line >= args.before_line:
            continue
        if apply_lines and args.after_line is not None and record.line <= args.after_line:
            continue
        if apply_turn and getattr(args, "turn_id", None) and record.turn_id != args.turn_id:
            continue
        if getattr(args, "window", None) is not None and record.window != args.window:
            continue
        selected.append(record)
    return selected


def build_action_components(records: list[Record]) -> tuple[list[list[Record]], set[int]]:
    actions = [record for record in records if record.kind in {"call", "result"}]
    if not actions:
        return [], set()
    union = UnionFind(len(actions))
    query_call_ids = {
        (record.window, record.call_id)
        for record in actions
        if record.kind == "call" and record.query_action and record.call_id
    }
    call_ids: dict[tuple[int, str], int] = {}
    for index, record in enumerate(actions):
        if record.call_id:
            call_key = (record.window, record.call_id)
            if call_key in call_ids:
                union.union(index, call_ids[call_key])
            else:
                call_ids[call_key] = index

    base_groups: dict[int, list[int]] = {}
    for index in range(len(actions)):
        base_groups.setdefault(union.find(index), []).append(index)

    handle_groups: dict[str, list[int]] = {}
    for root, indexes in base_groups.items():
        if any(
            (record.window, record.call_id) in query_call_ids
            for record in (actions[index] for index in indexes)
        ):
            continue
        component_handles = {
            handle for index in indexes for handle in actions[index].handles
        }
        for handle in component_handles:
            handle_groups.setdefault(handle, []).append(root)

    def explicit_continuation(indexes: list[int], handle: str) -> bool:
        for index in indexes:
            record = actions[index]
            if record.kind != "call" or handle not in record.handles:
                continue
            leaf_name = record.name.casefold().rsplit(".", 1)[-1]
            lowered_text = record.text.casefold()
            if leaf_name in {"wait", "write_stdin"} or "write_stdin" in lowered_text:
                return True
        return False

    for handle, roots in handle_groups.items():
        ordered_roots = sorted(
            set(roots),
            key=lambda root: min(actions[index].line for index in base_groups[root]),
        )
        if not ordered_roots:
            continue
        active_roots = [ordered_roots[0]]
        for root in ordered_roots[1:]:
            active_indexes = [index for active in active_roots for index in base_groups[active]]
            current_indexes = base_groups[root]
            active_records = sorted(
                (actions[index] for index in active_indexes),
                key=lambda record: record.line,
            )
            active_windows = {record.window for record in active_records}
            current_windows = {actions[index].window for index in current_indexes}
            active_state, _ = component_status(active_records)
            continuation = explicit_continuation(current_indexes, handle)
            joins_active_chain = (
                bool(active_windows.intersection(current_windows))
                and (continuation or active_state in {"running", "unpaired"})
            ) or (active_state in {"running", "unpaired"} and continuation)
            if joins_active_chain:
                union.union(base_groups[active_roots[0]][0], current_indexes[0])
                active_roots.append(root)
            else:
                active_roots = [root]

    grouped: dict[int, list[Record]] = {}
    for index, record in enumerate(actions):
        grouped.setdefault(union.find(index), []).append(record)
    components = [sorted(group, key=lambda record: record.line) for group in grouped.values()]
    components.sort(key=lambda group: group[-1].line)
    query_lines = {
        record.line
        for component in components
        if any(record.query_action for record in component)
        for record in component
    }
    return components, query_lines


def component_status(component: list[Record]) -> tuple[str, list[str]]:
    calls = {record.call_id for record in component if record.kind == "call" and record.call_id}
    results = {record.call_id for record in component if record.kind == "result" and record.call_id}
    unpaired = sorted(calls.symmetric_difference(results))
    latest_result_line = max(
        (record.line for record in component if record.kind == "result"),
        default=-1,
    )
    if any(
        record.kind == "call"
        and record.line > latest_result_line
        and (not record.call_id or record.call_id not in results)
        for record in component
    ):
        return "unpaired", unpaired
    for record in reversed(component):
        if record.kind != "result":
            continue
        if not record.call_id or record.call_id not in calls:
            return "unpaired", unpaired
        if record.status.startswith("exit:"):
            return ("succeeded" if record.status == "exit:0" else "failed"), unpaired
        if record.status == "succeeded":
            return "succeeded", unpaired
        if record.status == "failed":
            return "failed", unpaired
        if record.status == "running":
            return "running", unpaired
        return "completed-unverified", unpaired
    return "unpaired", unpaired


def successful_execution(component: list[Record]) -> bool:
    """Require an ordered, unambiguous call/result chain with a terminal success."""
    if not component or component[-1].kind != "result" or component[-1].status not in {"exit:0", "succeeded"}:
        return False
    pending: set[str] = set()
    seen: set[str] = set()
    for record in component:
        if not record.call_id or record.input_incomplete or record.status == "failed":
            return False
        if record.kind == "call":
            if record.call_id in seen:
                return False
            pending.add(record.call_id)
            seen.add(record.call_id)
        else:
            if record.call_id not in pending or (record.status.startswith("exit:") and record.status != "exit:0"):
                return False
            pending.remove(record.call_id)
    return not pending


def excerpt(text: str, max_chars: int, terms: list[str] | None = None) -> tuple[str, bool]:
    compact = compact_whitespace(text)
    if len(compact) <= max_chars:
        return compact, False
    start = 0
    if terms:
        lowered = compact.casefold()
        positions = [lowered.find(term.casefold()) for term in terms]
        positions = [position for position in positions if position >= 0]
        if positions:
            start = max(0, min(positions) - max_chars // 3)
    end = min(len(compact), start + max_chars)
    value = compact[start:end]
    if start > 0:
        value = "..." + value[3:]
    if end < len(compact):
        value = value[:-3] + "..."
    return value, True


def query_diagnostic_text(record: Record) -> str:
    if record.status.startswith("exit:"):
        return f"[history-query exit_code={record.status.removeprefix('exit:')}]"
    if record.status:
        return f"[history-query status={record.status}]"
    return "[history-query body omitted]"


def record_projection(
    record: Record,
    preview_chars: int,
    terms: list[str] | None = None,
    include_excerpt: bool = True,
    diagnostic_only: bool = False,
) -> dict[str, Any]:
    projected: dict[str, Any] = {
        "line": record.line,
        "timestamp": record.timestamp,
        "window": record.window,
        "kind": record.kind,
        "source": record.source,
    }
    optional = {
        "aliases": record.aliases if len(record.aliases) > 1 else [],
        "turn_id": record.turn_id,
        "phase": record.phase,
        "name": record.name,
        "call_id": record.call_id,
        "handles": [] if diagnostic_only else record.handles,
        "status": record.status,
        "record_id": record.record_id,
    }
    projected.update({key: value for key, value in optional.items() if value})
    if record.text and not diagnostic_only:
        projected["source_chars"] = len(record.text)
        if include_excerpt:
            preview, truncated = excerpt(record.text, preview_chars, terms)
            projected["excerpt"] = preview
            projected["excerpt_truncated"] = truncated
    elif diagnostic_only:
        preview, truncated = excerpt(query_diagnostic_text(record), preview_chars, terms)
        projected["excerpt"] = preview
        projected["excerpt_truncated"] = truncated
        projected["diagnostic_only"] = True
    return projected


def outline_projection(record: Record, preview_chars: int) -> dict[str, Any]:
    projected: dict[str, Any] = {
        "line": record.line,
        "timestamp": record.timestamp,
        "window": record.window,
        "kind": record.kind,
    }
    if record.turn_id:
        projected["turn_id"] = record.turn_id
    if record.text:
        preview, truncated = excerpt(record.text, preview_chars)
        projected["source_chars"] = len(record.text)
        projected["excerpt"] = preview
        projected["excerpt_truncated"] = truncated
    return projected


def candidate_reference(record: Record, diagnostic_only: bool = False) -> dict[str, Any]:
    projected: dict[str, Any] = {
        "line": record.line,
        "kind": record.kind,
    }
    optional = {
        "name": record.name,
        "call_id": record.call_id,
        "handles": [] if diagnostic_only else record.handles,
        "status": record.status,
    }
    projected.update({key: value for key, value in optional.items() if value})
    if record.text and not diagnostic_only:
        projected["source_chars"] = len(record.text)
    return projected


def candidate_evidence(
    record: Record,
    preview_chars: int,
    terms: list[str],
    diagnostic_only: bool = False,
) -> dict[str, Any]:
    projected = candidate_reference(record, diagnostic_only)
    selected_text = query_diagnostic_text(record) if diagnostic_only else record.text
    preview, truncated = excerpt(selected_text, preview_chars, terms)
    projected["excerpt"] = preview
    projected["excerpt_truncated"] = truncated
    if diagnostic_only:
        projected["diagnostic_only"] = True
    return projected


def base_metadata(command: str, loaded: LoadedSession) -> dict[str, Any]:
    sanitization_incomplete_lines = [
        record.line for record in loaded.records if record.input_incomplete
    ]
    return {
        "command": command,
        **({"thread_id": loaded.target_thread_id} if loaded.target_thread_id else {}),
        "safe_records": len(loaded.records),
        "scope": "all" if loaded.history_end is None else "prior",
        "history_before_line": loaded.history_end,
        "boundary_found": bool(loaded.history_end) if loaded.history_end is not None else None,
        "input_incomplete": loaded.incomplete,
        "refinement_reasons": ["input_incomplete"] if loaded.incomplete else [],
        "malformed_lines": loaded.malformed_lines[:10],
        "invalid_utf8_lines": loaded.skipped_invalid_utf8[:10],
        "sanitization_incomplete_lines": sanitization_incomplete_lines[:10],
    }


def query_filter_metadata(records: list[Record], query_lines: set[int]) -> dict[str, Any]:
    # Count before term matching/pagination: excluded bodies cannot safely be searched.
    count = sum(record.line in query_lines for record in records)
    metadata: dict[str, Any] = {
        "scope": "semantic_bounds_before_selection_and_pagination",
        "body_omitted_records": count,
        "mixed_call_evidence_may_be_omitted": bool(count),
    }
    if count:
        metadata["warning"] = (
            "History-query bodies are suppressed in this scope, including any task work "
            "batched into the same call. This is not proof of a mixed call or a link to "
            "selected results. Empty unpaired_call_ids does not prove a complete execution "
            "chain. Keep history queries in separate tool calls."
        )
    return {"query_filter": metadata}


def paginate_records(
    records: list[Record], direction: str, limit: int
) -> tuple[list[Record], bool, dict[str, int]]:
    if direction == "backward":
        page = records[-limit:]
        has_more = len(records) > len(page)
        cursor = {"next_before_line": page[0].line} if has_more and page else {}
    else:
        page = records[:limit]
        has_more = len(records) > len(page)
        cursor = {"next_after_line": page[-1].line} if has_more and page else {}
    return page, has_more, cursor


def item_cursor_line(item: dict[str, Any], mode: str) -> int | None:
    if mode == "after" and "user_messages" in item:
        # A window row starts at its first anchor but can cover many user turns.
        return item.get("last_user_line", item["line"])
    keys = (
        ("anchor_line", "line", "start_line")
        if mode == "before"
        else ("line", "anchor_line", "start_line")
    )
    for key in keys:
        value = item.get(key)
        if isinstance(value, int):
            return value
    return None


def cursor_mode(payload: dict[str, Any]) -> str | None:
    if payload.get("command") == "search":
        return "before"
    if payload.get("command") == "show":
        return "after"
    direction = payload.get("direction")
    if direction == "backward":
        return "before"
    if direction == "forward":
        return "after"
    return None


def refresh_cursor(payload: dict[str, Any], items: list[dict[str, Any]]) -> None:
    if payload.get("command") == "recall" and payload.get("has_more"):
        payload["next_skip"] = payload["skip"] + len(items)
        return
    mode = cursor_mode(payload)
    if not payload.get("has_more") or not items or mode is None:
        return
    lines = [
        line
        for item in items
        if (line := item_cursor_line(item, mode)) is not None
    ]
    if not lines:
        return
    if mode == "before":
        cursor_key = (
            "next_cursor_before_line"
            if payload.get("command") == "search"
            else "next_before_line"
        )
        payload[cursor_key] = min(lines)
    else:
        payload["next_after_line"] = max(lines)


def bounded_item_stub(item: dict[str, Any]) -> dict[str, Any]:
    stub: dict[str, Any] = {}
    for key in (
        "line",
        "start_line",
        "anchor_line",
        "window",
        "kind",
        "state",
        "status",
        "record_count",
        "source_chars",
    ):
        value = item.get(key)
        if isinstance(value, (int, bool)):
            stub[key] = value
        elif isinstance(value, str):
            stub[key] = value[:256]
    matched_terms = item.get("matched_terms")
    if isinstance(matched_terms, list):
        stub["matched_term_count"] = len(matched_terms)
    stub["projection_limited"] = True
    if item.get("kind") == "action-chain":
        stub["references_incomplete"] = True
    return stub


def render_json(payload: dict[str, Any]) -> bytes:
    rendered = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return rendered.encode("utf-8", errors="backslashreplace")


def write_json(encoded: bytes) -> None:
    binary = getattr(sys.stdout, "buffer", None)
    if binary is not None:
        binary.write(encoded + b"\n")
        binary.flush()
    else:
        sys.stdout.write(encoded.decode("utf-8") + "\n")
        sys.stdout.flush()


def emit_bounded(payload: dict[str, Any], item_key: str, preserve_newest: bool) -> None:
    items = payload.get(item_key)
    if not isinstance(items, list):
        write_json(render_json(payload))
        return
    refresh_cursor(payload, items)
    projection_reduced = False
    while True:
        rendered = render_json(payload)
        if len(rendered) + 1 <= MAX_OUTPUT_BYTES:
            write_json(rendered)
            return
        payload["output_limited"] = True
        payload["needs_refinement"] = True
        if "output_limited" not in payload["refinement_reasons"]:
            payload["refinement_reasons"].append("output_limited")
        if len(items) > 1:
            if preserve_newest:
                items.pop(0)
            else:
                items.pop()
            payload["returned"] = len(items)
            payload["has_more"] = True
            refresh_cursor(payload, items)
            continue
        if items and not projection_reduced:
            items[0] = bounded_item_stub(items[0])
            payload["projection_limited"] = True
            projection_reduced = True
            continue
        fallback = {
            "command": payload.get("command", "unknown"),
            "input_incomplete": True,
            "output_limited": True,
            "needs_refinement": True,
            "refinement_reasons": ["input_incomplete", "output_limited"],
            "error": "Bounded metadata could not be projected safely",
        }
        write_json(render_json(fallback))
        return


def native_projection(item: dict[str, Any], preview: int) -> dict[str, Any] | None:
    """Allowlist visible text, commands and paths. No raw RPC objects or tool bodies."""
    kind = item.get("type")
    entry: dict[str, Any] = {}
    if kind == "userMessage":
        text = visible_blocks(item.get("content"))
        entry["kind"] = "user"
    elif kind == "agentMessage":
        text = item.get("text")
        entry["kind"] = "assistant"
    elif kind == "commandExecution":
        text = item.get("command")
        if not isinstance(text, str) or looks_like_history_query(text):
            return None
        entry["kind"] = "command"
        code = normalized_exit_code(item.get("exitCode"))
        if code is not None:
            entry["exit_code"] = code
    elif kind == "fileChange" and isinstance(item.get("changes"), list):
        text = "\n".join(c["path"] for c in item["changes"]
                         if isinstance(c, dict) and isinstance(c.get("path"), str))
        entry["kind"] = "file_change"
    else:
        return None
    if not isinstance(text, str) or not text.strip() or looks_like_wrapper(text):
        return None
    if isinstance(item.get("id"), str):
        entry["item_id"] = redact_text(item["id"])[:256]
    entry["excerpt"], entry["excerpt_truncated"] = excerpt(redact_text(text), preview)
    return entry


def native_recall(target: SessionTarget, boundary: Boundary, turn: str, preview: int) -> list[dict[str, Any]]:
    home = codex_home()
    path = target.parts[-1].path
    thread = boundary.thread_id
    expected = target.other_thread or os.environ.get("CODEX_THREAD_ID", "").strip().lower()
    if not thread or thread != expected or not local_rollout(path, thread, home):
        raise NativeUnavailable("no_matching_local_thread")
    markers = 0
    if target.scope == "prior":
        if turn != boundary.turn_id and turn not in boundary.completed:
            raise NativeUnavailable("unconfirmed_prior_turn")
        if turn == boundary.turn_id:
            markers = boundary.in_turn
    items = read_turn(home, thread, turn, markers)
    visible = []
    for item in items:
        if item.get("type") == "agentMessage" and boundary.summaries:
            text = item.get("text")
            if isinstance(text, str) and any(redact_text(text).strip() in s for s in boundary.summaries):
                # Only the rollout can distinguish a duplicate from a synthesized summary.
                raise NativeUnavailable("summary_needs_local_anchor")
        entry = native_projection(item, preview)
        if entry is not None:
            visible.append(entry)
    if not visible:
        raise NativeUnavailable("no_visible_items")
    return visible


def command_recall(args: argparse.Namespace, target: SessionTarget) -> None:
    """Pin both readers to the same thread, turn and optional exclusive cutoff."""
    if target.scope == "all" and args.reader == "jsonl" and args.turn_id:
        # The caller pinned a turn and needs neither an inferred ID nor a cutoff.
        boundary = Boundary(0)
    else:
        boundary = prior_boundary(target, navigation=True)
    cutoff = boundary.line if target.scope == "prior" else None
    turn = args.turn_id or boundary.latest_turn_id
    loaded = LoadedSession([], [], [], cutoff, target.other_thread)
    reader = "jsonl"
    fallback = None
    entries: list[dict[str, Any]] = []
    if cutoff != 0 and turn and args.reader != "jsonl":
        try:
            entries = native_recall(target, boundary, turn, args.preview_chars)
            reader = "codex"
        except NativeUnavailable as error:
            fallback = str(error)
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            fallback = "transport_unavailable"
    if reader == "jsonl" and cutoff != 0:
        loaded = load_session(target, history_end=cutoff, recall_turn=turn)
        if not turn:
            # Some older rollouts carry turn IDs only on individual records.
            turn = next((r.turn_id for r in reversed(loaded.records)
                         if r.turn_id and r.kind != "compaction"), "")
    payload = base_metadata("recall", loaded)
    if reader == "jsonl" and turn and cutoff != 0:
        _, suppressed = build_action_components(loaded.records)
        records = [r for r in loaded.records if r.turn_id == turn and r.kind != "compaction"]
        payload.update(query_filter_metadata(records, suppressed))
        entries = [record_projection(r, args.preview_chars) for r in records if r.line not in suppressed]
    if fallback:
        payload["native_fallback"] = fallback
    if reader == "codex":
        payload["projection"] = "navigation_only"
        payload["tool_bodies_included"] = False
    end = max(0, len(entries) - args.skip)
    start = max(0, end - args.limit)
    payload.update(reader=reader, turn_id=redact_text(turn), history_completeness="unknown",
                   safe_records=len(entries), skip=args.skip, returned=end - start, has_more=start > 0,
                   needs_refinement=payload["input_incomplete"], items=entries[start:end])
    emit_bounded(payload, "items", preserve_newest=True)


def command_outline(args: argparse.Namespace, loaded: LoadedSession) -> None:
    records = filter_records(loaded.records, args)
    records = [record for record in records if record.kind in {"user", "compaction"}]
    if args.windows:
        # Group the structural outline only. No command bodies or action graph.
        windows: dict[int, dict[str, Any]] = {}
        for record in records:
            entry = windows.setdefault(record.window, {
                "line": record.line, "window": record.window, "user_messages": 0,
            })
            if record.kind == "user":
                entry["user_messages"] += 1
                entry["last_user_line"] = record.line
                if record.turn_id:
                    entry["last_turn_id"] = record.turn_id
        rows = list(windows.values())
        backward = args.direction == "backward"
        page = rows[-args.limit:] if backward else rows[:args.limit]
        payload = base_metadata("outline", loaded)
        payload.update(direction=args.direction, total_candidates=len(rows), returned=len(page),
                       has_more=len(rows) > len(page), items=page, needs_refinement=loaded.incomplete)
        emit_bounded(payload, "items", preserve_newest=backward)
        return
    page, has_more, cursor = paginate_records(records, args.direction, args.limit)
    payload = base_metadata("outline", loaded)
    payload.update(
        {
            "direction": args.direction,
            "total_candidates": len(records),
            "returned": len(page),
            "has_more": has_more,
            "needs_refinement": loaded.incomplete,
            **cursor,
            "items": [outline_projection(record, args.preview_chars) for record in page],
        }
    )
    emit_bounded(payload, "items", preserve_newest=args.direction == "backward")


def command_slice(args: argparse.Namespace, loaded: LoadedSession) -> None:
    records = filter_records(loaded.records, args)
    graph_records = filter_records(
        loaded.records,
        args,
        apply_lines=False,
        apply_turn=False,
    )
    components, query_lines = build_action_components(graph_records)
    del components
    query_metadata = query_filter_metadata(records, query_lines)
    if not args.include_query_actions:
        records = [record for record in records if record.line not in query_lines]
    if args.kind:
        kinds = set(args.kind)
        records = [record for record in records if record.kind in kinds]
    records = [record for record in records if record.kind != "compaction"]
    page, has_more, cursor = paginate_records(records, args.direction, args.limit)
    payload = base_metadata("slice", loaded)
    payload.update(query_metadata)
    payload.update(
        {
            "direction": args.direction,
            "total_candidates": len(records),
            "returned": len(page),
            "has_more": has_more,
            "needs_refinement": loaded.incomplete,
            **cursor,
            "items": [
                record_projection(
                    record,
                    args.preview_chars,
                    diagnostic_only=record.line in query_lines,
                )
                for record in page
            ],
        }
    )
    emit_bounded(payload, "items", preserve_newest=args.direction == "backward")


def action_search_text(record: Record, diagnostic_only: bool) -> str:
    if diagnostic_only:
        return query_diagnostic_text(record)
    # Operations such as spawn_agent often appear only in the tool name.
    return f"{record.name}\n{record.text}" if record.kind == "call" else record.text


def action_candidate(
    component: list[Record],
    matched_terms: list[str],
    preview_chars: int,
    diagnostic_only: bool = False,
    index_only: bool = False,
) -> dict[str, Any]:
    status, unpaired = component_status(component)
    query_component = diagnostic_only or any(record.query_action for record in component)
    evidence = []
    if not index_only:
        for record in component:
            folded = action_search_text(record, query_component).casefold()
            if any(term.casefold() in folded for term in matched_terms):
                evidence.append(candidate_evidence(record, preview_chars, matched_terms,
                                                   diagnostic_only=query_component))
                if len(evidence) == 2:
                    break
        if not evidence:
            evidence.append(candidate_evidence(component[0], preview_chars, matched_terms,
                                               diagnostic_only=query_component))
    references = [
        candidate_reference(record, diagnostic_only=query_component)
        for record in component[:10]
    ]
    return {
        "start_line": component[0].line,
        "anchor_line": component[-1].line,
        "kind": "action-chain",
        "windows": sorted({record.window for record in component}),
        "turn_ids": sorted({record.turn_id for record in component if record.turn_id}),
        "call_ids": sorted({record.call_id for record in component if record.call_id}),
        "handles": (
            []
            if query_component
            else sorted({handle for record in component for handle in record.handles})
        ),
        "state": status,
        "unpaired_call_ids": unpaired,
        "matched_terms": [redact_text(term) for term in matched_terms],
        "record_count": len(component),
        "references_incomplete": len(component) > len(references),
        "records": references,
        "evidence": evidence,
    }


def message_candidate(
    record: Record, matched_terms: list[str], preview_chars: int, index_only: bool
) -> dict[str, Any]:
    return {
        "start_line": record.line,
        "anchor_line": record.line,
        "kind": record.kind,
        "turn_id": record.turn_id,
        "matched_terms": [redact_text(term) for term in matched_terms],
        "record": (candidate_reference(record) if index_only
                   else candidate_evidence(record, preview_chars, matched_terms)),
    }


def command_search(args: argparse.Namespace, loaded: LoadedSession) -> None:
    records = filter_records(loaded.records, args)
    semantic_records = records
    if args.cursor_before_line is not None:
        records = [record for record in records if record.line < args.cursor_before_line]
    component_records = filter_records(
        loaded.records,
        args,
        apply_turn=False,
    )
    components, query_lines = build_action_components(component_records)
    if len(component_records) != len(loaded.records):
        # A cutoff can hide a history reader but retain its result.
        _, query_lines = build_action_components(loaded.records)
    components = [
        component
        for component in components
        if (args.cursor_before_line is None or component[-1].line < args.cursor_before_line)
        and (
            not args.turn_id
            or any(record.turn_id == args.turn_id for record in component)
        )
    ]
    if not args.include_query_actions:
        components = [
            component
            for component in components
            if not any(record.line in query_lines for record in component)
        ]

    terms = args.term

    folded_terms = [(term, term.casefold()) for term in terms]

    def matching_terms(text: str) -> list[str]:
        folded = text.casefold()
        matched = [term for term, key in folded_terms if key in folded]
        return matched if args.match == "any" or len(matched) == len(terms) else []

    candidates: list[tuple[int, int, dict[str, Any]]] = []
    for component in components:
        query_component = any(record.line in query_lines for record in component)
        if args.successful and (query_component or not successful_execution(component)):
            continue
        # For a proven method match only calls, without requiring the failed
        # diagnostic in a good result. Ordinary search includes result text too.
        combined = "\n".join(
            action_search_text(record, query_component)
            for record in component if not args.successful or record.kind == "call"
        )
        matched = matching_terms(combined)
        if matched:
            candidates.append(
                (
                    component[-1].line,
                    component[0].line,
                    action_candidate(
                        component,
                        matched,
                        args.preview_chars,
                        diagnostic_only=query_component,
                        index_only=args.index_only,
                    ),
                )
            )
    if args.include_messages and not args.successful:
        for record in records:
            if record.kind not in {"user", "assistant"} or not record.text:
                continue
            matched = matching_terms(record.text)
            if matched:
                candidate = message_candidate(record, matched, args.preview_chars, args.index_only)
                candidates.append(
                    (
                        record.line,
                        record.line,
                        candidate,
                    )
                )

    candidates.sort(key=lambda item: item[0], reverse=True)
    total_matches = len(candidates)
    page = candidates[: args.limit]
    has_more = total_matches > len(page)
    payload = base_metadata("search", loaded)
    payload.update(query_filter_metadata(semantic_records, query_lines))
    payload.update(
        {
            "match": args.match,
            "index_only": args.index_only,
            "successful_only": args.successful,
            "terms": [redact_text(term) for term in terms],
            "total_matches": total_matches,
            "returned": len(page),
            "has_more": has_more,
            "needs_refinement": loaded.incomplete,
            "next_cursor_before_line": (
                min(item[0] for item in page) if has_more and page else None
            ),
            "matches": [item[2] for item in page],
        }
    )
    if payload["next_cursor_before_line"] is None:
        payload.pop("next_cursor_before_line")
    emit_bounded(payload, "matches", preserve_newest=False)


def wants_fragment(args: argparse.Namespace) -> bool:
    return (args.tail or args.offset is not None or args.char_range is not None
            or args.before_text is not None or args.around is not None)


def result_fragment(record: Record, args: argparse.Namespace) -> dict[str, Any]:
    """Index into the already sanitized result, before preview whitespace folding."""
    item = record_projection(record, args.preview_chars, include_excerpt=False)
    text = record.text
    size, width = len(text), args.preview_chars
    start, end = 0, size
    if args.tail:
        start = max(0, size - width)
    elif args.offset is not None:
        start = args.offset
    elif args.char_range is not None:
        start, requested_end = args.char_range
        end = min(requested_end, size)
    else:
        needle = args.before_text if args.before_text is not None else args.around
        if not needle or len(needle) > MAX_TERM_CHARS:
            raise ValueError(f"Fragment anchor must contain 1..{MAX_TERM_CHARS} characters")
        # count() skips overlapping occurrences, which can make a repeated
        # suffix appear unique and splice the wrong part of a tool result.
        count, pos = 0, -1
        found = text.find(needle)
        while found != -1:
            count += 1
            if count == (args.occurrence or 1):
                pos = found
            found = text.find(needle, found + 1)
        item["occurrences"] = count
        if pos < 0:
            return {**item, "fragment_error": "anchor_not_found"}
        if count > 1 and args.occurrence is None:
            return {**item, "fragment_error": "ambiguous_anchor"}
        item.update(match_start=pos, match_end=pos + len(needle))
        if args.before_text is not None:
            start, end = max(0, pos - width), pos
        else:
            start = max(0, pos - max(0, width - len(needle)) // 2)
    if start > size:
        return {**item, "fragment_error": "offset_out_of_range"}
    end = min(end, start + width)
    item.update(excerpt=text[start:end], excerpt_start=start, excerpt_end=end,
                excerpt_truncated=start > 0 or end < size)
    if start:
        item["previous_range"] = f"{max(0, start - width)}:{start}"
    if end < size:
        item["next_offset"] = end
    return item


def command_show(args: argparse.Namespace, loaded: LoadedSession) -> None:
    scope_records = filter_records(
        loaded.records,
        args,
        apply_lines=False,
        apply_turn=False,
    )
    if args.before_line is not None:
        scope_records = [
            record for record in scope_records if record.line < args.before_line
        ]
    selector_records = [
        record
        for record in scope_records
        if not args.turn_id or record.turn_id == args.turn_id
    ]
    components, query_lines = build_action_components(scope_records)
    line_map = {
        alias: record
        for record in selector_records
        for alias in ({record.line, *record.aliases})
        if args.before_line is None or alias < args.before_line
    }
    selected: dict[int, Record] = {}
    for line in args.line:
        record = line_map.get(line)
        if record is not None:
            selected[record.line] = record
    for record in selector_records:
        if record.call_id and record.call_id in args.call_id:
            selected[record.line] = record
        if record.line not in query_lines and set(record.handles).intersection(args.handle):
            selected[record.line] = record
    if args.turn_id and not (args.line or args.call_id or args.handle):
        for record in selector_records:
            if record.turn_id == args.turn_id and record.line not in query_lines:
                selected[record.line] = record

    if args.include_related and selected:
        selected_lines = set(selected)
        # Reuse exactly the components that search built. Matching the raw handle
        # a second time would reattach unrelated jobs after a handle was recycled.
        for component in components:
            if any(record.line in selected_lines for record in component):
                for record in component:
                    selected[record.line] = record

    ordered = sorted(
        (
            record
            for record in selected.values()
            if (args.after_line is None or record.line > args.after_line)
            and (not args.results_only or record.kind == "result")
        ),
        key=lambda record: record.line,
    )
    total_selected = len(ordered)
    page = ordered[: args.limit]
    has_more = total_selected > len(page)
    payload = base_metadata("show", loaded)
    payload.update(query_filter_metadata(filter_records(loaded.records, args), query_lines))
    fragment = wants_fragment(args)
    if args.occurrence is not None and args.before_text is None and args.around is None:
        raise ValueError("--occurrence requires --before-text or --around")
    if fragment:
        if args.term or len(args.line) != 1 or args.call_id or args.handle or args.include_related:
            raise ValueError("Fragment reads require one --line and no other selectors or --term")
        if (not page or page[0].kind != "result" or page[0].line in query_lines
                or not page[0].call_id):
            raise ValueError("Fragment reads require one visible result inside the history boundary")
        calls = [r for r in scope_records if r.kind == "call" and r.window == page[0].window
                 and r.call_id == page[0].call_id]
        if len(calls) != 1 or calls[0].line >= page[0].line:
            raise ValueError("Fragment reads require one unambiguous preceding call")
        payload["projection"] = "selected_result_and_call_guards"
        items = [result_fragment(page[0], args)]
        if "fragment_error" in items[0]:
            payload["refinement_reasons"].append(items[0]["fragment_error"])
    else:
        items = [
            record_projection(record, args.preview_chars, args.term,
                              diagnostic_only=record.line in query_lines)
            for record in page
        ]
    payload.update(
        {
            "selected": total_selected,
            "results_only": args.results_only,
            "history_completeness": "unknown",
            "returned": len(page),
            "has_more": has_more,
            "needs_refinement": bool(payload["refinement_reasons"]),
            "items": items,
        }
    )
    if has_more and page:
        payload["next_after_line"] = page[-1].line
    emit_bounded(payload, "items", preserve_newest=False)


def char_range(value: str) -> tuple[int, int]:
    if re.fullmatch(r"\d+:\d+", value):
        start, end = map(int, value.split(":"))
        if start < end:
            return start, end
    raise argparse.ArgumentTypeError("expected zero-based START:END with START < END")


def capped_int(minimum: int, maximum: int):
    def parse(value: str) -> int:
        number = int(value)
        if number < minimum:
            raise argparse.ArgumentTypeError(
                f"expected at least {minimum}; values above {maximum} are capped"
            )
        return min(number, maximum)

    return parse


def add_output_control(
    parser: argparse.ArgumentParser,
    command: str,
    option: str,
    description: str,
) -> None:
    minimum, default, maximum = OUTPUT_CONTROL_CONTRACTS[command][option]
    parser.add_argument(
        f"--{option}",
        type=capped_int(minimum, maximum),
        default=default,
        metavar=f"{minimum}..{maximum}",
        help=(
            f"{description} (default: {default}; minimum: {minimum}; cap: {maximum}; "
            "values above the cap are capped)"
        ),
    )


def output_control_help() -> str:
    rows = []
    for command in QUERY_COMMANDS:
        limit_minimum, limit_default, limit_maximum = OUTPUT_CONTROL_CONTRACTS[command]["limit"]
        preview_minimum, preview_default, preview_maximum = OUTPUT_CONTROL_CONTRACTS[command][
            "preview-chars"
        ]
        rows.append(
            f"  {command}: --limit {limit_default} ({limit_minimum}..{limit_maximum}); "
            f"--preview-chars {preview_default} ({preview_minimum}..{preview_maximum})"
        )
    return "\n".join(rows)


def add_session_arguments(parser: argparse.ArgumentParser) -> None:
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--transcript", help="Local transcript path from the compact hook")
    source.add_argument("--session-id", metavar="ID_OR_LINK",
                        help="One requested Codex UUID or codex://threads/<UUID> link")
    parser.add_argument("--scope", choices=("prior", "all"),
                        help="Defaults to prior, or all for a different explicitly named thread. "
                             "Without CODEX_THREAD_ID use --scope all for a manual lookup. "
                             "Prior is empty without a compaction.")


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    add_session_arguments(parser)
    parser.add_argument("--before-line", type=int)
    parser.add_argument("--after-line", type=int)
    parser.add_argument("--turn-id")
    parser.add_argument("--window", type=int)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Use one launcher: query_session.py <outline|recall|slice|search|show> [options].\n"
            "These are positional subcommands, not separate *_session.py files.\n"
            "Output controls show default (minimum..cap); values above a cap are capped:\n"
            f"{output_control_help()}"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    recall = subparsers.add_parser("recall", help="Read a turn via stable Codex pages, falling back to JSONL")
    add_session_arguments(recall)
    recall.add_argument("--turn-id", help="Required for prior windows. Defaults to the latest turn "
                        "for a named other thread. Only other threads support --scope all here.")
    recall.add_argument("--reader", choices=("auto", "jsonl"), default="auto")
    recall.add_argument("--skip", type=capped_int(0, sys.maxsize), default=0,
                        help="Skip this many newer entries from the same reader and turn")
    add_output_control(recall, "recall", "limit", "Maximum entries per page")
    add_output_control(recall, "recall", "preview-chars", "Maximum characters per entry")

    outline = subparsers.add_parser("outline", help="List genuine user messages and compaction boundaries")
    add_common_arguments(outline)
    outline.add_argument("--windows", action="store_true", help="Group user anchors by compaction window")
    outline.add_argument("--direction", choices=("backward", "forward"), default="backward")
    add_output_control(outline, "outline", "limit", "Maximum records per page")
    add_output_control(outline, "outline", "preview-chars", "Maximum characters per excerpt")
    outline.set_defaults(handler=command_outline)

    slice_parser = subparsers.add_parser("slice", help="Page through safe records in a selected span or turn")
    add_common_arguments(slice_parser)
    slice_parser.add_argument("--direction", choices=("backward", "forward"), default="backward")
    add_output_control(slice_parser, "slice", "limit", "Maximum records per page")
    add_output_control(slice_parser, "slice", "preview-chars", "Maximum characters per excerpt")
    slice_parser.add_argument(
        "--kind",
        action="append",
        choices=("user", "assistant", "call", "result"),
    )
    slice_parser.add_argument("--include-query-actions", action="store_true")
    slice_parser.set_defaults(handler=command_slice)

    search = subparsers.add_parser("search", help="Find bounded candidates using literal term intersections")
    add_common_arguments(search)
    search.add_argument("--term", action="append", required=True,
                        help="Literal match on tool names, inputs and results. Repeat for more terms.")
    search.add_argument("--cursor-before-line", type=int)
    search.add_argument("--match", choices=("all", "any"), default="all")
    add_output_control(search, "search", "limit", "Maximum candidates per page")
    add_output_control(search, "search", "preview-chars", "Maximum characters per excerpt")
    search.add_argument("--include-query-actions", action="store_true")
    search.add_argument("--include-messages", action="store_true")
    search.add_argument("--successful", action="store_true",
                        help="Find paired successful executions matching call terms, newest first. "
                             "A successful process is only a candidate for a verified method.")
    search.add_argument(
        "--index-only", action="store_true",
        help="Return candidate anchors and states without body excerpts; input is still scanned",
    )
    search.set_defaults(handler=command_search)

    show = subparsers.add_parser("show", help="Expand selected safe records and related action chains")
    add_common_arguments(show)
    show.add_argument("--line", action="append", type=int, default=[])
    show.add_argument("--call-id", action="append", default=[])
    show.add_argument("--handle", action="append", default=[])
    show.add_argument("--term", action="append", default=[])
    fragment = show.add_mutually_exclusive_group()
    fragment.add_argument("--offset", type=capped_int(0, sys.maxsize), help="Start at a sanitized character offset")
    fragment.add_argument("--range", dest="char_range", type=char_range, metavar="START:END",
                          help="Read a half-open character range of one result --line")
    fragment.add_argument("--tail", action="store_true", help="Read the end of one result --line")
    fragment.add_argument("--before-text", help="Read just before an exact retained fragment")
    fragment.add_argument("--around", help="Read around an exact fragment in one result --line")
    show.add_argument("--occurrence", type=capped_int(1, sys.maxsize), help="One-based occurrence of an ambiguous fragment")
    show.add_argument("--include-related", action="store_true")
    show.add_argument(
        "--results-only", action="store_true",
        help="Project only results after related-chain selection; preserve chronological pagination",
    )
    add_output_control(show, "show", "limit", "Maximum selected records per page")
    add_output_control(show, "show", "preview-chars", "Maximum characters per excerpt")
    show.set_defaults(handler=command_show)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        target = resolve_target(args)
        if args.command == "recall":
            command_recall(args, target)
            return 0
        end = prior_boundary(target).line if target.scope == "prior" else None
        if args.command == "outline":
            loaded = load_outline(target, history_end=end)
        elif args.command == "show" and wants_fragment(args) and len(args.line) == 1:
            loaded = load_session(target, history_end=end, result_line=args.line[0])
        else:
            loaded = load_session(target, history_end=end)
        if args.command == "show" and not (
            args.line or args.call_id or args.handle or args.turn_id
        ):
            raise ValueError("show requires --line, --call-id, --handle, or --turn-id")
        if args.command == "search":
            if len(args.term) > MAX_SEARCH_TERMS:
                raise ValueError(f"search accepts at most {MAX_SEARCH_TERMS} terms")
            if any(not term.strip() for term in args.term):
                raise ValueError("search terms must not be empty")
            if any(len(term) > MAX_TERM_CHARS for term in args.term):
                raise ValueError(f"search terms must be at most {MAX_TERM_CHARS} characters")
        args.handler(args, loaded)
    except (OSError, ValueError) as error:
        print(json.dumps({"error": str(error), "incomplete": True}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
