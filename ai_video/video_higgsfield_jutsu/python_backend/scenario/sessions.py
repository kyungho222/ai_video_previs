"""Persist scenario context for later previs requests."""

import json
import re
from pathlib import Path
from uuid import UUID, uuid4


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
    sections.extend(label+record[key] for label,key in (('제목: ','title'),('개요: ','summary')) if record[key])
    for index, scene in enumerate(record['scenes'], 1):
        if re.search(r'(?m)^##\s+씬\s+\d+', scene['prompt']):
            sections.append(scene['prompt'])
            continue
        title=scene['title'].strip()
        # Strip only leading scene numbering on the delivery copy.
        prefix=r'^(?:(?:장면|scene|shot|카드|card)\s*\d+\s*[.:：)\-]?\s*|\d+\s*[.)]\s+)'
        while re.match(prefix,title,re.I):title=re.sub(prefix,'',title,count=1,flags=re.I)
        heading=f'장면 {index}'+('. '+title if title else '')
        sections.append(heading+'\n'+scene['prompt'])
    return "\n\n".join(sections)
