"""Scenario expansion policy, independent of previs execution instructions."""
import json
from pathlib import Path
from ai_video.video_higgsfield_jutsu.python_backend.safety.prompt_filter import TEXT_ONLY_INPUT_GUARD
from ai_video.video_higgsfield_jutsu.python_backend.safety.scenario_admission import INSTRUCTIONS as ADMISSION_INSTRUCTIONS

SYSTEM_INSTRUCTIONS = TEXT_ONLY_INPUT_GUARD + '\n\n' + Path(__file__).with_name('scenario_system.txt').read_text(encoding='utf-8')
SCENARIO_INSTRUCTIONS = SYSTEM_INSTRUCTIONS + '\n\nINPUT ADMISSION\n' + ADMISSION_INSTRUCTIONS


def build_scenario_request(model,title,summary,output_format):
    return {'model':model,'instructions':SCENARIO_INSTRUCTIONS,
            'input':[{'role':'user','content':json.dumps({'title':title,'summary':summary},ensure_ascii=False)}],
            'text':{'format':output_format}}
