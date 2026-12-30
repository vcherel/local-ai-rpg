"""Prove that a check catches its bug: run `smoke.py` on code that has the bug.

A check that passes says nothing until it has been seen to fail. This runs the checks of
this tree, in a throwaway copy, against the source as it was at a ref, or against this
tree's source with one piece of text put back to what it was:

    uv run python scripts/verify/mutant.py --ref HEAD --expect struck_archer
    uv run python scripts/verify/mutant.py --expect struck_archer \\
        --replace src/game/combat.py "if not npc.is_archer:" "if True:"

A situation of `staged.py` is CAUGHT when it reported its problem and RAISED when it only
fell over, which on an old ref usually means it asked for something that did not exist yet
and proves nothing about the bug: use `--replace` for that one. Whatever `smoke.py` found by
itself is printed after them. Exits non-zero if an expected situation was not caught or,
with none named, if nothing was.
"""

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import smoke
import staged
from sandbox import child_env, sandbox


def judge(game):
    """Stands in for `staged.run`: one verdict per situation, and one falling over does not
    keep the rest from being run."""
    for situation in staged.SITUATIONS:
        name, problems = situation.__name__, []
        try:
            for problem in situation(game):
                problems.append(problem)
                print(f"CAUGHT {name}: {problem}")
        except Exception as error:
            print(f"RAISED {name}: {error!r}")
            continue
        if not problems:
            print(f"passed {name}")
    return []


def put_back(root: Path, file: str, old: str, new: str):
    path = root / file
    text = path.read_text()
    if text.count(old) != 1:
        sys.exit(f"{old!r} is in {file} {text.count(old)} times, not once")
    path.write_text(text.replace(old, new))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ref", help="take src from this git ref")
    parser.add_argument("--replace", nargs=3, action="append", default=[], metavar=("FILE", "OLD", "NEW"))
    parser.add_argument("--expect", nargs="+", default=[], choices=[s.__name__ for s in staged.SITUATIONS])
    parser.add_argument("--frames", type=int, default=300)
    args = parser.parse_args()
    if args.ref is None and not args.replace:
        parser.error("nothing to break: give --ref or --replace")

    with sandbox(args.ref) as root:
        for file, old, new in args.replace:
            put_back(root, file, old, new)
        command = [sys.executable, "scripts/verify/mutant.py", "--child", "--frames", str(args.frames)]
        result = subprocess.run(command, cwd=root, env=child_env(), capture_output=True, text=True)

    lines = result.stdout.splitlines()
    for verdict in ("CAUGHT", "RAISED"):
        print(*[line for line in lines if line.startswith(verdict)], sep="\n", end="\n")
    print("passed:", ", ".join(line.split()[1] for line in lines if line.startswith("passed ")) or "none")
    print(f"smoke.py itself: {result.stderr.strip() or 'nothing'}")

    caught = {line.split()[1].rstrip(":") for line in lines if line.startswith("CAUGHT")}
    missed = [name for name in args.expect if name not in caught]
    if missed:
        print(f"NOT PROVEN: {', '.join(missed)}")
    return 1 if missed or not (caught or result.returncode) else 0


if __name__ == "__main__":
    if "--child" in sys.argv:
        sys.argv.remove("--child")
        staged.run = judge
        sys.exit(smoke.main())
    sys.exit(main())
