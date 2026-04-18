#!/usr/bin/env python3
"""
chat — a minimal Ollama CLI wrapper with context telemetry.

Single-file. Requires prompt_toolkit for paste-aware input. See README.md for details.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import ANSI

# ---------- constants ----------

DEFAULT_HOST = "http://localhost:11434"
DEFAULT_MODEL = "gemma4:26b"
CONFIG_DIR = Path.home() / ".config" / "headroom"
CONFIG_FILE = CONFIG_DIR / "config.json"
CONVERSATIONS_DIR = CONFIG_DIR / "conversations"
SAVE_SCHEMA_VERSION = 1

# ANSI colors for the status line
DIM = "\033[2m"
ITALIC = "\033[3m"
YELLOW = "\033[33m"
RED = "\033[31m"
BOLD = "\033[1m"
RESET = "\033[0m"

# ---------- state ----------


@dataclass
class ChatState:
    """Holds everything the REPL needs to know about the current conversation."""

    model: str
    host: str
    num_ctx: int
    think: bool | None = None  # None = let Ollama decide; False = suppress thinking
    messages: list[dict[str, str]] = field(default_factory=list)
    context_tokens: int = 0  # authoritative: last turn's prompt_eval_count + eval_count
    pending_warmup: bool = False  # set after /load; first turn pays a full prompt eval

    def reset(self) -> None:
        """Wipe conversation history and token counter. Used by /clear."""
        self.messages = []
        self.context_tokens = 0
        self.pending_warmup = False


# ---------- spinner ----------

class Spinner:
    _FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._spin, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()

    def _spin(self) -> None:
        for frame in __import__("itertools").cycle(self._FRAMES):
            if self._stop.is_set():
                break
            sys.stdout.write(f"\r{frame}")
            sys.stdout.flush()
            time.sleep(0.08)


# ---------- http helpers ----------


def _http_post(url: str, payload: dict[str, Any], stream: bool = False):
    """POST JSON and return either the parsed response dict or a streaming iterator."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    resp = urllib.request.urlopen(req, timeout=300)
    if stream:
        return resp  # caller iterates over .readline()
    body = resp.read().decode("utf-8")
    return json.loads(body)


def _http_get(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_ollama_alive(host: str) -> None:
    """Hit /api/version. If this fails, Ollama isn't running — exit with a clear message."""
    try:
        _http_get(f"{host}/api/version")
    except (urllib.error.URLError, ConnectionError) as e:
        print(
            f"Error: couldn't reach Ollama at {host}\n"
            f"  ({e})\n"
            f"  Is `ollama serve` running?",
            file=sys.stderr,
        )
        sys.exit(1)


def get_model_context_window(host: str, model: str) -> int:
    """
    Query /api/show for a model's declared num_ctx. Fall back to 4096 (Ollama's
    global default) if we can't find it. Exits if the model doesn't exist locally.
    """
    try:
        info = _http_post(f"{host}/api/show", {"model": model})
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print(
                f"Error: model '{model}' not found locally.\n"
                f"  Run `ollama pull {model}` first, or pass a different model name.",
                file=sys.stderr,
            )
            sys.exit(1)
        raise

    # num_ctx can live in a few places depending on the model. Check in order.
    params_str = info.get("parameters", "") or ""
    match = re.search(r"num_ctx\s+(\d+)", params_str)
    if match:
        return int(match.group(1))

    model_info = info.get("model_info", {}) or {}
    for key, value in model_info.items():
        if key.endswith(".context_length") and isinstance(value, int):
            return value

    return 4096  # Ollama's current default fallback


# ---------- streaming chat ----------


def stream_chat(state: ChatState, user_message: str) -> None:
    """
    Send the full message history to /api/chat, stream tokens to stdout,
    update state with the assistant's reply and token counts.

    Handles Ctrl+C mid-stream: cancels the stream but keeps whatever
    partial response was received and adds it to history.
    """
    state.messages.append({"role": "user", "content": user_message})

    payload = {
        "model": state.model,
        "messages": state.messages,
        "stream": True,
        "options": {"num_ctx": state.num_ctx},
    }
    if state.think is not None:
        payload["think"] = state.think

    assistant_content = ""
    prompt_eval_count = 0
    eval_count = 0
    interrupted = False
    spinner = Spinner()

    if state.pending_warmup:
        print(
            f"{DIM}warming up on loaded conversation — first reply may take a while "
            f"while the model processes the full history...{RESET}"
        )
        state.pending_warmup = False

    try:
        spinner.start()
        resp = _http_post(f"{state.host}/api/chat", payload, stream=True)
    except urllib.error.URLError as e:
        spinner.stop()
        state.messages.pop()
        print(f"\n{RED}Error: request to Ollama failed: {e}{RESET}", file=sys.stderr)
        return

    first_token = True
    was_thinking = False
    try:
        for line in resp:
            if not line:
                continue
            try:
                chunk = json.loads(line.decode("utf-8"))
            except json.JSONDecodeError:
                continue

            if "error" in chunk:
                spinner.stop()
                print(f"\n{RED}Ollama error: {chunk['error']}{RESET}", file=sys.stderr)
                state.messages.pop()
                return

            msg = chunk.get("message") or {}

            thought = msg.get("thinking", "")
            if thought:
                if first_token:
                    spinner.stop()
                    first_token = False
                    was_thinking = True
                    print(f"{DIM}{ITALIC}", end="", flush=True)
                print(thought, end="", flush=True)

            piece = msg.get("content", "")
            if piece:
                if first_token:
                    spinner.stop()
                    first_token = False
                elif was_thinking:
                    print(f"{RESET}\n{DIM}---{RESET}\n", flush=True)
                    was_thinking = False
                assistant_content += piece
                print(piece, end="", flush=True)

            if chunk.get("done"):
                prompt_eval_count = chunk.get("prompt_eval_count", 0)
                eval_count = chunk.get("eval_count", 0)
                break
    except KeyboardInterrupt:
        spinner.stop()
        interrupted = True
        print(f"{RESET}\n{DIM}[interrupted]{RESET}")
    finally:
        try:
            resp.close()
        except Exception:
            pass

    # Ensure we end on a newline before the status line.
    if assistant_content and not assistant_content.endswith("\n"):
        print()

    if assistant_content:
        state.messages.append({"role": "assistant", "content": assistant_content})

        # Only the final chunk has the counts. If we were interrupted before
        # the done chunk arrived, we don't get authoritative counts — skip the
        # update so we don't lie. Next turn will self-correct.
        if not interrupted:
            state.context_tokens = prompt_eval_count + eval_count
    else:
        # Nothing got generated — roll back the user message so history stays clean.
        state.messages.pop()

    print(render_status_line(state))


# ---------- display ----------


def render_status_line(state: ChatState) -> str:
    used = state.context_tokens
    total = state.num_ctx
    pct = (used / total * 100) if total else 0
    if pct >= 90:
        color = RED
    elif pct >= 70:
        color = YELLOW
    else:
        color = DIM
    return f"{color}[ctx {used:,}/{total:,} · {pct:.0f}%]{RESET}"


def print_info(state: ChatState) -> None:
    think_val = "on" if state.think is True else ("off" if state.think is False else "auto")
    print(f"{BOLD}model{RESET}    {state.model}")
    print(f"{BOLD}host{RESET}     {state.host}")
    print(f"{BOLD}ctx{RESET}      {state.context_tokens:,} / {state.num_ctx:,} tokens")
    print(f"{BOLD}messages{RESET} {len(state.messages)}")
    print(f"{BOLD}think{RESET}    {think_val}")


def print_help() -> None:
    print(
        "commands:\n"
        "  /save <filename>   save conversation to ~/.config/headroom/conversations/\n"
        "  /load [filename]   load a saved conversation (no arg lists files)\n"
        "  /clear             clear conversation history and token counter\n"
        "  /clear-screen      clear the terminal screen\n"
        "  /think [on|off|auto]  toggle model thinking mid-session\n"
        "  /info              show model, host, context usage\n"
        "  /help              show this help\n"
        "  /exit              exit headroom\n"
        "  Ctrl+C             cancel in-flight response / exit at prompt\n"
        "  Ctrl+D             exit"
    )


# ---------- save ----------


def do_save(state: ChatState, raw_name: str) -> None:
    name = raw_name.strip()
    if not name:
        print(f"{RED}usage: /save <filename>{RESET}")
        return
    if "/" in name or "\\" in name or name.startswith("."):
        print(f"{RED}invalid filename (no path separators or leading dots){RESET}")
        return
    if not name.endswith(".json"):
        name += ".json"
    if not state.messages:
        print(f"{DIM}nothing to save (no messages yet){RESET}")
        return

    CONVERSATIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = CONVERSATIONS_DIR / name
    payload = {
        "version": SAVE_SCHEMA_VERSION,
        "model": state.model,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "title": raw_name.strip(),
        "messages": state.messages,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"{DIM}saved {len(state.messages)} messages to {path}{RESET}")


# ---------- load ----------


_VALID_ROLES = {"user", "assistant", "system"}


def do_load(state: ChatState, raw_name: str) -> None:
    name = raw_name.strip()

    # Bare /load: list available files.
    if not name:
        if not CONVERSATIONS_DIR.exists():
            print(f"{DIM}no saved conversations yet{RESET}")
            return
        files = sorted(p.name for p in CONVERSATIONS_DIR.glob("*.json"))
        if not files:
            print(f"{DIM}no saved conversations yet{RESET}")
            return
        print(f"{DIM}saved conversations in {CONVERSATIONS_DIR}:{RESET}")
        for f in files:
            print(f"  {f}")
        return

    if "/" in name or "\\" in name or name.startswith("."):
        print(f"{RED}invalid filename (no path separators or leading dots){RESET}")
        return
    if not name.endswith(".json"):
        name += ".json"

    if state.messages:
        print(
            f"{RED}refusing to load: current conversation is not empty. "
            f"Run /clear first.{RESET}"
        )
        return

    path = CONVERSATIONS_DIR / name
    if not path.exists():
        print(f"{RED}no such file: {path}{RESET}")
        return

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"{RED}could not parse {path}: {e}{RESET}")
        return

    version = data.get("version")
    if version != SAVE_SCHEMA_VERSION:
        print(
            f"{RED}unsupported save schema version {version!r} "
            f"(expected {SAVE_SCHEMA_VERSION}){RESET}"
        )
        return

    messages = data.get("messages")
    if not isinstance(messages, list) or not messages:
        print(f"{RED}file has no messages{RESET}")
        return
    for i, m in enumerate(messages):
        if (
            not isinstance(m, dict)
            or m.get("role") not in _VALID_ROLES
            or not isinstance(m.get("content"), str)
        ):
            print(f"{RED}malformed message at index {i}{RESET}")
            return

    saved_model = data.get("model")
    if saved_model and saved_model != state.model:
        print(
            f"{YELLOW}warning: file was saved with model {saved_model!r}, "
            f"current is {state.model!r}. Tokenization and context sizes may differ.{RESET}"
        )

    state.messages = messages
    # Token count is unknown until the next live turn updates it authoritatively.
    state.context_tokens = 0
    state.pending_warmup = True
    print(
        f"{DIM}loaded {len(messages)} messages from {path}. "
        f"Token count will refresh on next response.{RESET}"
    )


# ---------- config ----------


def load_config() -> dict[str, Any]:
    if not CONFIG_FILE.exists():
        return {}
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(
            f"{RED}Warning: config at {CONFIG_FILE} is malformed JSON ({e}). "
            f"Using defaults.{RESET}",
            file=sys.stderr,
        )
        return {}


def resolve_host(cli_host: str | None, config: dict[str, Any]) -> str:
    # Precedence: CLI arg > env var > config file > default
    if cli_host:
        return cli_host
    env_host = os.environ.get("OLLAMA_HOST")
    if env_host:
        # OLLAMA_HOST can be bare "host:port" — normalize to a URL.
        if not env_host.startswith(("http://", "https://")):
            env_host = f"http://{env_host}"
        return env_host
    if "host" in config:
        return config["host"]
    return DEFAULT_HOST


def resolve_model(cli_model: str | None, config: dict[str, Any]) -> str:
    if cli_model:
        return cli_model
    return config.get("default_model", DEFAULT_MODEL)


# ---------- repl ----------


def repl(state: ChatState) -> None:
    print(
        f"{DIM}chat — {state.model} @ {state.host} "
        f"(ctx {state.num_ctx:,}). /help for commands.{RESET}"
    )

    session: PromptSession = PromptSession()

    while True:
        try:
            line = session.prompt(ANSI(f"{BOLD}>{RESET} "))
        except EOFError:
            print()
            return
        except KeyboardInterrupt:
            print()
            return

        line = line.strip()
        if not line:
            continue

        if line.startswith('"""'):
            inner = line[3:]
            if inner.endswith('"""'):
                line = inner[:-3].strip()
            else:
                parts = [inner]
                while True:
                    try:
                        cont = session.prompt(ANSI(f"{DIM}...{RESET} "))
                    except (EOFError, KeyboardInterrupt):
                        break
                    if cont.endswith('"""'):
                        parts.append(cont[:-3])
                        break
                    parts.append(cont)
                line = "\n".join(parts).strip()
            if not line:
                continue

        if line.startswith("/"):
            parts = line.split(None, 1)
            cmd = parts[0].lower()
            arg = parts[1] if len(parts) > 1 else ""

            if cmd == "/help":
                print_help()
            elif cmd == "/info":
                print_info(state)
            elif cmd == "/clear":
                state.reset()
                print(f"{DIM}conversation cleared{RESET}")
            elif cmd == "/save":
                do_save(state, arg)
            elif cmd == "/load":
                do_load(state, arg)
            elif cmd == "/clear-screen":
                print("\033[2J\033[H", end="")
            elif cmd == "/think":
                if arg.lower() in ("on", "true", "1"):
                    state.think = True
                elif arg.lower() in ("off", "false", "0"):
                    state.think = False
                elif arg.lower() in ("auto", ""):
                    state.think = None
                else:
                    print(f"{RED}usage: /think [on|off|auto]{RESET}")
                    continue
                think_val = "on" if state.think is True else ("off" if state.think is False else "auto")
                print(f"{DIM}think set to {think_val}{RESET}")
            elif cmd == "/exit":
                raise SystemExit(0)
            else:
                print(f"{RED}unknown command: {cmd}{RESET}  (try /help)")
            continue

        stream_chat(state, line)


# ---------- entry point ----------


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="headroom",
        description="Minimal Ollama CLI wrapper with context telemetry.",
    )
    p.add_argument(
        "model",
        nargs="?",
        default=None,
        help=f"Model to use (default from config, falls back to {DEFAULT_MODEL})",
    )
    p.add_argument(
        "--host",
        default=None,
        help="Ollama host URL (overrides OLLAMA_HOST and config)",
    )
    p.add_argument(
        "--think",
        default=None,
        type=lambda x: x.lower() not in ("false", "0", "no"),
        metavar="{true,false}",
        help="Enable or disable model thinking (default: model decides)",
    )
    return p.parse_args()


def main() -> None:
    # Make SIGPIPE behave normally if piped into head, etc.
    try:
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    except (AttributeError, ValueError):
        pass  # Windows

    args = parse_args()
    config = load_config()
    host = resolve_host(args.host, config)
    model = resolve_model(args.model, config)

    check_ollama_alive(host)
    num_ctx = get_model_context_window(host, model)

    state = ChatState(model=model, host=host, num_ctx=num_ctx, think=args.think)
    try:
        repl(state)
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
