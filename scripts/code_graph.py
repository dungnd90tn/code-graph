#!/usr/bin/env python3
"""Run directly from a plugin checkout, without installing the Python package."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from code_graph.cli import main

raise SystemExit(main())
