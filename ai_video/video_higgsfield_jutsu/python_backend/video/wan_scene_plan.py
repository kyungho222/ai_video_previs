"""Reversible, model-facing projection of the confirmed event scene plan."""
from collections import Counter
from itertools import groupby
import json
import math
import re

from ..previs.previs_reference import SCENE_PLAN_POLICY
from .camera_mp4 import REFERENCE_CLIP_FPS


_COMPACT_HEADER = SCENE_PLAN_POLICY + ' Time groups follow.'
_ROW = re.compile(r'^Scene plan (\d+), (\S+s) (.+)$')
_WINDOW = re.compile(r'^Scene (\d+), (\S+s):$')
_IDS = re.compile(r'\b(?:requested_[\w-]+|candidate_\d+)\b')
_ALIASES = re.compile(r'(?<!\w)@\d+\b')
_END_STATES = re.compile(r' endStates=(\[.*\])(?= outcome=|$)')
_CAMERA_DEFAULTS = 'Camera defaults for listed camera rows only: '
_CAMERA_KEYS = ('movement', 'transition', 'azimuth', 'end_azimuth', 'elevation', 'directionPolicy')


def _fields(text):
    values = {}
    decoder = json.JSONDecoder()
    while text:
        match = re.match(r'([A-Za-z_]\w*)=', text)
        if not match or match[1] in values:
            raise ValueError('Invalid camera fields')
        values[match[1]], end = decoder.raw_decode(text, match.end())
        text = text[end:].lstrip()
    return values


def _format_fields(fields):
    return ' '.join(f'{key}={json.dumps(value, ensure_ascii=False, separators=(",", ":"))}'
                    for key, value in fields.items())


def _canonical_rows(plan, source):
    rows = []
    for line in plan.splitlines()[1:]:
        match = _ROW.fullmatch(line)
        if not match:
            raise ValueError('Invalid scene plan row')
        card, window, body = match.groups()
        if states := _END_STATES.search(body):
            values = json.loads(states[1])
            for entry in values:
                quote = entry.get('sourceQuote')
                if quote and quote in source:
                    del entry['sourceQuote']
                for key in ('target', 'offset'):
                    if key in entry and entry[key] is None:
                        del entry[key]
            body = body[:states.start(1)] + json.dumps(values, ensure_ascii=False, separators=(',', ':')) + body[states.end(1):]
        rows.append((card, window, body))

    edges = {edge for _, window, _ in rows for edge in window[:-1].split('–')}
    protected = {edge for _, window, body in rows if not _IDS.match(body)
                 for edge in window[:-1].split('–')}
    display = {}
    for edge in edges - protected:
        value = float(edge)
        short = round(value, 2)
        frame, new_frame = value * REFERENCE_CLIP_FPS, short * REFERENCE_CLIP_FPS
        if (short != value and (math.floor(frame), math.ceil(frame)) == (math.floor(new_frame), math.ceil(new_frame))
                and not re.search(rf'(?<![\d.]){re.escape(edge)}(?![\d.])', source)):
            display[edge] = f'{short:g}'
    ordered = [float(display.get(edge, edge)) for edge in sorted(edges, key=float)]
    if any(a >= b for a, b in zip(ordered, ordered[1:])):
        display.clear()
    return [(card, '–'.join(display.get(edge, edge) for edge in window[:-1].split('–')) + 's',
             _fields(body[7:]) if body.startswith('camera ') else body) for card, window, body in rows]


def _camera_defaults(rows):
    cameras = [body for _, _, body in rows if isinstance(body, dict)]
    defaults = {}
    for key in _CAMERA_KEYS:
        if len(cameras) < 3 or not all(key in row for row in cameras):
            continue
        counts = Counter(_format_fields({key: row[key]}) for row in cameras)
        text, count = counts.most_common(1)[0]
        if count >= 3:
            defaults.update(_fields(text))
    return defaults


def _plan_block(prompt):
    return next((block for block in prompt.split('\n\n')
                 if block.startswith((SCENE_PLAN_POLICY + '\n', _COMPACT_HEADER + '\n'))), '')


def compact_wan_scene_plan(prompt):
    plan = _plan_block(prompt)
    if not plan or plan.startswith(_COMPACT_HEADER):
        return prompt
    source = prompt.replace(plan, '', 1)
    try:
        rows = _canonical_rows(plan, source)
    except (TypeError, ValueError):
        return prompt  # Older prose can span lines and has no reliable row boundaries.
    defaults = _camera_defaults(rows)
    groups = [_COMPACT_HEADER]
    aliases = {}
    if not _ALIASES.search(plan):
        for ident, count in Counter(_IDS.findall(plan)).items():
            if count >= 3 and len(ident) >= 10:
                aliases[ident] = f'@{len(aliases) + 1}'
    if aliases:
        groups.append('Plan IDs: ' + ', '.join(f'{alias}={key}' for key, alias in aliases.items()))
    if defaults:
        groups.append(_CAMERA_DEFAULTS + _format_fields(defaults))
    for (card, window), group in groupby(rows, key=lambda row: row[:2]):
        groups.append(f'Scene {card}, {window}:')
        for _, _, body in group:
            if isinstance(body, dict):
                body = 'camera ' + _format_fields({k: v for k, v in body.items()
                                                    if k not in defaults or defaults[k] != v})
            groups.append('  ' + _IDS.sub(lambda m: aliases.get(m[0], m[0]), body))
    compact = '\n'.join(groups)
    return prompt.replace(plan, compact, 1) if len(compact) < len(plan) else prompt


def _expand_plan(plan):
    lines = iter(plan.splitlines()[1:])
    line = next(lines, '')
    aliases = {}
    defaults = {}
    if line.startswith('Plan IDs: '):
        pairs = [item.split('=', 1) for item in line[len('Plan IDs: '):].split(', ')]
        aliases = dict(pairs)
        if len(aliases) != len(pairs) or len(set(aliases.values())) != len(pairs):
            raise ValueError('Invalid scene plan aliases')
        line = next(lines, '')
    if line.startswith(_CAMERA_DEFAULTS):
        defaults = _fields(line[len(_CAMERA_DEFAULTS):])
        line = next(lines, '')
    group = None
    rows = []
    while line:
        if match := _WINDOW.fullmatch(line):
            group = match.groups()
        elif group and line.startswith('  '):
            body = _ALIASES.sub(lambda m: aliases[m[0]], line[2:])
            if body.startswith('camera '):
                body = {**defaults, **_fields(body[7:])}
            rows.append((*group, body))
        else:
            raise ValueError('Invalid compact scene plan row')
        line = next(lines, '')
    return rows


def verify_wan_scene_plan(expected, prompt):
    prefixes = (SCENE_PLAN_POLICY + '\n', _COMPACT_HEADER + '\n')
    if sum(block.startswith(prefixes) for block in prompt.split('\n\n')) > 1:
        raise ValueError('WAN 제출문에 장면 계획이 중복됐습니다.')
    original, submitted = _plan_block(expected), _plan_block(prompt)
    source = expected.replace(original, '', 1) if original else expected
    remainder = prompt.replace(submitted, '', 1) if submitted else prompt
    if [line for line in source.splitlines() if _ROW.fullmatch(line)] != [
            line for line in remainder.splitlines() if _ROW.fullmatch(line)]:
        raise ValueError('WAN 제출문에 장면 계획 외부 연출 행이 추가되거나 변경됐습니다.')
    if original == submitted:
        return
    if not original or not submitted.startswith(_COMPACT_HEADER):
        raise ValueError('WAN 제출문의 장면 계획이 누락되거나 변경됐습니다.')
    try:
        matches = _canonical_rows(original, source) == _expand_plan(submitted)
    except (KeyError, TypeError, ValueError):
        matches = False
    if not matches:
        raise ValueError('WAN 제출문의 장면 계획이 확정 실행 구조와 다릅니다.')
