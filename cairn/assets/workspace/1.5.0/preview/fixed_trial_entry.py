"""Pinned fixed-TEST entry. Executing main launches; never use it for validation."""
import hashlib
import json
from pathlib import Path
import sys
import types


def read(path):
    with Path(path).open('rb') as f:raw=f.read(262145)
    if len(raw)>262144:raise ValueError('Trial packet exceeds bound.')
    return raw


def main(packet,question_id,answer_id):
    packet=Path(packet).resolve();plan=json.loads(read(packet/'proposal.json'))
    if plan['schema']!='ade-fixed-test-proposal/1' or packet.name!=plan['proposal_id']:raise ValueError('Wrong trial packet.')
    pins=dict(plan['runtime']['package']);launch=dict(plan['runtime']['launch'])
    own=Path(__file__).resolve()
    for path in (own,packet/'config.proposed.json',packet/'gate-evidence.json'):
        if hashlib.sha256(read(path)).hexdigest()!=pins.get(str(path)):raise ValueError('Trial bootstrap pin changed.')
    assembly_path,=(Path(p) for p in pins if Path(p).name=='assembly.py')
    raw=read(assembly_path)
    if hashlib.sha256(raw).hexdigest()!=pins[str(assembly_path)]:raise ValueError('Assembly bootstrap changed.')
    module=types.ModuleType('_fixed_trial_assembly');module.__file__=str(assembly_path)
    exec(compile(raw,str(assembly_path),'exec'),module.__dict__)
    assembled=module.Assembly(launch['manifest'],pins[launch['manifest']]);server=assembled.load_server()
    import fixed_trial,runtime_launch
    source=Path.home()/'OneDrive/Desktop/cairn/CLAUDE.md'
    _,section=source.read_text(encoding='utf-8').split('## Canary\n')
    footer,=[s for s in section.split('\n## ')[0].splitlines() if s.startswith('> ')]
    if read(packet/'question.txt')!=(fixed_trial.question(plan)+'\n\n'+footer).encode():raise ValueError('Exact trial question changed.')
    home=Path.home();local=home/'AppData/Local';vault=home/'.cairn'
    roots=[p for p in [home/'AppData/Roaming/Claude/claude-code-sessions',*local.glob('Packages/Claude_*/LocalCache/Roaming/Claude/claude-code-sessions'),*local.glob('Claude-Data/claude_*/claude-code-sessions')] if p.is_dir()]
    boundary=fixed_trial.Boundary(plan,read(packet/'config.proposed.json'),json.loads(read(packet/'gate-evidence.json')),
        dict(roots=roots,projects=home/'.claude/projects',vault=vault/'cairn.db',registry=vault/'accounts.json'),
        dict(profile=home/'.codex',cairn_root=vault,bin_root=local/'OpenAI/Codex/bin'),question_id,answer_id,footer)
    runtime_launch.run(boundary,Path(launch['config']).parent/'launch-once.json',server)


if __name__=='__main__':
    if len(sys.argv)!=4:raise SystemExit('Needs exact packet and native Claude question/answer UUIDs.')
    main(*sys.argv[1:])
