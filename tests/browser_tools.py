"""Discover already provisioned Node Playwright/Chromium; never download tools."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


def browser_tools():
    """Explicit paths fail closed; absent optional tools may skip clean CI hosts."""
    required = os.environ.get('TEST_REQUIRE_BROWSER') == '1'
    module = os.environ.get('TEST_PLAYWRIGHT_MODULE')
    executable = os.environ.get('TEST_CHROMIUM_EXECUTABLE')

    def unavailable(message):
        if required or module or executable:
            pytest.fail(message)
        pytest.skip(message + '; this test never downloads tools.')

    node = shutil.which('node')
    if not node:
        unavailable('Node is not provisioned')
    # Node honors its normal module search and NODE_PATH on every platform.
    probe = r"""
const path = require('node:path');
let entry = process.argv[1];
if (entry) entry = path.resolve(entry);
else for (const name of ['playwright', 'playwright-core']) {
  try { entry = require.resolve(name); break; }
  catch (e) { if (e.code !== 'MODULE_NOT_FOUND') throw e; }
}
if (!entry) process.exit(3);
const {chromium} = require(entry);
console.log(JSON.stringify({module: entry, executable: chromium.executablePath()}));
"""
    result = subprocess.run([node, '-e', probe, module or ''], capture_output=True,
                            text=True, timeout=15)
    if result.returncode == 3 and not module:
        unavailable('Playwright is not provisioned')
    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout)
    if executable:
        assert Path(executable).is_file(), 'TEST_CHROMIUM_EXECUTABLE must name an existing browser'
    else:
        executable = found['executable']
        if not Path(executable).is_file():
            executable = next((p for name in ('chromium', 'chromium-browser',
                               'google-chrome', 'chrome', 'chrome-headless-shell')
                               if (p := shutil.which(name))), None)
        if not executable:
            unavailable('Chromium is not provisioned')
    return node, found['module'], executable
