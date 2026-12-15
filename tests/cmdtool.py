"""Tiny command runner the tests call as ``ht`` so proof commands work the same in sh and cmd.exe.

ht ok | ht fail | ht exit N | ht exists PATH | ht touch PATH | ht sleep SECONDS
"""

import sys
import time
from pathlib import Path


def main(argv):
    verb = argv[0] if argv else "ok"
    if verb == "ok":
        return 0
    if verb == "fail":
        return 1
    if verb == "exit":
        return int(argv[1])
    if verb == "exists":
        return 0 if Path(argv[1]).exists() else 1
    if verb == "touch":
        Path(argv[1]).touch()
        return 0
    if verb == "sleep":
        time.sleep(float(argv[1]))
        return 0
    print(f"ht: unknown verb {verb!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
