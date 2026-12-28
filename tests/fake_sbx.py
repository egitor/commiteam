"""A stand-in for sbx. The "sandbox" is a folder: same protocol, no isolation."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ["FAKE_SBX"])
CGROUP = "/sys/fs/cgroup/docker"
# For each counter file: the variable that replaces its text, and the usual text.
COUNTERS = {
    f"{CGROUP}/memory.peak": ("FAKE_PEAK", str(700 * 1024 * 1024)),
    f"{CGROUP}/cpu.stat": (
        "FAKE_CPU_STAT",
        "usage_usec 1356368\nuser_usec 900000\nsystem_usec 456368",
    ),
    f"{CGROUP}/cpu.pressure": (
        "FAKE_CPU_PRESSURE",
        "some avg10=0.00 avg60=0.00 avg300=0.00 total=29764\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=1111",
    ),
}


def _environment(name: str) -> dict[str, str]:
    """Each box has its own home: a fake agent must not read or write the files of
    the person who runs the tests."""
    home = STATE / "homes" / name
    given: dict[str, str] = json.loads((STATE / "env.json").read_text())
    env = os.environ | given | {"HOME": str(home)}
    env.pop("CODEX_HOME", None)
    # A test can ask for another folder of Codex than the default one.
    if folder := os.environ.get("FAKE_CODEX_HOME"):
        env["CODEX_HOME"] = str(home / folder)
    return env


def main(args: list[str]) -> int:  # noqa: C901
    assert args.pop(0) == "--no-input"
    with (STATE / "calls.jsonl").open("a") as calls:
        calls.write(json.dumps(args) + "\n")
    if args[0] == os.environ.get("FAKE_SBX_FAIL"):
        print(f"error: {args[0]} is broken", file=sys.stderr)
        return 1
    boxes = STATE / "boxes"
    match args:
        case ["create", *_]:
            name = args[args.index("--name") + 1]
            repo = next(arg for arg in args if arg.endswith("/repo"))
            subprocess.run(["git", "clone", "-q", repo, str(boxes / name)], check=True)
            (STATE / "homes" / name).mkdir(parents=True)
            remote = ["remote", "add", f"sandbox-{name}", str(boxes / name)]
            subprocess.run(["git", "-C", repo, *remote], check=True)
            env = [args[i + 1] for i, arg in enumerate(args) if arg == "--env"]
            (STATE / "env.json").write_text(json.dumps(dict(e.split("=") for e in env)))
        case ["ls", "-q"]:
            print("\n".join(path.name for path in boxes.iterdir()))
        case ["rm", "--force", name]:
            shutil.rmtree(boxes / name)
            shutil.rmtree(STATE / "homes" / name, ignore_errors=True)
        case ["exec", _, "cat", file]:
            # An unknown file is an unexpected call.
            variable, usual = COUNTERS[file]
            # The read of one counter can fail alone.
            if Path(file).name == os.environ.get("FAKE_FAIL_READ"):
                return 1
            print(os.environ.get(variable, usual))
        case ["exec", "-i", name, "timeout", "-k", _, _, *command]:
            if "FAKE_HANG" in os.environ:
                time.sleep(60)
            if code := os.environ.get("FAKE_EXIT"):
                return int(code)
            box = boxes / name
            done = subprocess.run(command, cwd=box, env=_environment(name), check=False)
            # sbx fails after this program ran, so its output and its commits exist.
            if command[0] == os.environ.get("FAKE_BREAK_AFTER"):
                text = os.environ.get("FAKE_BREAK_TEXT", "the host is not fully awake")
                print(text, file=sys.stderr, flush=True)
                if "FAKE_LOSE_BOX" in os.environ:
                    shutil.rmtree(box)
                return 125
            return done.returncode
        case ["exec", name, *command]:
            # The read of the session file of Codex can fail alone.
            if "FAKE_FAIL_SESSION" in os.environ and "codex-session" in command:
                print("text of the sandbox", file=sys.stderr)
                return 1
            box = boxes / name
            return subprocess.run(
                command, cwd=box, env=_environment(name), check=False
            ).returncode
        case ["policy", "allow", "network", "--sandbox", _, _]:
            pass
        case _:
            raise AssertionError(f"unexpected call: {args}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
