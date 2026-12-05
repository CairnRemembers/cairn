"""Explicit linked transports; fresh native verification precedes every effect.

The catalog supplies exact registered identity; readiness is supplied by the
provider's admitted one-shot helper. No inbox or native chat is auto-created.
"""
import hashlib
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

import platform_api as host
from m2c_admission import need, identifier, encode
from m2c_managed import executable


class CodexQueue:
    image_capable = True

    def __init__(self, binary, verify, *, runner=subprocess.run):
        need(callable(verify)); self.binary, self.verify, self.runner = binary, verify, runner

    def check(self, binding):
        need(binding.get('kind') == 'codex_queue' and self.verify(binding) is True,
             'Linked Codex identity is unavailable.', 'unavailable', 409)
        identifier(binding['native_id'])
        need(executable(self.binary) == binding['executable'], 'Linked Codex executable differs.')

    def deliver(self, binding, mid, envelope, *, effect_boundary=nullcontext):
        identifier(mid); self.check(binding)
        argv = [self.binary['path'], 'queue', '--thread', binding['native_id'], '--message', envelope, '--resume']
        need(host.command_fits(argv), 'Linked command exceeds its bound.')
        with effect_boundary():
            result = host.run_hidden(self.runner, argv, cwd=binding['cwd'], env=host.child_environment(os.environ),
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=5, check=False)
        match = re.fullmatch(r'Queued message ([0-9a-f-]{36}) for thread ' + re.escape(binding['native_id']) + r'\.\s*', result.stdout.strip())
        accepted = result.returncode == 0 and match is not None
        if accepted: identifier(match[1])
        # --resume can warn while queue succeeds. Never call this a wake receipt.
        return ('QUEUED' if accepted else 'DELIVERY_UNKNOWN'), {
            'exit_code': result.returncode, 'queue_id': match[1] if accepted else None,
            'wake_verified': False, 'stdout_sha256': hashlib.sha256(result.stdout.encode()).hexdigest(),
            'stderr_sha256': hashlib.sha256(result.stderr.encode()).hexdigest()}


class FileInbox:
    image_capable = True

    def __init__(self, provider, directory, verify, readiness):
        need(provider in ('claude', 'gemini') and callable(verify) and callable(readiness))
        self.provider, self.directory = provider, host.plain(Path(directory))
        need(self.directory.is_dir(), 'Admitted inbox is missing.')
        self.verify, self.readiness = verify, readiness

    def check(self, binding):
        need(binding.get('kind') == self.provider + '_file_inbox'
             and Path(binding.get('inbox', '')) == self.directory
             and host.plain(self.directory) == self.directory and self.verify(binding) is True,
             'Linked inbox identity is unavailable.', 'unavailable', 409)
        # This verifier must include helper invocation/output association, not
        # merely a process PID, generic model text or an arbitrary frame string.
        need(self.readiness(binding) is True, 'The admitted one-shot inbox helper is not ready.', 'unavailable', 409)

    def deliver(self, binding, mid, envelope, *, effect_boundary=nullcontext):
        identifier(mid); self.check(binding)
        data = encode({'schema': 'ade-' + self.provider + '-inbox/1', 'id': mid, 'envelope': envelope})
        need(len(data) <= 65536, 'Inbox message exceeds its bound.')
        final = self.directory / (mid + '.json')
        def receipt(repeat):
            need(host.plain(final) == final and final.stat().st_nlink == 1 and final.stat().st_size == len(data)
                 and final.read_bytes() == data, 'Existing inbox content differs.')
            return 'QUEUED', {'inbox_file': final.name, 'sha256': hashlib.sha256(data).hexdigest(),
                              'repeat': repeat, 'wake_verified': False}
        if final.exists(): return receipt(True)
        stage = self.directory / ('.' + mid + '.' + str(uuid.uuid4()) + '.tmp')
        with stage.open('xb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        existed = False
        try:
            with effect_boundary():
                self.check(binding)
                try: os.link(stage, final)
                except FileExistsError: existed = True
        finally:
            stage.unlink()
        return receipt(existed)
