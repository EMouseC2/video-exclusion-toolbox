"""Pytest path setup for the DV360 advertiser dispatcher."""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_SERVICE = os.path.dirname(_HERE)
_SRC = os.path.dirname(_SERVICE)
for path in (_SERVICE, _SRC):
  if path not in sys.path:
    sys.path.insert(0, path)
