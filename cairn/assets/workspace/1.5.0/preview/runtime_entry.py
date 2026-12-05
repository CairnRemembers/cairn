"""Pinned local entry for an already reviewed v5 runtime packet.
No captured owner wording in Codex is treated as authentication. The caller must
also obtain the owner's operational permission in the current Codex chat.
"""
import hashlib,json,sys,types
from pathlib import Path

def read(path,limit=65536):
    with Path(path).open('rb') as f:raw=f.read(limit+1)
    if len(raw)>limit:raise ValueError('Packet exceeds bound')
    return raw

def canary():
    source=Path.home()/'OneDrive/Desktop/cairn/CLAUDE.md'
    _,section=source.read_text(encoding='utf-8').split('## Canary\n')
    line,=[s for s in section.split('\n## ')[0].splitlines() if s.startswith('> ')]
    return line

def main(packet,question_id,answer_id):
    packet=Path(packet).resolve();plan=json.loads(read(packet/'proposal.json'))
    scope=plan['runtime'];pins=dict(scope['package']);launch=dict(scope['launch'])
    if plan['schema']!='ade-rebaseline-proposal/5' or packet.name!=plan['proposal_id']:raise ValueError('Wrong runtime packet')
    # Verify captured bootstrap bytes before importing any local runtime source.
    own=Path(__file__).resolve()
    if hashlib.sha256(own.read_bytes()).hexdigest()!=pins.get(str(own)):raise ValueError('Entry changed')
    for name in ('gate-evidence.json','old-config.json'):
        path=packet/name
        if hashlib.sha256(read(path)).hexdigest()!=pins.get(str(path)):raise ValueError('Disclosure changed')
    assembly_path,=(Path(p) for p in pins if Path(p).name=='assembly.py')
    raw=read(assembly_path)
    if hashlib.sha256(raw).hexdigest()!=pins[str(assembly_path)]:raise ValueError('Assembly bootstrap changed')
    module=types.ModuleType('_runtime_assembly_bootstrap');module.__file__=str(assembly_path)
    exec(compile(raw,str(assembly_path),'exec'),module.__dict__)
    assembled=module.Assembly(launch['manifest'],pins[launch['manifest']]);server=assembled.load_server()
    import runtime_bridge,runtime_launch,rebaseline_plan as proposal,approval_match
    old=read(packet/'old-config.json');gate=json.loads(read(packet/'gate-evidence.json'))
    new,expected=proposal.build(old,{s:plan['seats'][s]['new'] for s in ('codex','claude')},accounts=plan['accounts'],expected_revision=plan['old_revision'],issued_unix=plan['issued_unix'],proposal_id=plan['proposal_id'],runtime=scope)
    if expected!=plan:raise ValueError('Runtime proposal changed')
    footer=canary()
    if read(packet/'question.txt')!=(approval_match.gate_question(plan)+'\n\n'+footer).encode():raise ValueError('Exact question changed')
    home=Path.home();local=home/'AppData/Local';vault=home/'.cairn'
    roots=[p for p in [home/'AppData/Roaming/Claude/claude-code-sessions',*local.glob('Packages/Claude_*/LocalCache/Roaming/Claude/claude-code-sessions'),*local.glob('Claude-Data/claude_*/claude-code-sessions')] if p.is_dir()]
    boundary=runtime_bridge.Boundary(plan,old,new,launch['config'],gate,dict(roots=roots,projects=home/'.claude/projects',vault=vault/'cairn.db',registry=vault/'accounts.json'),dict(profile=home/'.codex',cairn_root=vault,bin_root=local/'OpenAI/Codex/bin'),question_id,answer_id,footer)
    runtime_launch.run(boundary,packet/'launch-once.json',server)

if __name__=='__main__':
    if len(sys.argv)!=4:raise SystemExit('Needs exact packet, native Claude question UUID and answer UUID.')
    main(*sys.argv[1:])
