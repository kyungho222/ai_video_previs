"""Bounded structured generation transport; never retries or invents JSON tails."""
import asyncio
import time
import httpx
from ai_video.json_integrity import load_model_json, ModelJSONIntegrityError


class GenerationGuard:
    """Count structural whitespace, preserving whitespace inside JSON strings."""
    def __init__(self, *, clock=time.monotonic):
        self.in_string = False
        self.escaped = False
        self.whitespace = 0
        self.maximum_whitespace = 0
        self.tail = ''
        self.characters = 0
        self.warnings = []
        self.whitespace_runs = 0
        self.removed_whitespace = 0
        self.normalized = []
        self.clock = clock
        self.last_meaningful_at = clock()
        self.seen_content = False

    def feed(self, chunk):
        self.characters += len(chunk)
        if chunk and not self.seen_content:
            self.last_meaningful_at = self.clock()
        self.seen_content = self.seen_content or bool(chunk)
        abort = None
        meaningful = False
        for char in chunk:
            if self.in_string:
                self.normalized.append(char)
                meaningful = meaningful or char not in ' \t\r\n'
                if self.escaped:
                    self.escaped = False
                elif char == '\\':
                    self.escaped = True
                elif char == '"':
                    self.in_string = False
            elif char == '"':
                self.normalized.append(char)
                meaningful = True
                self.in_string = True
                self.whitespace = 0
            elif char in ' \t\r\n':
                self.whitespace += 1
                self.maximum_whitespace = max(self.maximum_whitespace, self.whitespace)
                self.removed_whitespace += 1
                if self.whitespace == 128:
                    self.whitespace_runs += 1
                    if len(self.warnings) < 8:
                        self.warnings.append({'kind': 'structural_whitespace', 'threshold': 128,
                                              'handling': 'continue_and_compress'})
                if self.whitespace >= 1024:
                    abort = 'runaway_whitespace'
            else:
                self.normalized.append(char)
                meaningful = True
                self.whitespace = 0
        if meaningful:
            self.last_meaningful_at = self.clock()
        if abort:
            return abort
        self.tail = (self.tail + chunk)[-1024:]
        # Sustained low-entropy runs, not repeated object fields or short lists.
        if len(self.tail) >= 512:
            for width in range(1, 65):
                pattern = self.tail[-width:]
                count = max(8, (512 + width - 1) // width)
                if pattern.strip() and self.tail.endswith(pattern * count):
                    return 'runaway_repetition'
        return None


async def stream_chat_response(http, url, *, meaningful_timeout=45, first_content_timeout=180, **kwargs):
    """Assemble SSE into the ordinary chat envelope, retaining partial failures."""
    guard = GenerationGuard()
    texts = []
    tools = {}
    usage = None
    finish = None
    abort = None
    identifier = None
    model = None
    refusal = ''
    done = False
    async with http.stream('POST', url, **kwargs) as response:
        if not response.is_success or 'application/json' in response.headers.get('content-type', ''):
            await response.aread()
            return response
        # Standard SSE permits a data event to span multiple lines.
        pending = []
        lines = response.aiter_lines().__aiter__()
        started = time.monotonic()
        while True:
            # Initial grammar compilation retains the normal 180s first-byte
            # allowance; once content starts, stalled semantic progress gets 45s.
            remaining = (meaningful_timeout - (guard.clock() - guard.last_meaningful_at) if guard.seen_content
                         else first_content_timeout - (time.monotonic() - started))
            try:
                async with asyncio.timeout(max(.001, remaining)):
                    line = await anext(lines)
            except StopAsyncIteration:
                break
            except TimeoutError:
                abort = 'no_meaningful_output'
                break
            if remaining <= 0:
                abort = 'no_meaningful_output'
                break
            if line.startswith('data:'):
                pending.append(line[5:].lstrip(' '))
                continue
            if line or not pending:
                continue
            data = '\n'.join(pending)
            pending = []
            if data == '[DONE]':
                done = True
                break
            try:
                event = load_model_json(data)
            except ValueError:
                abort = 'invalid_stream_event'
                break
            if event.get('error'):
                abort = 'provider_stream_error'
                break
            identifier = event.get('id') or identifier
            model = event.get('model') or model
            usage = event.get('usage') or usage
            for choice in event.get('choices') or []:
                if choice.get('index', 0) != 0:
                    continue
                delta = choice.get('delta') or {}
                chunk = delta.get('content') or ''
                if chunk:
                    texts.append(chunk)
                    abort = guard.feed(chunk)
                refusal += delta.get('refusal') or ''
                for call in delta.get('tool_calls') or []:
                    target = tools.setdefault(call['index'], {'id': '', 'type': 'function',
                                                             'function': {'name': '', 'arguments': ''}})
                    target['id'] += call.get('id') or ''
                    for key in ('name', 'arguments'):
                        target['function'][key] += (call.get('function') or {}).get(key) or ''
                finish = choice.get('finish_reason') or finish
            if abort:
                break
        if not abort and not (done and finish):
            abort = 'incomplete_stream'
        diagnostic = {'finishReason': finish, 'abortReason': abort,
                      'characters': sum(map(len, texts)), 'maxStructuralWhitespace': guard.maximum_whitespace,
                      'usageComplete': usage is not None, 'transport': 'guarded_sse'}
        diagnostic.update(whitespaceWarningCount=guard.whitespace_runs, warnings=guard.warnings,
            structuralWhitespaceRemoved=guard.removed_whitespace,
            meaningfulStallSeconds=meaningful_timeout, streamClosed=True,
            serverCancellation={'requested': bool(abort), 'mechanism': 'http_disconnect', 'confirmed': False})
        integrity = {}
        try:
            load_model_json(''.join(texts), audit=integrity)
            diagnostic['outputFormat'] = 'recovered_duplicate_keys' if integrity.get('duplicates') else 'json'
        except ModelJSONIntegrityError:
            diagnostic['outputFormat'] = 'ambiguous_duplicate_keys'
        except ValueError:
            diagnostic['outputFormat'] = 'incomplete_json' if abort or finish == 'length' else 'invalid_json'
        diagnostic['jsonIntegrity'] = integrity
        message = {'content': ''.join(texts), 'role': 'assistant'}
        if tools:
            message['tool_calls'] = [tools[k] for k in sorted(tools)]
        if refusal:
            message['refusal'] = refusal
        value = {'id': identifier, 'model': model, 'usage': usage,
                 'choices': [{'index': 0, 'message': message,
                              'finish_reason': 'client_aborted' if abort else finish}],
                 'generation_diagnostics': diagnostic}
        value['normalized_output_text'] = ''.join(guard.normalized)
        headers = {k: v for k, v in response.headers.items()
                   if k.lower() not in ('content-length', 'content-encoding', 'content-type')}
        return httpx.Response(response.status_code, request=response.request, headers=headers, json=value)
