"""Compile validated scene data with packaged, reviewed Blender code only."""
import json
from pathlib import Path
from ai_video.video_higgsfield_jutsu.python_backend.contracts.scene_contract import validate_scene


def compile_scene(plan, duration, aspect):
    from ai_video.video_higgsfield_jutsu.python_backend.previs.execution.remote_scene_program import compile_native_program
    return compile_native_program(plan, duration, aspect)['code']
