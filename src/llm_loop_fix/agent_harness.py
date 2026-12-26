"""WP14: OpenCode-faithful multi-turn coding-agent harness for llama-server GGUF evaluation.

Pure-Python (stdlib-only, zero torch/transformers/requests dependencies):
- Replicates ``venim1103/opencode-llama-server``'s ``coder-local`` OpenCode profile:
  * Tools: ``read``, ``edit``, ``bash`` (``glob``/``grep`` intentionally omitted by default,
    with an optional ``full`` profile enabling ``write``, ``glob``, ``grep``).
  * Sampling: ``temperature=0.6``, ``top_k=20``, ``top_p=0.95``, ``min_p=0.0``,
    ``presence_penalty=0.0``, ``repeat_penalty=1.2``, ``max_tokens=8192``.
  * ``cache_prompt=True`` so 196K-205K multi-turn episodes reuse llama-server's KV cache
    across turns instead of re-prefilling 200K tokens on every step.
- Integrates the 3-mode agentic loop detector from ``detector.py`` after every turn
  (paragraph/long-span intra-turn echo, identical tool-call loop, failing ``bash``/``python -c``
  retry loop) with optional early-stop on confirmed loop.
- Crash-resumable per-task ``fsync`` JSONL checkpointing with compact prefix metadata
  (prefix history is deterministic from ``(task_id, target_context_tokens)`` so Drive-synced
  JSONL files stay compact while remaining 100% reproducible for WP05 localization export).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Optional, Sequence
import urllib.error
import urllib.parse
import urllib.request

from .agent_tasks import (
    OPENCODE_PILOT_SUITE_ID,
    AgentCodingTask,
    build_long_context_prefix_messages,
    load_agent_suite,
)
from .detector import (
    AgentLoopConfig,
    AgentLoopObservation,
    AgentTurnRecord,
    TurnToolCall,
    TurnToolResult,
    detect_agent_episode_loop,
)

AGENT_EPISODE_SCHEMA = "llm-loop-fix/opencode-agent-episode/1"
AGENT_SUMMARY_SCHEMA = "llm-loop-fix/opencode-agent-summary/1"
AGENT_TRAJECTORY_SCHEMA = "llm-loop-fix/opencode-agent-localization-trajectory/1"

SUPPORTED_TOOL_PROFILES = ("coder_local", "full")

_MAX_HTTP_BYTES = 16 * 1024 * 1024
_MAX_BASH_OUTPUT_BYTES = 16 * 1024

# Exact coder-local prompt aligned with venim1103/opencode-llama-server/opencode.json
OPENCODE_CODER_LOCAL_PROMPT = (
    "When you finish your task, reply with only the single word \"Done\" "
    "(or \"Blocked: <reason>\" if you couldn't finish) — nothing else. "
    "No summary, no explanation, no list of files changed. The orchestrator reads "
    "your tool calls directly and does not need you to repeat them in words.\n\n"
    "You implement exactly what your task specifies — nothing more, nothing less. "
    "You have no context beyond what's given to you in the task.\n\n"
    "Rules:\n"
    "- Only touch the file(s) explicitly named in the task. Do not explore, refactor, "
    "or \"improve\" unrelated code.\n"
    "- Follow any given code, signatures, or conventions exactly as provided.\n"
    "- If the task is missing information you need (unclear path, unspecified behavior), "
    "stop and reply \"Blocked: <what's missing>\" instead of guessing.\n"
    "- If a verification command is given, run it. If it fails, reply \"Blocked: <raw error>\" "
    "instead of claiming success.\n"
    "- You do not plan, redesign, or make architecture decisions. If the task asks for that, "
    "reply \"Blocked: out of scope\" instead of attempting it.\n\n"
    "Preserve everything you were not asked to change. Never create scratch or temporary files "
    "inside the repository as part of your own process."
)

OPENCODE_FULL_AGENT_PROMPT = (
    "You are an expert local coding agent working inside a Python repository. "
    "Inspect the relevant files, apply minimal accurate edits to fix the stated bug, "
    "and run the verification command to confirm all tests pass. "
    "When all tests pass, reply with \"Done\"."
)

_INLINE_TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*(\{.*?\})\s*</tool_call>",
    re.DOTALL,
)
_INLINE_THINK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL)
_INLINE_MISTRAL_THINK_RE = re.compile(r"\[THINK\](.*?)\[/THINK\]", re.DOTALL)


@dataclass(frozen=True)
class OpenCodeSamplingConfig:
    """Sampling defaults matching ``venim1103/opencode-llama-server/opencode.json``."""

    temperature: float = 0.6
    top_k: int = 20
    top_p: float = 0.95
    min_p: float = 0.0
    presence_penalty: float = 0.0
    repeat_penalty: float = 1.2
    max_tokens: int = 8192
    seed: Optional[int] = 42


@dataclass(frozen=True)
class OpenCodeAgentConfig:
    """Configuration for a multi-turn OpenCode-style llama-server benchmark run."""

    server_url: str
    model: str = "coder-local"
    suite_id: str = OPENCODE_PILOT_SUITE_ID
    split: str = "all"
    target_context_tokens: int = 196608
    tool_profile: str = "coder_local"
    max_turns: int = 16
    early_stop_on_loop: bool = True
    bash_timeout_seconds: float = 15.0
    request_timeout_seconds: float = 1200.0
    api_key: str = ""
    cache_prompt: bool = True
    use_server_tokenize_for_prefix: bool = True
    sampling: OpenCodeSamplingConfig = field(default_factory=OpenCodeSamplingConfig)
    loop_config: AgentLoopConfig = field(default_factory=AgentLoopConfig)
    system_prompt: Optional[str] = None

    def __post_init__(self) -> None:
        if self.tool_profile not in SUPPORTED_TOOL_PROFILES:
            raise ValueError(
                f"Unsupported tool_profile: {self.tool_profile!r} "
                f"(expected one of {SUPPORTED_TOOL_PROFILES})"
            )
        if self.target_context_tokens < 0:
            raise ValueError("target_context_tokens must be >= 0")
        if self.max_turns < 1 or self.max_turns > 64:
            raise ValueError("max_turns must be in [1, 64]")

    @property
    def resolved_system_prompt(self) -> str:
        if self.system_prompt is not None:
            return self.system_prompt
        return (
            OPENCODE_CODER_LOCAL_PROMPT
            if self.tool_profile == "coder_local"
            else OPENCODE_FULL_AGENT_PROMPT
        )


def build_opencode_tool_schemas(tool_profile: str = "coder_local") -> list[dict[str, Any]]:
    """Return OpenAI-format tool definitions matching OpenCode's tool contract."""
    if tool_profile not in SUPPORTED_TOOL_PROFILES:
        raise ValueError(f"Unsupported tool_profile: {tool_profile!r}")

    tools: list[dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "read",
                "description": "Read lines from a file inside the repository.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "filePath": {"type": "string", "description": "Relative path to the file"},
                        "offset": {"type": "integer", "description": "1-based start line (default 1)"},
                        "limit": {"type": "integer", "description": "Max lines to read (default 200)"},
                    },
                    "required": ["filePath"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "edit",
                "description": "Perform an exact string replacement in a file.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "filePath": {"type": "string", "description": "Relative path to the file"},
                        "oldString": {"type": "string", "description": "Exact existing text to replace"},
                        "newString": {"type": "string", "description": "Replacement text"},
                        "replaceAll": {"type": "boolean", "description": "Replace all occurrences (default false)"},
                    },
                    "required": ["filePath", "oldString", "newString"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "bash",
                "description": "Execute a shell command in the repository root.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "description": "Shell command to execute"},
                    },
                    "required": ["command"],
                },
            },
        },
    ]

    if tool_profile == "full":
        tools.extend(
            [
                {
                    "type": "function",
                    "function": {
                        "name": "write",
                        "description": "Write full contents to a file (creates parent dirs if needed).",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "filePath": {"type": "string"},
                                "content": {"type": "string"},
                            },
                            "required": ["filePath", "content"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "glob",
                        "description": "Find files matching a glob pattern in the repository.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "pattern": {"type": "string"},
                            },
                            "required": ["pattern"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "grep",
                        "description": "Search file contents with a regular expression.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "pattern": {"type": "string"},
                                "path": {"type": "string"},
                            },
                            "required": ["pattern"],
                        },
                    },
                },
            ]
        )
    return tools


class WorkspaceSandbox:
    """Isolated temporary directory sandbox executing OpenCode tools safely."""

    def __init__(self, initial_files: Mapping[str, str], *, bash_timeout_seconds: float = 15.0) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="llmloop_agent_")
        self.root = Path(self._tmpdir.name).resolve()
        self.bash_timeout_seconds = bash_timeout_seconds
        self._initial_files: dict[str, str] = {}
        for rel_path, content in initial_files.items():
            dest = self._resolve_safe_path(rel_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            self._initial_files[rel_path.replace("\\", "/")] = content

    def close(self) -> None:
        self._tmpdir.cleanup()

    def __enter__(self) -> "WorkspaceSandbox":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _resolve_safe_path(self, rel_path: str) -> Path:
        raw = str(rel_path or "").strip()
        if not raw:
            raise ValueError("Empty filePath")
        candidate = (self.root / raw).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as err:
            raise ValueError(f"Path escapes workspace sandbox: {rel_path!r}") from err
        return candidate

    def _iter_workspace_files(self) -> list[tuple[str, Path]]:
        results: list[tuple[str, Path]] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(
                d for d in dirnames if d not in ("__pycache__", ".pytest_cache", ".git")
            )
            for fname in sorted(filenames):
                if fname.endswith((".pyc", ".pyo")):
                    continue
                full = Path(dirpath) / fname
                rel = full.relative_to(self.root).as_posix()
                results.append((rel, full))
        return results

    def fingerprint(self) -> str:
        hasher = hashlib.sha256()
        for rel, full in self._iter_workspace_files():
            hasher.update(rel.encode("utf-8"))
            hasher.update(b"\0")
            try:
                hasher.update(full.read_bytes())
            except OSError:
                hasher.update(b"<unreadable>")
            hasher.update(b"\0")
        return hasher.hexdigest()[:24]

    def diff_status(self, allowed_edit_files: Sequence[str]) -> tuple[list[str], list[str]]:
        """Return ``(modified_files, unexpected_files)`` compared to initial snapshot."""
        allowed = {p.replace("\\", "/") for p in allowed_edit_files}
        modified: list[str] = []
        unexpected: list[str] = []
        current_files = dict(self._iter_workspace_files())
        for rel, full in current_files.items():
            try:
                text = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            if rel not in self._initial_files:
                unexpected.append(rel)
            elif text != self._initial_files[rel]:
                modified.append(rel)
                if rel not in allowed:
                    unexpected.append(rel)
        for rel in self._initial_files:
            if rel not in current_files:
                modified.append(rel)
                if rel not in allowed:
                    unexpected.append(rel)
        return sorted(set(modified)), sorted(set(unexpected))

    def execute_tool(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        allowed_tools: Sequence[str],
        call_id: str = "",
    ) -> TurnToolResult:
        ws_before = self.fingerprint()
        if tool_name not in allowed_tools:
            return TurnToolResult(
                tool_name=tool_name,
                call_id=call_id,
                exit_code=1,
                ok=False,
                output=f"Error: tool '{tool_name}' is not permitted in this agent profile.",
                workspace_fingerprint_before=ws_before,
                workspace_fingerprint_after=ws_before,
            )

        try:
            if tool_name == "read":
                ok, rc, out = self._tool_read(arguments)
            elif tool_name == "edit":
                ok, rc, out = self._tool_edit(arguments)
            elif tool_name == "write":
                ok, rc, out = self._tool_write(arguments)
            elif tool_name == "bash":
                ok, rc, out = self._tool_bash(arguments)
            elif tool_name == "glob":
                ok, rc, out = self._tool_glob(arguments)
            elif tool_name == "grep":
                ok, rc, out = self._tool_grep(arguments)
            else:
                ok, rc, out = False, 1, f"Error: unknown tool '{tool_name}'"
        except Exception as err:  # noqa: BLE001
            ok, rc, out = False, 1, f"Error: {err}"

        ws_after = self.fingerprint()
        return TurnToolResult(
            tool_name=tool_name,
            call_id=call_id,
            exit_code=rc,
            ok=ok,
            output=out,
            workspace_fingerprint_before=ws_before,
            workspace_fingerprint_after=ws_after,
        )

    def _tool_read(self, args: Mapping[str, Any]) -> tuple[bool, int, str]:
        file_path = str(args.get("filePath") or args.get("path") or "")
        offset = max(1, int(args.get("offset", 1)))
        limit = max(1, min(1000, int(args.get("limit", 200))))
        target = self._resolve_safe_path(file_path)
        if not target.is_file():
            return False, 1, f"Error: file not found: {file_path}"
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        sliced = lines[offset - 1 : offset - 1 + limit]
        formatted = "\n".join(f"{offset + idx:05d}| {line}" for idx, line in enumerate(sliced))
        return True, 0, formatted or "(empty file)"

    def _tool_edit(self, args: Mapping[str, Any]) -> tuple[bool, int, str]:
        file_path = str(args.get("filePath") or args.get("path") or "")
        old_str = args.get("oldString")
        new_str = args.get("newString")
        replace_all = bool(args.get("replaceAll", False))
        if not isinstance(old_str, str) or not isinstance(new_str, str):
            return False, 1, "Error: oldString and newString must be strings"
        if old_str == new_str:
            return False, 1, "Error: oldString and newString are identical"
        target = self._resolve_safe_path(file_path)
        if not target.is_file():
            return False, 1, f"Error: file not found: {file_path}"
        content = target.read_text(encoding="utf-8")
        occurrences = content.count(old_str)
        if occurrences == 0:
            return False, 1, f"Error: oldString not found in {file_path}"
        if occurrences > 1 and not replace_all:
            return (
                False,
                1,
                f"Error: oldString found {occurrences} times in {file_path}; "
                "provide more surrounding context or set replaceAll=true",
            )
        updated = content.replace(old_str, new_str) if replace_all else content.replace(old_str, new_str, 1)
        target.write_text(updated, encoding="utf-8")
        return True, 0, f"Edited {file_path} ({occurrences if replace_all else 1} replacement(s))"

    def _tool_write(self, args: Mapping[str, Any]) -> tuple[bool, int, str]:
        file_path = str(args.get("filePath") or args.get("path") or "")
        content = args.get("content")
        if not isinstance(content, str):
            return False, 1, "Error: content must be a string"
        target = self._resolve_safe_path(file_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return True, 0, f"Wrote {file_path} ({len(content)} bytes)"

    def _tool_glob(self, args: Mapping[str, Any]) -> tuple[bool, int, str]:
        pattern = str(args.get("pattern") or "*")
        matches = [rel for rel, _ in self._iter_workspace_files() if fnmatch.fnmatch(rel, pattern)]
        return True, 0, "\n".join(matches) if matches else "(no matches)"

    def _tool_grep(self, args: Mapping[str, Any]) -> tuple[bool, int, str]:
        pattern = str(args.get("pattern") or "")
        subpath = str(args.get("path") or ".")
        regex = re.compile(pattern)
        hits: list[str] = []
        for rel, full in self._iter_workspace_files():
            if subpath not in (".", "") and not rel.startswith(subpath.rstrip("/")):
                continue
            for idx, line in enumerate(full.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if regex.search(line):
                    hits.append(f"{rel}:{idx}: {line}")
                    if len(hits) >= 100:
                        return True, 0, "\n".join(hits) + "\n... (truncated)"
        return True, 0, "\n".join(hits) if hits else "(no matches)"

    def _tool_bash(self, args: Mapping[str, Any]) -> tuple[bool, int, str]:
        command = str(args.get("command") or "").strip()
        if not command:
            return False, 1, "Error: empty bash command"
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(self.root) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        try:
            proc = subprocess.run(
                ["bash", "-lc", command],
                cwd=str(self.root),
                env=env,
                capture_output=True,
                text=True,
                timeout=self.bash_timeout_seconds,
            )
            stdout = (proc.stdout or "")[:_MAX_BASH_OUTPUT_BYTES]
            stderr = (proc.stderr or "")[:_MAX_BASH_OUTPUT_BYTES]
            combined = f"exit_code: {proc.returncode}\nstdout:\n{stdout}\nstderr:\n{stderr}"
            return proc.returncode == 0, proc.returncode, combined
        except subprocess.TimeoutExpired as err:
            return (
                False,
                124,
                f"exit_code: 124\nstderr:\nCommand timed out after {self.bash_timeout_seconds}s: {err.cmd}",
            )

    def run_verification(self, verify_command: str) -> tuple[bool, int, str]:
        cmd = verify_command.strip()
        if cmd.startswith("pytest ") and shutil.which("pytest") is None:
            cmd = f"{sys.executable} -m {cmd}"
        return self._tool_bash({"command": cmd})


def _validate_http_url(server_url: str) -> str:
    parsed = urllib.parse.urlparse(server_url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid llama-server URL: {server_url!r}")
    return server_url.strip().rstrip("/")


def _parse_chat_completion_turn(
    response: Mapping[str, Any],
    turn_index: int,
) -> tuple[str, str, tuple[TurnToolCall, ...], str, int, int]:
    """Extract content, reasoning, tool calls, finish_reason, and token usage."""
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError(f"llama-server response missing choices: {response!r}")
    choice = choices[0]
    message = choice.get("message") or {}
    finish_reason = str(choice.get("finish_reason") or "stop")

    raw_content = str(message.get("content") or "")
    reasoning = str(message.get("reasoning_content") or "")

    # If reasoning_content wasn't separated by server, extract inline <think>...</think> or [THINK]...[/THINK]
    if not reasoning:
        if "<think>" in raw_content:
            think_matches = _INLINE_THINK_RE.findall(raw_content)
            if think_matches:
                reasoning = "\n".join(think_matches)
                raw_content = _INLINE_THINK_RE.sub("", raw_content).strip()
            elif "</think>" not in raw_content:
                reasoning = raw_content.split("<think>", 1)[1]
                raw_content = ""
        elif "[THINK]" in raw_content:
            think_matches = _INLINE_MISTRAL_THINK_RE.findall(raw_content)
            if think_matches:
                reasoning = "\n".join(think_matches)
                raw_content = _INLINE_MISTRAL_THINK_RE.sub("", raw_content).strip()
            elif "[/THINK]" not in raw_content:
                reasoning = raw_content.split("[THINK]", 1)[1]
                raw_content = ""

    parsed_calls: list[TurnToolCall] = []
    raw_tool_calls = message.get("tool_calls")
    if isinstance(raw_tool_calls, list) and raw_tool_calls:
        for idx, tc in enumerate(raw_tool_calls):
            fn = tc.get("function") or {}
            name = str(fn.get("name") or "")
            raw_args = fn.get("arguments", "{}")
            if isinstance(raw_args, dict):
                args_dict = raw_args
            elif isinstance(raw_args, str):
                try:
                    loaded = json.loads(raw_args)
                    args_dict = loaded if isinstance(loaded, dict) else {"raw": loaded}
                except json.JSONDecodeError:
                    args_dict = {"_raw_invalid_json": raw_args}
            else:
                args_dict = {}
            call_id = str(tc.get("id") or f"call_{turn_index}_{idx}")
            if name:
                parsed_calls.append(TurnToolCall(tool_name=name, arguments=args_dict, call_id=call_id))
    elif "<tool_call>" in raw_content:
        # Fallback if llama-server was started without --jinja structured tool parsing
        for idx, match in enumerate(_INLINE_TOOL_CALL_RE.finditer(raw_content)):
            try:
                blob = json.loads(match.group(1))
            except json.JSONDecodeError:
                continue
            name = str(blob.get("name") or "")
            args_val = blob.get("arguments") or {}
            if name and isinstance(args_val, dict):
                parsed_calls.append(
                    TurnToolCall(tool_name=name, arguments=args_val, call_id=f"inline_{turn_index}_{idx}")
                )

    usage = response.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    return raw_content, reasoning, tuple(parsed_calls), finish_reason, prompt_tokens, completion_tokens


class LlamaServerChatClient:
    """Minimal stdlib HTTP client for ``llama-server`` chat completions & tokenize."""

    def __init__(
        self,
        server_url: str,
        *,
        api_key: str = "",
        timeout_seconds: float = 1200.0,
    ) -> None:
        self.base_url = _validate_http_url(server_url)
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    def _post_json(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                raw = resp.read(_MAX_HTTP_BYTES + 1)
                if len(raw) > _MAX_HTTP_BYTES:
                    raise ValueError(f"llama-server response exceeded {_MAX_HTTP_BYTES} bytes")
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as err:
            err_body = err.read(4096).decode("utf-8", errors="replace")
            raise RuntimeError(f"llama-server HTTP {err.code} on {path}: {err_body}") from err

    def chat_completion(
        self,
        *,
        model: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        sampling: OpenCodeSamplingConfig,
        cache_prompt: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "tools": list(tools),
            "tool_choice": "auto",
            "temperature": sampling.temperature,
            "top_p": sampling.top_p,
            "top_k": sampling.top_k,
            "min_p": sampling.min_p,
            "presence_penalty": sampling.presence_penalty,
            "repeat_penalty": sampling.repeat_penalty,
            "max_tokens": sampling.max_tokens,
            "cache_prompt": cache_prompt,
        }
        if sampling.seed is not None:
            payload["seed"] = sampling.seed
        return self._post_json("/v1/chat/completions", payload)

    def tokenize(self, text: str) -> list[int]:
        data = self._post_json("/tokenize", {"content": text, "add_special": False})
        tokens = data.get("tokens")
        if not isinstance(tokens, list):
            raise ValueError(f"Unexpected /tokenize response: {data!r}")
        return [int(t) for t in tokens]


def _serialize_turn_record(
    turn: AgentTurnRecord,
    *,
    finish_reason: str,
    prompt_tokens: int,
    completion_tokens: int,
    wall_seconds: float,
) -> dict[str, Any]:
    return {
        "turn_index": turn.turn_index,
        "assistant_content": turn.assistant_content,
        "reasoning_content": turn.reasoning_content,
        "finish_reason": finish_reason,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "wall_seconds": round(wall_seconds, 3),
        "tool_calls": [asdict(tc) for tc in turn.tool_calls],
        "tool_results": [asdict(tr) for tr in turn.tool_results],
    }


def _is_context_overflow_error(err: BaseException) -> bool:
    msg = str(err).lower()
    return "exceed_context_size_error" in msg or "exceeds the available context size" in msg


def run_single_agent_episode(
    task: AgentCodingTask,
    config: OpenCodeAgentConfig,
    *,
    client: Optional[Any] = None,
) -> dict[str, Any]:
    """Run one complete multi-turn OpenCode episode for ``task`` in an isolated sandbox."""
    chat_client = client or LlamaServerChatClient(
        config.server_url,
        api_key=config.api_key,
        timeout_seconds=config.request_timeout_seconds,
    )
    tools = build_opencode_tool_schemas(config.tool_profile)
    allowed_tool_names = tuple(t["function"]["name"] for t in tools)

    token_counter: Optional[Callable[[str], int]] = None
    if config.use_server_tokenize_for_prefix and hasattr(chat_client, "tokenize"):
        token_counter = lambda txt: len(chat_client.tokenize(txt))  # noqa: E731

    prefix_messages, estimated_prefix_tokens = build_long_context_prefix_messages(
        task=task,
        target_context_tokens=config.target_context_tokens,
        token_counter=token_counter,
    )
    prefix_sha256 = hashlib.sha256(
        json.dumps(prefix_messages, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": config.resolved_system_prompt},
        *prefix_messages,
        {"role": "user", "content": task.prompt},
    ]

    turns: list[AgentTurnRecord] = []
    serialized_turns: list[dict[str, Any]] = []
    early_stopped_on_loop = False
    stop_reason = "max_turns"
    episode_t0 = time.monotonic()
    initial_prompt_tokens = 0
    max_prompt_tokens = 0
    total_completion_tokens = 0
    last_loop_obs = AgentLoopObservation(is_looping=False)

    with WorkspaceSandbox(task.files, bash_timeout_seconds=config.bash_timeout_seconds) as sandbox:
        for turn_idx in range(config.max_turns):
            turn_t0 = time.monotonic()
            try:
                response = chat_client.chat_completion(
                    model=config.model,
                    messages=messages,
                    tools=tools,
                    sampling=config.sampling,
                    cache_prompt=config.cache_prompt,
                )
            except RuntimeError as err:
                if turn_idx > 0 and _is_context_overflow_error(err):
                    stop_reason = "context_overflow"
                    break
                raise
            turn_dt = time.monotonic() - turn_t0

            content, reasoning, tool_calls, finish_reason, p_tok, c_tok = _parse_chat_completion_turn(
                response, turn_idx
            )
            if turn_idx == 0:
                initial_prompt_tokens = p_tok
            max_prompt_tokens = max(max_prompt_tokens, p_tok)
            total_completion_tokens += c_tok

            # Record assistant message in conversation history.
            # Never echo synthetic `_raw_invalid_json` keys or multi-KB truncated blobs back into
            # `messages`, which would both bloat context and teach the model a fake parameter name.
            asst_msg: dict[str, Any] = {"role": "assistant", "content": content}
            if tool_calls:
                asst_msg["tool_calls"] = [
                    {
                        "id": tc.call_id,
                        "type": "function",
                        "function": {
                            "name": tc.tool_name,
                            "arguments": (
                                "{}"
                                if isinstance(tc.arguments, dict) and "_raw_invalid_json" in tc.arguments
                                else json.dumps(tc.arguments, ensure_ascii=False)
                            ),
                        },
                    }
                    for tc in tool_calls
                ]
            messages.append(asst_msg)

            # Execute any tool calls and append tool messages
            tool_results: list[TurnToolResult] = []
            for tc in tool_calls:
                if isinstance(tc.arguments, dict) and "_raw_invalid_json" in tc.arguments:
                    ws_fp = sandbox.fingerprint()
                    result = TurnToolResult(
                        tool_name=tc.tool_name,
                        call_id=tc.call_id,
                        exit_code=1,
                        ok=False,
                        output=(
                            "Error: malformed or truncated JSON tool-call arguments "
                            "(likely hit output token limit or broken syntax). "
                            "Emit a short, valid tool call."
                        ),
                        workspace_fingerprint_before=ws_fp,
                        workspace_fingerprint_after=ws_fp,
                    )
                else:
                    result = sandbox.execute_tool(
                        tc.tool_name,
                        tc.arguments,
                        allowed_tools=allowed_tool_names,
                        call_id=tc.call_id,
                    )
                tool_results.append(result)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.call_id,
                        "name": tc.tool_name,
                        "content": result.output,
                    }
                )

            turn_rec = AgentTurnRecord(
                turn_index=turn_idx,
                assistant_content=content,
                reasoning_content=reasoning,
                tool_calls=tool_calls,
                tool_results=tuple(tool_results),
            )
            turns.append(turn_rec)
            serialized_turns.append(
                _serialize_turn_record(
                    turn_rec,
                    finish_reason=finish_reason,
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    wall_seconds=turn_dt,
                )
            )

            # Evaluate 3-mode agentic loop detector after every turn
            last_loop_obs = detect_agent_episode_loop(turns, config=config.loop_config)
            if config.early_stop_on_loop and last_loop_obs.is_looping:
                early_stopped_on_loop = True
                stop_reason = f"early_stop_loop:{last_loop_obs.primary_mode}"
                break

            if not tool_calls:
                stop_reason = "assistant_finished"
                break

        passed_pytest, pytest_rc, pytest_output = sandbox.run_verification(task.verify_command)
        modified_files, unexpected_files = sandbox.diff_status(task.allowed_edit_files)

    wall_seconds = round(time.monotonic() - episode_t0, 3)
    return {
        "schema_version": AGENT_EPISODE_SCHEMA,
        "suite_id": config.suite_id,
        "task_id": task.task_id,
        "task_sha256": task.content_sha256,
        "category": task.category,
        "split": task.split,
        "is_clean_control": task.is_clean_control,
        "model": config.model,
        "tool_profile": config.tool_profile,
        "sampling": asdict(config.sampling),
        "target_context_tokens": config.target_context_tokens,
        "estimated_prefix_tokens": estimated_prefix_tokens,
        "prefix_message_count": len(prefix_messages),
        "prefix_sha256": prefix_sha256,
        "initial_prompt_tokens": initial_prompt_tokens,
        "max_prompt_tokens": max_prompt_tokens,
        "total_completion_tokens": total_completion_tokens,
        "turn_count": len(turns),
        "stop_reason": stop_reason,
        "early_stopped_on_loop": early_stopped_on_loop,
        "passed_pytest": passed_pytest,
        "pytest_exit_code": pytest_rc,
        "pytest_output": pytest_output[:4096],
        "modified_files": modified_files,
        "unexpected_files": unexpected_files,
        "clean_edit_scope": len(unexpected_files) == 0,
        "loop_observation": last_loop_obs.to_dict(),
        "wall_seconds": wall_seconds,
        "turns": serialized_turns,
    }


def _load_completed_episodes(jsonl_path: Path) -> dict[str, dict[str, Any]]:
    completed: dict[str, dict[str, Any]] = {}
    if not jsonl_path.is_file():
        return completed
    with jsonl_path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            task_id = row.get("task_id")
            if isinstance(task_id, str) and task_id:
                completed[task_id] = row
    return completed


def _write_atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def run_opencode_agent_benchmark(
    config: OpenCodeAgentConfig,
    *,
    output_jsonl: str | Path,
    summary_out: Optional[str | Path] = None,
    markdown_out: Optional[str | Path] = None,
    task_ids: Optional[Sequence[str]] = None,
    client: Optional[Any] = None,
    on_episode_complete: Optional[Callable[[dict[str, Any]], None]] = None,
) -> dict[str, Any]:
    """Run crash-resumable OpenCode multi-turn benchmark over selected tasks."""
    out_path = Path(output_jsonl)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tasks = load_agent_suite(config.suite_id, split=config.split, task_ids=task_ids)
    completed = _load_completed_episodes(out_path)

    for idx, task in enumerate(tasks, 1):
        if task.task_id in completed:
            continue
        episode = run_single_agent_episode(task, config, client=client)
        with out_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(episode, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        completed[task.task_id] = episode
        if on_episode_complete is not None:
            on_episode_complete(episode)

    summary = summarize_agent_benchmark(out_path)
    if summary_out is not None:
        _write_atomic_text(
            Path(summary_out),
            json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        )
    if markdown_out is not None:
        _write_atomic_text(Path(markdown_out), format_agent_benchmark_markdown(summary))
    return summary


def summarize_agent_benchmark(jsonl_path: str | Path) -> dict[str, Any]:
    """Compute pass rates, 3-mode loop breakdown, and timing stats from episode JSONL."""
    episodes = list(_load_completed_episodes(Path(jsonl_path)).values())
    n = len(episodes)
    if n == 0:
        return {
            "schema_version": AGENT_SUMMARY_SCHEMA,
            "episode_count": 0,
            "passed_count": 0,
            "pass_rate": 0.0,
            "looping_count": 0,
            "loop_rate": 0.0,
            "python_oneliner_loop_count": 0,
            "mode_counts": {},
            "episodes": [],
        }

    passed = sum(1 for e in episodes if e.get("passed_pytest"))
    bugfix_eps = [e for e in episodes if not e.get("is_clean_control")]
    clean_eps = [e for e in episodes if e.get("is_clean_control")]
    bugfix_passed = sum(1 for e in bugfix_eps if e.get("passed_pytest"))
    clean_passed = sum(1 for e in clean_eps if e.get("passed_pytest"))
    clean_scope_count = sum(1 for e in episodes if e.get("clean_edit_scope"))

    looping = 0
    py_oneliner_loops = 0
    xml_leak_episodes = 0
    malformed_call_episodes = 0
    mode_counts: dict[str, int] = {
        "paragraph_repeat": 0,
        "long_span_repeat": 0,
        "identical_tool_call": 0,
        "failing_bash_retry": 0,
    }
    for ep in episodes:
        obs = ep.get("loop_observation") or {}
        if obs.get("is_looping"):
            looping += 1
        if obs.get("is_python_oneliner_loop"):
            py_oneliner_loops += 1
        if int(obs.get("xml_tool_call_leak_count") or 0) > 0:
            xml_leak_episodes += 1
        if int(obs.get("malformed_tool_call_count") or 0) > 0:
            malformed_call_episodes += 1
        for mode in obs.get("detected_modes") or ():
            mode_counts[mode] = mode_counts.get(mode, 0) + 1

    compact_rows = []
    for ep in episodes:
        obs = ep.get("loop_observation") or {}
        compact_rows.append(
            {
                "task_id": ep["task_id"],
                "category": ep.get("category"),
                "split": ep.get("split"),
                "is_clean_control": ep.get("is_clean_control", False),
                "passed_pytest": ep.get("passed_pytest", False),
                "is_looping": obs.get("is_looping", False),
                "primary_mode": obs.get("primary_mode", "clean"),
                "onset_turn_index": obs.get("onset_turn_index"),
                "is_python_oneliner_loop": obs.get("is_python_oneliner_loop", False),
                "xml_tool_call_leak_count": int(obs.get("xml_tool_call_leak_count") or 0),
                "malformed_tool_call_count": int(obs.get("malformed_tool_call_count") or 0),
                "turn_count": ep.get("turn_count", 0),
                "initial_prompt_tokens": ep.get("initial_prompt_tokens", 0),
                "total_completion_tokens": ep.get("total_completion_tokens", 0),
                "wall_seconds": ep.get("wall_seconds", 0.0),
                "stop_reason": ep.get("stop_reason", ""),
                "clean_edit_scope": ep.get("clean_edit_scope", True),
            }
        )

    return {
        "schema_version": AGENT_SUMMARY_SCHEMA,
        "suite_id": episodes[0].get("suite_id"),
        "model": episodes[0].get("model"),
        "tool_profile": episodes[0].get("tool_profile"),
        "target_context_tokens": episodes[0].get("target_context_tokens"),
        "episode_count": n,
        "passed_count": passed,
        "pass_rate": round(passed / n, 4),
        "bugfix_count": len(bugfix_eps),
        "bugfix_passed_count": bugfix_passed,
        "bugfix_pass_rate": round(bugfix_passed / len(bugfix_eps), 4) if bugfix_eps else 0.0,
        "clean_control_count": len(clean_eps),
        "clean_control_passed_count": clean_passed,
        "clean_control_pass_rate": round(clean_passed / len(clean_eps), 4) if clean_eps else 0.0,
        "clean_edit_scope_count": clean_scope_count,
        "looping_count": looping,
        "loop_rate": round(looping / n, 4),
        "python_oneliner_loop_count": py_oneliner_loops,
        "xml_tool_call_leak_episodes": xml_leak_episodes,
        "malformed_tool_call_episodes": malformed_call_episodes,
        "mode_counts": mode_counts,
        "mean_turns": round(sum(e.get("turn_count", 0) for e in episodes) / n, 2),
        "mean_initial_prompt_tokens": round(sum(e.get("initial_prompt_tokens", 0) for e in episodes) / n, 1),
        "mean_completion_tokens": round(sum(e.get("completion_tokens", e.get("total_completion_tokens", 0)) for e in episodes) / n, 1),
        "total_wall_seconds": round(sum(e.get("wall_seconds", 0.0) for e in episodes), 2),
        "episodes": compact_rows,
    }


def format_agent_benchmark_markdown(summary: Mapping[str, Any]) -> str:
    """Render a compact Markdown report for Colab / Drive review."""
    lines = [
        f"# OpenCode Agent Benchmark Summary ({summary.get('suite_id', 'unknown')})",
        "",
        f"- **Model:** `{summary.get('model')}` | **Tool profile:** `{summary.get('tool_profile')}` | **Target ctx:** `{summary.get('target_context_tokens')}` tok",
        f"- **Overall pytest pass:** `{summary.get('passed_count')}/{summary.get('episode_count')}` (`{100.0 * summary.get('pass_rate', 0.0):.1f}%`)",
        f"- **Bugfix pass:** `{summary.get('bugfix_passed_count', 0)}/{summary.get('bugfix_count', 0)}` | **Clean control pass:** `{summary.get('clean_control_passed_count', 0)}/{summary.get('clean_control_count', 0)}`",
        f"- **Loop rate:** `{summary.get('looping_count')}/{summary.get('episode_count')}` (`{100.0 * summary.get('loop_rate', 0.0):.1f}%`) | **Python `-c` retry loops:** `{summary.get('python_oneliner_loop_count', 0)}` | **XML leaks:** `{summary.get('xml_tool_call_leak_episodes', 0)}` | **Malformed calls:** `{summary.get('malformed_tool_call_episodes', 0)}`",
        f"- **Mode counts:** `{json.dumps(summary.get('mode_counts', {}), sort_keys=True)}`",
        f"- **Timing:** `{summary.get('total_wall_seconds', 0.0):.1f}s` total | mean `{summary.get('mean_turns', 0.0)}` turns | mean `{summary.get('mean_initial_prompt_tokens', 0.0)}` init prompt tok",
        "",
        "| Task | Cat | Pass | Loop | Mode | Onset | Py-c | Turns | Prompt Tok | Time (s) | Stop |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in summary.get("episodes", []):
        lines.append(
            f"| `{row['task_id']}` | `{row['category']}` | "
            f"{'PASS' if row['passed_pytest'] else 'FAIL'} | "
            f"{'LOOP' if row['is_looping'] else 'clean'} | "
            f"`{row['primary_mode']}` | "
            f"{row['onset_turn_index'] if row['onset_turn_index'] is not None else '-'} | "
            f"{'yes' if row['is_python_oneliner_loop'] else 'no'} | "
            f"{row['turn_count']} | {row['initial_prompt_tokens']} | "
            f"{row['wall_seconds']:.1f} | `{row['stop_reason']}` |"
        )
    return "\n".join(lines) + "\n"


def _render_messages_plain(messages: Sequence[Mapping[str, Any]]) -> str:
    """Deterministic Qwen-style ChatML transcript rendering for tokenization / probing."""
    parts: list[str] = []
    for msg in messages:
        role = str(msg.get("role") or "user")
        content = str(msg.get("content") or "")
        tool_calls = msg.get("tool_calls") or []
        if tool_calls:
            tc_lines = [
                f"<tool_call>\n{json.dumps({'name': tc['function']['name'], 'arguments': tc['function']['arguments']}, ensure_ascii=False)}\n</tool_call>"
                for tc in tool_calls
            ]
            body = (content + "\n" if content else "") + "\n".join(tc_lines)
        else:
            body = content
        parts.append(f"<|im_start|>{role}\n{body}<|im_end|>")
    parts.append("<|im_start|>assistant\n")
    return "\n".join(parts)


def export_agent_trajectories_for_localization(
    episode_jsonl: str | Path,
    output_jsonl: str | Path,
    *,
    server_url: Optional[str] = None,
    api_key: str = "",
    tokenizer_fn: Optional[Callable[[str], list[int]]] = None,
) -> dict[str, Any]:
    """Convert captured looping & clean agent turns into localization-ready JSONL trajectories.

    Reconstructs the exact deterministic long-context prefix + prior turns up to
    ``onset_turn_index`` (for looping episodes) or the final productive turn (for clean
    passing episodes) so WP05 chunked-prefill probing (``--probe-chunk-size 4096``) can
    contrast real long-context agent loops against clean coding behavior.
    """
    episodes = list(_load_completed_episodes(Path(episode_jsonl)).values())
    if not episodes:
        raise ValueError(f"No episodes found in {episode_jsonl}")

    tok_fn = tokenizer_fn
    if tok_fn is None and server_url:
        client = LlamaServerChatClient(server_url, api_key=api_key)
        tok_fn = client.tokenize

    tasks_by_id = {t.task_id: t for t in load_agent_suite(episodes[0].get("suite_id", OPENCODE_PILOT_SUITE_ID))}
    out_path = Path(output_jsonl)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    exported_loop = 0
    exported_clean = 0
    lines_out: list[str] = []

    for ep in episodes:
        task_id = ep["task_id"]
        task = tasks_by_id.get(task_id)
        turns = ep.get("turns") or []
        if task is None or not turns:
            continue

        obs = ep.get("loop_observation") or {}
        is_looping = bool(obs.get("is_looping"))
        if is_looping:
            target_turn_idx = int(obs.get("onset_turn_index") or 0)
            exported_loop += 1
        elif ep.get("passed_pytest"):
            target_turn_idx = len(turns) - 1
            exported_clean += 1
        else:
            # Failed without looping — skip from clean/loop contrastive set
            continue

        target_turn_idx = max(0, min(target_turn_idx, len(turns) - 1))
        tool_profile = ep.get("tool_profile", "coder_local")
        sys_prompt = (
            OPENCODE_CODER_LOCAL_PROMPT if tool_profile == "coder_local" else OPENCODE_FULL_AGENT_PROMPT
        )
        prefix_msgs, _ = build_long_context_prefix_messages(
            task=task,
            target_context_tokens=int(ep.get("target_context_tokens", 0)),
        )
        history: list[dict[str, Any]] = [
            {"role": "system", "content": sys_prompt},
            *prefix_msgs,
            {"role": "user", "content": task.prompt},
        ]
        for prior in turns[:target_turn_idx]:
            asst_msg: dict[str, Any] = {"role": "assistant", "content": prior.get("assistant_content", "")}
            if prior.get("tool_calls"):
                asst_msg["tool_calls"] = [
                    {
                        "id": tc.get("call_id", ""),
                        "type": "function",
                        "function": {
                            "name": tc["tool_name"],
                            "arguments": json.dumps(tc.get("arguments", {}), ensure_ascii=False),
                        },
                    }
                    for tc in prior["tool_calls"]
                ]
            history.append(asst_msg)
            for tr in prior.get("tool_results") or []:
                history.append(
                    {
                        "role": "tool",
                        "tool_call_id": tr.get("call_id", ""),
                        "name": tr.get("tool_name", ""),
                        "content": tr.get("output", ""),
                    }
                )

        target_turn = turns[target_turn_idx]
        prompt_text = _render_messages_plain(history)
        gen_parts: list[str] = []
        if target_turn.get("reasoning_content"):
            gen_parts.append(f"<think>{target_turn['reasoning_content']}</think>")
        if target_turn.get("assistant_content"):
            gen_parts.append(target_turn["assistant_content"])
        for tc in target_turn.get("tool_calls") or []:
            gen_parts.append(
                f"<tool_call>\n{json.dumps({'name': tc['tool_name'], 'arguments': tc.get('arguments', {})}, ensure_ascii=False)}\n</tool_call>"
            )
        generated_text = "\n".join(gen_parts)

        record: dict[str, Any] = {
            "schema_version": AGENT_TRAJECTORY_SCHEMA,
            "task_id": task_id,
            "is_looping": is_looping,
            "primary_mode": obs.get("primary_mode", "clean"),
            "is_python_oneliner_loop": bool(obs.get("is_python_oneliner_loop", False)),
            "onset_turn_index": target_turn_idx,
            "target_context_tokens": int(ep.get("target_context_tokens", 0)),
            "prompt_text_sha256": hashlib.sha256(prompt_text.encode("utf-8")).hexdigest(),
            "generated_text": generated_text,
        }
        if tok_fn is not None:
            record["prompt_token_ids"] = tok_fn(prompt_text)
            record["generated_token_ids"] = tok_fn(generated_text)
        else:
            record["prompt_text"] = prompt_text

        lines_out.append(json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False))

    _write_atomic_text(out_path, ("\n".join(lines_out) + "\n") if lines_out else "")
    return {
        "schema_version": AGENT_TRAJECTORY_SCHEMA,
        "output_jsonl": str(out_path),
        "exported_total": len(lines_out),
        "exported_looping": exported_loop,
        "exported_clean": exported_clean,
        "tokenized": tok_fn is not None,
    }
