"""Compile validated scene data with packaged, reviewed Blender code only."""
import json
import re
from pathlib import Path
from ..scene_contract import validate_scene


def diagnostics_filename(job_id=None):
    if job_id is None:
        return 'previs-diagnostics.json'
    suffix = str(job_id).rsplit('-', 1)[-1]
    if not re.fullmatch(r'[A-Za-z0-9_]{1,64}', suffix):
        raise ValueError('진단 파일에 사용할 작업 ID가 올바르지 않습니다.')
    return 'previs-diagnostics-' + suffix + '.json'


def compile_scene(plan, duration, aspect, *, job_id=None):
    plan = validate_scene(plan, duration)
    resources = Path(__file__).resolve().parents[1] / 'resources'
    source = '\n'.join((resources / name).read_text('utf-8')
                       for name in ('scene_motion.py', 'scene_props.py', 'scene_visibility_policy.py', 'scene_runtime.py'))
    # repr(JSON) is a Python literal: labels and descriptions can never become source.
    return ('import json\n' + source + '\n_scene_plan=json.loads('
            + repr(json.dumps(plan, ensure_ascii=False, allow_nan=False)) + ')\n'
            + 'result=_jutsu_export_scene_diagnostics(build_declarative_scene(_scene_plan,'
            + repr(duration) + ',' + repr(aspect) + '),name=' + repr(diagnostics_filename(job_id)) + ')\n')
