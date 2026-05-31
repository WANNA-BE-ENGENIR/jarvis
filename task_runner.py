#!/usr/bin/env python3
"""
JARVIS Task Runner
Watches DIE TRYING/JARVIS/tasks.md for changes. Any line added under '## Pending'
as '- task description' is executed via `claude --print`. Output and
timestamp are written to '## Done', task is removed from Pending.
"""

import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# Force UTF-8 stdout so log file handles non-ASCII characters
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

TASKS_FILE = Path(r"C:\Users\Uporabnik\Documents\DIE TRYING\JARVIS\tasks.md")
POLL_INTERVAL = 2          # seconds between mtime checks
MAX_OUTPUT_CHARS = 3000    # truncate long claude output in the log

# Ensure npm binaries (where claude lives) are always on PATH for subprocesses
_NPM_BIN = r"C:\Users\Uporabnik\AppData\Roaming\npm"
if _NPM_BIN not in os.environ.get("PATH", ""):
    os.environ["PATH"] = _NPM_BIN + os.pathsep + os.environ.get("PATH", "")

def _find_claude() -> str:
    import shutil
    found = shutil.which("claude")
    if found:
        return found
    fallback = os.path.join(_NPM_BIN, "claude.cmd")
    if os.path.exists(fallback):
        return fallback
    return "claude"  # last resort, will error clearly

CLAUDE_CMD = _find_claude()


# ── File I/O ──────────────────────────────────────────────────────────────────

def read_file() -> str:
    return TASKS_FILE.read_text(encoding="utf-8")


def write_file(content: str) -> None:
    TASKS_FILE.write_text(content, encoding="utf-8")


def get_mtime() -> float:
    return TASKS_FILE.stat().st_mtime


# ── Parsing ───────────────────────────────────────────────────────────────────

def parse_pending(content: str) -> list[str]:
    """Return list of task strings found under ## Pending."""
    m = re.search(r'^## Pending\s*\n(.*?)(?=^## |\Z)', content, re.MULTILINE | re.DOTALL)
    if not m:
        return []
    return [
        line.strip()[2:].strip()
        for line in m.group(1).splitlines()
        if line.strip().startswith("- ") and len(line.strip()) > 2
    ]


# ── Mutation ──────────────────────────────────────────────────────────────────

def remove_from_pending(content: str, task: str) -> str:
    """Remove the first '- {task}' line inside the ## Pending section."""
    lines = content.split("\n")
    in_pending = False
    removed = False
    result = []
    for line in lines:
        stripped = line.strip()
        if stripped == "## Pending":
            in_pending = True
            result.append(line)
        elif re.match(r"^## ", stripped):
            in_pending = False
            result.append(line)
        elif in_pending and not removed and stripped == f"- {task}":
            removed = True  # drop this line
        else:
            result.append(line)
    return "\n".join(result)


def add_to_done(content: str, task: str, output: str, returncode: int) -> str:
    """Prepend a result block immediately after the ## Done heading."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    status = "✅" if returncode == 0 else "❌"

    out = output.strip()
    if len(out) > MAX_OUTPUT_CHARS:
        out = out[:MAX_OUTPUT_CHARS] + f"\n... (truncated, {len(output)} chars total)"
    if not out:
        out = "(no output)"

    indented = "\n".join(f"  {ln}" for ln in out.splitlines())
    entry = f"- {status} **{timestamp}** — `{task}`\n{indented}"

    return re.sub(
        r"(^## Done\s*\n)",
        lambda m: m.group(1) + entry + "\n\n",
        content,
        count=1,
        flags=re.MULTILINE,
    )


# ── Execution ─────────────────────────────────────────────────────────────────

def run_claude(task: str) -> tuple[str, int]:
    try:
        result = subprocess.run(
            [CLAUDE_CMD, "--print", "--dangerously-skip-permissions", task],
            capture_output=True,
            text=True,
            cwd=r"C:\jarvis",  # workspace root; Claude can write here without extra permissions
            timeout=300,
        )
        output = result.stdout
        if result.stderr.strip():
            output += f"\n[stderr]\n{result.stderr.strip()}"
        return output, result.returncode
    except subprocess.TimeoutExpired:
        return "Timed out after 300 seconds.", 1
    except FileNotFoundError:
        return "ERROR: `claude` CLI not found in PATH.", 1
    except Exception as exc:
        return f"ERROR: {exc}", 1


def process_all_pending() -> None:
    """Execute every task in Pending, oldest first, one at a time."""
    while True:
        content = read_file()
        tasks = parse_pending(content)
        if not tasks:
            return

        task = tasks[0]
        ts = datetime.now().strftime("%H:%M:%S")
        print(f"[{ts}] >> {task}", flush=True)

        output, rc = run_claude(task)
        status = "✅" if rc == 0 else "❌"

        # Re-read before writing to pick up any concurrent edits
        content = read_file()
        content = remove_from_pending(content, task)
        content = add_to_done(content, task, output, rc)
        write_file(content)

        ts = datetime.now().strftime("%H:%M:%S")
        lines = output.strip().splitlines()
        preview = lines[0][:80] if lines else "(no output)"
        print(f"[{ts}] {status} rc={rc} — {preview}", flush=True)


# ── Main loop ─────────────────────────────────────────────────────────────────

def main() -> None:
    print(f"JARVIS Task Runner — watching {TASKS_FILE}", flush=True)
    print("Add tasks under '## Pending' as:  - your task here", flush=True)
    print(f"Polling every {POLL_INTERVAL}s. Ctrl-C to stop.\n", flush=True)

    last_mtime = 0.0

    while True:
        try:
            mtime = get_mtime()
            if mtime != last_mtime:
                last_mtime = mtime
                process_all_pending()
                # Refresh after we may have written the file ourselves
                last_mtime = get_mtime()
        except FileNotFoundError:
            ts = datetime.now().strftime("%H:%M:%S")
            print(f"[{ts}] tasks.md not found, waiting...", flush=True)
        except KeyboardInterrupt:
            print("\nStopped.", flush=True)
            break
        except Exception as exc:
            ts = datetime.now().strftime("%H:%M:%S")
            print(f"[{ts}] Error: {exc}", flush=True)

        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
