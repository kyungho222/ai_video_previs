"""Shared source text patterns for scene staging."""
import re

REAR_WALL_SOURCE = re.compile(r'뒤(?:쪽|편)(?:의|에\s*있는)?\s*벽|\b(?:rear|back) wall\b', re.I)
