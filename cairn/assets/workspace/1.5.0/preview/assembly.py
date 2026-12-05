"""Sealed installed-relative Everyday assembly. No historical-path fallback.

Manifest trust comes from the verified setup, never a browser or CLI hash.
This loader grants no runtime effects. It snapshots every mapped code/asset and
support file before executing the server. Trial sources remain byte-identical;
the everyday entry selects only its own runtime.
"""
import hashlib
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import types

platform_api = globals().get('_ADE_PLATFORM')


def strict_pairs(items):
    value = {}
    for key, item in items:
        if key in value:
            raise ValueError("Duplicate assembly key")
        value[key] = item
    return value


def plain(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Exact installed path required")
    for item in (path, *path.parents):
        info = item.lstat()
        if platform_api is None or platform_api.is_link(info):
            raise ValueError("Application path contains a link or junction")
    return path.resolve(strict=True)


def read(path, limit):
    path = plain(path)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Application source is not regular")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    if len(raw) > limit or signature(before) != signature(opened) or signature(opened) != signature(after) or signature(after) != signature(path.stat()):
        raise ValueError("Application source changed or exceeds its bound")
    return raw


class PinnedFile:
    def __init__(self, path, raw):
        self.path, self.raw = Path(path), raw

    def __fspath__(self):
        return str(self.path)

    def __str__(self):
        return str(self.path)

    def read_bytes(self):
        return self.raw

    def read_text(self, encoding="utf-8", **kw):
        return self.raw.decode(encoding)


class Assembly(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, manifest, expected, *, platform):
        if platform is not platform_api:
            raise ValueError('The verified platform bootstrap differs')
        self.platform = platform
        self.manifest_path = plain(manifest)
        if self.manifest_path.name != "assembly-v1.json":
            raise ValueError("Everyday installed assembly name required")
        raw = read(self.manifest_path, 262144)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("Assembly manifest changed")
        self.manifest_sha = expected
        self.parent = self.manifest_path.parent
        data = json.loads(raw, object_pairs_hook=strict_pairs)
        if set(data) != {"schema", "files", "support"} or data["schema"] != "ade-everyday-assembly/1":
            raise ValueError("Everyday installed-relative assembly required")
        if not isinstance(data["files"], dict) or not isinstance(data["support"], dict) or not 1 <= len(data["files"]) + len(data["support"]) <= 256:
            raise ValueError("Assembly inventory exceeds its bound")
        self.files, self.support, self.loaded = {}, {}, {}
        destinations = set()
        total = 0
        for section, output in (("files", self.files), ("support", self.support)):
            for name, entry in data[section].items():
                if not isinstance(entry, dict) or set(entry) != {"path", "sha256", "bytes"}:
                    raise ValueError("Invalid assembly source descriptor")
                relative = entry["path"]
                if not isinstance(relative, str):
                    raise ValueError("Installed-relative path required")
                p = Path(relative)
                if (not relative or p.anchor or ".." in p.parts or ":" in relative
                        or "\\" in relative or p.as_posix() != relative or relative.casefold() in destinations):
                    raise ValueError("Invalid or colliding installed-relative source")
                if section == "files" and (Path(name).name != name or relative != "preview/" + name):
                    raise ValueError("Preview module lies outside its installed folder")
                if section == "support" and (name != relative or p.parts[0] not in {
                    "current-reader", "continuity-reader", "claude-ade-forward-20261004",
                    "claude-ade-readiness-r2-20261004", "claude-harness-shelf-20261004"}):
                    raise ValueError("Unexpected support file")
                path = plain(self.parent / relative)
                if not path.is_relative_to(self.parent):
                    raise ValueError("Source escaped the installed application")
                content = read(path, 1048576)
                if type(entry["bytes"]) is not int or len(content) != entry["bytes"] or hashlib.sha256(content).hexdigest() != entry["sha256"]:
                    raise ValueError("Application source changed: " + name)
                total += len(content)
                if total > 8 << 20:
                    raise ValueError("Application closure exceeds its byte bound")
                destinations.add(relative.casefold())
                output[name] = PinnedFile(path, content)
        self.modules = {name[:-3] for name in self.files if name.endswith(".py") and name not in ("serve.py", "assembly.py")}
        for relative, pin in platform.pins.items():
            name = Path(relative).name
            if name not in self.files or hashlib.sha256(self.files[name].raw).hexdigest() != pin:
                raise ValueError('The platform and assembly pins differ')
        if self.modules & sys.modules.keys():
            raise ValueError("Application modules already loaded")
        self.installed = False

    def file(self, name):
        if name not in self.files:
            raise ValueError("File outside sealed assembly: " + name)
        return self.files[name]

    def __truediv__(self, name):
        return self.file(name)

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.modules:
            return importlib.util.spec_from_file_location(fullname, str(self.file(fullname + ".py")), loader=self)

    def create_module(self, spec):
        if spec.name == 'platform_api':
            return self.platform
        return None

    def exec_module(self, module):
        if module.__name__ in self.loaded:
            raise ImportError("Application reload requires a new process")
        source = self.file(module.__name__ + ".py")
        if module.__name__ != 'platform_api':
            module._ADE_PLATFORM = self.platform
            exec(compile(source.raw, str(source), "exec"), module.__dict__)
        self.loaded[module.__name__] = module

    def install(self):
        if self.installed:
            raise ValueError("Assembly cannot be installed into the process twice")
        def pinned_import(name):
            if name != 'claude_watch_windows' or name not in self.modules:
                raise ImportError('Module outside verified assembly')
            if name in sys.modules:
                module = sys.modules[name]
                if self.loaded.get(name) is not module:
                    raise ImportError('The watcher module did not come from this assembly')
                return module
            module = importlib.util.module_from_spec(self.find_spec(name))
            sys.modules[name] = module
            try:
                self.exec_module(module)
            except BaseException:
                if sys.modules.get(name) is module:
                    del sys.modules[name]
                raise
            return module
        self.platform.bind_assembly(pinned_import)
        sys.meta_path.insert(0, self)
        self.installed = True

    def load_server(self):
        self.install()
        source = self.file("serve.py")
        module = types.ModuleType("assembled_ade_server")
        module.__file__ = str(source)
        module._ADE_ASSEMBLY = self
        exec(compile(source.raw, str(source), "exec"), module.__dict__)
        return module
