"""Compile the service's JSON Schema subset to bounded-whitespace EBNF.

Generation constraints do not replace Python schema or reference validation.
Unknown constraints fail closed before transport; none are silently discarded.
"""
from copy import deepcopy
from functools import lru_cache
import hashlib
import json


class SchemaGrammarError(ValueError):
    pass


_ANNOTATIONS = {'title', 'description', 'default', 'examples', '$schema', '$id', '$defs', 'definitions'}
_KEYWORDS = _ANNOTATIONS | {'type', 'properties', 'required', 'additionalProperties', 'items',
    'minItems', 'maxItems', 'minimum', 'maximum', 'minLength', 'maxLength', 'enum', 'const', '$ref', 'anyOf'}


def compile_schema_grammar(schema):
    """Return a fresh audit and cached grammar; never mutate the caller's schema."""
    try:
        source = json.dumps(schema, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    except (TypeError, ValueError) as error:
        raise SchemaGrammarError('Schema is not finite JSON') from error
    return deepcopy(_compile(source))


@lru_cache(maxsize=32)
def _compile(source):
    schema = json.loads(source)
    rules = {'ws': '" "?',
        'json_string': r'''"\"" json_char* "\""''',
        'json_char': r'''[^"\\\x00-\x1f] | "\\" (["\\/bfnrt] | "u" [0-9a-fA-F]{4})''',
        'json_integer': r'''"-"? ("0" | [1-9] [0-9]*)''',
        'json_number': r'''json_integer ("." [0-9]+)? ([eE] [+-]? [0-9]+)?'''}
    memo, active, post = {}, set(), []

    def fail(path, reason):
        raise SchemaGrammarError(path + ': ' + reason)

    def resolve(ref, path):
        if not isinstance(ref, str) or not ref.startswith('#/'):
            fail(path, 'only local schema references are supported')
        node = schema
        try:
            for key in ref[2:].split('/'):
                node = node[key.replace('~1', '/').replace('~0', '~')]
        except (KeyError, TypeError):
            fail(path, 'unknown schema reference')
        return node

    def literal(value):
        return json.dumps(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')),
                          ensure_ascii=False)

    def node(spec, path):
        if not isinstance(spec, dict):
            fail(path, 'a typed schema object is required')
        unknown = set(spec) - _KEYWORDS
        if unknown:
            fail(path, 'unsupported schema keywords: ' + ','.join(sorted(unknown)))
        if '$ref' in spec:
            if set(spec) - _ANNOTATIONS - {'$ref'}:
                fail(path, 'reference siblings require intersection support')
            ref = spec['$ref']
            if ref in active:
                fail(path, 'recursive schemas are not supported')
            active.add(ref)
            result = node(resolve(ref, path), path)
            active.remove(ref)
            return result
        for key in ('minimum', 'maximum', 'minLength', 'maxLength'):
            if key in spec:
                post.append({'path': path, 'keyword': key, 'value': spec[key],
                             'enforcement': 'python_schema_validation'})
        key = json.dumps(spec, ensure_ascii=False, separators=(',', ':'))
        if key in memo:
            return memo[key]
        name = 'n' + str(len(memo))
        memo[key] = name
        rules[name] = ''
        if 'const' in spec:
            expression = literal(spec['const'])
        elif 'enum' in spec:
            if not isinstance(spec['enum'], list) or not spec['enum']:
                fail(path, 'enum must contain values')
            expression = ' | '.join(literal(v) for v in spec['enum'])
        elif 'anyOf' in spec:
            if set(spec) - _ANNOTATIONS - {'anyOf'} or not spec['anyOf']:
                fail(path, 'anyOf siblings require intersection support')
            expression = ' | '.join(node(s, path + '/anyOf/' + str(i)) for i, s in enumerate(spec['anyOf']))
        elif isinstance(spec.get('type'), list):
            if not spec['type']:
                fail(path, 'empty type union')
            expression = ' | '.join(node({**spec, 'type': kind}, path) for kind in spec['type'])
        else:
            kind = spec.get('type')
            if kind == 'object':
                props = spec.get('properties', {})
                required = spec.get('required', [])
                if not isinstance(props, dict) or not isinstance(required, list) or any(k not in props for k in required):
                    fail(path, 'invalid object fields or required references')
                if spec.get('additionalProperties') is not False:
                    fail(path, 'open object keys require an explicit grammar implementation')
                children = [(k, node(s, path + '/properties/' + k)) for k, s in props.items()]
                # Two states track whether a preceding property emitted a comma.
                # Optional fields never permit duplicate or unknown keys.
                for i in range(len(children), -1, -1):
                    for prior in (0, 1):
                        tail = f'{name}_p{i}_{prior}'
                        if i == len(children):
                            rules[tail] = '""'
                            continue
                        prop, child = children[i]
                        emit = ('"," ws ' if prior else '') + literal(prop) + ' ws ":" ws ' + child + f' {name}_p{i+1}_1'
                        rules[tail] = emit if prop in required else emit + f' | {name}_p{i+1}_{prior}'
                expression = '"{" ws ' + name + '_p0_0 "}"'
            elif kind == 'array':
                item = node(spec.get('items'), path + '/items')
                minimum, maximum = spec.get('minItems', 0), spec.get('maxItems')
                if (type(minimum) is not int or minimum < 0 or
                        maximum is not None and (type(maximum) is not int or maximum < minimum)):
                    fail(path, 'invalid array bounds')
                if minimum > 10000 or maximum is not None and maximum > 10000:
                    fail(path, 'array grammar bound exceeds compiler resource limit')
                if maximum == 0:
                    entries = '""'
                else:
                    lower = max(1, minimum) - 1
                    upper = maximum - 1 if maximum is not None else None
                    repeat = ('*' if lower == 0 else '+' if lower == 1 else '{' + str(lower) + ',}') if upper is None else '{' + str(lower) + ',' + str(upper) + '}'
                    entries = item + ' (ws "," ws ' + item + ')' + repeat
                    if minimum == 0:
                        entries = '(' + entries + ')?'
                expression = '"[" ws ' + entries + ' ws "]"'
            elif kind in ('string', 'integer', 'number'):
                expression = 'json_' + kind
            elif kind == 'boolean':
                expression = '"true" | "false"'
            elif kind == 'null':
                expression = '"null"'
            else:
                fail(path, 'unsupported or absent schema type')
        rules[name] = expression
        return name

    root = node(schema, '$')
    grammar = '\n'.join(['root ::= ' + root] + [k + ' ::= ' + v for k, v in rules.items()])
    if len(grammar.encode('utf-8')) > 256 * 1024:
        fail('$', 'compiled grammar exceeds transport budget')
    return {'grammar': grammar, 'schemaSha256': hashlib.sha256(source.encode('utf-8')).hexdigest(),
            'postValidation': post, 'format': 'bounded_json_ebnf_v1'}


def compact_value_contract(schema):
    """Short field/type notation, not a schema document or fabricated example."""
    def visit(spec):
        if '$ref' in spec:
            node = schema
            for key in spec['$ref'][2:].split('/'):
                node = node[key.replace('~1', '/').replace('~0', '~')]
            return visit(node)
        if 'enum' in spec:
            return '|'.join(json.dumps(v, ensure_ascii=False) for v in spec['enum'])
        if 'const' in spec:
            return json.dumps(spec['const'], ensure_ascii=False)
        if 'anyOf' in spec:
            return '(' + '|'.join(visit(s) for s in spec['anyOf']) + ')'
        kind = spec.get('type')
        if isinstance(kind, list):
            return '(' + '|'.join(visit({**spec, 'type': k}) for k in kind) + ')'
        if kind == 'object':
            return '{' + ','.join(k + ('?' if k not in spec.get('required', []) else '') + ':' + visit(s)
                                  for k, s in spec.get('properties', {}).items()) + '}'
        if kind == 'array':
            return '[' + visit(spec['items']) + ']'
        return str(kind)
    return visit(schema)
