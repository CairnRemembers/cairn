"""Private, explicit Everyday memory enrollment; Off performs no vault reads."""
from pathlib import Path
import hashlib
import sys
import platform_api as host
from m2c_admission import need, exact, identifier, digest
from m2c_context import Enrolled, Previews
from real_context import EverydayApplication as Application, read_bounded, strict_json, guarded

SCHEMA = 'cairn-everyday-memory/1'


def enroll(root, workspace_ids, account, project):
    """Owner-local CLI action. Pins this runtime; never opens the vault."""
    from m2d_entry import record
    from m2d_setup import Setup
    root = host.plain(Path(root))
    saved = Setup(root, discover=lambda: []).read()
    need(saved is not None and set(workspace_ids) <= {w['id'] for w in saved['workspaces']})
    need(bool(workspace_ids) and type(account) is str and type(project) is str)
    from real_context import text_ok
    need(text_ok(account,128) and text_ok(project,128))
    for wid in workspace_ids: identifier(wid)
    target = root/'memory-enrollment.json'
    need(not target.exists(), 'Memory already enrolled; review the private record explicitly.')
    runtime = guarded(Path(sys.executable).resolve())
    config = root/'memory-bindings.json'
    pin = record(config, {'schema':'cairn-context-bindings/1','enabled':True,'revision':1,
        'bindings':[{'id':'codex','label':'Selected Cairn memory','account':account,
                     'project':project,'enabled':True}]})
    record(target, {'schema':SCHEMA,'runtime':{'path':str(runtime),
        'sha256':hashlib.sha256(read_bounded(runtime,32<<20)).hexdigest()},
        'config_sha256':pin,'bindings':{wid:'codex' for wid in workspace_ids}})


def previews(root, config, guard, home):
    # Constructing this service neither stats enrollment nor opens the vault.
    root, home = Path(root), Path(home)
    def reader():
        raw = read_bounded(root/'memory-enrollment.json', 32768)
        value = strict_json(raw)
        exact(value, {'schema','runtime','config_sha256','bindings'})
        need(value['schema'] == SCHEMA and type(value['bindings']) is dict)
        # Catalog admission remains the authority for each mapped workspace.
        for wid, binding in value['bindings'].items():
            identifier(wid); config.catalog.workspace(wid)
            need(binding == 'codex')
        path = root/'memory-bindings.json'
        need(hashlib.sha256(read_bounded(path,32768)).hexdigest() == value['config_sha256'],
             'Memory enrollment changed; review the private binding.')
        app = Application(path, home/'.cairn/cairn.db', runtime=value['runtime'])
        return Enrolled(app, config.slots, value['bindings'], guard), hashlib.sha256(raw).hexdigest()
    def retrieve(request):
        try:
            enrolled, pin = reader()
            value = enrolled.retrieve(request)
            value['provenance']['enrollment_sha256'] = pin
            return value
        except OSError:
            need(False, 'Memory is not enrolled. Enroll a local account and project explicitly.', 'unavailable',503)
    def recheck(value):
        enrolled, pin = reader()
        return pin == value['provenance'].get('enrollment_sha256') and enrolled.recheck(value)
    return Previews(config.slots, retrieve, recheck)
