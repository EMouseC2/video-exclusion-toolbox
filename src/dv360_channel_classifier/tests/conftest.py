"""Pytest path setup for the channel classifier."""

import os
import sys

project_root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src_dir = os.path.dirname(project_root_dir)
if src_dir not in sys.path:
  sys.path.insert(0, src_dir)
if project_root_dir not in sys.path:
  sys.path.insert(0, project_root_dir)
