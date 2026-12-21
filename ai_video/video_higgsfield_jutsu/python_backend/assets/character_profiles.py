"""Character defaults and persisted runtime profile references."""

import json
import logging
import re
from copy import deepcopy
from pathlib import Path

PROFILE_PATH = Path(__file__).resolve().parents[2] / 'asset_profiles' / 'character_profiles.json'
VOICE_FIELDS = {
    '음역': 'range', '음색': 'timbre', '공명': 'resonance', '질감': 'texture',
    '화법': 'speakingStyle', '발화 언어': 'language',
}
LANGUAGES = {'한국어': 'ko', '영어': 'en', '일본어': 'ja', '중국어': 'zh',
             '스페인어': 'es', '프랑스어': 'fr'}
VOICE_SECTION = re.compile(r'(?m)(^##[ \t]+캐릭터 및 보이스[ \t]*\r?\n)([\s\S]*?)(?=^#{1,6}[ \t]|\Z)')
VOICE_ROW = re.compile(r'\s*(?:[-*]\s+)?([^:：]+)[:：]\s*([^"“”]+)')
logger = logging.getLogger(__name__)


def load_character_profiles():
    try:
        rows = json.loads(PROFILE_PATH.read_text(encoding='utf-8'))
        if not isinstance(rows, dict):
            raise ValueError('expected profile records by DB ID')
    except (OSError, ValueError) as error:
        logger.warning('[character-profiles] load unavailable (%s)', type(error).__name__)
        return {}
    valid = {}
    for key, row in rows.items():
        voice = row.get('voice') if isinstance(row, dict) else None
        appearance = row.get('appearance') if isinstance(row, dict) else None
        if (re.fullmatch(r'[1-9][0-9]*', key) and isinstance(voice, dict)
                and all(isinstance(voice.get(field), str) and voice[field].strip()
                        for field in VOICE_FIELDS.values())
                and voice['language'] in LANGUAGES.values()
                and isinstance(appearance, dict)
                and all(isinstance(value, str) for value in appearance.values())
                and all(isinstance(row.get(field), str) for field in ('name', 'label', 'persona'))
                and (row.get('gender') is None or isinstance(row['gender'], str))
                and (row.get('age') is None or (type(row['age']) is int and 0 <= row['age'] <= 120))):
            valid[key] = row
    if len(valid) != len(rows):
        logger.warning('[character-profiles] ignored invalid entries=%d', len(rows)-len(valid))
    return valid


def db_asset_id(asset):
    if asset.get('role') == 'character' and asset.get('sourceKind') == 'shared_stylesheet':
        ident = (asset.get('stylesheet') or {}).get('id')
        if type(ident) is int and ident > 0:
            return str(ident)
    return None


def runtime_profile_key(asset):
    return db_asset_id(asset) or f"asset:{asset['id']}"


def _runtime_profile_path(assets):
    return assets.root.parent / PROFILE_PATH.name


def _read_runtime_profiles(path):
    if path.is_symlink():
        raise ValueError("캐릭터 프로필 저장 경로를 사용할 수 없습니다.")
    try:
        profiles = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(profiles, dict):
        raise ValueError("캐릭터 프로필 저장 형식이 올바르지 않습니다.")
    return profiles


def runtime_worn_style(assets, character, index_key):
    profiles = _read_runtime_profiles(_runtime_profile_path(assets))
    return profiles.get(runtime_profile_key(character), {}).get("wornStyles", {}).get(index_key)


def save_runtime_worn_style(assets, character, index_key, record):
    path = _runtime_profile_path(assets)
    temporary = path.with_suffix(".tmp")
    with assets.shared_lock():
        profiles = _read_runtime_profiles(path)
        profile = profiles.setdefault(runtime_profile_key(character), {})
        styles = profile.setdefault("wornStyles", {})
        if styles.get(index_key) == record:
            return
        styles[index_key] = record
        if temporary.is_symlink():
            raise ValueError("캐릭터 프로필 임시 저장 경로를 사용할 수 없습니다.")
        try:
            temporary.write_text(json.dumps(profiles, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def for_asset(asset, profiles):
    return profiles.get(db_asset_id(asset))


def pin_character_profiles(metadata, assets):
    if 'characterProfiles' in metadata:
        return deepcopy(metadata['characterProfiles'])
    ids = {key for asset in assets if (key := db_asset_id(asset)) is not None}
    if not ids:
        return {}
    return {key: row for key, row in load_character_profiles().items() if key in ids}


def reference_profile(assets, references, profiles):
    """A sheet member or ambiguous multi-asset identity has no DB-wide default."""
    if not references or any(ref.get('bbox') is not None for ref in references):
        return None
    keys = {db_asset_id(assets.get(ref['asset_id'], {})) for ref in references}
    return profiles.get(next(iter(keys))) if len(keys) == 1 else None


def profile_appearance(original, profile):
    from .character_direction import _appearance_description_projection

    result = dict(original) if isinstance(original, dict) else {'description': original}
    changes = dict(profile['appearance'])
    if profile.get('gender'):
        changes['gender'] = profile['gender']
    if profile.get('age') is not None:
        changes['age'] = f"{profile['age']}세"
    if 'description' not in changes and result.get('description'):
        retained, _ = _appearance_description_projection(result.pop('description'), changes.keys())
        if retained:
            result['description'] = retained
    result.update(changes)
    return result


def _user_voice_defaults(actor, cast, request):
    names = {actor['character_id'], actor.get('label'), *actor.get('aliases', []),
             *actor.get('source_object_ids', [])} - {None, ''}
    for other in cast:
        if other['character_id'] != actor['character_id']:
            names.difference_update([other.get('label'), *other.get('aliases', []),
                                     *other.get('source_object_ids', [])])
    # Only the explicit common voice block can replace persistent voice defaults.
    directions = []
    for section in VOICE_SECTION.finditer(request):
        for line in section[2].splitlines():
            match = VOICE_ROW.fullmatch(line)
            if match and match[1].strip() in names:
                directions.append((match[1].strip(), match[2].strip()))
    return directions[-1] if directions else ('', '')


def strip_applied_common_voice(text, cast):
    applied = {tuple(actor['authoredVoiceSource']) for actor in cast if actor.get('authoredVoiceSource')}
    if not applied:
        return text
    def strip_section(section):
        lines = []
        for line in section[2].splitlines(keepends=True):
            row = VOICE_ROW.fullmatch(line.rstrip('\r\n'))
            if not row or (row[1].strip(), row[2].strip()) not in applied:
                lines.append(line)
        return section[1] + ''.join(lines) if ''.join(lines).strip() else ''
    return VOICE_SECTION.sub(strip_section, text)


def apply_cast_profile(actor, profile, request, *, cast=(), authored_age=None):
    from ..audio.character_voice import declared_voice_age

    voice = dict(profile['voice'])
    speaker, direction = _user_voice_defaults(actor, cast, request)
    extra = []
    for clause in re.split(r'[;；]', direction):
        clause = clause.strip()
        field, separator, value = clause.partition(':')
        key = VOICE_FIELDS.get(field.strip().removeprefix('기본 '))
        if separator and key and value.strip():
            if key == 'language':
                language = LANGUAGES.get(value.strip(), value.strip())
                if language in LANGUAGES.values():
                    voice[key] = language
            else:
                voice[key] = value.strip()
        elif clause:
            extra.append(clause)
    description = ', '.join(voice[key] for key in VOICE_FIELDS.values() if key != 'language')
    if extra:
        # Unstructured user descriptions own the voice-description attribute.
        description = '; '.join(extra)
    age = declared_voice_age([{'source': 'user', 'value': authored_age or direction}])
    if not age and profile.get('age') is not None:
        age = declared_voice_age([{'source': 'character_profile', 'value': f"{profile['age']}세"}])
    if not age:
        age = actor.get('voice_age')
    return {**actor, 'appearance': profile_appearance(actor.get('appearance'), profile),
            'defaultPersona': profile['persona'], 'voice_language': voice['language'],
            'voice_description': description, 'voice_age': age, 'usesCharacterProfile': True,
            'hasProfileClothing': bool(profile['appearance'].get('clothing', '').strip()),
            **({'authoredVoiceSource': [speaker, direction]} if direction else {})}


def guide_profile_mapping(mapping, parts, assets):
    """Project profile defaults onto guide input without modifying asset analysis."""
    if not any(asset.get('characterProfile') for asset in assets):
        return mapping
    result = deepcopy(mapping)
    for entity in result['entities']:
        indices = entity.get('assetIndices', [])
        if len(indices) != 1 or not 1 <= indices[0] <= len(parts):
            continue
        part = parts[indices[0]-1]
        if part.get('bbox') is not None or not 1 <= part['sourceIndex'] <= len(assets):
            continue
        profile = assets[part['sourceIndex']-1].get('characterProfile')
        if profile:
            entity['appearance'] = profile_appearance(entity.get('appearance'), profile)
            entity['usesCharacterProfile'] = True
    return result
