"""Pytest path setup for dv360_common."""

import os
import sys

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
if _SRC not in sys.path:
  sys.path.insert(0, _SRC)
