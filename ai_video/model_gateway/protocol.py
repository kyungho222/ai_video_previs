"""Translate Responses message/tool/schema data to Chat Completions and back."""
from collections import Counter
from copy import deepcopy
import json
import re


_PREVIS_OPTIONAL_FIELDS = {
    "$.subjects[]": {"signalSwitchAt", "doorOpenAt", "doorOpenDuration", "doorCloseAt",
                     "doorCloseDuration", "doorInitialOpen"},
    "$.beats[]": {"appearanceDefaults"},
    "$.beats[].actions[]": {"bodyPart", "tracking", "headAngle", "handPosition", "hand", "motion",
                            "ownership", "releaseTarget", "interactionTarget", "faceCamera", "fixturePose"},
}


def _previs_optional_fields(path):
    legacy_path = re.sub(r'^\$\.beatsByCard\.card_\d+\[\]', '$.beats[]', path)
    if legacy_path == '$.eventStates[].actions[]':
        legacy_path = '$.beats[].actions[]'
    return _PREVIS_OPTIONAL_FIELDS.get(legacy_path, ())


def _gemma_previs_schema(schema, *, share_card_schema=False):
    result = deepcopy(schema)

    def visit(node, path):
        if 'required' in node:
            optional = _previs_optional_fields(path)
            node['required'] = [key for key in node['required'] if key not in optional]
        for key, child in node.get('properties', {}).items():
            visit(child, path + '.' + key)
        if isinstance(node.get('items'), dict):
            visit(node['items'], path + '[]')

    visit(result, '$')
    if share_card_schema:
        cards = result['properties'].get('beatsByCard', {}).get('properties', {})
        if len(cards) > 1:
            beat_list = next(iter(cards.values()))
            shared = [key for key, card in cards.items() if card == beat_list]
            definitions = result.setdefault('$defs', {})
            if len(shared) > 1 and 'previsCardBeats' not in definitions:
                definitions['previsCardBeats'] = beat_list
                for key in shared:
                    cards[key] = {'$ref': '#/$defs/previsCardBeats'}
    return result


def json_value_contract(schema, *, compact_previs=False):
    """Describe result fields without presenting a JSON schema to be copied."""
    lines = []
    enum_lines = {}

    def visit(node, path, required):
        kind = node.get('type', 'any')
        kinds = kind if isinstance(kind, list) else [kind]
        details = [' or '.join(kinds), 'required' if required else 'optional']
        if 'enum' in node:
            values = json.dumps(node['enum'], ensure_ascii=False, separators=(',', ':')) if compact_previs else json.dumps(node['enum'], ensure_ascii=False)
            if compact_previs and len(values) >= 80:
                enum_lines[len(lines)] = values
            details.append('allowed values=' + values)
        for key, label in (('minimum', 'minimum'), ('maximum', 'maximum'),
                           ('minItems', 'minimum entries'), ('maxItems', 'maximum entries'),
                           ('minLength', 'minimum length'), ('maxLength', 'maximum length')):
            if key in node:
                details.append(label + '=' + str(node[key]))
        if node.get('additionalProperties') is False:
            details.append('no extra fields')
        lines.append(path + ': ' + '; '.join(details))
        if 'object' in kinds:
            optional = _previs_optional_fields(path) if compact_previs else ()
            shared_card_schema = None
            for key, child in node.get('properties', {}).items():
                child_path = path + '.' + key
                is_required = key in node.get('required', []) and key not in optional
                if compact_previs and path == '$.beatsByCard':
                    if shared_card_schema and shared_card_schema[1:] == (child, is_required):
                        lines.append(f'{child_path}: same beat list requirements as {shared_card_schema[0]}')
                        continue
                    shared_card_schema = (child_path, child, is_required)
                visit(child, child_path, is_required)
        if 'array' in kinds and isinstance(node.get('items'), dict):
            visit(node['items'], path + '[]', True)
    visit(schema, '$', True)
    counts = Counter(enum_lines.values())
    shared = {values: f'list_{index}' for index, values in enumerate(
        (values for values, count in counts.items() if count > 1), start=1)}
    for index, values in enum_lines.items():
        if values in shared:
            lines[index] = lines[index].replace('allowed values=' + values, 'allowed values from ' + shared[values], 1)
    if shared:
        lines = ['Allowed-value lists (use a member value, never the list name):',
                 *(f'{name} = {values}' for values, name in shared.items()), *lines]
    return '\n'.join(lines)


def content_parts(value):
    if isinstance(value, str):
        return value
    parts = []
    for item in value or []:
        kind = item.get('type')
        if kind in ('input_text','output_text','text'):
            parts.append({'type':'text','text':item.get('text','')})
        elif kind == 'input_image':
            image = {'url':item['image_url']}
            if item.get('detail'):
                image['detail'] = item['detail']
            parts.append({'type':'image_url','image_url':image})
        elif kind == 'refusal':
            parts.append({'type':'text','text':item.get('refusal','')})
        else:
            raise ValueError('선택한 AI의 호환 API에서 지원하지 않는 입력 형식입니다: ' + str(kind))
    return parts


def chat_payload(body, route):
    if body.get('previous_response_id'):
        raise ValueError('다른 AI 공급사에는 전체 대화 내용을 전달해야 합니다.')
    messages = []
    if body.get('instructions'):
        messages.append({'role':'system','content':body['instructions']})
    inputs = body.get('input', [])
    if isinstance(inputs, str):
        inputs = [{'role':'user','content':inputs}]
    for item in inputs:
        kind = item.get('type')
        if kind == 'reasoning':
            continue
        if kind == 'function_call':
            call = {'id':item['call_id'],'type':'function',
                    'function':{'name':item['name'],'arguments':item['arguments']}}
            if messages and messages[-1].get('role') == 'assistant' and messages[-1].get('tool_calls'):
                messages[-1]['tool_calls'].append(call)
            else:
                messages.append({'role':'assistant','content':None,'tool_calls':[call]})
        elif kind == 'function_call_output':
            output = item.get('output','')
            messages.append({'role':'tool','tool_call_id':item['call_id'],
                             'content':output if isinstance(output,str) else json.dumps(output,ensure_ascii=False)})
        elif item.get('role'):
            role = 'system' if item['role'] == 'developer' else item['role']
            messages.append({'role':role,'content':content_parts(item.get('content',''))})
        else:
            raise ValueError('호환 AI 요청에 알 수 없는 대화 항목이 있습니다.')
    payload = {'model':route.model,'messages':messages,'stream':False}
    limit = body.get('max_output_tokens') or route.options.get('max_tokens') or 8192
    token_key = 'max_completion_tokens' if route.options.get('use_completion_tokens') else 'max_tokens'
    payload[token_key] = limit
    tools = body.get('tools')
    if tools:
        payload['tools'] = []
        for tool in tools:
            if tool.get('type') != 'function':
                raise ValueError('선택한 AI 모델은 함수 도구만 지원합니다.')
            payload['tools'].append({'type':'function','function':{
                key:tool[key] for key in ('name','description','parameters','strict') if key in tool}})
    if 'tool_choice' in body:
        choice = body['tool_choice']
        payload['tool_choice'] = ({'type':'function','function':{'name':choice['name']}}
                                  if isinstance(choice,dict) and choice.get('type') == 'function' else choice)
    fmt = body.get('text',{}).get('format',{})
    if fmt.get('type') == 'json_schema':
        schema = {key:fmt[key] for key in ('name','schema','strict') if key in fmt}
        previs = fmt.get('name') == 'previs_scene_design'
        groups = fmt['schema'].get('properties', {}).get('beatsByCard', {}).get('properties', {})
        grouped_gemma = route.provider == 'gemma' and previs and bool(groups)
        event_rows = fmt['schema'].get('properties', {}).get('eventStates', {}).get('items', {}).get('properties', {})
        compact_event_plan = grouped_gemma and 'actions' in event_rows and 'flow' not in fmt['schema'].get('required', ())
        if compact_event_plan and route.options.get('schema_mode') == 'json_object':
            payload['response_format'] = {'type':'json_schema','json_schema':{
                **schema,'schema':_gemma_previs_schema(fmt['schema'], share_card_schema=True),
            }}
        elif route.options.get('schema_mode') == 'json_object' or route.provider in ('deepseek','moonshot','kimi'):
            contract = ('\nReturn a JSON INSTANCE containing actual result values for the task above. '
                        'Do not return the schema, field definitions, examples, or explanations. '
                        'Perform the requested analysis and fill each field with its actual result. '
                        'Boolean fields must contain true or false, not descriptions of boolean types. '
                        'For a required array with no findings, return an empty array. '
                        'Result field requirements (paths describe structure, not literal output keys):\n'
                        + json_value_contract(fmt['schema'], compact_previs=previs))
            if previs:
                contract += ('\nOmit optional fields that do not apply. If a scene needs door/signal timing, '
                             'an action modifier, or a fixture transform, provide the applicable fields. '
                             'Put shared starting appearance in the top-level appearanceDefaults.')
            if route.options.get('schema_mode') == 'json_object' and messages and messages[0]['role'] == 'system':
                # Some local chat templates discard or confuse consecutive system messages.
                prefix = ''
                if grouped_gemma:
                    prefix = (
                        'Return a single JSON scene. Required top-level keys: '
                        + ', '.join(fmt['schema'].get('required', []))
                        + '. Use three JSON numbers between 0 and 1 for background RGB, such as '
                        '"background": [0.12, 0.14, 0.18] when the source does not specify a color. '
                        'Fill every required beatsByCard group: '
                        + ', '.join(groups)
                        + '. Use the text of each source card for its sourceCards.outputGroup. '
                        'Give each group at least one beat. Add extra beats only within the group they belong to. '
                        'Put continuity, camera and appearanceChanges on the beat object only. '
                        + ('Put every actor action in eventStates[].actions with card-local beatIndex. '
                           if 'actions' in fmt['schema']['properties'].get('eventStates', {}).get('items', {}).get('properties', {})
                           else 'Keep actor actions inside its actions array. ')
                        + 'Use each schema key literally, with its value in a separate JSON position. '
                        'Within one beat, describe each principal action once using the most specific supported action. '
                        'Reach and generic gesture both occupy the arm channel for that actor. Use a generic gesture '
                        'only when it adds a separately requested action in a separate beat. '
                        'Use reach, hold or ownership only for the object explicitly handled in the source card. '
                        'An object the actor looks at or stands near belongs to gaze, camera focus or a spatial '
                        'relation as appropriate. For movement of the actor’s own body or clothing, use one '
                        'appropriate self-directed action with a null target. '
                        'For an unspecified solo conversational framing, keep a stable medium shot that covers '
                        'the posture changes, and preserve any explicitly requested camera movement or framing. '
                        'A beat runs all of its actions together. For explicit before/after instructions, split the '
                        'actions into separate beats in that order even when their channels differ.\n\n'
                    )
                messages[0] = {**messages[0], 'content': prefix + messages[0]['content'] + contract}
            else:
                messages.insert(0, {'role': 'system', 'content': contract})
            if grouped_gemma:
                payload['response_format'] = {'type': 'json_schema', 'json_schema': {
                    **schema, 'schema': _gemma_previs_schema(fmt['schema']),
                }}
            else:
                payload['response_format'] = {'type':'json_object'}
        else:
            payload['response_format'] = {'type':'json_schema','json_schema':schema}
    for key, value in (route.options.get('extra_body') or {}).items():
        if key in ('model','messages','tools','response_format','stream'):
            raise ValueError('모델 매핑의 extra_body가 공통 요청 필드를 덮어쓸 수 없습니다.')
        payload[key] = value
    return payload


def chat_usage(value):
    raw = value.get('usage') if isinstance(value, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {'input_tokens': raw.get('prompt_tokens'), 'output_tokens': raw.get('completion_tokens'),
            'total_tokens': raw.get('total_tokens'), 'input_tokens_details': raw.get('prompt_tokens_details', {}),
            'output_tokens_details': raw.get('completion_tokens_details', {}), 'provider_usage': raw}


def response_payload(value):
    choice = value['choices'][0]
    message = choice['message']
    text = message.get('content') or ''
    if not isinstance(text,str):
        raise ValueError('Invalid model text')
    output = []
    if text:
        output.append({'type':'message','role':'assistant','content':[{'type':'output_text','text':text}]})
    if message.get('refusal'):
        output.append({'type':'message','role':'assistant','content':[{'type':'refusal','refusal':message['refusal']}]})
    for item in message.get('tool_calls') or []:
        output.append({'type':'function_call','call_id':item['id'],
                       'name':item['function']['name'],'arguments':item['function']['arguments']})
    usage = chat_usage(value)
    completed = choice.get('finish_reason') in ('stop','tool_calls') and bool(output)
    result = {'id':value.get('id'),'status':'completed' if completed else 'incomplete',
              'output_text':text,'output':output,'usage':usage}
    if not completed:
        result['incomplete_details'] = {'reason':choice.get('finish_reason') or 'unknown'}
    return result
