"""Persist scenario context for later previs requests."""

import json
import re
from pathlib import Path
from uuid import UUID, uuid4

from .contract import move_scene_title_time_to_body, scenario_banner, strip_scenario_banner
from .sections import order_scenario_sections

SCENARIO_INTRO = '아래 장면 순서대로 숏폼 프리비즈를 만들어 주세요.'
PREVIEW_NOTICE = '시나리오 준비 완료 · 보내기를 누르면 프리비즈를 생성합니다.'
ADDITIONAL_REQUIREMENTS = '\n\n추가 요청사항:\n'


class ScenarioSessions:
    def __init__(self, directory):
        self.directory = Path(directory)

    def path(self, session_id):
        return self.directory / (str(UUID(session_id)) + ".json")

    def save(self, record, session_id=None):
        session_id = session_id or str(uuid4())
        path = self.path(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix("." + str(uuid4()) + ".tmp")
        try:
            temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return session_id

    def get(self, session_id):
        return json.loads(self.path(session_id).read_text(encoding="utf-8"))


def scenario_prompt(record):
    sections = [SCENARIO_INTRO]
    banner = scenario_banner(record['title'], record['summary'])
    if banner:
        sections.append(banner)
    scenes = order_scenario_sections(record['scenes'])
    for index, original in enumerate(scenes, 1):
        scene = move_scene_title_time_to_body(original)
        prompt = scene['prompt']
        if index == 1:
            prompt = strip_scenario_banner(prompt, record['title'], record['summary'])
        if re.search(r'(?m)^##\s+씬\s+\d+', prompt):
            sections.append(prompt)
            continue
        title=scene['title'].strip()
        # Strip only leading scene numbering on the delivery copy.
        prefix=r'^(?:(?:장면|scene|shot|카드|card)\s*\d+\s*[.:：)\-]?\s*|\d+\s*[.)]\s+)'
        while re.match(prefix,title,re.I):title=re.sub(prefix,'',title,count=1,flags=re.I)
        heading=f'장면 {index}'+('. '+title if title else '')
        sections.append(heading+'\n'+prompt)
    return "\n\n".join(sections)


def _strip_scenario_echo(requirements, original):
    """Drop an exact pasted preview and retain any separate user instructions."""
    candidate = requirements.removeprefix(PREVIEW_NOTICE + '\n\n').strip()
    if candidate == original:
        return ''
    if candidate.startswith(original + '\n\n'):
        suffix = candidate[len(original):].strip()
        return re.sub(r'^추가\s*요청사항\s*[:：]\s*', '', suffix, count=1)
    return requirements


def scenario_previs_input(record, requirements):
    original = scenario_prompt(record).replace('\r\n', '\n').strip()
    requirements = re.sub(r'^추가\s*요청사항\s*[:：]\s*', '', requirements.replace('\r\n', '\n').strip(), count=1)
    requirements = _strip_scenario_echo(requirements, original)
    message = original + (ADDITIONAL_REQUIREMENTS + requirements if requirements else '')
    return message, requirements


def deduplicate_scenario_echo(text):
    """Read legacy saved prompts that appended a copy of their own scenario."""
    if not isinstance(text, str):
        return text
    normalized = text.replace('\r\n', '\n').strip()
    original, marker, requirements = normalized.partition(ADDITIONAL_REQUIREMENTS)
    if not marker or not original.startswith(SCENARIO_INTRO + '\n\n'):
        return text
    clean = _strip_scenario_echo(requirements, original)
    if clean == requirements:
        return text
    return original + (ADDITIONAL_REQUIREMENTS + clean if clean else '')


def scenario_source_cards(record):
    """Keep the stored scene boundaries and extract directives within each card."""
    from ..scene_intent import source_scene_sections

    cards = []
    for index, original in enumerate(order_scenario_sections(record['scenes'])):
        scene = move_scene_title_time_to_body(original)
        prompt = scene['prompt']
        sections = source_scene_sections(prompt)
        if not sections:
            sections = source_scene_sections(f"## 씬 {index + 1}. {scene['title']}\n{prompt}")
        section = sections[0] if len(sections) == 1 else {
            'heading': scene['title'], 'text': prompt, 'range': None,
        }
        cards.append({**section, 'card': index})
    return cards
