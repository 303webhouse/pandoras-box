"""R-IV.1545(e): the same sandbox as the other test directories, before any application module."""
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent.parent
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from tests._sandbox import install, pytest_collection_finish, pytest_terminal_summary  # noqa: E402,F401

install()
