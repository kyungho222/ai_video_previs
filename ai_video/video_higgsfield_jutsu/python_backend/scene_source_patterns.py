"""Shared source text patterns for scene staging."""
import re


_TIMED_ACTION = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:초|seconds?\b|s\b)?\s*(?:[~～–—-]|\bto\b)\s*"
    r"(\d+(?:\.\d+)?)\s*(?:초|seconds?\b|s\b)", re.I)


def explicit_action_windows(source, duration):
    """Read literal, contiguous action ranges without changing the selected length."""
    matches = list(_TIMED_ACTION.finditer(source))
    windows = []
    previous = 0.
    for index, match in enumerate(matches):
        start, end = map(float, match.groups())
        if abs(start - previous) > 1e-6 or end - start < 1 / 24 or end > duration + 1e-6:
            return "", []
        following = matches[index + 1].start() if index + 1 < len(matches) else len(source)
        windows.append((start, end, source[match.start():following].strip()))
        previous = end
    if not windows or abs(previous - duration) > 1e-6:
        return "", []
    return source[:matches[0].start()].strip(), windows

REAR_WALL_SOURCE = re.compile(r'뒤(?:쪽|편)(?:의|에\s*있는)?\s*벽|\b(?:rear|back) wall\b', re.I)
