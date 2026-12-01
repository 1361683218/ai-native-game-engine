"""程序化场景编排器守护：可复现性 + 模型引用完整性 + 房子拼装规则。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))


class TestTownComposer(unittest.TestCase):
    def run_composer(self, seed, out):
        r = subprocess.run(
            [sys.executable, 'tools/town_composer.py', '--seed', str(seed),
             '--houses', '6', '--trees', '8', '--out', str(out)],
            cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(Path(out).read_text(encoding='utf-8'))

    def test_same_seed_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as td:
            a, b = Path(td) / 'a.json', Path(td) / 'b.json'
            self.run_composer(42, a)
            self.run_composer(42, b)
            self.assertEqual(a.read_bytes(), b.read_bytes(), '同 seed 必须字节一致（可复现）')

    def test_different_seed_changes_layout(self):
        with tempfile.TemporaryDirectory() as td:
            a, b = Path(td) / 'a.json', Path(td) / 'b.json'
            sa, sb = self.run_composer(7, a), self.run_composer(8, b)
            self.assertNotEqual(sa, sb, '不同 seed 应产生不同布局')

    def test_all_model_references_exist(self):
        with tempfile.TemporaryDirectory() as td:
            scene = self.run_composer(42, Path(td) / 's.json')
            missing = [e['model'] for e in scene['entities']
                       if 'model' in e and not (ROOT / e['model']).exists()]
            self.assertEqual(missing, [], f'引用了不存在的模型: {missing}')

    def test_house_has_four_walls_and_roof(self):
        """房子拼装规则守护：4 面墙 + 1 屋顶，墙贴 0.45 平面、y 从 0 起。"""
        with tempfile.TemporaryDirectory() as td:
            scene = self.run_composer(42, Path(td) / 's.json')
            walls = [e for e in scene['entities'] if 'wall' in e.get('model', '')]
            roofs = [e for e in scene['entities'] if 'roof' in e.get('model', '')]
            self.assertGreaterEqual(len(walls), 24, '6 栋房至少 24 面墙')
            self.assertGreaterEqual(len(roofs), 6, '6 栋房至少 6 个屋顶')
            # 墙的 y 必须是 0（实测几何 y∈[0,1]，从地面起）
            self.assertTrue(all(abs(e['position'][1]) < 0.01 for e in walls),
                            '墙必须从地面 y=0 起，否则悬空')
            # 屋顶 y 必须 > 0（盖在墙上）
            self.assertTrue(all(e['position'][1] > 1.0 for e in roofs),
                            '屋顶必须盖在墙顶')


if __name__ == '__main__':
    unittest.main()
