# -*- coding: utf-8 -*-
"""v5.94 修复回归测试：阈值 list/tuple 兼容（电脑版预测闪退）。

crash.log 取证（2026-12-01）：
- PRED_UI_ERROR: warning_system.py:536 check_and_alert_predictions
  TypeError: can't multiply sequence by non-int of type 'float'
  （阈值 (lower, upper) 被直接乘 1.03；JSON 回读后为 list）
- REFRESH_UI_ERROR: data_processor.py:1560 get_warning_level
  TypeError: '>' not supported between instances of 'list' and 'int'
  （v5.93 重写只认 tuple，list 落入 else 把整个 list 当上限）
"""
import os
import sys
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'src'))

from warning_system import WarningSystem  # noqa: E402
from data_processor import get_warning_level, margin_to_limit  # noqa: E402


def _ws() -> WarningSystem:
    ws = WarningSystem()
    ws._save_history = lambda: None
    ws.warning_history = []
    return ws


class TestListThresholdGrades(unittest.TestCase):
    """get_warning_level / margin_to_limit 必须兼容 list 阈值（JSON 回读形态）"""

    # tuple 与 list 语义必须完全一致
    TH_TUPLE = {'氨氮': (None, 15.0), 'pH值': (6.0, 9.0)}
    TH_LIST = {'氨氮': [None, 15.0], 'pH值': [6.0, 9.0]}

    def test_list_far_silent(self):
        self.assertEqual(get_warning_level(9.0, '氨氮', self.TH_LIST), '正常')

    def test_list_near_yellow(self):
        self.assertEqual(get_warning_level(14.4, '氨氮', self.TH_LIST), '黄色预警')

    def test_list_mild_over_orange(self):
        self.assertEqual(get_warning_level(16.5, '氨氮', self.TH_LIST), '橙色预警')

    def test_list_severe_over_red(self):
        self.assertEqual(get_warning_level(19.0, '氨氮', self.TH_LIST), '红色预警')

    def test_list_lower_bound(self):
        # 破下限（pH<6）：破幅 (6-4)/6=33% >20% → 红色
        self.assertEqual(get_warning_level(4.0, 'pH值', self.TH_LIST), '红色预警')
        self.assertEqual(get_warning_level(5.0, 'pH值', self.TH_LIST), '橙色预警')

    def test_list_matches_tuple(self):
        for v in (5.0, 9.0, 14.4, 16.5, 19.0):
            for name in ('氨氮', 'pH值'):
                self.assertEqual(
                    get_warning_level(v, name, self.TH_LIST),
                    get_warning_level(v, name, self.TH_TUPLE),
                    f'{name}={v}: list 与 tuple 分级不一致')

    def test_margin_to_limit_list(self):
        # v5.93 门控依赖 margin_to_limit，同样需兼容 list
        self.assertAlmostEqual(
            margin_to_limit(14.0, '氨氮', self.TH_LIST),
            margin_to_limit(14.0, '氨氮', self.TH_TUPLE))
        # 上限 15，值 9 → 余量 (15-9)/15=0.4
        self.assertAlmostEqual(margin_to_limit(9.0, '氨氮', self.TH_LIST), 0.4)
        # 无限值参数 → 999
        self.assertEqual(margin_to_limit(9.0, '无关参数', self.TH_LIST), 999.0)

    def test_mixed_sources(self):
        # 真实场景：默认配置是 tuple，用户自定义经 JSON 回读是 list，混在同 dict
        th = {'氨氮': (None, 15.0), 'pH值': [6.0, 9.0]}
        self.assertEqual(get_warning_level(16.5, '氨氮', th), '橙色预警')
        self.assertEqual(get_warning_level(4.0, 'pH值', th), '红色预警')


class TestPredictionHysteresisListThreshold(unittest.TestCase):
    """check_and_alert_predictions 迟滞逻辑：阈值 list 不再抛 TypeError（crash.log 536 行）"""

    def test_hysteresis_with_list_threshold(self):
        ws = _ws()
        ws._pred_debounce_needed = 1
        items = [{
            'ent_name': 'E', 'subname': '总排口', 'param': '氨氮',
            'predicted': 16.5,           # 已超上限 15.0
            'warning_level': '橙色预警',  # 由 get_warning_level 预先算好
            'pred_type': '下一小时', 'confidence': 0.9,
        }]
        th = {'氨氮': [None, 15.0]}      # JSON 回读形态（旧代码此处炸 TypeError）
        ws.check_and_alert_predictions(items, th)  # 核心断言：不抛 TypeError
        self.assertTrue(ws._last_pred_details)     # 迟滞未压制（16.5 > 15*1.03）
        self.assertEqual(ws._last_pred_details[0]['level'], '橙色预警')

    def test_hysteresis_side_selection(self):
        f = WarningSystem._threshold_side_value
        self.assertEqual(f((None, 15.0), 16.5), 15.0)   # 超上限 → 上限侧
        self.assertEqual(f([6.0, 9.0], 5.0), 6.0)       # 破下限 → 下限侧
        self.assertEqual(f([6.0, 9.0], 8.5), 9.0)       # 贴上限 → 上限侧
        self.assertEqual(f(30.0, 31.0), 30.0)           # 单值阈值原样
        self.assertEqual(f([None, None], 1.0), 0)       # 无数值侧 → 0
        self.assertEqual(f('N/A', 1.0), 0)              # 脏数据 → 0

    def test_predicted_string_tolerated(self):
        ws = _ws()
        ws._pred_debounce_needed = 1
        items = [{
            'ent_name': 'E', 'subname': '总排口', 'param': '氨氮',
            'predicted': '16.5',          # 服务端原值字符串形态
            'warning_level': '橙色预警',
            'pred_type': '下一小时', 'confidence': 0.9,
        }]
        th = {'氨氮': [None, 15.0]}
        ws.check_and_alert_predictions(items, th)  # 不应抛异常
        self.assertTrue(ws._last_pred_details)     # '16.5' 被转成数值后正常入列

    def test_predicted_none_skipped(self):
        ws = _ws()
        ws._pred_debounce_needed = 1
        items = [{
            'ent_name': 'E', 'subname': '总排口', 'param': '氨氮',
            'predicted': None, 'warning_level': '橙色预警',
            'pred_type': '下一小时', 'confidence': 0.9,
        }]
        ws.check_and_alert_predictions(items, {'氨氮': [None, 15.0]})
        self.assertEqual(ws._last_pred_details, [])  # 无法数值化的项跳过


if __name__ == '__main__':
    unittest.main(verbosity=2)
