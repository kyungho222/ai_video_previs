"""Adapt common API response envelopes into a scene object without model-name rules."""
from ai_video.json_integrity import load_model_json, ModelJSONIntegrityError, recover_json_units
import re


def recover_scene_object(response, *, integrity=None):
    """Separate transport completion from recoverability of preserved JSON."""
    text = response.get('output_text')
    if not isinstance(text, str):
        chunks = [part.get('text', '') for row in response.get('output') or []
                  for part in row.get('content') or [] if part.get('type') == 'output_text']
        text = ''.join(chunks)
    if not text and isinstance(response.get('structuredContent'), dict):
        import json
        text = json.dumps(response['structuredContent'], ensure_ascii=False)
    result = recover_json_units(text or '')
    if integrity is not None:
        integrity.update(result.get('integrity') or {})
        integrity.update(status='python_recovered' if result['complete'] and response.get('status') not in (None, 'completed')
                         else 'normal_response' if result['complete'] else 'ai_repair_required',
                         unfinished=result['unfinished'], unresolved=result['unresolved'])
    return result


def extract_scene_object(response, *, integrity=None):
    if not isinstance(response, dict):
        raise ValueError('모델 응답은 JSON 객체여야 합니다.')
    if response.get('status') not in (None, 'completed'):
        diagnostic = response.get('generation_diagnostics') or {}
        reason = diagnostic.get('abortReason') or (response.get('incomplete_details') or {}).get('reason')
        safe_reason = reason if isinstance(reason, str) and re.fullmatch(r'[a-zA-Z0-9_.-]{1,80}', reason) else 'unknown'
        if integrity is not None:
            integrity.update(status='incomplete', terminationReason=safe_reason)
        raise ValueError('모델 응답이 완료되지 않았습니다. 종료 원인: ' + safe_reason)
    if isinstance(response.get('structuredContent'), dict):
        if integrity is not None:
            integrity.update(status='already_parsed', duplicateCheck='unavailable_without_raw_text')
        return response['structuredContent']
    chunks = []
    for item in response.get('output', []):
        if isinstance(item, dict):
            chunks += [part.get('text', '') for part in item.get('content', [])
                       if isinstance(part, dict) and part.get('type') == 'output_text']
    if not chunks:
        choices = response.get('choices')
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            content = (choices[0].get('message') or {}).get('content')
            if isinstance(content, str):
                chunks = [content]
    if not chunks and isinstance(response.get('content'), list):
        chunks = [part.get('text', '') for part in response['content']
                  if isinstance(part, dict) and part.get('type') == 'text']
    if not chunks and isinstance(response.get('candidates'), list) and response['candidates']:
        content = response['candidates'][0].get('content') or {}
        chunks = [part.get('text', '') for part in content.get('parts', []) if isinstance(part, dict)]
    if not chunks and isinstance(response.get('output_text'), str):
        chunks = [response['output_text']]
    try:
        value = load_model_json(''.join(chunks), audit=integrity)
    except ModelJSONIntegrityError:
        raise
    except (ValueError, TypeError) as error:
        raise ValueError('모델 장면 응답에서 JSON 객체를 읽을 수 없습니다.') from error
    if not isinstance(value, dict):
        raise ValueError('모델 장면 응답은 JSON 객체여야 합니다.')
    return value
