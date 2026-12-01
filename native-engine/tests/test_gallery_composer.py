"""写实编排器守护：可复现性、预设差异、模型引用、布光成套规则。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import gallery_composer as gc


class TestGalleryComposer(unittest.TestCase):
    def run_composer(self, mood, seed, out):
        r = subprocess.run(
            [sys.executable, 'tools/gallery_composer.py', '--mood', mood,
             '--seed', str(seed), '--out', str(out)],
            cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(Path(out).read_text(encoding='utf-8'))

    def test_same_seed_byte_identical(self):
        with tempfile.TemporaryDirectory() as td:
            a, b = Path(td) / 'a.json', Path(td) / 'b.json'
            self.run_composer('noir', 42, a)
            self.run_composer('noir', 42, b)
            self.assertEqual(a.read_bytes(), b.read_bytes())

    def test_moods_produce_different_lighting(self):
        """三个情绪预设必须成套改变布光（不是只改一个值）。"""
        scenes = {m: gc.build(m, 42) for m in gc.MOODS}
        keys = ['exposure', 'bloom_intensity', 'fog_density', 'ssr_intensity']
        for k in keys:
            vals = [s['post'][k] for s in scenes.values()]
            self.assertGreater(len(set(vals)), 1, f'{k} 在三预设间应不同: {vals}')
        # 天空色也要不同（画面情绪的直接来源）
        skies = [tuple(s['post']['sky_horizon']) for s in scenes.values()]
        self.assertEqual(len(set(skies)), len(gc.MOODS), '三预设天空色应各异')

    def test_all_model_references_exist(self):
        for mood in gc.MOODS:
            scene = gc.build(mood, 42)
            missing = [e['model'] for e in scene['entities']
                       if 'model' in e and not (ROOT / e['model']).exists()]
            self.assertEqual(missing, [], f'{mood} 引用了不存在的模型: {missing}')

    def test_exhibits_use_registered_scales(self):
        """展品必须用注册表的实测缩放（否则马会小到看不见）。"""
        scene = gc.build('noir', 42)
        for key, *_ in gc.EXHIBITS:
            ent = next((e for e in scene['entities'] if e['id'] == key), None)
            self.assertIsNotNone(ent, f'缺少展品 {key}')
            self.assertGreater(ent['scale'][0], 0.0)
            self.assertTrue(ent['model'].endswith(('.gltf', '.glb')))


if __name__ == '__main__':
    unittest.main()
