"""Run R or Python in a locked-down subprocess (macOS sandbox-exec).

What the sandbox allows and blocks:
- no network at all (sockets are denied, so DNS fails too)
- file writes only inside a fresh temp folder that's deleted afterwards
- no reading .env, cram.db, ~/.ssh, ~/.claude, or the keychain
- a wall-clock timeout (the whole process group is killed), CPU and file-size limits
- the student's own folder can be exposed read-only (symlinked into the temp folder)

If sandbox-exec isn't available (not macOS), code is never run.
"""

from __future__ import annotations

import os
import resource
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from agent.config import PROJECT_ROOT

MAX_OUTPUT = 8000
MAX_LINKED_ENTRIES = 200
INTERPRETERS = {"r": ("Rscript", ["--vanilla"], "script.R"), "python": ("python3", ["-I", "-B"], "script.py")}


class SandboxUnavailable(RuntimeError):
    """No supported sandbox on this machine."""


@dataclass
class RunResult:
    language: str
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    seconds: float

    def to_dict(self) -> dict[str, object]:
        return {"language": self.language, "exit_code": self.exit_code, "timed_out": self.timed_out,
                "seconds": round(self.seconds, 2), "stdout": self.stdout, "stderr": self.stderr}


def _q(path: str | Path) -> str:
    """Quote a path for the sandbox profile language."""
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def profile(workdir: Path) -> str:
    """Seatbelt profile: allow by default, then deny network, most writes, and secret reads."""
    home = Path.home().resolve()
    work = workdir.resolve()
    secrets = [
        f"(literal {_q(PROJECT_ROOT.resolve() / '.env')})",
        f"(literal {_q(PROJECT_ROOT.resolve() / 'cram.db')})",
        f"(subpath {_q(home / '.ssh')})",
        f"(subpath {_q(home / '.claude')})",
        f"(subpath {_q(home / '.config' / 'anthropic')})",
        f"(subpath {_q(home / 'Library' / 'Keychains')})",
    ]
    return "\n".join([
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-write*)",
        f"(allow file-write* (subpath {_q(work)}) (literal \"/dev/null\") (literal \"/dev/tty\")"
        " (regex #\"^/dev/fd/\"))",
        f"(deny file-read* {' '.join(secrets)})",
    ])


def available() -> bool:
    return shutil.which("sandbox-exec") is not None


def _limits(cpu_seconds: int) -> None:
    """Runs in the child before exec."""
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (50 * 2**20, 50 * 2**20))


def _clip(text: str) -> str:
    """Keep the start and the end (errors are usually at the end)."""
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    return f"{text[:half]}\n…[{len(text) - MAX_OUTPUT} chars cut]…\n{text[-half:]}"


def _link_student_dir(src: Path, work: Path) -> None:
    """Expose the student's folder read-only by symlinking its top-level entries."""
    for i, entry in enumerate(sorted(src.iterdir())):
        if i >= MAX_LINKED_ENTRIES:
            break
        if entry.name.startswith("."):
            continue  # skip .env, .git, etc.
        target = work / entry.name
        if not target.exists():
            target.symlink_to(entry)


def run(language: str, code: str, timeout: float = 20.0, student_dir: Path | None = None,
        executables: dict[str, str] | None = None) -> RunResult:
    """Run `code` and capture output. Raises SandboxUnavailable or ValueError."""
    lang = language.strip().lower()
    if lang in ("rscript",):
        lang = "r"
    if lang not in INTERPRETERS:
        raise ValueError("language must be 'r' or 'python'")
    if not available():
        raise SandboxUnavailable("No sandbox (sandbox-exec) on this machine, so code won't be run.")
    exe_name, args, script_name = INTERPRETERS[lang]
    exe = (executables or {}).get(lang) or shutil.which(exe_name)
    if not exe:
        raise ValueError(f"{exe_name} isn't installed or isn't on PATH.")

    work = Path(tempfile.mkdtemp(prefix="cram-run-")).resolve()
    try:
        (work / script_name).write_text(code)
        if student_dir and student_dir.is_dir():
            _link_student_dir(student_dir, work)
        # Real HOME so R/Python find user-installed packages; writes there are still denied.
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(Path.home()), "TMPDIR": str(work),
               "LANG": os.environ.get("LANG", "en_US.UTF-8"), "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(work)}
        cmd = ["sandbox-exec", "-p", profile(work), exe, *args, script_name]
        start = time.monotonic()
        proc = subprocess.Popen(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, start_new_session=True,
                                preexec_fn=lambda: _limits(int(timeout) + 2))
        try:
            out, err = proc.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
            timed_out = True
        return RunResult(lang, None if timed_out else proc.returncode, _clip(out), _clip(err), timed_out,
                         time.monotonic() - start)
    finally:
        shutil.rmtree(work, ignore_errors=True)
