"""Lossless inspection of model JSON before constructing ordinary dictionaries."""
import hashlib
import json
import re


def recover_json_units(text):
    """Inspect complete tokens in a truncated document without inventing its tail.

    A partial candidate is evidence for bounded repair, never an executable plan.
    Ordered key pairs still pass through the same duplicate-key validator.
    """
    report = {'rawText': text, 'candidate': None, 'complete': False,
              'unfinished': [], 'unresolved': [], 'changes': []}
    wrapped = re.fullmatch(r'\s*```(?:json)?\s*([\s\S]*?)\s*```\s*', text, re.I)
    source = wrapped[1] if wrapped else text
    if wrapped:
        report['changes'].append({'reason': 'explicit_json_fence_removed'})
    audit = {}
    try:
        report['candidate'] = load_model_json(source, audit=audit)
        report.update(complete=True, integrity=audit)
        return report
    except ModelJSONIntegrityError as error:
        report.update(integrity=error.audit, unresolved=error.audit['unresolved'])
        return report
    except (ValueError, RecursionError):
        pass
    decoder = json.JSONDecoder(object_pairs_hook=_Pairs)
    pos, absent = 0, object()

    def skip():
        nonlocal pos
        while pos < len(source) and source[pos] in ' \t\r\n':
            pos += 1

    def unfinished(path, reason):
        report['unfinished'].append({'path': path, 'reason': reason})

    def read(path):
        nonlocal pos
        skip()
        if pos == len(source):
            unfinished(path, 'missing_value')
            return absent, False
        opening = source[pos]
        if opening in '{[':
            pos += 1
            is_object = opening == '{'
            closing = '}' if is_object else ']'
            result = _Pairs() if is_object else []
            skip()
            if pos < len(source) and source[pos] == closing:
                pos += 1
                return result, True
            while True:
                skip()
                if is_object:
                    try:
                        key, end = decoder.raw_decode(source, pos)
                        if not isinstance(key, str):
                            raise ValueError('non-string key')
                        pos = end
                        skip()
                        if pos == len(source) or source[pos] != ':':
                            raise ValueError('missing colon')
                        pos += 1
                    except ValueError:
                        unfinished(path, 'unfinished_object_key')
                        return result, False
                    child_path = path + '.' + key
                else:
                    child_path = path + '[' + str(len(result)) + ']'
                child, complete = read(child_path)
                if child is not absent:
                    result.append((key, child) if is_object else child)
                if not complete:
                    return result, False
                skip()
                if pos < len(source) and source[pos] == closing:
                    pos += 1
                    return result, True
                if pos == len(source) or source[pos] != ',':
                    unfinished(path, 'unfinished_container')
                    return result, False
                pos += 1
        try:
            value, end = decoder.raw_decode(source, pos)
            # A cut number such as 1e / 12 may continue; never commit a prefix.
            if type(value) in (int, float) and (end == len(source) or source[end] not in ',]} \t\r\n'):
                raise ValueError('unfinished_number')
            if end < len(source) and source[end] not in ',]} \t\r\n':
                raise ValueError('invalid token boundary')
            pos = end
            return value, True
        except ValueError:
            unfinished(path, 'invalid_or_incomplete_value')
            return absent, False

    def render(value):
        if isinstance(value, _Pairs):
            return '{' + ','.join(json.dumps(k) + ':' + render(v) for k, v in value) + '}'
        if isinstance(value, list):
            return '[' + ','.join(render(v) for v in value) + ']'
        return json.dumps(value, ensure_ascii=False, allow_nan=False)

    try:
        candidate, complete = read('$')
        skip()
        if pos < len(source) and complete:
            report['unresolved'].append({'path': '$', 'reason': 'unexpected_trailing_content'})
            complete = False
        if candidate is not absent:
            report['candidate'] = load_model_json(render(candidate), audit=audit)
            report.update(complete=complete, integrity=audit)
    except ModelJSONIntegrityError as error:
        report.update(integrity=error.audit, unresolved=error.audit['unresolved'])
    except (ValueError, RecursionError):
        report['unresolved'].append({'path': '$', 'reason': 'unrecoverable_partial_json'})
    return report


class ModelJSONIntegrityError(ValueError):
    def __init__(self, message, audit):
        super().__init__(message)
        self.audit = audit


class _Pairs(list):
    pass


class _Expanded(list):
    pass


def sanitize_json_text(text, *, sanitize_scalar, redact_key):
    """Redact a wire snapshot without converting duplicate keys into a dict."""
    def render(value):
        if isinstance(value, _Pairs):
            return '{' + ','.join(json.dumps(key, ensure_ascii=False) + ':' +
                (json.dumps('[redacted]') if redact_key(key) else render(item)) for key, item in value) + '}'
        if isinstance(value, list):
            return '[' + ','.join(render(item) for item in value) + ']'
        return json.dumps(sanitize_scalar(value), ensure_ascii=False)
    try:
        return render(json.loads(text, object_pairs_hook=_Pairs))
    except ValueError:
        return sanitize_scalar(text)


def load_model_json(text, *, audit=None):
    report = audit if audit is not None else {}
    report.update(rawSha256=hashlib.sha256(text.encode('utf-8')).hexdigest(),
                  rawCharacters=len(text), duplicates=[], changes=[], unresolved=[])

    def fail(path, keys):
        report['status'] = 'unresolved'
        report['unresolved'].append({'path': path, 'keys': keys, 'reason': 'ambiguous_duplicate_keys'})
        raise ModelJSONIntegrityError('duplicate JSON keys cannot be safely recovered at ' + path, report)

    def convert(node, path, *, array_item=False):
        if isinstance(node, _Pairs):
            keys = [key for key, _ in node]
            duplicates = list(dict.fromkeys(key for i, key in enumerate(keys) if key in keys[:i]))
            if duplicates:
                report['duplicates'].append({'path': path, 'keys': duplicates, 'pairCount': len(node)})
                # Recover only complete, same-shaped identified records accidentally
                # concatenated inside ONE array item. Never split an ordinary object.
                groups = []
                if array_item and keys[0] == 'id':
                    for key, value in node:
                        if key == 'id':
                            groups.append([])
                        groups[-1].append((key, value))
                    shape = [key for key, _ in groups[0]]
                    ids = [group[0][1] for group in groups]
                    if (len(groups) > 1 and len(shape) >= 2 and len(shape) == len(set(shape))
                            and all([key for key, _ in group] == shape for group in groups)
                            and all(isinstance(ident, str) and ident.strip() for ident in ids)
                            and len(set(ids)) == len(ids)):
                        result = _Expanded(convert(_Pairs(group), path + f'/record/{i}') for i, group in enumerate(groups))
                        report['changes'].append({'path': path, 'reason': 'concatenated_identified_records_expanded', 'ids': ids})
                        return result
                # Even identical duplicate keys are recorded, never silently overwritten.
                def identical(key, value):
                    first = next(v for k, v in node if k == key)
                    return type(value) is type(first) and json.dumps(value) == json.dumps(first)
                if all(identical(key, value) for key, value in node):
                    report['changes'].append({'path': path, 'reason': 'identical_duplicate_values_collapsed', 'keys': duplicates})
                else:
                    fail(path, duplicates)
            return {key: convert(value, path + '.' + key) for key, value in node}
        if isinstance(node, list):
            result = []
            for i, value in enumerate(node):
                item = convert(value, f'{path}[{i}]', array_item=True)
                result.extend(item) if isinstance(item, _Expanded) else result.append(item)
            return result
        return node

    def non_finite(value):
        raise ValueError('Non-finite JSON number: ' + value)

    result = convert(json.loads(text, object_pairs_hook=_Pairs, parse_constant=non_finite), '$')
    report['status'] = 'recovered' if report['changes'] else 'valid'
    return result
