"""Make the addon sources importable (rootfs/app is the import root in the container)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "app"))
