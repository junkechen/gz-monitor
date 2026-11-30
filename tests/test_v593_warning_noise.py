# -*- coding: utf-8 -*-
"""v5.93 预警降噪机制测试：分级重构 + 接近限值门控 + 状态机推送。

用户诉求：远离限值不打扰、同状态不重复推、升级/恢复才提醒、低风险降级合并。
"""
import os
import sys
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'src'))

from warning_system import WarningSystem  # noqa: E402
from data_processor import get_warning_level, margin_to_limit  # noqa: E402

ENT = '山东冠洲股份有限公司'


def _ws() -> WarningSystem:
    ws = WarningSystem()
    ws._save_history = lambda: None
    ws.warning_history = []
    return ws


def _data(params):
    return {'1716|' + ENT: {
        'subid': '1716', 'ent_name': ENT, 'subname': '总排口',
        'subtype': '废水', 'params': params,
    }}


class TestWarningLevelGrades(unittest.TestCase):
    """v5.93 分级：未超限不报、接近关注、超限按幅度"""

    TH = {'氨氮': (None, 15.0), 'pH值': (6.0, 9.0)}

    def test_far_silent(self):
        self.assertEqual(get_warning_level(9.0, '氨氮', self.TH), '正常')

    def test_near_yellow(self):
        self.assertEqual(get_warning_level(14.4, '氨氮', self.TH), '黄色预警')

    def test_mild_over_orange(self):
        self.assertEqual(get_warning_level(16.5, '氨氮', self.TH), '橙色预警')

    def test_severe_over_red(self):
        self.assertEqual(get_warning_level(19.0, '氨氮', self.TH), '红色预警')

    def test_lower_bound(self):
        self.assertEqual(get_warning_level(5.8, 'pH值', self.TH), '橙色预警')
        self.assertEqual(get_warning_level(4.5, 'pH值', self.TH), '红色预警')
        self.assertEqual(get_warning_level(8.8, 'pH值', self.TH), '黄色预警')

    def test_no_threshold_silent(self):
        self.assertEqual(get_warning_level(12345.0, '流量', {'流量': 99999.0}), '正常')

    def test_margin_to_limit(self):
        self.assertAlmostEqual(margin_to_limit(9.0, '氨氮', self.TH), 0.4)
        self.assertEqual(margin_to_limit(99999.0, '氨氮', self.TH), 0.0)
        self.assertEqual(margin_to_limit(1.0, '无此参数', self.TH), 999.0)


class TestSameValueGate(unittest.TestCase):
    """同值预警：接近限值才报，远离静默（窗口保留）"""

    TH = {'氨氮': (None, 15.0)}

    def _same_for_minutes(self, ws, value, minutes, th):
        """模拟 value 恒定 minutes 分钟（每分钟一轮）"""
        from config import SAME_VALUE_THRESHOLDS
        self.assertIn('氨氮', SAME_VALUE_THRESHOLDS)
        import time as _t
        base = _t.time() - (minutes + 1) * 60
        ws._same_value_history[(ENT, '总排口', '氨氮')] = __import__(
            'collections').deque(maxlen=500)
        for i in range(minutes + 1):
            ws._same_value_history[(ENT, '总排口', '氨氮')].append(
                (base + i * 60, value))
        ws.check_and_alert(_data([
            {'name': '氨氮(mg/L)', 'code': '311', 'value': value},
        ]), th)

    def test_same_value_far_silent(self):
        """远离限值（5.0/15，余量 67%）同值 4 小时 → 静默"""
        ws = _ws()
        self._same_for_minutes(ws, 5.0, 241, self.TH)
        self.assertEqual(ws._last_realtime_details, [])

    def test_same_value_near_warns(self):
        """接近限值（14.0/15，余量 6.7%≤10%）同值 4 小时 → 黄色预警"""
        ws = _ws()
        self._same_for_minutes(ws, 14.0, 241, self.TH)
        self.assertEqual(len(ws._last_realtime_details), 1)
        self.assertEqual(ws._last_realtime_details[0]['type'],
                         'realtime_samevalue')


class TestRapidChangeGate(unittest.TestCase):
    """急变预警：外推越限或已接近限值才报；远离限值（含下降）静默"""

    TH = {'氨氮': (None, 15.0)}

    def test_rapid_rise_projected_over(self):
        """3→9.1（203%），外推 15.2>15 → 趋势指向越限，须报"""
        ws = _ws()
        ws._last_value[(ENT, '总排口', '氨氮')] = 3.0
        ws.check_and_alert(_data([
            {'name': '氨氮(mg/L)', 'code': '311', 'value': 9.1},
        ]), self.TH)
        self.assertEqual(len(ws._last_realtime_details), 1)
        self.assertEqual(ws._last_realtime_details[0]['type'],
                         'realtime_rapidchange')

    def test_rapid_far_silent(self):
        """2→3.5（75%），外推 5.0 远离限值 15 → 静默"""
        ws = _ws()
        ws._last_value[(ENT, '总排口', '氨氮')] = 2.0
        ws.check_and_alert(_data([
            {'name': '氨氮(mg/L)', 'code': '311', 'value': 3.5},
        ]), self.TH)
        self.assertEqual(ws._last_realtime_details, [])

    def test_rapid_drop_far_silent(self):
        """远离限值时的急剧下降（好事）不报：8→3（限值15）"""
        ws = _ws()
        ws._last_value[(ENT, '总排口', '氨氮')] = 8.0
        ws.check_and_alert(_data([
            {'name': '氨氮(mg/L)', 'code': '311', 'value': 3.0},
        ]), self.TH)
        self.assertEqual(ws._last_realtime_details, [])

    def test_rapid_near_limit_warns_even_without_projection(self):
        """当前已接近限值（14/15 余量 6.7%≤15%）→ 急变即报"""
        ws = _ws()
        ws._last_value[(ENT, '总排口', '氨氮')] = 10.0
        ws.check_and_alert(_data([
            {'name': '氨氮(mg/L)', 'code': '311', 'value': 14.0},  # +40%
        ]), self.TH)
        self.assertEqual(len(ws._last_realtime_details), 1)


class TestHistoryDedupe(unittest.TestCase):
    """预警历史：同 key 同等级 10 分钟内只写一次"""

    TH = {'氨氮': (None, 15.0)}

    def test_persistent_overrun_written_once(self):
        ws = _ws()
        for _ in range(5):  # 模拟连续 5 轮刷新（每轮 1 分钟）同值超标
            ws.check_and_alert(_data([
                {'name': '氨氮(mg/L)', 'code': '311', 'value': 18.0},
            ]), self.TH)
        hist = [h for h in ws.warning_history
                if h.get('type') == 'realtime']
        self.assertEqual(len(hist), 1)


class TestStateMachineRecovery(unittest.TestCase):
    """推送状态机在预警回调侧的行为已由 test_v591_push 覆盖；
    此处验证恢复推送的触发链路（PushService 依赖 detail.level）"""

    TH = {'氨氮': (None, 15.0)}

    def test_level_reset_when_recovered(self):
        ws = _ws()
        ws.check_and_alert(_data([
            {'name': '氨氮(mg/L)', 'code': '311', 'value': 19.0},  # 超幅26.7%>20%
        ]), self.TH)
        self.assertEqual(ws._last_realtime_details[0]['level'], '红色预警')
        # 恢复正常后本轮 detail 为空 → PushService 视为恢复
        ws.check_and_alert(_data([
            {'name': '氨氮(mg/L)', 'code': '311', 'value': 5.0},
        ]), self.TH)
        self.assertEqual(ws._last_realtime_details, [])


if __name__ == '__main__':
    unittest.main()
