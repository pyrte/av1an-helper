"""Repository paths independent of the test runner’s working directory."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER_SCRIPT = ROOT / "av1an_helper.py"
SCRIPT = HELPER_SCRIPT
SCRIPTS = (HELPER_SCRIPT, ROOT / "av1an_helper2.py")
