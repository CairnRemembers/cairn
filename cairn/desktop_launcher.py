"""Windows app-mode entry point. Invoked hidden by the packaged VBS shim."""
from pathlib import Path
import argparse
import base64
import ctypes
import os
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

URL = 'http://127.0.0.1:7331/garden'
BROWSER_FLAGS = ('--no-first-run', '--no-default-browser-check', '--disable-sync',
                 '--disable-features=msImplicitSignIn')
ASSETS = Path(__file__).parent / 'assets'


def install_shortcut():
    """Create/update the app link only; no browser launch or package installation."""
    if os.name != 'nt': raise ValueError('Desktop shortcuts are Windows-only.')
    runtime = python_executable()
    shim = (ASSETS / 'desktop-launcher.vbs').resolve(strict=True)
    icon = (ASSETS / 'cairn-app.ico').resolve(strict=True)
    if not shim.is_file() or not icon.is_file(): raise ValueError('Packaged shortcut assets are missing.')
    # Values travel as environment data, never interpolated into PowerShell code.
    script = r'''$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$desktop = [Environment]::GetFolderPath('Desktop')
if ([string]::IsNullOrWhiteSpace($desktop)) { throw 'Windows Desktop folder is unavailable.' }
$destination = Join-Path $desktop 'Cairn.lnk'
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($destination)
$link.TargetPath = Join-Path $env:WINDIR 'System32\wscript.exe'
$link.Arguments = '"' + $env:CAIRN_SHORTCUT_SHIM + '" "' + $env:CAIRN_SHORTCUT_RUNTIME + '"'
$link.IconLocation = $env:CAIRN_SHORTCUT_ICON + ',0'
$link.WorkingDirectory = Split-Path -Parent $env:CAIRN_SHORTCUT_SHIM
$link.WindowStyle = 7
$link.Description = 'Cairn desktop app'
$link.Save()
[Console]::WriteLine($destination)
'''
    env = dict(os.environ, CAIRN_SHORTCUT_RUNTIME=str(runtime),
               CAIRN_SHORTCUT_SHIM=str(shim), CAIRN_SHORTCUT_ICON=str(icon))
    powershell = Path(os.environ['WINDIR']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-EncodedCommand',
        base64.b64encode(script.encode('utf-16-le')).decode('ascii')], env=env,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', check=True,
        creationflags=subprocess.CREATE_NO_WINDOW)
    return result.stdout.strip()



def python_executable(value=None):
    path = Path(value or sys.executable).resolve(strict=True)
    if path.name.lower() != 'python.exe': raise ValueError('The launcher requires python.exe.')
    return path


def browser_executable():
    for base, relative in (
        (os.environ.get('PROGRAMFILES(X86)'), 'Microsoft/Edge/Application/msedge.exe'),
        (os.environ.get('PROGRAMFILES'), 'Microsoft/Edge/Application/msedge.exe'),
        (os.environ.get('LOCALAPPDATA'), 'Microsoft/Edge/Application/msedge.exe'),
        (os.environ.get('PROGRAMFILES'), 'Google/Chrome/Application/chrome.exe'),
        (os.environ.get('LOCALAPPDATA'), 'Google/Chrome/Application/chrome.exe')):
        if base and (Path(base)/relative).is_file(): return Path(base)/relative
    raise ValueError('Install Edge or Chromium before creating the app shortcut.')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None


def ready():
    # No proxy or redirected origin; no vault/API request.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(URL,timeout=1) as response:
            if (response.status != 200 or response.url != URL
                    or response.headers.get('X-Cairn-App') != 'garden/1'
                    or response.headers.get_content_type() != 'text/html'):
                raise ValueError('The dashboard port belongs to an unverified server.')
            return True
    except urllib.error.URLError as exc:
        if isinstance(exc,urllib.error.HTTPError): raise ValueError('Unverified dashboard response') from exc
        return False



def style_app_windows(pid, seen):
    # EnumWindows yields top-level windows only. PID and visibility are checked
    # before any DWM call; never enumerate or style unrelated browser processes.
    if os.name != 'nt' or type(pid) is not int or pid <= 0:
        return
    try:
        from ctypes import wintypes as w
        user = ctypes.WinDLL('user32', use_last_error=True)
        dwm = ctypes.WinDLL('dwmapi')
        callback_type = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        user.EnumWindows.argtypes = [callback_type, w.LPARAM]
        user.EnumWindows.restype = w.BOOL
        user.IsWindowVisible.argtypes = [w.HWND]
        user.IsWindowVisible.restype = w.BOOL
        user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
        user.GetWindowThreadProcessId.restype = w.DWORD
        dwm.DwmSetWindowAttribute.argtypes = [w.HWND, w.DWORD, w.LPCVOID, w.DWORD]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long

        @callback_type
        def visit(hwnd, _):
            try:
                if hwnd in seen or not user.IsWindowVisible(hwnd):
                    return True
                owner = w.DWORD()
                if not user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner)) or owner.value != pid:
                    return True
                seen.add(hwnd)
                for attribute, color in ((20, 1), (35, 0x000E1416), (36, 0x00D2E2E8)):
                    value = w.DWORD(color)
                    # Unsupported attributes return HRESULTs; no exception or
                    # retry loop. Dark-mode attr20 remains useful on Windows10.
                    dwm.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
            except Exception:
                pass
            return True
        user.EnumWindows(visit, 0)
    except Exception:
        pass  # Optional appearance must never prevent launch or close the app.


def wait_app_windows(app):
    seen = set()
    started = time.monotonic()
    while app.poll() is None:
        style_app_windows(app.pid, seen)
        time.sleep(.1 if time.monotonic() - started < 3 else .5)
    return app.wait()


def launch(*, timeout=25):
    if os.name != 'nt': raise ValueError('This app launcher is Windows-only.')
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateMutexW.argtypes=[w.LPVOID,w.BOOL,w.LPCWSTR]; kernel.CreateMutexW.restype=w.HANDLE
    kernel.CloseHandle.argtypes=[w.HANDLE]
    handle = kernel.CreateMutexW(None,False,'Local\\CairnDesktopAppLauncher')
    if not handle: raise OSError('App launcher gate unavailable')
    if ctypes.get_last_error() == 183:
        kernel.CloseHandle(handle); return
    child = None
    try:
        exe, browser = python_executable(), browser_executable()
        if not ready():
            child = subprocess.Popen([str(exe),'-X','utf8','-B','-m','cairn','dashboard','--no-browser'],
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW)
            deadline = time.monotonic()+timeout
            while not ready():
                if child.poll() is not None or time.monotonic() >= deadline: raise ValueError('Dashboard did not become ready.')
                time.sleep(.15)
        # Dedicated profile prevents an unrelated existing browser process from
        # consuming the app invocation and releasing the launch gate early.
        app = subprocess.Popen([str(browser),'--app='+URL,
            '--user-data-dir='+str(Path.home()/'.cairn/app-browser'),*BROWSER_FLAGS],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        wait_app_windows(app)
    except BaseException:
        if child is not None and child.poll() is None:
            child.terminate(); child.wait(timeout=5)
        raise
    finally: kernel.CloseHandle(handle)



def _port(port):
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Invalid dashboard port.')
    return port


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name == 'nt':
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('127.0.0.1', _port(port)))
        except OSError:
            return False
    return True


def _spawn(arguments):
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True,
                  cwd=str(Path(__file__).resolve().parent.parent))
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs['start_new_session'] = True
    return subprocess.Popen([str(python_executable()), '-X', 'utf8', '-B', '-m', *arguments], **kwargs)


def spawn_restart(old_pid, port):
    return _spawn(['cairn.desktop_launcher', '--wait-restart', str(old_pid), str(_port(port))])


def start_dashboard(port):
    return _spawn(['cairn', 'dashboard', '--port='+str(_port(port)), '--no-browser'])


def process_alive(pid):
    if type(pid) is not int or pid <= 0:
        raise ValueError('Invalid old dashboard process.')
    if os.name == 'nt':
        from ctypes import wintypes as w
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        kernel.OpenProcess.restype = w.HANDLE
        kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        kernel.WaitForSingleObject.restype = w.DWORD
        kernel.CloseHandle.argtypes = [w.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
        if not handle:
            if ctypes.get_last_error() == 87:  # no such process
                return False
            raise OSError('Cannot verify old dashboard exit.')
        try:
            result = kernel.WaitForSingleObject(handle, 0)
            if result not in (0, 258):
                raise OSError('Cannot verify old dashboard exit.')
            return result == 258
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)  # existence probe, never a terminating signal
        return True
    except ProcessLookupError:
        return False


def wait_restart(old_pid, port, *, timeout=120):
    _port(port)
    deadline = time.monotonic() + timeout
    while process_alive(old_pid) or not port_free(port):
        if time.monotonic() >= deadline:
            raise ValueError('Old dashboard or port is still active; no replacement started.')
        time.sleep(.2)
    return start_dashboard(port)


def restart(*, port=7331, stop_workspace=False):
    origin = 'http://127.0.0.1:' + str(_port(port))
    request = urllib.request.Request(origin+'/api/garden/restart',
        data=json.dumps({'stop_workspace':stop_workspace}).encode(),
        headers={'Content-Type':'application/json', 'Origin':origin,
                 'Sec-Fetch-Site':'same-origin', 'X-Cairn-Restart':'1'}, method='POST')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=55) as response:
            value = json.load(response)
            if (response.status != 202 or response.headers.get('X-Cairn-App') != 'garden/1'
                    or value.get('restarting') is not True):
                raise ValueError('Dashboard did not accept a verified restart.')
            return value
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            raise ValueError('Workspace is active or stopping. Use --stop-workspace to confirm a clean stop.') from exc
        raise ValueError('Dashboard refused restart (HTTP '+str(exc.code)+').') from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        # An unresponsive listener is not permission to kill its Workspace.
        # Starting on an occupied port cannot succeed safely.
        if not port_free(port):
            raise ValueError('Dashboard is unresponsive but its port is occupied; no process was killed.')
        start_dashboard(port)
        return {'restarting':True, 'started':True}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Open Cairn as a local desktop app.')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--restart', action='store_true', help='Restart gracefully; never force-kill Workspace.')
    group.add_argument('--wait-restart', nargs=2, type=int, metavar=('OLD_PID','PORT'))
    parser.add_argument('--stop-workspace', action='store_true', help='Confirm a clean Workspace stop before restart.')
    parser.add_argument('--port', type=int, default=7331)
    group.add_argument('--install-shortcut', action='store_true', help='Create/update Cairn.lnk only; no dependency installs.')
    args = parser.parse_args(argv)
    if args.stop_workspace and not args.restart:
        parser.error('--stop-workspace requires --restart')
    try:
        if args.wait_restart: wait_restart(*args.wait_restart)
        elif args.restart: print(json.dumps(restart(port=args.port, stop_workspace=args.stop_workspace)))
        elif args.install_shortcut: print(install_shortcut())
        else: launch()
    except Exception as exc:
        if args.restart or args.wait_restart:
            print('Cairn restart refused: ' + str(exc), file=sys.stderr)
        elif args.install_shortcut:
            print('Cairn shortcut could not be created: ' + str(exc), file=sys.stderr)
        elif os.name == 'nt':
            ctypes.windll.user32.MessageBoxW(None,
                'Cairn could not open the app. Check the Python installation and local dashboard port.',
                'Cairn',0x10)
        return 1
    return 0


if __name__ == '__main__': raise SystemExit(main())
