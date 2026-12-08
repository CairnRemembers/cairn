"""Stdlib portable Core checks; no pytest installation or live vault required."""
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from cairn import workspace_host as host, desktop_launcher as launcher, codex_native as native


class PortableTests(unittest.TestCase):
    def test_tui_origin_exact_pair_and_subagent_exclusion(self):
        self.assertTrue(native.admitted_origin({'originator':'codex-tui','source':'cli'}))
        for source in ('exec','vscode',None,{}):
            self.assertFalse(native.admitted_origin({'originator':'codex-tui','source':source}))
        for key in ('parent_thread_id','parent_session_id','subagent_id'):
            self.assertFalse(native.admitted_origin({'originator':'codex-tui','source':'cli',key:'child'}))

    def test_controller_status_has_no_unverified_url(self):
        value={'state':'RUNNING','boot':'a','child':{'state':'RUNNING','boot':'b','workspace_url':'http://127.0.0.1:54321'}}
        adapter=SimpleNamespace(controller=SimpleNamespace(status=lambda:value,
            backend=SimpleNamespace(origin='http://127.0.0.1:7331')))
        self.assertEqual(host.status(adapter,'http://127.0.0.1:7331')['state'],'UNAVAILABLE')
        value['child']['boot']='a'
        self.assertEqual(host.status(adapter,'http://127.0.0.1:7331')['url'],'http://127.0.0.1:54321/')

    def test_missing_bundle_never_initializes_home(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            with self.assertRaises(FileNotFoundError):
                host.construct('http://127.0.0.1:7331',bundle=root/'missing',home=root,mode='everyday')
            self.assertFalse((root/'.cairn-everyday').exists())

    def test_strict_requires_explicit_local_enrollment(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(host.WorkspaceError):
                host.construct('http://127.0.0.1:7331',home=Path(directory),mode='strict')

    def test_exact_loopback_origin(self):
        self.assertEqual(host.origin('http://127.0.0.1:8123'),'http://127.0.0.1:8123')
        for value in ('http://example.test:8123','http://localhost:8123','http://127.0.0.1:8123/'):
            with self.assertRaises(ValueError):host.origin(value)

    def test_python_exe_only(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ('python.exe','pythonw.exe'):
                p=Path(directory)/name;p.write_bytes(b'inert')
                if name=='python.exe':self.assertEqual(launcher.python_executable(p),p.resolve())
                else:
                    with self.assertRaises(ValueError):launcher.python_executable(p)

    def test_redirect_and_unverified_server_are_refused(self):
        self.assertIsNone(launcher.NoRedirect().redirect_request(None,None,None,None,None,None))
        class Response:
            status=200;url=launcher.URL
            headers=SimpleNamespace(get=lambda key:'wrong',get_content_type=lambda:'text/html')
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch.object(launcher.urllib.request,'build_opener',return_value=SimpleNamespace(open=lambda *a,**k:Response())):
            with self.assertRaises(ValueError):launcher.ready()


if __name__=='__main__':unittest.main()
