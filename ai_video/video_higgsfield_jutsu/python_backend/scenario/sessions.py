"""Persist scenario context for later previs requests."""

import json
import re
from pathlib import Path
from uuid import UUID, uuid4

from .contract import move_scene_title_time_to_body, scenario_banner, strip_scenario_banner
from .sections import order_scenario_sections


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
    sections = [
        "아래 장면 순서대로 숏폼 프리비즈를 만들어 주세요.",
    ]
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
