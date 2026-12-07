"""Windows launcher: forward argv without shell interpolation."""

import subprocess
import sys

args = sys.argv[1:]
if args and args[0] == "python":
    command = [sys.executable, "-X", "utf8", "-B", "-E", "-s", *args[1:]]
else:
    command = [sys.executable, "-X", "utf8", "-B", "-E", "-s", "-m", "agentdeck", *args]
try:
    raise SystemExit(subprocess.call(command))
except KeyboardInterrupt:
    raise SystemExit(130)
