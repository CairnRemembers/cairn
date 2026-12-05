"""Generate or check ADE's start policy, seat-transfer-policy.json, beside ade_workspace.

The policy pins the exact bytes of the six follower modules that serve.py loads, and it ships with
seat following DISABLED (enabled: false). Turning following on stays a separate, owner-approved step.

R9c: the policy is created with an exclusive open ('x'), so a file that appears at any moment before the write
is never overwritten (named refusal, exit 2). The module pins are hashed again after the write; if a module
changed while generating, exit 3 (the written policy then fails --check and serve.py refuses to start).

usage:
  python make_ade_policy.py [repo-root]           write <root>/seat-transfer-policy.json (never overwrites)
  python make_ade_policy.py [repo-root] --check   exit 0 only if the policy matches the shipped modules and is disabled
repo-root defaults to the parent of this file's folder.
exit: 0 ok · 1 --check failed · 2 REFUSE, policy already exists · 3 FAIL, modules changed while generating"""
import hashlib
import json
import sys
from pathlib import Path

# Must equal serve.FollowerSnapshot.package (a Stage B R9 test checks this).
PACKAGE = ('ade_capture.py', 'canonical_text.py', 'capture_maintenance.py', 'capture_rebind.py', 'claude_adapter.py', 'codex_frontier.py', 'context_monitor.py', 'export_recovery.py', 'maintenance_runtime.py', 'maintenance_worker.py', 'message_window.py', 'messaging.py', 'messaging_evidence.py', 'messaging_extras.py', 'messaging_lineage.py', 'native_audit.py', 'native_parser.py', 'native_reconcile.py', 'native_titles.py', 'reply_capture.py', 'seat_follower.py', 'seat_transfer.py', 'seat_transfer_proof.py', 'snapshot_boundary.py', 'transfer_expiry.py')


class PolicyExistsRefusal(Exception):
    """The policy file already exists; the generator never overwrites it."""


def module_pins(ade):
    return {name: hashlib.sha256((ade / name).read_bytes()).hexdigest() for name in PACKAGE}


def write_policy(ade, out):
    """Exclusive create. Raises PolicyExistsRefusal if out exists at the moment of the open. Returns the pins written."""
    want = module_pins(ade)
    body = {'enabled': False, 'follower_package': want, 'generated_by': 'ade_workspace/make_ade_policy.py'}
    data = json.dumps(body, indent=1, sort_keys=True) + '\n'
    try:
        with open(out, 'x', encoding='utf-8', newline='\n') as f:
            f.write(data)
    except FileExistsError as exc:
        raise PolicyExistsRefusal(str(out)) from exc
    return want


def main(argv):
    args = [a for a in argv[1:] if a != '--check']
    root = Path(args[0]).resolve() if args else Path(__file__).resolve().parent.parent
    ade, out = root / 'ade_workspace', root / 'seat-transfer-policy.json'
    if '--check' in argv:
        want = module_pins(ade)
        try:
            have = json.loads(out.read_bytes())
        except (OSError, ValueError):
            print('FAIL: ADE start policy missing or unreadable: %s' % out)
            return 1
        ok = isinstance(have, dict) and have.get('follower_package') == want and have.get('enabled') is False
        print(('OK: ' if ok else 'FAIL: policy does not match the shipped modules or is not disabled: ') + str(out))
        return 0 if ok else 1
    try:
        written = write_policy(ade, out)
    except PolicyExistsRefusal:
        print('REFUSE: %s exists; never overwritten; use --check' % out)
        return 2
    if module_pins(ade) != written:
        print('FAIL: follower modules changed while generating; %s does not match them and will be refused' % out)
        return 3
    print('wrote %s' % out)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
