"""Global task summary keeps incomplete financial delivery visible."""
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ShopeeMonthlyGlobalStatusTests(unittest.TestCase):
    def test_pending_delivery_only_marks_finished_real_task(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js unavailable")
        script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const summary = { textContent: '' };
global.document = { currentScript: null, getElementById: () => summary };
global.window = { localStorage: { getItem() { return null; } }, location: { href: 'http://localhost/' } };
global.location = { search: '' };
const source = fs.readFileSync(process.argv[1], 'utf8').replace(/\r\n/g, '\n');
vm.runInThisContext(source.replace('    $,\n    api,', '    $,\n    renderGlobalTaskStatus,\n    api,'));
const task = { ok: true, tool: 'shopee_id_monthly_invoice', name: '月度账单',
  status: 'success', result: { status: 'complete', delivery_status: 'pending' } };
for (const delivery_status of ['pending', 'failed', 'partial']) {
  HQYL.renderGlobalTaskStatus({ ...task, result: { ...task.result, delivery_status } });
  assert.equal(summary.textContent, '月度账单财务交付待处理');
}
for (const status of ['running', 'pending']) {
  HQYL.renderGlobalTaskStatus({ ...task, status });
  assert.equal(summary.textContent, '月度账单运行中');
}
HQYL.renderGlobalTaskStatus({ ...task, result: { ...task.result, preview: true } });
assert.equal(summary.textContent, '界面演示 · 未处理真实文件');
HQYL.renderGlobalTaskStatus({ ...task, result: { status: 'complete_with_unavailable', delivery_status: 'success' } });
assert.equal(summary.textContent, '月度账单已完成，可补查税票');
HQYL.renderGlobalTaskStatus({ ...task, tool: 'other' });
assert.equal(summary.textContent, '月度账单已完成');
HQYL.renderGlobalTaskStatus({ ...task, result: { status: 'complete', delivery_status: 'success' } });
assert.equal(summary.textContent, '月度账单已完成');
"""
        result = subprocess.run(
            [node, "-e", script, str(ROOT / "frontend/assets/common.js")],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
