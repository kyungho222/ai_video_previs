"""Compatibility import; implementation lives in previs.workflow."""
from importlib import import_module as _import_module
import sys as _sys

_implementation = _import_module("..previs.workflow", __package__)
_sys.modules[__name__] = _implementation
