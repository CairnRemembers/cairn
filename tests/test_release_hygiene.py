"""Offline Git hygiene and real wheel/sdist boundary checks; no secret-audit claim."""
import csv
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]


def git_environment():
    # A harness or another test can leave partial GIT_CONFIG_* overrides.
    # Git reads only this disposable repository and its explicit ignore file.
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    return env


@pytest.fixture
def repository(tmp_path):
    git = shutil.which('git')
    if not git:
        pytest.fail('Git is required for release hygiene checks; no download fallback')
    repo = tmp_path / 'repo'
    repo.mkdir()
    # Ignore global/system configuration so a developer's local excludes cannot mask a gap.
    env = git_environment()
    def run(*args):
        return subprocess.run([git, '-c', 'core.excludesFile=' + os.devnull,
                               '-C', str(repo), *args], env=env,
                              text=True, capture_output=True, check=False)
    assert run('init', '--quiet').returncode == 0
    shutil.copyfile(ROOT / '.gitignore', repo / '.gitignore')
    return repo, run


def ignored(run, path):
    result = run('check-ignore', '--no-index', '--', path)
    assert result.returncode in (0, 1), result.stderr
    return result.returncode == 0


def test_environment_files_and_placeholder_exception(repository):
    _, run = repository
    for prefix in ('', 'nested/'):
        for name in ('.env', '.env.local', '.env.production', '.env.example.local'):
            assert ignored(run, prefix + name), prefix + name
        assert not ignored(run, prefix + '.env.example')


def test_database_and_journal_files(repository):
    _, run = repository
    for extension in ('.db', '.sqlite3'):
        for suffix in ('', '-shm', '-wal', '-journal'):
            assert ignored(run, 'nested/teammates' + extension + suffix)


def test_store_directories_and_backups(repository):
    _, run = repository
    for name in ('.lock', '.recovery-pending', '.init-staged', 'backups/export.json'):
        assert ignored(run, 'nested/conversation.db.ade/' + name)
    for prefix in ('', 'nested/'):
        assert ignored(run, prefix + 'backups/profile.json')


def test_fixture_sources_and_ordinary_locks_remain_visible(repository):
    _, run = repository
    for name in ('tests/fixture.py', 'tests/fixture.json', 'tests/fixture.jsonl',
                 'tests/fixture.mjs', 'package-lock.json', 'deps.lock', 'notes-journal'):
        assert not ignored(run, name)
    for name in ('cairn/assets/workspace/1.5.0/release.json',
                 'cairn/assets/btn-workspace.png', 'cairn/assets/cairn-app.ico'):
        assert not ignored(run, name)


def test_ignore_does_not_protect_already_tracked_files(repository):
    repo, run = repository
    (repo / '.env').write_text('SYNTHETIC_PLACEHOLDER=not-a-secret\n', encoding='utf-8')
    assert run('add', '--force', '--', '.env').returncode == 0
    assert run('ls-files', '--', '.env').stdout.strip() == '.env'
    assert run('check-ignore', '--', '.env').returncode == 1
    assert ignored(run, '.env')  # Rule matches, but it does not remove tracked content.


@pytest.fixture(scope='module')
def archives(tmp_path_factory):
    # Build only a disposable source copy. No pip, isolation downloads, or installs.
    home = tmp_path_factory.mktemp('release-hygiene')
    source = home / 'source'
    # Do not sweep ignored owner databases, .env files or prior build output into tests.
    # Include current tracked files plus the pending runtime/bundle release files.
    # Never sweep arbitrary ignored files or owner data into the build.
    git = shutil.which('git')
    assert git, 'Git is required; no download fallback'
    listing = subprocess.run([git, '-C', str(ROOT), 'ls-files', '-z'],
                             capture_output=True, check=True, env=git_environment())
    pending = subprocess.run([git, '-C', str(ROOT), 'ls-files', '--others',
                              '--exclude-standard', '-z', '--', 'cairn', 'SECURITY.md', '.github'],
                             capture_output=True, check=True, env=git_environment())
    names = set((listing.stdout + pending.stdout).decode('utf-8').split('\0'))
    for name in sorted(names):
        if not name:
            continue
        relative = PurePosixPath(name)
        assert not relative.is_absolute() and '..' not in relative.parts
        original = ROOT / name
        assert not original.is_symlink() and original.resolve().is_relative_to(ROOT.resolve())
        if not original.exists():
            continue  # Pending tracked deletions are absent from the release payload.
        destination = source / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, destination)
    for directory in ('ade', 'docs', 'tests', 'experiments', '.github'):
        (source / directory).mkdir(parents=True, exist_ok=True)
        (source / directory / 'LOCAL_ONLY_SENTINEL.txt').write_text(
            'synthetic local-only fixture', encoding='utf-8')
    dist = home / 'dist'
    dist.mkdir()
    env = os.environ.copy()
    env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home),
               LOCALAPPDATA=str(home), PIP_NO_INDEX='1',
               PIP_DISABLE_PIP_VERSION_CHECK='1', PYTHONDONTWRITEBYTECODE='1')
    code = (
        'import sys,socket; '
        "sys.addaudithook(lambda event,args: (_ for _ in ()).throw(RuntimeError('network disabled')) "
        "if event in ('socket.connect','socket.getaddrinfo') else None); "
        'destination=sys.argv[1]; '
        'from setuptools.build_meta import build_wheel,build_sdist; '
        'build_wheel(destination); build_sdist(destination)'
    )
    result = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(dist)],
                            cwd=source, env=env, text=True, capture_output=True,
                            timeout=180, check=False)
    (home / 'build.log').write_text(result.stdout + result.stderr, encoding='utf-8')
    assert result.returncode == 0, f'Build failed; see {home / "build.log"}'
    wheels, sdists = list(dist.glob('*.whl')), list(dist.glob('*.tar.gz'))
    assert len(wheels) == len(sdists) == 1
    with zipfile.ZipFile(wheels[0]) as archive:
        assert archive.testzip() is None
        names = archive.namelist()
        assert len(names) == len(set(names))
        wheel = {name: archive.read(name) for name in names if not name.endswith('/')}
    with tarfile.open(sdists[0]) as archive:
        members = archive.getmembers()
        assert all(m.isfile() or m.isdir() for m in members)
        assert len(members) == len({m.name for m in members})
        assert len({m.name.split('/')[0] for m in members}) == 1
        sdist = {m.name.split('/', 1)[1]: archive.extractfile(m).read()
                 for m in members if m.isfile()}
    return wheel, sdist


def assert_release_paths(files):
    for name in files:
        path = PurePosixPath(name)
        assert not path.is_absolute() and '..' not in path.parts and '\\' not in name
        assert not set(path.parts) & {'ade', 'docs', 'tests', 'experiments', 'work', '.git', '.github', '.claude', '.cairn', 'backups'}
        assert not any(part.endswith('.ade') for part in path.parts)
        assert not path.name.startswith('.env')
        assert not path.name.endswith(('.db', '.sqlite3', '.db-wal', '.db-shm',
                                      '.db-journal', '.sqlite3-wal', '.sqlite3-shm',
                                      '.sqlite3-journal', '.jsonl', '.bak', '.pyc'))
        assert 'LOCAL_ONLY_SENTINEL' not in name


def test_actual_wheel_boundary_and_record(archives):
    import base64
    wheel, _ = archives
    assert_release_paths(wheel)
    assert all(name.startswith('cairn/') or '.dist-info/' in name for name in wheel)
    assert {'cairn/workspace_host.py', 'cairn/desktop_launcher.py',
            'cairn/codex_events.py', 'cairn/peer.py'} <= wheel.keys()
    record = next(name for name in wheel if name.endswith('.dist-info/RECORD'))
    rows = list(csv.reader(io.StringIO(wheel[record].decode('utf-8'))))
    assert len(rows) == len(wheel) and {row[0] for row in rows} == set(wheel)
    for name, digest, size in rows:
        if name == record:
            assert digest == size == ''
        else:
            expected = base64.urlsafe_b64encode(hashlib.sha256(wheel[name]).digest()).rstrip(b'=').decode()
            assert digest == 'sha256=' + expected
            assert int(size) == len(wheel[name])


def test_actual_sdist_boundary_and_package_parity(archives):
    wheel, sdist = archives
    assert_release_paths(sdist)
    roots = {'LICENSE', 'NOTICE', 'MANIFEST.in', 'PKG-INFO', 'README.md',
             'pyproject.toml', 'setup.cfg'}
    assert all(name.startswith('cairn/') or name.startswith('cairn_remembers.egg-info/')
               or name in roots for name in sdist)
    assert {n: b for n, b in wheel.items() if n.startswith('cairn/')} == {
        n: b for n, b in sdist.items() if n.startswith('cairn/')}



def test_release_metadata_and_cli_aliases():
    import json
    import tomllib
    project = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']
    registry = json.loads((ROOT / 'server.json').read_text(encoding='utf-8'))
    assert project['version'] == registry['version'] == '0.4.4'
    assert project['scripts']['cairn'] == project['scripts']['cairn-remembers'] == 'cairn.__main__:main'
    package, = registry['packages']
    assert package['identifier'] == project['name'] == 'cairn-remembers'
    assert package['version'] == '0.4.4' and package['transport']['type'] == 'stdio'
    assert package['packageArguments'] == [{'type': 'positional', 'value': 'mcp'}]
    assert json.loads((ROOT / 'glama.json').read_text(encoding='utf-8'))['maintainers']


def test_complete_workspace_and_desktop_assets_in_both_archives(archives):
    wheel, sdist = archives
    bundle = ROOT / 'cairn/assets/workspace/1.5.0'
    payload = {p.relative_to(ROOT).as_posix(): p.read_bytes()
               for p in bundle.rglob('*') if p.is_file() and '__pycache__' not in p.parts
               and p.suffix != '.pyc'}
    assert len(payload) == 177
    for name in ('btn-workspace.png', 'btn-garden.png', 'btn-brain.png',
                 'cairn-app.ico', 'desktop-launcher.vbs'):
        path = ROOT / 'cairn/assets' / name
        payload[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    for files in archives:
        for name, data in payload.items():
            assert files.get(name) == data, name
    from email.parser import BytesParser
    metadata = next(data for name, data in wheel.items() if name.endswith('.dist-info/METADATA'))
    assert BytesParser().parsebytes(metadata)['Version'] == '0.4.4'
    assert BytesParser().parsebytes(sdist['PKG-INFO'])['Version'] == '0.4.4'
    for files in archives:
        readme = files['cairn/assets/workspace/1.5.0/README.md'].decode('utf-8')
        assert 'ships inside Cairn 0.4.4' in readme
        assert 'partial in 0.4.4' in readme
        assert readme.count('/blob/v0.4.4/') == 4
        assert '0.4.2' not in readme
    entries = next(data for name, data in wheel.items() if name.endswith('.dist-info/entry_points.txt'))
    from configparser import ConfigParser
    config = ConfigParser(); config.read_string(entries.decode('utf-8'))
    assert config['console_scripts']['cairn'] == config['console_scripts']['cairn-remembers'] == 'cairn.__main__:main'


def test_font_attribution_and_removed_assets(archives):
    wheel, sdist = archives
    font = 'cairn/assets/fonts/OFL-SpaceMono.txt'
    expected = (ROOT / font).read_bytes()
    assert expected.split(b'\n', 1)[1] == (ROOT / 'cairn/assets/fonts/OFL-VT323.txt').read_bytes().split(b'\n', 1)[1]
    assert expected.startswith(b'Copyright 2016 The Space Mono Project Authors')
    for files in archives:
        assert files[font] == expected
        assert 'cairn/assets/restart-cairn.ico' not in files
    notice = (ROOT / 'NOTICE').read_bytes()
    assert b'https://github.com/CairnRemembers/cairn/blob/v0.4.3/LICENSE_GUIDE.md' in notice
    assert b'Space Mono Regular' in notice and font.encode() in notice
    assert sdist['NOTICE'] == notice
    assert next(data for name, data in wheel.items() if name.endswith('.dist-info/licenses/NOTICE')) == notice
