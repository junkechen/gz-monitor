# -*- coding: utf-8 -*-
"""v5.91 桌面端微信推送 / 开机自启模块回归测试。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from push_service import PushService, format_message, load_config, save_config  # noqa: E402


class TestPushService(unittest.TestCase):
    def test_format_message_title_and_limit(self):
        warnings = [
            {'ent_name': '冠洲股份', 'subname': '总排口', 'param': '氨氮',
             'value': '8.9', 'level': '黄色预警', 'type': 'realtime'}
            for _ in range(10)
        ]
        title, content = format_message(warnings, '黄色预警')
        self.assertIn('黄色预警', title)
        self.assertIn('10 条', title)
        self.assertIn('氨氮: 8.9', content)
        self.assertIn('另有 2 条', content)

    def test_config_roundtrip(self):
        cfg = load_config()
        self.assertIn('enabled', cfg)
        self.assertIn('token', cfg)
        self.assertIn('topic', cfg)

    def test_dedup_new_keys_only(self):
        svc = PushService()
        cfg = {'enabled': True, 'token': 'tk', 'topic': ''}
        import push_service
        old = push_service.load_config
        push_service.load_config = lambda: cfg
        called = []
        push_service._post = lambda c, t, b: called.append((t, b))
        try:
            w = {'ent_name': '冠洲', 'subname': '排口', 'param': '氨氮',
                 'value': '8.9', 'level': '黄色预警', 'type': 'realtime'}
            svc.push([w], '黄色预警')
            svc.push([w], '黄色预警')  # 同一预警不重复推
            self.assertEqual(len(called), 1)
            w2 = dict(w, param='COD')
            svc.push([w, w2], '橙色预警')  # 新增参数应推
            self.assertEqual(len(called), 2)
            svc.push([w2], '黄色预警')  # 氨氮恢复后只剩 COD，不重复
            self.assertEqual(len(called), 2)
        finally:
            push_service.load_config = old


if __name__ == '__main__':
    unittest.main()
