#!/usr/bin/env python3
"""Jarvis Launcher — desktop control panel for the Jarvis AI stack."""

import json
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
import requests
import webbrowser
from tkinter import scrolledtext

# ── Config ────────────────────────────────────────────────────────────────────

JARVIS_DIR = r"C:\jarvis"
WEBHOOK_URL = "http://localhost:8080/webhook/rag-query"
TASK_RUNNER_SCRIPT = os.path.join(JARVIS_DIR, "task_runner.py")
TASK_LOG_PATH      = os.path.join(JARVIS_DIR, "task_runner.log")

CONTAINERS = [
    ("ChromaDB",   "jarvis_chromadb"),
    ("n8n",        "jarvis_n8n"),
    ("Ollama",     "jarvis_ollama"),
    ("SearXNG",    "jarvis_searxng"),
    ("Open WebUI", "jarvis_webui"),
    ("ntfy",       "jarvis_ntfy"),
]

QUICK_LINKS = [
    ("Open WebUI", "http://localhost:3000"),
    ("n8n",        "http://localhost:8080"),
    ("SearXNG",    "http://localhost:8888"),
]

# ── Theme ─────────────────────────────────────────────────────────────────────

BG     = "#0f0f1a"
PANEL  = "#1a1b2e"
CARD   = "#16213e"
LINE   = "#1e293b"
GREEN  = "#22c55e"
RED    = "#ef4444"
AMBER  = "#f59e0b"
TEXT   = "#e2e8f0"
MUTED  = "#64748b"
BLUE   = "#3b82f6"
INDIGO = "#6366f1"

# ── Process helpers ───────────────────────────────────────────────────────────

_NO_WIN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _run(cmd, **kwargs):
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=15,
            creationflags=_NO_WIN, **kwargs,
        )
    except Exception:
        return None


def docker_running_names():
    """Return set of running container names."""
    r = _run(["docker", "ps", "--format", "{{.Names}}"])
    if r and r.returncode == 0:
        return {line.strip() for line in r.stdout.splitlines() if line.strip()}
    return set()


def find_task_runner_pid():
    """Return PID of a running task_runner.py process, or None."""
    # Primary: WMIC (available on Windows 10/11)
    try:
        r = subprocess.run(
            ["wmic", "process", "where",
             "commandline like '%task_runner.py%'",
             "get", "processid"],
            capture_output=True, text=True, timeout=5,
            creationflags=_NO_WIN,
        )
        for line in r.stdout.splitlines():
            line = line.strip()
            if line.isdigit() and int(line) > 0:
                return int(line)
    except Exception:
        pass
    # Fallback: PowerShell WMI
    try:
        ps = (
            "Get-WmiObject Win32_Process "
            "-Filter \"CommandLine like '%task_runner.py%'\" | "
            "Select-Object -ExpandProperty ProcessId"
        )
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=5,
            creationflags=_NO_WIN,
        )
        for line in r.stdout.splitlines():
            line = line.strip()
            if line.isdigit() and int(line) > 0:
                return int(line)
    except Exception:
        pass
    return None


# ── App ───────────────────────────────────────────────────────────────────────

class JarvisLauncher(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Jarvis Control Panel")
        self.geometry("740x980")
        self.minsize(640, 800)
        self.configure(bg=BG)

        self._lock = threading.Lock()
        self._pending = []
        self._task_pid = None

        self._dots = {}         # cname -> (canvas, oval_id)
        self._tr_indicator = None
        self._tr_dot = None

        self._build_ui()
        threading.Thread(target=self._bg_poll, daemon=True).start()
        self.after(200, self._drain_updates)

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        # Header
        hdr = tk.Frame(self, bg=PANEL, pady=14)
        hdr.pack(fill="x")
        tk.Label(hdr, text="JARVIS", font=("Consolas", 22, "bold"),
                 fg=BLUE, bg=PANEL).pack()
        tk.Label(hdr, text="AI Stack Control Panel",
                 font=("Consolas", 9), fg=MUTED, bg=PANEL).pack()

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=18, pady=12)

        # ── Container status ──────────────────────────────────────────────────
        self._section(body, "Docker Containers")
        grid = tk.Frame(body, bg=BG)
        grid.pack(fill="x", pady=(4, 10))
        for i, (label, cname) in enumerate(CONTAINERS):
            row, col = divmod(i, 3)
            cell = tk.Frame(grid, bg=CARD, padx=12, pady=9)
            cell.grid(row=row, column=col, padx=4, pady=4, sticky="ew")
            grid.columnconfigure(col, weight=1)

            cv = tk.Canvas(cell, width=12, height=12, bg=CARD,
                           highlightthickness=0)
            cv.pack(side="left", padx=(0, 8))
            dot = cv.create_oval(1, 1, 11, 11, fill=MUTED, outline="")
            self._dots[cname] = (cv, dot)

            tk.Label(cell, text=label, font=("Consolas", 9),
                     fg=TEXT, bg=CARD).pack(side="left")

        # ── Docker controls ───────────────────────────────────────────────────
        self._section(body, "Docker Controls")
        ctrl = tk.Frame(body, bg=BG)
        ctrl.pack(fill="x", pady=(4, 10))
        self._btn_up = self._make_btn(ctrl, "▶  Start All", BLUE, self._start_all)
        self._btn_up.pack(side="left", padx=(0, 8))
        self._btn_dn = self._make_btn(ctrl, "■  Stop All", RED, self._stop_all)
        self._btn_dn.pack(side="left")
        self._dc_lbl = tk.Label(ctrl, text="", font=("Consolas", 8),
                                fg=MUTED, bg=BG)
        self._dc_lbl.pack(side="left", padx=12)

        # ── Quick launch ──────────────────────────────────────────────────────
        self._section(body, "Quick Launch")
        ql = tk.Frame(body, bg=BG)
        ql.pack(fill="x", pady=(4, 10))
        for label, url in QUICK_LINKS:
            self._make_btn(ql, label, INDIGO,
                           lambda u=url: webbrowser.open(u)).pack(side="left", padx=(0, 8))

        # ── Task Runner ───────────────────────────────────────────────────────
        self._section(body, "Task Runner")
        tr = tk.Frame(body, bg=BG)
        tr.pack(fill="x", pady=(4, 10))

        self._tr_indicator = tk.Canvas(tr, width=12, height=12, bg=BG,
                                       highlightthickness=0)
        self._tr_indicator.pack(side="left", padx=(0, 8), pady=3)
        self._tr_dot = self._tr_indicator.create_oval(1, 1, 11, 11,
                                                       fill=MUTED, outline="")
        self._tr_lbl = tk.Label(tr, text="Checking…",
                                font=("Consolas", 9), fg=MUTED, bg=BG)
        self._tr_lbl.pack(side="left", padx=(0, 18))
        self._make_btn(tr, "Start", GREEN, self._tr_start).pack(side="left", padx=(0, 8))
        self._make_btn(tr, "Stop",  RED,   self._tr_stop).pack(side="left")

        # ── Chat ──────────────────────────────────────────────────────────────
        self._section(body, "RAG Chat")
        inp_row = tk.Frame(body, bg=BG)
        inp_row.pack(fill="x", pady=(4, 6))

        self._entry = tk.Entry(inp_row, font=("Consolas", 10),
                               bg=CARD, fg=TEXT, insertbackground=TEXT,
                               relief="flat", bd=6)
        self._entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._entry.bind("<Return>", lambda _: self._send())

        self._btn_send = self._make_btn(inp_row, "Send", BLUE, self._send)
        self._btn_send.pack(side="left")

        self._out = scrolledtext.ScrolledText(
            body, height=9, font=("Consolas", 9),
            bg=CARD, fg=TEXT, relief="flat", bd=4,
            wrap="word", state="disabled",
        )
        self._out.pack(fill="both", expand=True)

        # ── Task Log ──────────────────────────────────────────────────────────
        self._section(body, "Task Log")
        self._log_out = scrolledtext.ScrolledText(
            body, height=8, font=("Consolas", 8),
            bg=CARD, fg=TEXT, relief="flat", bd=4,
            wrap="word", state="disabled",
        )
        self._log_out.tag_configure("green",  foreground=GREEN)
        self._log_out.tag_configure("red",    foreground=RED)
        self._log_out.tag_configure("yellow", foreground=AMBER)
        self._log_out.pack(fill="both", expand=False)
        self.after(100, self._refresh_task_log)

    def _section(self, parent, title):
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", pady=(10, 0))
        tk.Label(row, text=title.upper(), font=("Consolas", 8, "bold"),
                 fg=MUTED, bg=BG).pack(side="left")
        tk.Frame(row, bg=LINE, height=1).pack(
            side="left", fill="x", expand=True, padx=(8, 0), pady=5)

    def _make_btn(self, parent, text, color, cmd):
        return tk.Button(
            parent, text=text, command=cmd,
            font=("Consolas", 9, "bold"),
            bg=color, fg="white",
            activebackground=color, activeforeground="white",
            relief="flat", bd=0, padx=14, pady=6, cursor="hand2",
        )

    # ── Background polling ────────────────────────────────────────────────────

    def _bg_poll(self):
        """Runs in a daemon thread; enqueues status updates every 5 s."""
        while True:
            running = docker_running_names()
            cstatus = {cn: (cn in running) for _, cn in CONTAINERS}
            pid = find_task_runner_pid()
            with self._lock:
                self._pending.append(("containers", cstatus))
                self._pending.append(("task_runner", pid))
            time.sleep(5)

    def _drain_updates(self):
        """Runs on the main thread; applies queued status updates to the UI."""
        with self._lock:
            updates, self._pending = self._pending, []
        for kind, data in updates:
            if kind == "containers":
                for cname, ok in data.items():
                    if cname in self._dots:
                        cv, dot = self._dots[cname]
                        cv.itemconfig(dot, fill=GREEN if ok else RED)
            elif kind == "task_runner":
                pid = data
                self._task_pid = pid
                if pid:
                    self._tr_indicator.itemconfig(self._tr_dot, fill=GREEN)
                    self._tr_lbl.config(text=f"Running  (PID {pid})", fg=GREEN)
                else:
                    self._tr_indicator.itemconfig(self._tr_dot, fill=RED)
                    self._tr_lbl.config(text="Stopped", fg=RED)
        self.after(200, self._drain_updates)

    # ── Docker actions ────────────────────────────────────────────────────────

    def _start_all(self):
        self._compose_action("up")

    def _stop_all(self):
        self._compose_action("down")

    def _compose_action(self, action):
        cmd = (["docker", "compose", "up", "-d"] if action == "up"
               else ["docker", "compose", "down"])
        self._dc_lbl.config(text="Working…", fg=AMBER)
        self._btn_up.config(state="disabled")
        self._btn_dn.config(state="disabled")

        def go():
            r = _run(cmd, cwd=JARVIS_DIR)
            ok = r is not None and r.returncode == 0
            msg, col = ("Done", GREEN) if ok else ("Failed", RED)

            def update():
                self._dc_lbl.config(text=msg, fg=col)
                self._btn_up.config(state="normal")
                self._btn_dn.config(state="normal")
                self.after(3000, lambda: self._dc_lbl.config(text=""))

            self.after(0, update)

        threading.Thread(target=go, daemon=True).start()

    # ── Task Runner actions ───────────────────────────────────────────────────

    def _tr_start(self):
        if find_task_runner_pid():
            return
        try:
            log_out = open(os.path.join(JARVIS_DIR, "task_runner.log"),
                           "a", encoding="utf-8")
            log_err = open(os.path.join(JARVIS_DIR, "task_runner_err.log"),
                           "a", encoding="utf-8")
            proc = subprocess.Popen(
                [sys.executable, TASK_RUNNER_SCRIPT],
                cwd=JARVIS_DIR,
                stdout=log_out,
                stderr=log_err,
                creationflags=_NO_WIN,
            )
            self._task_pid = proc.pid
        except Exception as e:
            self._append(f"[Error starting task_runner: {e}]\n")

    def _tr_stop(self):
        pid = self._task_pid or find_task_runner_pid()
        if not pid:
            return
        try:
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                capture_output=True, creationflags=_NO_WIN,
            )
            self._task_pid = None
        except Exception as e:
            self._append(f"[Error stopping task_runner: {e}]\n")

    # ── Chat ──────────────────────────────────────────────────────────────────

    def _send(self):
        query = self._entry.get().strip()
        if not query:
            return
        self._entry.delete(0, "end")
        self._append(f"\nYou: {query}\n")
        self._btn_send.config(state="disabled")

        # Insert "Thinking..." placeholder and record its position
        self._out.config(state="normal")
        self._out.insert("end", "\n")
        self._thinking_mark = self._out.index("end")
        self._out.insert("end", "Jarvis: Thinking...\n\n")
        self._out.see("end")
        self._out.config(state="disabled")

        threading.Thread(target=self._do_request, args=(query,), daemon=True).start()

    def _do_request(self, query):
        try:
            resp = requests.post(WEBHOOK_URL, json={"query": query}, timeout=120)
            resp.raise_for_status()

            data = resp.json()
            # n8n often wraps responses in an array — unwrap first item
            if isinstance(data, list):
                data = data[0] if data else {}

            answer = None
            if isinstance(data, dict):
                answer = (data.get("answer") or data.get("response")
                          or data.get("output") or data.get("text"))

            if not answer or not str(answer).strip():
                answer = resp.text.strip() or "[empty response]"

            self.after(0, lambda a=answer: self._replace_thinking(f"Jarvis: {a}\n\n"))
        except requests.exceptions.ConnectionError:
            self.after(0, lambda: self._replace_thinking("[Connection error: is n8n running?]\n\n"))
        except requests.exceptions.HTTPError as e:
            self.after(0, lambda: self._replace_thinking(f"[HTTP error: {e}]\n\n"))
        except Exception as e:
            self.after(0, lambda: self._replace_thinking(f"[Error: {e}]\n\n"))
        finally:
            self.after(0, lambda: self._btn_send.config(state="normal"))

    def _replace_thinking(self, text):
        self._out.config(state="normal")
        self._out.delete(self._thinking_mark, "end")
        self._out.insert("end", text)
        self._out.see("end")
        self._out.config(state="disabled")

    def _refresh_task_log(self):
        lines = []
        try:
            with open(TASK_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except FileNotFoundError:
            lines = ["[task_runner.log not found]\n"]
        except Exception as e:
            lines = [f"[Error reading log: {e}]\n"]

        self._log_out.config(state="normal")
        self._log_out.delete("1.0", "end")
        for line in lines[-20:]:
            if "✅" in line:
                tag = "green"
            elif "❌" in line:
                tag = "red"
            elif ">>" in line:
                tag = "yellow"
            else:
                tag = ""
            self._log_out.insert("end", line, tag)
        self._log_out.see("end")
        self._log_out.config(state="disabled")
        self.after(3000, self._refresh_task_log)

    def _append(self, text):
        self._out.config(state="normal")
        self._out.insert("end", text)
        self._out.see("end")
        self._out.config(state="disabled")


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = JarvisLauncher()
    app.mainloop()
