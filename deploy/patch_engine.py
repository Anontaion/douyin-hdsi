#!/usr/bin/env python3
"""Apply the nested-comment reply action to an existing engine copy."""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bridge"))
from engine_patch.patch import patch_engine

parser = argparse.ArgumentParser()
parser.add_argument("--engine", default=r"D:\Tools\astrbot_plugin_douyin_dm")
args = parser.parse_args()
print(patch_engine(Path(args.engine)))
