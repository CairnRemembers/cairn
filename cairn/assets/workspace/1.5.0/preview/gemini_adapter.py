"""Read native Antigravity helper output and its subsequent visible final.

Positional pairing is accepted only for a complete, contiguous native interval.
Registration pins one exact helper invocation, including its tool-array index
and raw row hash. No generic model text, queue receipt, or unpaired async result
can establish consumption. This module neither starts nor arms a native chat.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re

import platform_api as host
from m2c_admission import need, exact, identifier, Refused
from gemini_capture_receipt import Reader as CaptureReader, visible

MAX_SOURCE = 32 << 20
MAX_ROW = 1 << 20
CONTRACT = 'antigravity-positional-helper/1'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def pairs(items):
    value = {}
    for key, item in items:
        need(key not in value, 'Duplicate native field.')
        value[key] = item
    return value


def registration(value):
    exact(value, {'command_line', 'step_index', 'call_index', 'row_sha256'})
    need(type(value['command_line']) is str and 0 < len(value['command_line']) <= 8192
         and '\x00' not in value['command_line'], 'Invalid watcher invocation.')
    need(type(value['step_index']) is int and value['step_index'] >= 0
         and type(value['call_index']) is int and 0 <= value['call_index'] < 32,
         'Invalid watcher position.')
    need(type(value['row_sha256']) is str and re.fullmatch('[0-9a-f]{64}', value['row_sha256']),
         'Invalid watcher source pin.')
    return value


def rows(raw):
    """Discard private thinking fields; retain only visible association data."""
    need(len(raw) <= MAX_SOURCE, 'Native source exceeds its bound.')
    offset = 0
    result = []
    for line in raw.splitlines(keepends=True):
        need(len(result)<100000, 'Native row count exceeds its bound.')
        need(len(line) <= MAX_ROW, 'Native row exceeds its bound.')
        if not line.endswith(b'\n'):
            break  # An in-progress tail is never a final or a paired result.
        value = json.loads(line, object_pairs_hook=pairs,
            parse_constant=lambda _: need(False, 'Nonfinite native field.'))
        need(type(value) is dict and type(value.get('step_index')) is int
             and value['step_index'] >= 0, 'Native step identity is unavailable.')
        row = {k: value.get(k) for k in ('step_index', 'type', 'source', 'status',
                                        'content', 'tool_calls', 'model')}
        row.update(offset=offset, row_sha256=sha(line))
        result.append(row)
        offset += len(line)
    return result


def done(row, kind):
    return row['type'] == kind and row['source'] == 'MODEL' and row['status'] == 'DONE'


def calls(row):
    value = row['tool_calls']
    need(value is None or type(value) is list and len(value) <= 32, 'Invalid native tool list.')
    return value or []


def is_watcher(call, command):
    if type(call) is not dict or call.get('name') != 'run_command': return False
    args=call.get('args')
    need(type(args) is dict, 'Invalid native command arguments.')
    value=args.get('CommandLine')
    need(type(value) is str, 'Invalid native command line.')
    # Native transcripts can JSON-encode individual argument values. Preserve
    # an exact registered plain command (including quoted Windows paths), or
    # decode exactly one JSON-string layer. Never strip quotes heuristically.
    if value != command and value.lstrip().startswith('"'):
        try:value=json.loads(value)
        except (ValueError,TypeError):need(False,'Malformed encoded native command line.')
        need(type(value) is str, 'Native command line must decode to text.')
    return value == command


def daemon_argument(value):
    if type(value) is str:
        try:value=json.loads(value)
        except (ValueError,TypeError):need(False,'Malformed encoded daemon argument.')
    need(type(value) is bool, 'Native daemon argument must be boolean.')
    return value


def registrations(raw, command):
    """Pin the exact native tool array position and bytes, never model prose."""
    return _registrations(rows(raw),command)


def _registrations(data,command):
    found=[]
    for row in data:
        if not done(row,'PLANNER_RESPONSE'): continue
        matches=[i for i,call in enumerate(calls(row)) if is_watcher(call,command)]
        need(len(matches)<=1, 'Repeated helper in native tool array.')
        if matches:
            index=matches[0]
            need(not daemon_argument(calls(row)[index]['args'].get('IsDaemon',False)),
                 'Daemon helper invocation is unavailable.')
            found.append(registration({'command_line':command,'step_index':row['step_index'],
                'call_index':index,'row_sha256':row['row_sha256']}))
    need(len(found)<=128, 'Native helper registration bound exceeded.')
    return found


def background_task(row, native_id=None):
    if row['type'] != 'GENERIC' or row['source'] != 'MODEL' or row['status'] not in ('RUNNING', 'DONE'):
        return None
    content = row['content']
    if type(content) is not str: return None
    marker = 'Tool is running as a background task with task id: '
    if marker not in content: return None
    tasks = re.findall(re.escape(marker) + r'([^\s]+)', content)
    need(content.count(marker) == 1 and len(tasks) == 1
         and re.fullmatch(r'[0-9a-f-]+/task-\d+', tasks[0]), 'Background task identity is ambiguous.')
    if native_id is not None:
        identifier(native_id)
        need(tasks[0].startswith(native_id + '/task-'), 'Background task belongs to another chat.')
    return tasks[0]


def task_markers(content, task):
    return (len(re.findall(r'(?<![\w])sender=' + re.escape(task) + r'(?=[\s>]|$)', content)) == 1
            and content.count('Task id "' + task + '" finished with result:') == 1)


def task_completion(row, task):
    content = row['content']
    return (row['source'] == 'SYSTEM' and row['type'] == 'SYSTEM_MESSAGE'
            and type(content) is str and task_markers(content, task))


def background_completion(data, end, command, task):
    """Only a contiguous interval before another owner turn/watcher can finish."""
    found = []; state = 'WAITING_FOR_OUTPUT'; previous = data[end]['step_index']
    for cursor in range(end + 1, len(data)):
        row = data[cursor]
        need(row['step_index'] == previous + 1, 'Native background interval is discontinuous.')
        previous = row['step_index']
        if row['type'] == 'USER_INPUT':
            state = 'INTERRUPTED'; break
        if row['type'] == 'PLANNER_RESPONSE' and any(is_watcher(c, command) for c in calls(row)):
            state = 'NEXT_WATCHER'; break
        if task_completion(row, task): found.append(cursor)
    need(len(found) <= 1, 'Multiple background completions claim the same task.')
    return (found[0] if found else None), state


def pending_command(raw, command, native_id):
    data = rows(raw); records = _registrations(data, command)
    if not records: return False
    last = records[-1]
    positions = [i for i, row in enumerate(data) if row['step_index'] == last['step_index']]
    need(len(positions) == 1, 'Repeated helper step.')
    start = positions[0]
    if start == len(data) - 1: return True
    end = start + 1 + last['call_index']
    if end >= len(data): return False
    for i, row in enumerate(data[start + 1:end + 1], 1):
        need(row['step_index'] == last['step_index'] + i, 'Native tool-result interval is discontinuous.')
        if row['type'] != 'GENERIC' or row['source'] != 'MODEL': return False
    task = background_task(data[end], native_id)
    if task is None: return False
    completion, state = background_completion(data, end, command, task)
    return completion is None and state == 'WAITING_FOR_OUTPUT'


def associated_command(raw, command, mid, envelope, *, native_id=None):
    data=rows(raw);candidates=_registrations(data,command)
    if not candidates:return {'state':'WAITING_FOR_INVOCATION'}
    found=[];last={'state':'WAITING_FOR_OUTPUT'}
    for candidate in candidates:
        last=_associate(data,candidate,mid,envelope,native_id=native_id)
        if last['state']=='ASSOCIATED':found.append(last)
    need(len(found)<=1, 'Multiple native outputs claim the same helper delivery.')
    return found[0] if found else last


def associate(raw, watcher, mid, envelope, *, native_id=None):
    """Pure verified interval, or an explicit non-final state. Never guesses."""
    return _associate(rows(raw),watcher,mid,envelope,native_id=native_id)


def _associate(data, watcher, mid, envelope, *, native_id=None):
    registration(watcher); identifier(mid)
    need(type(envelope) is str and 0 < len(envelope.encode()) <= 32768)
    matches = [n for n, row in enumerate(data) if row['step_index'] == watcher['step_index']]
    need(len(matches) <= 1, 'Repeated helper step.')
    if not matches: return {'state': 'WAITING_FOR_INVOCATION'}
    start = matches[0]; invocation = data[start]
    need(done(invocation, 'PLANNER_RESPONSE') and invocation['row_sha256'] == watcher['row_sha256'],
         'Admitted helper invocation changed.')
    tools = calls(invocation); index = watcher['call_index']
    need(index < len(tools) and is_watcher(tools[index], watcher['command_line'])
         and sum(is_watcher(c, watcher['command_line']) for c in tools) == 1,
         'Helper tool association is ambiguous.')
    need(daemon_argument(tools[index]['args'].get('IsDaemon', False)) is False,
         'Daemon helper output is not an admitted one-shot result.')
    end = start + len(tools)
    if end >= len(data): return {'state': 'WAITING_FOR_OUTPUT'}
    for i, row in enumerate(data[start + 1:end + 1]):
        need(row['step_index'] == invocation['step_index'] + 1 + i,
             'Native tool-result interval is discontinuous.')
        if row['type'] == 'USER_INPUT': return {'state': 'INTERRUPTED'}
        need(row['type'] == 'GENERIC' and row['source'] == 'MODEL', 'Native tool-result ordering changed.')
        if i != index and row['status'] not in ('DONE', 'ERROR'):
            return {'state': 'OUTPUT_NOT_SUCCESSFUL'}
    output = data[start + 1 + index]
    task = background_task(output, native_id)
    if task is not None:
        completion, state = background_completion(data, end, watcher['command_line'], task)
        if completion is None: return {'state': state}
        output = data[completion]; end = completion
    if output['status'] != 'DONE': return {'state': 'OUTPUT_NOT_SUCCESSFUL'}
    content = output['content']
    frame = 'ADE_MESSAGE id=' + mid + '\n' + envelope + '\nEND_ADE_MESSAGE'
    need(type(content) is str, 'Helper output is unavailable.')
    # Only a whole frame on line boundaries, appearing once, is accepted.
    framed = re.search(r'(?:\A|\n)' + re.escape(frame) + r'(?=\n|\Z)', content)
    if framed is None: return {'state': 'FRAME_NOT_OBSERVED'}
    need(content.count(frame) == 1, 'Repeated helper message frame.')
    outside = content[:framed.start()] + '\n' + content[framed.end():]
    if task is not None:
        need(task_markers(outside, task), 'Background completion identity is unproved.')
    need(len(re.findall(r'(?m)^Command exited with code 0\.$', outside)) == 1
         and not re.search(r'(?m)^Command exited with code (?!0\.$).*', outside),
         'Successful helper completion is unproved.')
    previous = data[end]['step_index']
    cursor = end + 1
    steps = []
    while cursor < len(data):
        row = data[cursor]
        need(row['step_index'] == previous + 1, 'Native final interval is discontinuous.')
        previous = row['step_index']
        if row['type'] == 'USER_INPUT': return {'state': 'INTERRUPTED'}
        need(row['type'] == 'PLANNER_RESPONSE', 'Unpaired result before native final.')
        native_calls = calls(row)
        next_watchers = [c for c in native_calls if is_watcher(c, watcher['command_line'])]
        if next_watchers:
            need(len(next_watchers) == 1 and not daemon_argument(next_watchers[0]['args'].get('IsDaemon', False)),
                 'Next watcher is ambiguous.')
            if done(row, 'PLANNER_RESPONSE') and type(row['content']) is str and row['content'].strip():
                return {'state': 'ASSOCIATED', 'row': row, 'invocation_step': invocation['step_index'],
                        'output_step': output['step_index'], 'output_sha256': output['row_sha256'], 'steps': steps[-12:]}
            return {'state': 'NEXT_WATCHER'}
        if not done(row, 'PLANNER_RESPONSE'): return {'state': 'WAITING_FOR_FINAL'}
        if native_calls:
            from m2d_continuity import structured_steps, finished_steps
            for call in native_calls:
                steps.extend(finished_steps(structured_steps({'type':'tool_use','tool_name':call.get('name')})))
            # Intermediate tool rounds must also be fully positionally checked.
            if cursor + len(native_calls) >= len(data): return {'state': 'WAITING_FOR_FINAL'}
            for i, result in enumerate(data[cursor + 1:cursor + 1 + len(native_calls)]):
                need(result['step_index'] == row['step_index'] + 1 + i
                     and result['type'] == 'GENERIC' and result['source'] == 'MODEL'
                     and result['status'] in ('DONE', 'ERROR'), 'Intermediate tool interval is ambiguous.')
            previous = data[cursor + len(native_calls)]['step_index']
            cursor += 1 + len(native_calls)
            continue
        if type(row['content']) is str and row['content'].strip():
            return {'state': 'ASSOCIATED', 'row': row, 'invocation_step': invocation['step_index'],
                    'output_step': output['step_index'], 'output_sha256': output['row_sha256'], 'steps': steps[-12:]}
        cursor += 1
    return {'state': 'WAITING_FOR_FINAL'}


@contextmanager
def snapshot(binding):
    identifier(binding['native_id'])
    path = Path(binding['transcript'])
    need(path.parts[-4:] == (binding['native_id'], '.system_generated', 'logs', 'transcript_full.jsonl'),
         'Native transcript path differs.')
    with host.pinned_file(path, shared_write=True) as stream:
        before = os.fstat(stream.fileno())
        need([before.st_dev, before.st_ino] == binding['source_identity'] and before.st_size <= MAX_SOURCE,
             'Native source identity changed.')
        raw = stream.read(before.st_size)
        need(len(raw) == before.st_size, 'Native source changed during read.')
        yield raw
        stream.seek(0)
        need(stream.read(len(raw)) == raw and os.fstat(stream.fileno()).st_size >= before.st_size,
             'Native source changed during capture verification.')


class Reader:
    """Concrete callable used by Runtime.captures['gemini'] after admission."""
    def __init__(self, vault, capture, maintenance, verify_binding, *, linked_command=None):
        need(type(capture) is CaptureReader and callable(verify_binding))
        self.vault, self.capture, self.maintenance = Path(vault), capture, maintenance
        self.verify_binding = verify_binding
        self.linked_command = linked_command

    def __call__(self, item, session, mid, envelope):
        binding = item.get('binding')
        need(item['provider'] == 'gemini' and item['mode'] == 'link_existing' and session is None
             and type(binding) is dict and binding.get('kind') == 'gemini_file_inbox'
             and self.verify_binding(binding) is True, 'Gemini native binding is not admitted.')
        with snapshot(binding) as raw:
            if self.linked_command is None:
                association = associate(raw, binding['watcher'], mid, envelope, native_id=binding['native_id'])
            else:
                command = self.linked_command(binding,mid,envelope)
                if command is None:return {'state':'WAITING_FOR_INVOCATION'}
                association = associated_command(raw,command,mid,envelope,native_id=binding['native_id'])
            if association['state'] != 'ASSOCIATED': return association
            row = association['row']; source = visible(row, binding['native_id'])
            receipt = self.capture.verify(self.vault, binding, source, self.maintenance)
            if receipt.get('state') != 'VERIFIED': return {'state': 'CAPTURE_NOT_VERIFIED'}
            need(self.verify_binding(binding) is True, 'Gemini native binding changed during capture.')
            proof = {'state': 'VERIFIED', 'message_id': mid, 'slot_id': item['slot_id'],
                'native_id': binding['native_id'], 'envelope_sha256': sha(envelope.encode()),
                'consumed': True, 'final': True, 'text': source['text'],
                'source_key': 'gemini:' + binding['native_id'] + ':' + str(source['step']),
                'source_sha256': row['row_sha256'], 'capture_receipt': receipt,
                'association': {'contract': CONTRACT, 'invocation_step': association['invocation_step'],
                    'output_step': association['output_step'], 'output_sha256': association['output_sha256'],
                    'final_step': source['step']}}
        return proof  # Prefix recheck must complete before publishing the proof.
