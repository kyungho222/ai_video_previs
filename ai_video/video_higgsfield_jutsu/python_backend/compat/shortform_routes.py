"""Compatibility import; implementation lives in scenario.routes."""
from importlib import import_module as _import_module
import sys as _sys

_implementation = _import_module("..scenario.routes", __package__)
_sys.modules[__name__] = _implementation
