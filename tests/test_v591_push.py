# -*- coding: utf-8 -*-
"""v5.91 桌面端微信推送 / 开机自启模块回归测试。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from push_service import PushService, format_message, load_config, save_config  # noqa: E402


class TestPushService(unittest.TestCase):
    def setUp(self):
        """v5.95：PushService 状态已落盘，测试用临时文件隔离，避免读到真实状态"""
        import push_service
        tmp = tempfile.mkdtemp()
        self._old_state_path = push_service._state_path
        push_service._state_path = lambda: os.path.join(tmp, 'push_state.json')

    def tearDown(self):
        import push_service
        push_service._state_path = self._old_state_path

    def test_format_message_title_and_limit(self):
        warnings = [
            {'ent_name': '冠洲股份', 'subname': '总排口', 'param': '氨氮',
             'value': '8.9', 'level': '黄色预警', 'type': 'realtime'}
            for _ in range(10)
        ]
        title, content = format_message(warnings, [], '黄色预警')
        self.assertIn('黄色预警', title)
        self.assertIn('10 条', title)
        self.assertIn('氨氮: 8.9', content)
        self.assertIn('另有 2 条', content)

    def test_format_message_recovered_only(self):
        """v5.93：仅恢复时也生成推送（标题为恢复通知）"""
        rec = [{'ent_name': '冠洲', 'subname': '排口', 'param': '氨氮',
                'value': '5.0', 'level': '正常', 'type': 'recovered'}]
        title, content = format_message([], rec, '正常')
        self.assertIn('恢复正常', title)
        self.assertIn('已恢复正常', content)

    def test_config_roundtrip(self):
        cfg = load_config()
        self.assertIn('enabled', cfg)
        self.assertIn('token', cfg)
        self.assertIn('topic', cfg)

    def test_dedup_new_keys_only(self):
        """v5.93 状态机：升级/恢复才推，同级持续与降级不推"""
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
            svc.push([w], '黄色预警')      # 新预警 → 推
            self.assertEqual(len(called), 1)
            svc.push([w], '黄色预警')      # 同级持续 → 不推
            self.assertEqual(len(called), 1)
            w2 = dict(w, param='COD', level='橙色预警')
            svc.push([w, w2], '橙色预警')  # COD 新预警（升级）→ 推
            self.assertEqual(len(called), 2)
            w2y = dict(w2, level='黄色预警')
            svc.push([w2y], '黄色预警')    # COD 降级不推；氨氮消失 → 恢复提醒
            self.assertEqual(len(called), 3)
            self.assertIn('已恢复', called[-1][1])
            svc.push([w2y], '黄色预警')    # 状态稳定 → 不推
            self.assertEqual(len(called), 3)
            wr = dict(w, value='5.0')      # 氨氮重新出现（黄）→ 推
            svc.push([w2y, wr], '黄色预警')
            self.assertEqual(len(called), 4)
        finally:
            push_service.load_config = old


if __name__ == '__main__':
    unittest.main()
