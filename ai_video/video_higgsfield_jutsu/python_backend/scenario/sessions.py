"""Persist scenario context for later previs requests."""

import json
import re
from pathlib import Path
from uuid import UUID, uuid4

from .contract import move_scene_title_time_to_body, scenario_banner, strip_scenario_banner
from .sections import inline_wardrobe_assignments, order_scenario_sections

SCENARIO_INTRO = '아래 장면 순서대로 숏폼 프리비즈를 만들어 주세요.'
# Story plus reviewed directions; individual ad-hoc requests keep their original limit.
MAX_PRODUCTION_CHARS = 20000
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


def _previs_record(record):
    scenes = list(record['scenes'])
    if scenes:
        first = scenes[0]
        prompt = first['prompt'].replace('\r\n', '\n')
        summary = record.get('summary', '').replace('\r\n', '\n')
        prompt = strip_scenario_banner(prompt, record['title'], summary)
        prompt = strip_scenario_banner(prompt, '', summary)
        scenes[0] = {**first, 'prompt': prompt}
    return {**record, 'summary': '', 'scenes': scenes}


def strip_scenario_intro(prompt):
    return re.sub(r'\A[ \t]*' + re.escape(SCENARIO_INTRO) + r'[ \t]*(?:\r?\n|\Z)\s*', '', prompt)


def strip_previs_overview(prompt, record):
    """Remove the known scenario overview from an older completed baseline."""
    title, summary = record['title'], record.get('summary', '')
    if not prompt:
        return prompt
    prompt = strip_scenario_intro(prompt)
    if not summary:
        return prompt
    normalized = prompt.replace('\r\n', '\n')
    for heading in (scenario_banner(title, summary), scenario_banner(title, summary).replace('# ', '제목: ', 1)):
        if normalized.startswith(heading + '\n\n'):
            return '\n\n'.join(filter(None, (scenario_banner(title, ''), normalized[len(heading):].lstrip())))
    return prompt


def scenario_direction_snapshot(record):
    """Pin only production inputs, never account or mutable session metadata."""
    record = _previs_record(record)
    return {
        'title': record['title'], 'summary': record['summary'],
        'scenes': [{key: scene[key] for key in ('title', 'prompt', 'direction') if key in scene}
                   for scene in record['scenes']],
    }


def _ordered_cards(record):
    if any('direction' in card for card in record['scenes']):
        return record['scenes']
    return [move_scene_title_time_to_body(card) for card in order_scenario_sections(record['scenes'])]


def _production_card(scene, include_direction):
    direction = scene.get('direction', '').strip() if include_direction else ''
    if not direction:
        return scene
    return {**scene, 'prompt': scene['prompt'].rstrip() + '\n\n씬 연출:\n' + direction}


def scenario_prompt(record, *, include_direction=False):
    sections = []
    banner = scenario_banner(record['title'], record['summary'])
    if banner:
        sections.append(banner)
    for index, original in enumerate(_ordered_cards(record), 1):
        scene = _production_card(original, include_direction)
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
    candidate = strip_scenario_intro(requirements.removeprefix(PREVIEW_NOTICE + '\n\n').strip())
    original = strip_scenario_intro(original)
    if not original:
        return requirements
    if candidate == original:
        return ''
    if candidate.startswith(original + '\n\n'):
        suffix = candidate[len(original):].strip()
        return re.sub(r'^추가\s*요청사항\s*[:：]\s*', '', suffix, count=1)
    return requirements


def scenario_previs_input(record, requirements):
    requirements = re.sub(r'^추가\s*요청사항\s*[:：]\s*', '', requirements.replace('\r\n', '\n').strip(), count=1)
    previs = _previs_record(record)
    production = scenario_prompt(previs, include_direction=True).replace('\r\n', '\n').strip()
    for preview in (scenario_prompt(record, include_direction=True), scenario_prompt(record),
                    production, scenario_prompt(previs)):
        requirements = _strip_scenario_echo(requirements, preview.replace('\r\n', '\n').strip())
    message = production + (ADDITIONAL_REQUIREMENTS + requirements if requirements else '')
    return message, requirements


def deduplicate_scenario_echo(text):
    """Read legacy saved prompts that appended a copy of their own scenario."""
    if not isinstance(text, str):
        return text
    text = strip_scenario_intro(text)
    normalized = text.replace('\r\n', '\n').strip()
    original, marker, requirements = normalized.partition(ADDITIONAL_REQUIREMENTS)
    if not marker:
        return text
    clean = _strip_scenario_echo(requirements, original)
    if clean == requirements:
        return text
    return original + (ADDITIONAL_REQUIREMENTS + clean if clean else '')


def scenario_source_cards(record):
    """Keep the stored scene boundaries and extract directives within each card."""
    from ..scene.scene_intent import source_scene_sections

    cards = []
    for index, scene in enumerate(_ordered_cards(_previs_record(record))):
        prompt = scene['prompt']
        sections = source_scene_sections(prompt)
        if not sections:
            sections = source_scene_sections(f"## 씬 {index + 1}. {scene['title']}\n{prompt}")
        section = sections[0] if len(sections) == 1 else {
            'heading': scene['title'], 'text': prompt, 'range': None,
        }
        if scene.get('direction'):
            section = {**section, 'text': section['text'].rstrip() + '\n\n씬 연출:\n' + scene['direction'].strip()}
        if assignments := inline_wardrobe_assignments(section['text']):
            section = {**section, 'wardrobeAssignments': assignments}
        cards.append({**section, 'card': index})
    return cards
