# -*- coding: utf-8 -*-
"""v5.95 桌面端预警提醒对齐 APK v1.6.0 规则的回归测试。

覆盖三块：
1. 声音事件化：首次评估静默采纳 / 仅升级响铃 / 同级与恢复静默
2. 响铃有限化：按等级限定次数（不再无限循环到预警消失）
3. 推送状态持久化：重启不重推 + 全部恢复也能发恢复摘要并清空状态
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

import push_service
from push_service import PushService
from warning_system import WarningSystem


def _detail(ent='冠洲', sub='总排口', param='氨氮', value=16.5, level='橙色预警',
            typ='realtime'):
    return {'ent_name': ent, 'subname': sub, 'param': param, 'value': value,
            'level': level, 'type': typ, 'threshold': '15.0',
            'datetime': '2026-12-01 03:00:00'}


class TestEventDrivenSound(unittest.TestCase):
    """_merge_and_notify 声音触发必须事件化（对齐 APK：仅升级响、恢复静默）"""

    def _ws(self):
        ws = WarningSystem()
        calls = {'start': [], 'stop': 0}
        ws.start_alert = lambda level='黄色预警': calls['start'].append(level)
        ws.stop_alert = lambda: calls.__setitem__('stop', calls['stop'] + 1)
        ws.warning_callback = lambda *a, **k: None
        return ws, calls

    def test_first_eval_adopts_silently(self):
        """启动后首次评估：静默采纳当前预警，不响铃（重启不重放）"""
        ws, calls = self._ws()
        ws._last_realtime_details = [_detail(level='橙色预警')]
        ws._merge_and_notify()
        self.assertEqual(calls['start'], [])
        self.assertEqual(ws._alert_last_order, 2)

    def test_upgrade_rings_once_then_stays_silent(self):
        ws, calls = self._ws()
        ws._last_realtime_details = [_detail(level='黄色预警')]
        ws._merge_and_notify()                        # 首评：黄（静默）
        self.assertEqual(calls['start'], [])
        ws._last_realtime_details = [_detail(level='红色预警')]
        ws._merge_and_notify()                        # 升级：红 → 响
        self.assertEqual(calls['start'], ['红色预警'])
        ws._merge_and_notify()                        # 同级持续 → 不再响
        self.assertEqual(calls['start'], ['红色预警'])

    def test_recovery_silent_then_new_yellow_rings(self):
        ws, calls = self._ws()
        ws._last_realtime_details = [_detail(level='橙色预警')]
        ws._merge_and_notify()                        # 首评：橙（静默）
        ws._last_realtime_details = []
        ws._merge_and_notify()                        # 恢复 → 静默（只停铃）
        self.assertEqual(calls['start'], [])
        self.assertEqual(calls['stop'], 1)
        ws._last_realtime_details = [_detail(level='黄色预警')]
        ws._merge_and_notify()                        # 新预警（0→1 升级）→ 响
        self.assertEqual(calls['start'], ['黄色预警'])

    def test_downgrade_silent(self):
        ws, calls = self._ws()
        ws._last_realtime_details = [_detail(level='红色预警')]
        ws._merge_and_notify()                        # 首评：红（静默）
        ws._last_realtime_details = [_detail(level='黄色预警')]
        ws._merge_and_notify()                        # 降级 → 静默
        self.assertEqual(calls['start'], [])
        self.assertEqual(calls['stop'], 1)

    def test_prediction_only_warning_counts(self):
        """仅预测预警也参与同一套事件化响铃"""
        ws, calls = self._ws()
        ws._last_pred_details = [_detail(level='黄色预警',
                                         typ='prediction_下一小时')]
        ws._merge_and_notify()                        # 首评：黄（静默）
        ws._last_pred_details = [_detail(level='橙色预警',
                                         typ='prediction_下一小时')]
        ws._merge_and_notify()                        # 预测升级 → 响
        self.assertEqual(calls['start'], ['橙色预警'])

    def test_bounded_repeats_table(self):
        self.assertEqual(WarningSystem._ALERT_REPEATS,
                         {'黄色预警': 2, '橙色预警': 4, '红色预警': 8})


class TestPushStatePersistence(unittest.TestCase):
    """推送状态落盘：重启不重推；全部恢复时发恢复摘要并清空状态"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state_file = os.path.join(self.tmp, 'push_state.json')
        self._old = (push_service._state_path, push_service.load_config, push_service._post)
        push_service._state_path = lambda: self.state_file
        push_service.load_config = lambda: {'enabled': True, 'token': 'tk', 'topic': ''}
        self.posted = []
        push_service._post = lambda c, t, b: self.posted.append((t, b))

    def tearDown(self):
        (push_service._state_path, push_service.load_config, push_service._post) = self._old

    def _w(self, level='橙色预警'):
        return {'ent_name': '冠洲', 'subname': '排口', 'param': '氨氮',
                'value': '16.5', 'level': level, 'type': 'realtime'}

    def test_state_persisted_and_not_repushed_after_restart(self):
        PushService().push([self._w()], '橙色预警')
        self.assertTrue(os.path.exists(self.state_file))
        self.assertEqual(len(self.posted), 1)
        self.posted.clear()
        PushService().push([self._w()], '橙色预警')   # 模拟重启后同一预警
        self.assertEqual(self.posted, [])              # 状态已恢复 → 不重推

    def test_all_recovered_summary_and_state_cleared(self):
        svc = PushService()
        svc.push([self._w()], '橙色预警')
        self.posted.clear()
        svc.push([], '正常')                           # 全部恢复（空列表）
        self.assertEqual(len(self.posted), 1)
        title, body = self.posted[0]
        self.assertIn('恢复正常', title)
        self.assertIn('已恢复正常', body)
        with open(self.state_file, 'r', encoding='utf-8') as f:
            self.assertEqual(json.load(f), {})         # 状态已清空
        self.posted.clear()
        svc.push([], '正常')                           # 再次空列表 → 不推
        self.assertEqual(self.posted, [])

    def test_recovered_param_not_repapped_after_restart(self):
        """恢复发生时状态已落盘清空 → 重启后不会把旧预警当新预警重推"""
        PushService().push([self._w()], '橙色预警')
        PushService().push([], '正常')
        self.posted.clear()
        PushService().push([], '正常')
        self.assertEqual(self.posted, [])


if __name__ == '__main__':
    unittest.main()
