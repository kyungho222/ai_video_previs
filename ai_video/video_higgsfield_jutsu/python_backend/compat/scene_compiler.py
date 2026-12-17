"""Compatibility import; implementation lives in previs.compiler."""
from importlib import import_module as _import_module
import sys as _sys

_implementation = _import_module("..previs.compiler", __package__)
_sys.modules[__name__] = _implementation
