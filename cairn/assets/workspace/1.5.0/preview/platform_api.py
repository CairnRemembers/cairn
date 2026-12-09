"""Verified platform facade. Importing this file grants no host capability.

The bootstrap supplies a complete byte snapshot and its already trusted manifest
descriptors. Backends never load from sys.path. Assembly later binds the watcher
dependency through its own pinned loader, before any watcher operation is used.
"""
import hashlib
import os
from pathlib import Path
import types

CLOSURE = frozenset('preview/' + name + '.py' for name in (
    'platform_api', 'platform_windows', 'platform_process_windows',
    'platform_posix', 'claude_watch_windows'))
WATCH = frozenset({'EffectFence', 'Mutex', 'directory', 'pinned_file', 'locked_snapshot', 'read',
                   'file_sha', 'token', 'process', 'matches', 'watch_plain'})
PROCESS = frozenset({'ContainedProcess', 'ContainmentRefused', 'ParentOwner', 'OwnerLeaseRefused',
                     'child_is_contained'})
COMMON = frozenset({'home', 'is_link', 'plain', 'normalize_path', 'display_path',
                    'command_bytes', 'command_fits', 'binary_flag', 'hidden_flags',
                    'child_environment', 'lock_byte', 'unlock_byte', 'require_supported',
                    'retain_journal', 'run_hidden', 'legacy_readiness_lease', 'live_read_busy',
                    'context_environment', 'find_cli', 'cli_argv', 'open_lock', 'lock_fd', 'unlock_fd', 'native_local_path', 'claude_roots'})


class Facade(types.ModuleType):
    def __init__(self, root, sources):
        super().__init__('platform_api')
        self.__file__ = str(root / 'preview/platform_api.py')
        self.root = root
        self.pins = {name: hashlib.sha256(raw).hexdigest() for name, raw in sources.items()}
        self._sources = dict(sources)
        self._importer = None
        backend = 'platform_windows' if os.name == 'nt' else 'platform_posix'
        self._common = self._compile(backend)
        self._common.require_supported()
        self._process = self._compile('platform_process_windows') if os.name == 'nt' else self._common

    def _compile(self, name):
        relative = 'preview/' + name + '.py'
        module = types.ModuleType('_ade_' + name)
        module.__file__ = str(self.root / relative)
        if name == 'platform_process_windows':
            module.plain = self._common.plain
        exec(compile(self._sources[relative], module.__file__, 'exec'), module.__dict__)
        return module

    def bind_assembly(self, importer):
        if self._importer is not None or not callable(importer):
            raise ValueError('Platform assembly cannot be rebound.')
        self._importer = importer

    def __getattr__(self, name):
        if name in COMMON:
            return getattr(self._common, name)
        if name in PROCESS:
            return getattr(self._process, name)
        if name in WATCH:
            if self._importer is None:
                raise ValueError('The verified watcher assembly is not bound.')
            if os.name != 'nt':
                return getattr(self._common, 'plain' if name == 'watch_plain' else name)
            return getattr(self._importer('claude_watch_windows'), 'plain' if name == 'watch_plain' else name)
        raise AttributeError(name)


def load_verified(root, sources, descriptors):
    """Verify the whole boundary before executing even one backend byte."""
    if (type(sources) is not dict or set(sources) != CLOSURE
            or type(descriptors) is not dict or set(descriptors) != CLOSURE):
        raise ValueError('The complete platform closure is required.')
    for name in CLOSURE:
        raw, item = sources[name], descriptors[name]
        if (type(raw) is not bytes or len(raw) > 1048576 or type(item) is not dict
                or set(item) != {'bytes', 'sha256'} or type(item['bytes']) is not int
                or item['bytes'] != len(raw) or item['sha256'] != hashlib.sha256(raw).hexdigest()):
            raise ValueError('The platform closure changed.')
    root = Path(root)
    if not root.is_absolute() or '..' in root.parts:
        raise ValueError('An exact platform root is required.')
    return Facade(root, sources)
