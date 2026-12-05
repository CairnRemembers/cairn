"""Pinned native CLI turns. No discovery, session creation on save, or retries.

The caller commits dispatch intent before execute and persists each emitted
identity synchronously. A CLI result is transport evidence, never a capture
receipt. Default native hooks, MCP configuration and persistence stay enabled.
"""
import hashlib
from contextlib import nullcontext
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
import tempfile

import platform_api as host
from m2c_admission import need, exact, identifier, encode, text, behavior_prose

MAX_OUTPUT = 8 << 20
MAX_REPLY = 1 << 20
# One bounded reply can expand sixfold as JSON escapes, plus event metadata.
MAX_LINE = MAX_OUTPUT


class Cancellation:
    """Read-only union of workspace Stop and one explicitly cancelled turn."""
    def __init__(self, *events): self.events = events
    def is_set(self): return any(event.is_set() for event in self.events)


def diagnostic(provider, code):
    """Closed diagnostics: never copy native error text, tokens or request IDs."""
    label = {'claude': 'Claude', 'codex': 'Codex', 'gemini': 'Gemini'}[provider]
    if code == 'auth_expired':
        command = 'claude auth login' if provider == 'claude' else provider + ' login'
        return {'error_code': code, 'detail': label + " CLI sign-in expired. Run '" + command + "' in your terminal, then send a new message."}
    if code == 'cli_error':
        return {'error_code': code, 'detail': label + ' CLI failed. Check its sign-in and terminal diagnostics. This message will not be retried automatically.'}
    return {'error_code': None, 'detail': None}


def executable(value):
    exact(value, {'path', 'sha256', 'version'} | ({'entry'} if 'entry' in value else set()))
    if 'entry' in value:
        exact(value['entry'], {'path', 'sha256'})
        entry = host.plain(Path(value['entry']['path']))
        need(entry.stat().st_nlink == 1 and entry.suffix == '.js')
        need(hashlib.sha256(host.read(entry, 32 << 20)).hexdigest() == value['entry']['sha256'],
             'Native package entry changed.', 'unavailable', 409)
    text(value['version'], 128, blank=False)
    path = host.plain(Path(value['path']))
    need(path.is_file() and path.stat().st_nlink == 1, 'Native executable is not a regular unlinked file.')
    before = path.stat()
    pin = hashlib.sha256()
    with path.open('rb') as stream:
        while block := stream.read(1 << 20):
            pin.update(block)
    after = path.stat()
    need((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
         (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
         and pin.hexdigest() == value['sha256'], 'Native executable changed.', 'unavailable', 409)
    return str(path)


def plan(provider, binary, workspace, *, native_id, first, model, behavior, envelope,
         access_level='read_only', driver=None):
    need(provider in ('claude', 'codex', 'gemini'), 'Fresh chat transport is not admitted.', 'unavailable', 409)
    need(access_level in ('read_only', 'workspace_edit'), 'Unknown access level.')
    exe = executable(binary)
    cwd = host.plain(Path(workspace))
    need(cwd.is_dir(), 'Admitted project folder is unavailable.')
    text(model, 64); text(envelope, 65536, blank=False)
    need(type(first) is bool and type(behavior) is dict)
    if native_id is not None: identifier(native_id)
    if provider == 'claude':
        need(native_id is not None, 'Claude requires its reserved session UUID.')
        argv = [exe, '-p', '--session-id' if first else '--resume', native_id,
                '--output-format', 'stream-json', '--verbose', '--include-partial-messages', '--permission-mode',
                'acceptEdits' if access_level == 'workspace_edit' else 'plan']
        chosen = {k: behavior[k] for k in ('personality', 'instructions')
                  if behavior.get(k, '').strip()}
        if chosen:
            # Supply on every invocation: CLI system options are per process.
            argv += ['--append-system-prompt', behavior_prose(chosen)]
    elif provider == 'codex':
        need((native_id is None) == first, 'Codex requires the emitted ID for exact resume.')
        # Global configuration applies to exec and exact-ID exec resume alike.
        # Explicit roots override any user's broader workspace-write defaults.
        argv = [exe, '-c', 'sandbox_mode="' +
                ('workspace-write' if access_level == 'workspace_edit' else 'read-only') + '"',
                '-c', 'sandbox_workspace_write.writable_roots=[]',
                '-c', 'sandbox_workspace_write.exclude_tmpdir_env_var=true',
                '-c', 'sandbox_workspace_write.exclude_slash_tmp=true',
                '-c', 'sandbox_workspace_write.network_access=false',
                '-c', 'approval_policy="never"', 'exec']
        if first:
            argv += ['--json', '-C', str(cwd)]
        else:
            argv += ['resume', native_id, '--json']
    else:
        need((native_id is None) == first, 'Gemini requires the emitted ID for exact resume.')
        need(driver in (None, 'gemini', 'agy'), 'Unknown Gemini driver.')
        # Default asks are refused in headless mode. Never use plan: it can
        # transition to YOLO. Existing user CLI policies still apply.
        if driver == 'agy':
            # Qualified Windows agy 1.5.22 advertises accept-edits/auto/plan,
            # not default. No advertised mode proves read-only execution.
            need(access_level == 'workspace_edit',
                 'Antigravity CLI has no qualified read-only mode. Link an existing chat or choose workspace edit explicitly.',
                 'unavailable', 409)
            argv = [exe, '--mode', 'accept-edits', '--output-format', 'stream-json',
                    '--input-format', 'stream-json']
            if native_id is not None: argv += ['--conversation', native_id]
        else:
            argv = [exe, '--approval-mode', 'auto_edit' if access_level == 'workspace_edit' else 'default',
                    '--output-format', 'stream-json']
            if native_id is not None: argv += ['--resume', native_id]
    if 'entry' in binary: argv.insert(1, binary['entry']['path'])
    if model:
        argv += ['--model', model]
    if provider == 'codex':
        argv += ['-']
    need(host.command_fits(argv), 'Native command exceeds its bound.')
    return {'provider': provider, 'argv': argv, 'cwd': str(cwd), 'stdin': envelope,
            'native_id': native_id, 'first': first, 'binary': dict(binary),
            **({'driver': driver or 'gemini'} if provider == 'gemini' else {})}


class Events:
    """Consume only documented identity/terminal fields; never export thinking."""
    def __init__(self, command, on_identity):
        self.command, self.on_identity = command, on_identity
        self.native_id = command['native_id']
        self.identity_seen = False
        self.terminal = None
        self.failed = False
        self.reply = ''
        self.model_activity = False
        self.error_code = None
        self.telemetry = None
        if callable(command.get('on_context')):
            from m2d_continuity import Telemetry
            self.telemetry = Telemetry(command['provider'], command.get('initial_context'))
        if command['provider'] == 'gemini':
            from m2d_gemini import Stream
            self.gemini = Stream(command.get('driver') or 'gemini', self.native_id, command['cwd'], on_identity)

    def activity(self, value):
        """Publish a closed stage vocabulary, never tool arguments or thinking."""
        stage = None
        kind = value.get('type')
        item = value.get('item', {})
        if type(item) is not dict: item = {}
        block = value.get('content_block', {})
        if type(block) is not dict: block = {}
        if kind == 'stream_event' and type(value.get('event')) is dict:
            return self.activity(value['event'])
        if kind == 'assistant' and type(value.get('message')) is dict:
            for content in value['message'].get('content', []):
                if type(content) is dict:
                    self.activity({'type': 'content_block_start', 'content_block': content})
        if kind in ('thread.started', 'turn.started', 'system', 'message_start'):
            stage = 'thinking'
        if item.get('type') == 'reasoning' or block.get('type') == 'thinking': stage = 'thinking'
        if item.get('type') == 'file_change': stage = 'writing'
        if item.get('type') in ('command_execution', 'mcp_tool_call', 'web_search'): stage = 'using_tool'
        tool = block.get('name') if block.get('type') == 'tool_use' else None
        if tool:
            stage = ('reading' if tool in ('Read', 'Glob', 'Grep') else
                     'writing' if tool in ('Write', 'Edit', 'NotebookEdit') else 'using_tool')
        if kind in ('turn.completed', 'turn.failed', 'result', 'error'): stage = None
        callback = self.command.get('on_activity')
        if callable(callback) and (stage is not None or kind in ('turn.completed', 'turn.failed', 'result', 'error')):
            callback(stage)

    def row(self, raw):
        value = json.loads(raw)
        need(type(value) is dict, 'Malformed native output.')
        provider = self.command['provider']
        # Reject foreign IDs/workspaces before publishing model evidence.
        gemini_stage = self.gemini.row(value) if provider == 'gemini' else None
        self.activity(value)
        if callable(self.command.get('on_step')):
            from m2d_continuity import structured_steps
            for step in structured_steps(value): self.command['on_step'](step)
        if self.telemetry is not None:
            context = self.telemetry.row(value)
            if context is not None: self.command['on_context'](context)
        if (value.get('type') in ('assistant', 'stream_event', 'item.completed')
                and value.get('isApiErrorMessage') is not True):
            self.model_activity = True
        if provider == 'gemini':
            callback = self.command.get('on_activity')
            if callable(callback): callback(gemini_stage)
            self.native_id = self.gemini.native_id
            self.identity_seen, self.terminal, self.failed = self.gemini.identity_seen, self.gemini.terminal, self.gemini.failed
            self.reply = self.gemini.reply
            return
        if provider == 'codex' and value.get('type') == 'item.completed':
            item = value.get('item', {})
            if item.get('type') == 'agent_message': self.reply += item.get('text', '')
        if provider == 'claude' and value.get('type') == 'result' and type(value.get('result')) is str:
            self.reply = value['result']
        need(len(self.reply.encode()) <= MAX_REPLY, 'Native reply exceeds its bound.')
        emitted = None
        if provider == 'codex' and value.get('type') == 'thread.started':
            emitted = identifier(value.get('thread_id'))
        elif provider == 'claude' and value.get('type') == 'system' and value.get('subtype') == 'init':
            emitted = identifier(value.get('session_id'))
        if emitted:
            need(self.native_id in (None, emitted), 'Native session identity changed.')
            need(not self.identity_seen, 'Repeated native session identity.')
            self.on_identity(emitted)
            self.native_id, self.identity_seen = emitted, True
        if provider == 'codex' and value.get('type') in ('turn.completed', 'turn.failed', 'error'):
            need(self.identity_seen and self.terminal is None, 'Native terminal order changed.')
            self.terminal = value['type']
            self.failed = self.terminal != 'turn.completed'
        if provider == 'claude' and value.get('type') == 'result':
            need(self.identity_seen and self.terminal is None and value.get('session_id') == self.native_id,
                 'Native result identity changed.')
            self.terminal = 'result'
            self.failed = value.get('is_error') is not False or value.get('subtype') != 'success'
            if self.failed:
                error = str(value.get('result', ''))[:8192].lower()
                usage = value.get('usage', {})
                zero_output = type(usage) is dict and usage.get('output_tokens', 0) == 0
                self.error_code = ('auth_expired' if not self.model_activity and zero_output
                    and '401' in error and 'authentication_error' in error
                    and ('expired' in error or 'invalid' in error) else 'cli_error')
                self.reply = ''

    def receipt(self, exit_code, stdout_sha256, stderr_sha256):
        unavailable = self.error_code == 'auth_expired' and self.identity_seen and self.terminal == 'result'
        return {'state': 'UNAVAILABLE' if unavailable else 'TURN_FINISHED' if exit_code == 0 and self.identity_seen and self.terminal
                and not self.failed else 'DELIVERY_UNKNOWN',
                'native_id': self.native_id, 'exit_code': exit_code,
                'stdout_sha256': stdout_sha256, 'stderr_sha256': stderr_sha256,
                'capture_verified': False, 'reply': self.reply if not self.failed else '',
                'pre_model_failure': bool(unavailable),
                **diagnostic(self.command['provider'], self.error_code or ('cli_error' if self.failed or exit_code else None))}


def execute(command, on_identity, *, popen=subprocess.Popen, timeout=180, cancelled=None,
            effect_boundary=nullcontext):
    """Bound both pipes and time. Caller owns the native process containment.

    Threads only drain pipe events; no model polling or background auto-renewal.
    Output is hashed in memory and discarded; native files own reply evidence.
    """
    need(callable(on_identity) and 0 < timeout <= 1800)
    events = Events(command, on_identity)
    # Stage the complete bounded prompt before crossing the native boundary.
    # The child inherits a positioned read handle at spawn. No feeder thread
    # can deliver new bytes after Stop, or block behind a child ignoring stdin.
    raw_input = command['stdin'].encode('utf-8')
    need(0 < len(raw_input) <= 65536, 'Native input exceeds its bound.')
    if command['provider'] == 'gemini' and command.get('driver') == 'agy':
        # agy 1.5.22 requires one NDJSON user event, not a bare -p flag.
        # Bound the prompt before escaping; embedded newlines remain one turn.
        raw_input = json.dumps({'event': 'user', 'message': {'content': command['stdin']}},
                               ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
    with tempfile.TemporaryFile(mode='w+b') as input_file:
        input_file.write(raw_input); input_file.flush(); input_file.seek(0)
        with effect_boundary():
            need(not (cancelled and cancelled.is_set()), 'Native turn interrupted before launch.')
            if 'binary' in command:
                need(executable(command['binary']) == command['argv'][0],
                     'Native executable changed before launch.')
            process = host.run_hidden(popen, command['argv'], cwd=command['cwd'],
                env=dict(os.environ), stdin=input_file, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    inbox = queue.Queue(maxsize=32)
    stopped = threading.Event()
    def offer(item):
        while not stopped.is_set():
            try:
                inbox.put(item, timeout=.1)
                return
            except queue.Full:
                pass
    def drain(name, stream):
        count = 0
        try:
            while not stopped.is_set():
                raw = stream.readline(MAX_LINE + 1)
                if not raw: break
                count += len(raw)
                offer((name, raw))
                if len(raw) > MAX_LINE or count > MAX_OUTPUT: break
        finally:
            offer((name, None))
    readers = [threading.Thread(target=drain, args=(name, stream), daemon=True)
               for name, stream in (('stdout', process.stdout), ('stderr', process.stderr))]
    for reader in readers: reader.start()
    end = time.monotonic() + timeout
    pins = {name: hashlib.sha256() for name in ('stdout', 'stderr')}
    counts = {name: 0 for name in pins}; ended = set()
    try:
        while len(ended) < 2:
            remaining = end - time.monotonic()
            need(remaining > 0 and not (cancelled and cancelled.is_set()), 'Native turn interrupted.')
            try: name, raw = inbox.get(timeout=min(remaining, .2))
            except queue.Empty: continue
            need(name in pins, 'Native input acceptance is unknown.')
            if raw is None:
                ended.add(name); continue
            counts[name] += len(raw); pins[name].update(raw)
            need(len(raw) <= MAX_LINE and counts[name] <= MAX_OUTPUT, 'Native output exceeds its bound.')
            if name == 'stdout':
                need(raw.endswith(b'\n'), 'Incomplete native output.')
                events.row(raw)
        code = process.wait(timeout=max(.01, end - time.monotonic()))
        return events.receipt(code, pins['stdout'].hexdigest(), pins['stderr'].hexdigest())
    finally:
        stopped.set()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        for reader in readers: reader.join(timeout=1)
        # A descendant can retain a pipe after the direct child exits. Closing
        # a BufferedReader/Writer while another thread owns its I/O lock can
        # block indefinitely. Leave those handles to parent job teardown and
        # report uncertainty instead of exceeding Stop's bounded drain.
        threads = readers
        for worker, stream in zip(threads, (process.stdout, process.stderr)):
            if stream and not worker.is_alive(): stream.close()
        need(not any(worker.is_alive() for worker in threads), 'Native descendant pipes did not drain.')
