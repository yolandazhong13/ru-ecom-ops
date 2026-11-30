"""pytest configuration — adds the scripts directory to sys.path.

All test modules import sibling scripts by name (e.g. `from unified_action_executor
import ...`). pytest does not add the test file's directory to sys.path by default
when a package __init__.py is present, so we do it here once for the whole suite.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
