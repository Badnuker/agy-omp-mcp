"""Wrapper around the local `omp` (oh-my-pi) CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

READ_ONLY_TOOLS = "read,grep,glob"
VALID_THINKING_LEVELS = frozenset(
    {"off", "minimal", "low", "medium", "high", "xhigh", "max", "auto"}
)


class OmpError(RuntimeError):
    """Raised when invoking or parsing output from local `omp` fails."""


@dataclass
class OmpRunResult:
    """Structured result of a single `omp --mode json -p` invocation."""

    ok: bool
    text: str
    model: str | None = None
    provider: str | None = None
    model_id: str | None = None
    models_used: list[str] = field(default_factory=list)
    requested_model: str | None = None
    configured_default_model: str | None = None
    thinking_level: str | None = None
    session_id: str | None = None
    cwd: str | None = None
    duration_ms: int = 0
    usage: dict[str, Any] = field(default_factory=dict)
    tools_used: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    returncode: int | None = None

    @property
    def display_model(self) -> str:
        """Best human-readable identifier for the model used in this run."""
        if self.model:
            return self.model
        if self.requested_model:
            return f"{self.requested_model} (requested)"
        if self.configured_default_model:
            return f"{self.configured_default_model} (default)"
        return "unknown"

    def to_metadata(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "model": self.display_model,
            "resolved_model": self.model,
            "provider": self.provider,
            "model_id": self.model_id,
            "models_used": self.models_used,
            "requested_model": self.requested_model,
            "configured_default_model": self.configured_default_model,
            "thinking_level": self.thinking_level,
            "session_id": self.session_id,
            "cwd": self.cwd,
            "duration_ms": self.duration_ms,
            "usage": self.usage,
            "tools_used": self.tools_used,
            "error": self.error,
            "returncode": self.returncode,
        }


def find_omp_binary() -> str:
    """Resolve the local `omp` executable path."""
    env_bin = os.environ.get("OMP_BIN", "").strip()
    if env_bin:
        if Path(env_bin).is_file():
            return env_bin
        found = shutil.which(env_bin)
        if found:
            return found
        raise OmpError(f"OMP_BIN is set to '{env_bin}', but the executable was not found.")

    found = shutil.which("omp")
    if found:
        return found

    home = Path.home()
    candidates = [
        home / ".bun" / "bin" / "omp.exe",
        home / ".bun" / "bin" / "omp",
        home / ".local" / "bin" / "omp",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    raise OmpError(
        "Could not locate the local `omp` executable in PATH or ~/.bun/bin. "
        "Install oh-my-pi (`omp`) or set the OMP_BIN environment variable."
    )


def _run_omp_json_command(args: list[str], timeout: float = 15.0) -> Any:
    """Run a quick non-interactive `omp` subcommand that outputs JSON."""
    omp_bin = find_omp_binary()
    proc = subprocess.run(
        [omp_bin, *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise OmpError(f"`omp {' '.join(args)}` exited with code {proc.returncode}: {detail}")
    raw = proc.stdout.strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OmpError(f"Failed to parse JSON from `omp {' '.join(args)}`: {exc}") from exc


def get_omp_model_config(timeout: float = 15.0) -> dict[str, Any]:
    """Query local `omp` for configured default model, role models, presets, and thinking level."""
    model_roles: dict[str, Any] = {}
    model_presets: dict[str, Any] = {}
    default_thinking: str | None = None
    omp_version: str | None = None

    try:
        omp_bin = find_omp_binary()
        ver_proc = subprocess.run(
            [omp_bin, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
        )
        if ver_proc.returncode == 0:
            omp_version = ver_proc.stdout.strip()
    except Exception:
        omp_version = None

    roles_resp = _run_omp_json_command(["config", "get", "modelRoles", "--json"], timeout=timeout)
    if isinstance(roles_resp, dict) and isinstance(roles_resp.get("value"), dict):
        model_roles = roles_resp["value"]

    try:
        presets_resp = _run_omp_json_command(
            ["config", "get", "modelPresets", "--json"], timeout=timeout
        )
        if isinstance(presets_resp, dict) and isinstance(presets_resp.get("value"), dict):
            model_presets = presets_resp["value"]
    except OmpError:
        pass

    try:
        thinking_resp = _run_omp_json_command(
            ["config", "get", "defaultThinkingLevel", "--json"], timeout=timeout
        )
        if isinstance(thinking_resp, dict):
            val = thinking_resp.get("value")
            if isinstance(val, str):
                default_thinking = val
    except OmpError:
        pass

    return {
        "omp_version": omp_version,
        "omp_binary": find_omp_binary(),
        "default_model": model_roles.get("default"),
        "model_roles": model_roles,
        "model_presets": model_presets,
        "default_thinking_level": default_thinking,
    }


def list_omp_models(filter_text: str | None = None, timeout: float = 20.0) -> list[dict[str, Any]]:
    """List available chat models from local `omp models --json`."""
    data = _run_omp_json_command(["models", "--json"], timeout=timeout)
    raw_models = data.get("models", []) if isinstance(data, dict) else []
    needle = (filter_text or "").strip().lower()
    results: list[dict[str, Any]] = []
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        selector = str(item.get("selector") or "")
        provider = str(item.get("provider") or "")
        model_id = str(item.get("id") or "")
        name = str(item.get("name") or "")
        if needle:
            haystack = f"{selector} {provider} {model_id} {name}".lower()
            if needle not in haystack:
                continue
        results.append(
            {
                "selector": selector or (f"{provider}/{model_id}" if provider and model_id else model_id),
                "provider": provider,
                "id": model_id,
                "name": name,
                "reasoning": bool(item.get("reasoning")),
                "context_window": item.get("contextWindow"),
            }
        )
    return results


def build_omp_command(
    *,
    omp_bin: str,
    prompt: str,
    cwd: str | None = None,
    model: str | None = None,
    thinking: str | None = None,
    session_id: str | None = None,
    read_only: bool = False,
    allow_codebase_read: bool = True,
    tools: str | None = None,
    ephemeral: bool = False,
    max_time: int | None = None,
) -> list[str]:
    """Build the `omp` CLI command line for headless JSON execution."""
    cmd = [omp_bin, "--mode", "json", "-p"]

    if cwd:
        cmd.extend(["--cwd", cwd])

    if model:
        cmd.extend(["--model", model.strip()])

    if thinking:
        level = thinking.strip().lower()
        if level not in VALID_THINKING_LEVELS:
            raise OmpError(
                f"Invalid thinking level '{thinking}'. "
                f"Expected one of: {', '.join(sorted(VALID_THINKING_LEVELS))}."
            )
        cmd.extend(["--thinking", level])

    if session_id:
        cmd.extend(["--resume", session_id.strip()])
    elif ephemeral:
        cmd.append("--no-session")

    if read_only:
        cmd.append("--no-tools")
        if allow_codebase_read:
            cmd.extend(["--tools", READ_ONLY_TOOLS])
    else:
        cmd.append("--auto-approve")
        if tools:
            cmd.extend(["--tools", tools.strip()])

    if max_time and max_time > 0:
        cmd.extend(["--max-time", str(int(max_time))])

    cmd.append(prompt)
    return cmd


def _extract_text_from_message(message: dict[str, Any]) -> str:
    """Extract concatenated text blocks from an `omp` assistant message payload."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
    return "".join(parts)


def _format_model_name(provider: str | None, model_id: str | None) -> str | None:
    if provider and model_id:
        if model_id.startswith(f"{provider}/"):
            return model_id
        return f"{provider}/{model_id}"
    return model_id or provider or None


class OmpEventAccumulator:
    """Incrementally parses JSONL events emitted by `omp --mode json -p`."""

    def __init__(
        self,
        *,
        requested_model: str | None = None,
        configured_default_model: str | None = None,
        cwd: str | None = None,
        on_model_detected: Callable[[str], None] | None = None,
        on_tool_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.requested_model = requested_model
        self.configured_default_model = configured_default_model
        self.cwd = cwd
        self._on_model_detected = on_model_detected
        self._on_tool_event = on_tool_event

        self.session_id: str | None = None
        self.thinking_level: str | None = None
        self.provider: str | None = None
        self.model_id: str | None = None
        self.model: str | None = None
        self.models_used: list[str] = []
        self.usage: dict[str, Any] = {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
            "totalTokens": 0,
            "costUsd": 0.0,
        }
        self.tools_used: list[dict[str, Any]] = []
        self._assistant_texts: list[str] = []
        self._final_assistant_text: str | None = None
        self._non_json_lines: list[str] = []
        self._error_messages: list[str] = []

    def _record_model(self, provider: Any, model_id: Any) -> None:
        prov_str = provider.strip() if isinstance(provider, str) and provider.strip() else None
        mod_str = model_id.strip() if isinstance(model_id, str) and model_id.strip() else None
        full = _format_model_name(prov_str, mod_str)
        if not full:
            return
        is_new = full not in self.models_used
        if is_new:
            self.models_used.append(full)
        self.provider = prov_str or self.provider
        self.model_id = mod_str or self.model_id
        self.model = full
        if is_new and self._on_model_detected:
            try:
                self._on_model_detected(full)
            except Exception:
                pass

    def _accumulate_usage(self, usage: Any) -> None:
        if not isinstance(usage, dict):
            return
        for key in ("input", "output", "cacheRead", "cacheWrite", "totalTokens"):
            val = usage.get(key)
            if isinstance(val, (int, float)):
                self.usage[key] = int(self.usage.get(key, 0) + val)
        cost = usage.get("cost")
        if isinstance(cost, dict) and isinstance(cost.get("total"), (int, float)):
            self.usage["costUsd"] = round(float(self.usage.get("costUsd", 0.0)) + float(cost["total"]), 6)

    def feed_line(self, line: str) -> None:
        stripped = line.strip()
        if not stripped:
            return
        if not stripped.startswith("{"):
            self._non_json_lines.append(stripped)
            return
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            self._non_json_lines.append(stripped)
            return
        if not isinstance(event, dict):
            return

        etype = event.get("type")

        if etype == "session":
            sid = event.get("id")
            if isinstance(sid, str) and sid:
                self.session_id = sid
            ecwd = event.get("cwd")
            if isinstance(ecwd, str) and ecwd:
                self.cwd = ecwd

        elif etype == "thinking_level_changed":
            resolved = event.get("resolved") or event.get("thinkingLevel")
            if isinstance(resolved, str) and resolved:
                self.thinking_level = resolved

        elif etype == "message_start":
            msg = event.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                self._record_model(msg.get("provider"), msg.get("model"))

        elif etype == "message_end":
            msg = event.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                self._record_model(msg.get("provider"), msg.get("model"))
                self._accumulate_usage(msg.get("usage"))
                stop_reason = msg.get("stopReason")
                err_msg = msg.get("errorMessage")
                if stop_reason == "error" and isinstance(err_msg, str) and err_msg:
                    self._error_messages.append(err_msg)
                text = _extract_text_from_message(msg).strip()
                if text:
                    self._assistant_texts.append(text)
                    self._final_assistant_text = text

        elif etype == "turn_end":
            msg = event.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                self._record_model(msg.get("provider"), msg.get("model"))
                text = _extract_text_from_message(msg).strip()
                if text:
                    self._final_assistant_text = text

        elif etype == "tool_execution_start":
            tool_name = str(event.get("toolName") or "unknown")
            args = event.get("args") if isinstance(event.get("args"), dict) else {}
            entry = {
                "tool": tool_name,
                "path": args.get("path") or args.get("file_path") or args.get("command"),
            }
            self.tools_used.append(entry)
            if self._on_tool_event:
                try:
                    self._on_tool_event(tool_name, args)
                except Exception:
                    pass

        elif etype == "agent_end":
            messages = event.get("messages")
            if isinstance(messages, list):
                for msg in reversed(messages):
                    if isinstance(msg, dict) and msg.get("role") == "assistant":
                        self._record_model(msg.get("provider"), msg.get("model"))
                        text = _extract_text_from_message(msg).strip()
                        if text:
                            self._final_assistant_text = text
                            break

        elif etype == "error":
            err = event.get("error") or event.get("message")
            if isinstance(err, str) and err:
                self._error_messages.append(err)

    def build_result(
        self,
        *,
        returncode: int | None,
        duration_ms: int,
        stderr_text: str = "",
        extra_error: str | None = None,
    ) -> OmpRunResult:
        final_text = self._final_assistant_text or ""
        if not final_text and self._assistant_texts:
            final_text = self._assistant_texts[-1]
        if not final_text and self._non_json_lines:
            final_text = "\n".join(self._non_json_lines)

        errors: list[str] = []
        if extra_error:
            errors.append(extra_error)
        errors.extend(self._error_messages)
        if returncode not in (None, 0) and stderr_text.strip():
            errors.append(stderr_text.strip())

        ok = returncode == 0 and not extra_error and not self._error_messages
        error_str = "\n".join(errors).strip() or None
        if not ok and not error_str:
            error_str = f"`omp` exited with code {returncode}."

        return OmpRunResult(
            ok=ok,
            text=final_text,
            model=self.model,
            provider=self.provider,
            model_id=self.model_id,
            models_used=list(self.models_used),
            requested_model=self.requested_model,
            configured_default_model=self.configured_default_model,
            thinking_level=self.thinking_level,
            session_id=self.session_id,
            cwd=self.cwd,
            duration_ms=duration_ms,
            usage=dict(self.usage),
            tools_used=list(self.tools_used),
            error=error_str,
            returncode=returncode,
        )


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    """Cleanly terminate a subprocess (and its child tree on Windows)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=5,
            )
            return
        except Exception:
            pass
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_omp(
    *,
    prompt: str,
    cwd: str | None = None,
    model: str | None = None,
    thinking: str | None = None,
    session_id: str | None = None,
    read_only: bool = False,
    allow_codebase_read: bool = True,
    tools: str | None = None,
    ephemeral: bool = False,
    timeout_seconds: int = 300,
    configured_default_model: str | None = None,
    on_model_detected: Callable[[str], None] | None = None,
    on_tool_event: Callable[[str, dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
    on_process_started: Callable[[subprocess.Popen[str]], None] | None = None,
) -> OmpRunResult:
    """Execute local `omp` in headless JSON mode and return structured output + model info."""
    if not prompt or not prompt.strip():
        raise OmpError("`prompt` must be a non-empty string.")

    resolved_cwd: str | None = None
    if cwd:
        cwd_path = Path(cwd).expanduser().resolve()
        if not cwd_path.is_dir():
            raise OmpError(f"`cwd` does not exist or is not a directory: {cwd}")
        resolved_cwd = str(cwd_path)

    if configured_default_model is None and not model:
        try:
            configured_default_model = get_omp_model_config(timeout=8.0).get("default_model")
        except Exception:
            configured_default_model = None

    omp_bin = find_omp_binary()
    cmd = build_omp_command(
        omp_bin=omp_bin,
        prompt=prompt,
        cwd=resolved_cwd,
        model=model,
        thinking=thinking,
        session_id=session_id,
        read_only=read_only,
        allow_codebase_read=allow_codebase_read,
        tools=tools,
        ephemeral=ephemeral,
        max_time=timeout_seconds if timeout_seconds and timeout_seconds > 0 else None,
    )

    accumulator = OmpEventAccumulator(
        requested_model=model.strip() if model else None,
        configured_default_model=configured_default_model,
        cwd=resolved_cwd,
        on_model_detected=on_model_detected,
        on_tool_event=on_tool_event,
    )

    start_ts = time.monotonic()
    stderr_chunks: list[str] = []
    extra_error: str | None = None

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=resolved_cwd,
    )
    if on_process_started:
        on_process_started(proc)

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_chunks.append(line)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    timed_out = False
    cancelled = False

    def _watchdog() -> None:
        nonlocal timed_out, cancelled
        deadline = start_ts + max(1, timeout_seconds) if timeout_seconds and timeout_seconds > 0 else None
        while proc.poll() is None:
            if cancel_event and cancel_event.is_set():
                cancelled = True
                _terminate_process_tree(proc)
                return
            if deadline is not None and time.monotonic() >= deadline:
                timed_out = True
                _terminate_process_tree(proc)
                return
            time.sleep(0.2)

    watchdog_thread = threading.Thread(target=_watchdog, daemon=True)
    watchdog_thread.start()

    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            accumulator.feed_line(line)
            if cancel_event and cancel_event.is_set():
                cancelled = True
                _terminate_process_tree(proc)
                break
        proc.wait(timeout=10)
    except Exception as exc:
        extra_error = str(exc)
        _terminate_process_tree(proc)
    finally:
        stderr_thread.join(timeout=2)

    duration_ms = int((time.monotonic() - start_ts) * 1000)
    if cancelled:
        extra_error = "Task was cancelled."
    elif timed_out:
        extra_error = f"Task timed out after {timeout_seconds}s."

    return accumulator.build_result(
        returncode=proc.returncode,
        duration_ms=duration_ms,
        stderr_text="".join(stderr_chunks),
        extra_error=extra_error,
    )


@dataclass
class BackgroundTask:
    """Tracks an asynchronous background `omp` run."""

    task_id: str
    prompt_preview: str
    cwd: str | None
    read_only: bool
    status: str = "running"
    requested_model: str | None = None
    configured_default_model: str | None = None
    detected_model: str | None = None
    recent_tools: list[str] = field(default_factory=list)
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    result: OmpRunResult | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    process: subprocess.Popen[str] | None = None

    @property
    def current_model(self) -> str:
        if self.result and self.result.model:
            return self.result.model
        if self.detected_model:
            return self.detected_model
        if self.requested_model:
            return f"{self.requested_model} (requested)"
        if self.configured_default_model:
            return f"{self.configured_default_model} (default)"
        return "unknown"

    @property
    def elapsed_seconds(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return round(max(0.0, end - self.started_at), 2)


class BackgroundTaskManager:
    """Thread-safe manager for asynchronous `omp` tasks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, BackgroundTask] = {}

    def start_task(
        self,
        *,
        prompt: str,
        cwd: str | None = None,
        model: str | None = None,
        thinking: str | None = None,
        session_id: str | None = None,
        read_only: bool = False,
        allow_codebase_read: bool = True,
        tools: str | None = None,
        timeout_seconds: int = 600,
        on_model_detected: Callable[[str, str], None] | None = None,
    ) -> BackgroundTask:
        if not prompt or not prompt.strip():
            raise OmpError("`prompt` must be a non-empty string.")
        if cwd:
            cwd_path = Path(cwd).expanduser().resolve()
            if not cwd_path.is_dir():
                raise OmpError(f"`cwd` does not exist or is not a directory: {cwd}")
            cwd = str(cwd_path)

        configured_default: str | None = None
        if not model:
            try:
                configured_default = get_omp_model_config(timeout=8.0).get("default_model")
            except Exception:
                configured_default = None

        task_id = uuid.uuid4().hex[:12]
        preview = prompt.strip().replace("\n", " ")[:120]
        task = BackgroundTask(
            task_id=task_id,
            prompt_preview=preview,
            cwd=cwd,
            read_only=read_only,
            requested_model=model.strip() if model else None,
            configured_default_model=configured_default,
        )
        with self._lock:
            self._tasks[task_id] = task

        def _handle_model(detected: str) -> None:
            with self._lock:
                task.detected_model = detected
            if on_model_detected:
                on_model_detected(task_id, detected)

        def _handle_tool(tool_name: str, args: dict[str, Any]) -> None:
            detail = args.get("path") or args.get("file_path") or args.get("command")
            entry = f"{tool_name}({detail})" if detail else tool_name
            with self._lock:
                task.recent_tools.append(entry)
                if len(task.recent_tools) > 15:
                    task.recent_tools = task.recent_tools[-15:]

        def _handle_proc(proc: subprocess.Popen[str]) -> None:
            with self._lock:
                task.process = proc

        def _worker() -> None:
            try:
                res = run_omp(
                    prompt=prompt,
                    cwd=cwd,
                    model=model,
                    thinking=thinking,
                    session_id=session_id,
                    read_only=read_only,
                    allow_codebase_read=allow_codebase_read,
                    tools=tools,
                    timeout_seconds=timeout_seconds,
                    configured_default_model=configured_default,
                    on_model_detected=_handle_model,
                    on_tool_event=_handle_tool,
                    cancel_event=task.cancel_event,
                    on_process_started=_handle_proc,
                )
            except Exception as exc:
                res = OmpRunResult(
                    ok=False,
                    text="",
                    requested_model=task.requested_model,
                    configured_default_model=task.configured_default_model,
                    cwd=cwd,
                    error=str(exc),
                )

            with self._lock:
                task.result = res
                task.finished_at = time.monotonic()
                if task.cancel_event.is_set():
                    task.status = "cancelled"
                elif res.ok:
                    task.status = "completed"
                else:
                    task.status = "failed"

        thread = threading.Thread(target=_worker, name=f"omp-task-{task_id}", daemon=True)
        thread.start()
        return task

    def get_task(self, task_id: str) -> BackgroundTask | None:
        with self._lock:
            return self._tasks.get(task_id)

    def cancel_task(self, task_id: str) -> BackgroundTask | None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            task.cancel_event.set()
            proc = task.process
            if task.status == "running":
                task.status = "cancelling"
        if proc is not None:
            _terminate_process_tree(proc)
        return task

    def cancel_all(self) -> None:
        with self._lock:
            tasks = list(self._tasks.values())
        for task in tasks:
            if task.status in ("running", "cancelling"):
                self.cancel_task(task.task_id)
