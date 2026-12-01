"""Lossless transport for Python operations with a 256 KiB UTF-8 code limit.

The original program remains available locally and executes in the same global
namespace remotely. No scene data, validation or helper is truncated.
"""
import ast
import base64
import hashlib
import json
import zlib

PYTHON_CODE_LIMIT=256*1024
PYTHON_DECODE_LIMIT=16*1024*1024
PACKED_HEADER='# JUTSU_PYTHON_ZLIB_V1\n'


def pack_python_code(code):
    if not isinstance(code,str):raise ValueError('Python code required')
    raw=code.encode('utf-8')
    if len(raw)<=PYTHON_CODE_LIMIT:return code
    if len(raw)>PYTHON_DECODE_LIMIT:raise ValueError('Python source exceeds the 16 MiB decoded transport limit')
    envelope={'decodedBytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),
              'payload':base64.b64encode(zlib.compress(raw,9)).decode('ascii')}
    loader=(PACKED_HEADER+'_jutsu_python_envelope='+repr(envelope)+'\n'
        'import base64 as _jutsu_wire_base64, zlib as _jutsu_wire_zlib, hashlib as _jutsu_wire_hashlib\n'
        '_jutsu_wire_raw=_jutsu_wire_zlib.decompress(_jutsu_wire_base64.b64decode(_jutsu_python_envelope["payload"]))\n'
        'if len(_jutsu_wire_raw)!=_jutsu_python_envelope["decodedBytes"] or _jutsu_wire_hashlib.sha256(_jutsu_wire_raw).hexdigest()!=_jutsu_python_envelope["sha256"]:\n'
        ' raise ValueError("Python transport integrity check failed")\n'
        'exec(compile(_jutsu_wire_raw.decode("utf-8"),"<jutsu-python>","exec"),globals(),locals())\n')
    if len(loader.encode('utf-8'))>PYTHON_CODE_LIMIT:
        raise ValueError('Python source exceeds 256 KiB after lossless compression; no code was truncated')
    return loader


def unpack_python_code(code):
    if not isinstance(code,str):raise ValueError('Python code required')
    if not code.startswith(PACKED_HEADER):return code
    tree=ast.parse(code)
    first=tree.body[0] if tree.body else None
    if not isinstance(first,ast.Assign) or len(first.targets)!=1 or not isinstance(first.targets[0],ast.Name) or first.targets[0].id!='_jutsu_python_envelope':
        raise ValueError('Invalid Python transport envelope')
    envelope=ast.literal_eval(first.value)
    if not isinstance(envelope,dict):raise ValueError('Invalid Python transport envelope')
    size=envelope.get('decodedBytes');payload=envelope.get('payload')
    if type(size) is not int or not 0<=size<=PYTHON_DECODE_LIMIT or not isinstance(payload,str) or len(payload)>PYTHON_CODE_LIMIT:
        raise ValueError('Invalid Python transport size')
    inflater=zlib.decompressobj()
    raw=inflater.decompress(base64.b64decode(payload,validate=True),size+1)
    if len(raw)!=size or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail or hashlib.sha256(raw).hexdigest()!=envelope.get('sha256'):
        raise ValueError('Invalid Python transport integrity')
    return raw.decode('utf-8')


def python_code_metrics(code):
    original=unpack_python_code(code).encode('utf-8')
    return {'encoding':'zlib-base64-v1' if code.startswith(PACKED_HEADER) else 'plain',
            'submittedBytes':len(code.encode('utf-8')),'decodedBytes':len(original),
            'limitBytes':PYTHON_CODE_LIMIT,'sha256':hashlib.sha256(original).hexdigest()}
