"""Compatibility import; implementation lives in video.policy."""
from importlib import import_module as _import_module
import sys as _sys

_implementation = _import_module("..video.policy", __package__)
_sys.modules[__name__] = _implementation
