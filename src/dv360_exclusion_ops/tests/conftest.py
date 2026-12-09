"""Path setup for the exclusion-ops tests."""

import os
import sys

src_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if src_dir not in sys.path:
  sys.path.insert(0, src_dir)
