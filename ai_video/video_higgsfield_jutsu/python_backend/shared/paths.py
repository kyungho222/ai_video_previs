"""Stable filesystem anchors independent of package nesting."""
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FEATURE_ROOT = BACKEND_ROOT.parent
RESOURCE_ROOT = BACKEND_ROOT / 'previs' / 'resources'
