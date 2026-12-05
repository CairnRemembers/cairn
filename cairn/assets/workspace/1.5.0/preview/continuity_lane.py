"""Pinned stdlib reader in a private namespace; no import of installed Cairn."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import types

NAMES=('owner_actions','daily_reader','project_transcript','transcript_evidence')

def load_lane(directory=None,pin_path=None):
    here=Path(__file__).parent
    directory=Path(directory) if directory else here.parent/'continuity-reader'
    pin_path=Path(pin_path) if pin_path else here/'continuity-reader-pin.json'
    pin=json.loads(pin_path.read_bytes())['manifest_sha256']
    raw=(directory/'MANIFEST.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=pin:raise ValueError('Continuity reader manifest changed')
    manifest=json.loads(raw)
    if set(manifest['files'])!={name+'.py' for name in NAMES}:raise ValueError('Unexpected continuity reader closure')
    verified={}
    for name in NAMES:
        raw=(directory/(name+'.py')).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=manifest['files'][name+'.py']['sha256']:raise ValueError('Continuity reader source changed')
        verified[name]=raw
    # All hashes checked before any candidate source executes. Import only from
    # verified in-memory modules; never add a live checkout to sys.path.
    namespace='_ade_continuity_'+pin
    package=types.ModuleType(namespace);package.__path__=[]
    sys.modules[namespace]=package
    try:
        for name in NAMES:
            qualified=namespace+'.'+name
            module=types.ModuleType(qualified)
            module.__file__=str(directory/(name+'.py'));module.__package__=namespace
            sys.modules[qualified]=module;setattr(package,name,module)
            exec(compile(verified[name],module.__file__,'exec'),module.__dict__)
    except BaseException:
        for key in [namespace]+[namespace+'.'+name for name in NAMES]:sys.modules.pop(key,None)
        raise
    return package

def reader(database,evidence_root=None):
    lane=load_lane()
    def read(day=None,cursor=None):
        if not database:raise ValueError('No explicit current transcript database')
        evidence=lane.transcript_evidence.Evidence(evidence_root) if evidence_root else None
        with lane.project_transcript.read_connection(database) as conn:
            data=lane.project_transcript.transcript(conn,datetime.now(timezone.utc).date().isoformat() if day is None else day,cursor,evidence)
        data.pop('query_plan',None)
        return data
    return read
