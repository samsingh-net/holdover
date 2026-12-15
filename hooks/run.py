#!/usr/bin/env python3
"""Entry point Claude Code calls for each Holdover hook event."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from holdover.hooks import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
