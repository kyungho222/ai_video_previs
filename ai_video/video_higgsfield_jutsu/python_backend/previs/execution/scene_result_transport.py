"""Lossless scene diagnostics transport; also embedded in remote Blender code.

The remote operation serializer has a 256 KiB result limit. Reserve 64 KiB
for its surrounding envelope; never drop geometry or validation evidence.
"""

SCENE_RESULT_WIRE_BUDGET = 192 * 1024
SCENE_RESULT_DECODE_LIMIT = 32 * 1024 * 1024
SCENE_RESULT_ENCODING = 'scene-json-zlib-base64-v1'


def pack_scene_result(result):
    import base64
    import hashlib
    import json
    import zlib

    # ASCII measures conservatively even when the operation serializer escapes
    # Korean strings. The compressed contents themselves retain UTF-8 strings.
    if len(json.dumps(result, ensure_ascii=True).encode('utf-8')) <= SCENE_RESULT_WIRE_BUDGET:
        return result
    raw = json.dumps(result, ensure_ascii=False, allow_nan=False,
                     separators=(',', ':')).encode('utf-8')
    if len(raw) > SCENE_RESULT_DECODE_LIMIT:
        raise ValueError('Scene diagnostics exceed the 32 MiB decoded transport limit')
    envelope = {'sceneResultEncoding': SCENE_RESULT_ENCODING, 'decodedBytes': len(raw),
                'sha256': hashlib.sha256(raw).hexdigest(),
                'payload': base64.b64encode(zlib.compress(raw, 9)).decode('ascii')}
    if len(json.dumps(envelope).encode('utf-8')) > SCENE_RESULT_WIRE_BUDGET:
        raise ValueError('Compressed scene diagnostics exceed the 192 KiB transport budget; '
                         'diagnostic data was not truncated')
    return envelope


def unpack_scene_result(result):
    import base64
    import hashlib
    import json
    import zlib

    if not isinstance(result, dict) or 'sceneResultEncoding' not in result:
        return result
    if result['sceneResultEncoding'] != SCENE_RESULT_ENCODING:
        raise ValueError('Unsupported scene result encoding')
    size = result.get('decodedBytes')
    if type(size) is not int or not 0 <= size <= SCENE_RESULT_DECODE_LIMIT:
        raise ValueError('Invalid scene result decoded size')
    payload = result.get('payload')
    if not isinstance(payload, str) or len(payload) > SCENE_RESULT_WIRE_BUDGET:
        raise ValueError('Invalid scene result payload size')
    inflater = zlib.decompressobj()
    raw = inflater.decompress(base64.b64decode(payload, validate=True), size + 1)
    if len(raw) != size or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
        raise ValueError('Invalid scene result compressed size')
    if hashlib.sha256(raw).hexdigest() != result.get('sha256'):
        raise ValueError('Scene result checksum mismatch')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('Scene result must be an object')
    return value
