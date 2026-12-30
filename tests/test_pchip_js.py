"""billing/pchip.js 与权威 fixtures 的交叉验证（通过 node 执行）。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PCHIP_JS = REPO_ROOT / "billing" / "pchip.js"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pchip_cases.json"
TOLERANCE = 1e-9

NODE = shutil.which("node")

RUNNER = """
const fs = require('fs');
require(process.argv[1]);
const cases = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const out = cases.map(c => Pchip.evaluate(c.x, c.y, c.targets));
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(NODE is None, reason="node 不可用，跳过 JS 交叉验证")
def test_pchip_js_matches_fixtures():
    completed = subprocess.run(
        [NODE, "-e", RUNNER, str(PCHIP_JS), str(FIXTURES)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    results = json.loads(completed.stdout)
    cases = json.loads(FIXTURES.read_text(encoding="utf-8"))
    assert len(results) == len(cases)
    for case, actual in zip(cases, results):
        expected = case["expected"]
        assert len(actual) == len(expected)
        for a, b in zip(actual, expected):
            assert abs(a - b) <= TOLERANCE * max(1.0, abs(b)), case["name"]
