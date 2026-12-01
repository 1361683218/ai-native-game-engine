"""MCP 编排器工具 + 搜索发现能力守护。

用户要求核心原则：让模型有搜索工具的能力，而不是一股脑全塞给它。
所以这里重点守护"新资产能被按需搜到"和"工具只给摘要不塞全量"。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import mcp_server as m
import engine_catalog as ec


class TestComposerTools(unittest.TestCase):
    def test_search_discovers_new_cc0_assets(self):
        """新导入的 CC0 资产必须能被按需搜到——搜不到等于不存在。"""
        cases = [
            ('哥特雕像', 'gothic_statue'),
            ('青铜鳐鱼', 'bronze_ray_statue'),
            ('风车小镇', 'windmill'),
            ('吊灯', 'Chandelier'),
        ]
        for query, expected in cases:
            r = m.handle_tool('search', {'query': query, 'kind': 'asset', 'limit': 5})
            self.assertTrue(r.get('found'), f'search({query}) 应找到资产')
            ids = [h.get('id', '') for h in r.get('hits', [])]
            self.assertTrue(any(expected.lower() in i.lower() for i in ids),
                            f'search({query}) 应命中 {expected}，实际 {ids}')

    def test_search_rejects_fabricated_asset(self):
        """负向：编造的资产不能被假命中（搜索要有区分度）。"""
        r = m.handle_tool('search', {'query': '水晶塔', 'kind': 'asset'})
        self.assertFalse(r.get('found'), f'编造资产不该命中: {r.get("hits")}')

    def test_catalog_cache_invalidates_on_code_change(self):
        """代码改动（词表扩展）必须让索引缓存失效——否则 AI 无从得知要 force_refresh。"""
        source = ROOT / 'tools' / 'engine_catalog.py'
        text = source.read_text(encoding='utf-8')
        self.assertIn('catalog_code:', text, '签名函数必须纳入代码 mtime')
        before = ec._signature()
        # 模拟代码改动：touch 后签名必须变（缓存自动失效）
        import os
        old_mtime = source.stat().st_mtime
        try:
            os.utime(source, (old_mtime + 100, old_mtime + 100))
            self.assertNotEqual(ec._signature(), before, '代码改动后索引签名应变化')
        finally:
            os.utime(source, (old_mtime, old_mtime))

    def test_composer_presets_is_summary_only(self):
        """发现型工具只给名字+参数摘要，不返回资产清单（省上下文）。"""
        r = m.handle_tool('composer_presets', {})
        self.assertTrue(r.get('ok'))
        self.assertIn('town', r['composers'])
        self.assertIn('gallery', r['composers'])
        text = json.dumps(r, ensure_ascii=False)
        # 不能把资产路径一股脑塞进来
        self.assertNotIn('.gltf', text)
        self.assertNotIn('.glb', text)
        self.assertIn('search', r.get('principle', ''))

    def test_compose_scene_town_and_gallery(self):
        """两个编排器都能通过 MCP 生成可载入的场景。"""
        for composer, extra in [('town', {'houses': 5, 'trees': 5}),
                                ('gallery', {'mood': 'atelier'})]:
            name = f'ut_compose_{composer}'
            r = m.handle_tool('compose_scene', {'composer': composer, 'seed': 11,
                                                'name': name, **extra})
            self.assertTrue(r.get('ok'), f'{composer} 编排失败: {r}')
            self.assertGreater(r['entities'], 3)
            self.assertTrue(r.get('has_camera_path'))
            # 必须能用名字载入（不是逼 AI 猜完整路径）
            back = m.handle_tool('load_scene', {'name': name})
            self.assertTrue(back.get('ok'), f'{composer} 生成后 load_scene(name) 失败: {back}')
    def test_unknown_composer_rejected(self):
        r = m.handle_tool('compose_scene', {'composer': 'nope'})
        self.assertFalse(r.get('ok'))
        self.assertIn('next', r)


if __name__ == '__main__':
    unittest.main()
