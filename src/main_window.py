# -*- coding: utf-8 -*-
"""
GZ安环监测系统 - 主界面
使用PyQt5实现
"""

import sys
import os
import time
import gc
import json
import logging
import threading
from datetime import datetime, timedelta
from typing import Optional

# ── 日志系统配置 ──────────────────────────────────────────────────────────────
if getattr(sys, 'frozen', False):
    # PyInstaller 打包后：日志写到 EXE 同级 logs/ 目录
    _log_dir = os.path.join(os.path.dirname(sys.executable), "logs")
else:
    _log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
os.makedirs(_log_dir, exist_ok=True)
_log_file = os.path.join(_log_dir, f"gz_monitor_{datetime.now().strftime('%Y%m%d')}.log")

logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.FileHandler(_log_file, encoding='utf-8'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

# v5.78：服务端日数据接口(index=2)可用性（None=未探测 / False=不可用）
# v5.83 更正：该接口并非恒空——v5.78 误判的根因是查询参数带了时间后缀
# （' 00:00'/' 23:59'），日接口只接受裸日期。api_client 已修复，此处
# 探测逻辑保留为防御（万一服务端再度异常，自动降级小时聚合）。
_DAILY_API_AVAILABLE = None


# ── v5.58 自定义基线配置持久化（用户自主设置，独立于预测算法）─────────────
def _baseline_custom_path() -> str:
    """返回自定义基线配置文件路径（data/baseline_custom.json）。"""
    if getattr(sys, 'frozen', False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "data", "baseline_custom.json")


def _get_bl_custom_cfg() -> dict:
    """读取自定义基线配置，损坏/缺失时返回默认（上一天+前10个工作日）。"""
    default = {'use_prev_day': True, 'use_last_n_workdays': 10,
               'use_all_history': False, 'range_enabled': False,
               'range_start': '', 'range_end': ''}
    try:
        p = _baseline_custom_path()
        if not os.path.exists(p):
            return dict(default)
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return dict(default)
        return {
            'use_prev_day': bool(data.get('use_prev_day', default['use_prev_day'])),
            'use_last_n_workdays': max(0, min(60, int(data.get(
                'use_last_n_workdays', default['use_last_n_workdays'])))),
            'use_all_history': bool(data.get('use_all_history', default['use_all_history'])),
            # v5.61：自由时间段基线
            'range_enabled': bool(data.get('range_enabled', False)),
            'range_start': str(data.get('range_start', '') or '')[:19],
            'range_end': str(data.get('range_end', '') or '')[:19],
        }
    except Exception:  # noqa - 配置错误回退默认
        return dict(default)


# ── v5.95 纯 openpyxl/csv 表格写出（替代 pandas.to_excel/to_csv）────────────
# 目的：pandas 仅剩这 3 处导出在用，却让 exe 多背 5.8MB（压缩后）。
# 改用已在包内的 openpyxl + 标准库 csv 后，spec 可 exclude pandas。
def _save_table_to_xlsx(file_path, headers, rows, sheet_name='Sheet1'):
    """把 {列名: 值} 字典列表写为 xlsx（表头第 1 行，数据从第 2 行起）。"""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = (sheet_name or 'Sheet1')[:31]
    for ci, h in enumerate(headers, 1):
        ws.cell(row=1, column=ci, value=h)
    for ri, r in enumerate(rows, 2):
        for ci, h in enumerate(headers, 1):
            v = r.get(h, '')
            ws.cell(row=ri, column=ci, value=v if v is not None else '')
    wb.save(file_path)


def _save_table_to_csv(file_path, headers, rows):
    """把 {列名: 值} 字典列表写为 csv（utf-8-sig，Excel 可直接打开）。"""
    import csv
    with open(file_path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(headers)
        for r in rows:
            w.writerow([r.get(h, '') if r.get(h, '') is not None else ''
                        for h in headers])


def _union_headers(dict_rows):
    """按首次出现顺序合并字典列表的全部键（列对齐语义与 pd.DataFrame 一致）。"""
    headers = []
    seen = set()
    for r in dict_rows:
        if isinstance(r, dict):
            for k in r.keys():
                if k not in seen:
                    seen.add(k)
                    headers.append(k)
    return headers


def _save_bl_custom_cfg(cfg: dict) -> None:
    """保存自定义基线配置到磁盘。"""
    try:
        p = _baseline_custom_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
    except Exception:  # noqa - 保存失败静默
        pass


def log_performance(func):
    """性能日志装饰器：记录函数执行时间"""
    def wrapper(*args, **kwargs):
        start = time.time()
        result = func(*args, **kwargs)
        elapsed = time.time() - start
        if elapsed > 1.0:  # 超过1秒才记录
            logger.info(f"[PERF] {func.__name__} 耗时 {elapsed:.2f}秒")
        return result
    return wrapper

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QTabWidget, QLabel, QLineEdit, QPushButton, QComboBox, QTableWidget,
    QTableWidgetItem, QListWidget, QListWidgetItem, QHeaderView, QGroupBox, QFormLayout, QMessageBox,
    QDateEdit, QTimeEdit, QDateTimeEdit, QFileDialog, QSplitter, QFrame, QScrollArea,
    QDialog, QDialogButtonBox, QSpinBox, QCheckBox, QProgressBar,
    QMenuBar, QMenu, QSizePolicy, QSystemTrayIcon, QAction
)
from PyQt5.QtCore import Qt, QTimer, QDate, QTime, QDateTime, pyqtSignal, QThread
from PyQt5.QtGui import QColor, QFont, QIcon, QPixmap, QPainter, QImage

from multi_account_api import GZMultiAccountClient, GZApiClient
from account_manager import load_accounts, save_accounts, load_warn_thresholds, save_warn_thresholds
from data_processor import (
    parse_realtime_data, parse_history_data, predict_hour_value,
    predict_next_hour_value, predict_day_average, predict_future_hours,
    get_display_params_for_sub, filter_params_for_display,
    is_water_sub, is_gas_sub, get_subtype_code, CODE_TO_NAME,
    get_intervention_state_machine, merge_corrected_data_into_grouped,
    classify_data_state
)
from warning_system import WarningSystem, PredictionWarning
from chart_widget import ChartWidget
from abnormal_scanner import AbnormalStore, scan_all, ALL_TYPES
from config import (COLORS, WATER_DISPLAY_PARAMS, GAS_DISPLAY_PARAMS, RIGHT_AXIS_PARAMS,
                    HISTORY_TTL, HISTORY_INDEX, SERIES_CAP, FIG_DPI, THROTTLE_MS, EMPTY_PLACEHOLDER,
                    APP_RELEASE_VERSION)
from refresh_utils import TableDiff, classify_axis
from history_fetch_worker import HistoryFetchWorker, make_history_cache_key
from pred_param_selector import ParamPickerPanel
import traceback

# 教学引导版本号：变更引导内容后递增此值，并结合 app_info.onboarding_version
# 可强制已看过旧版引导的用户重看新版本。
ONBOARDING_VERSION = 2


# ── 后台预测线程 ──────────────────────────────────────────────────────────────
class PredictionWorker(QThread):
    """
    在后台线程中执行预测计算（API调用 + 预测算法），完成时通过信号传递结果，
    避免在主线程执行导致UI冻结。
    """
    prediction_done = pyqtSignal(list)  # 预测完成后发送全量结果列表

    def __init__(self, grouped_data, multi_client, prediction_horizon,
                 prediction_params, pred_type, thresholds,
                 sub_itemcodes_cache, api_data_cache, thresholds_cache,
                 get_subtype_code_fn, is_water_sub_fn,
                 code_to_name_map, intervention_sm=None,
                 get_sub_itemcodes_fn=None, daily_forecast_days=7,
                 cache_lock=None, baseline_mode='auto'):
        super().__init__()
        self.grouped_data = grouped_data
        self.multi_client = multi_client
        self.prediction_horizon = prediction_horizon
        self.prediction_params = prediction_params
        self.pred_type = pred_type
        self.thresholds = thresholds
        self._sub_itemcodes_cache = sub_itemcodes_cache
        self._api_data_cache = api_data_cache
        self._thresholds_cache = thresholds_cache
        self._get_subtype_code = get_subtype_code_fn
        self._is_water_sub = is_water_sub_fn
        self._code_to_name_map = code_to_name_map
        self._intervention_sm = intervention_sm
        self._get_sub_itemcodes = get_sub_itemcodes_fn
        self._cache_lock = cache_lock
        # v5.46：日排放量预测的未来天数
        self.daily_forecast_days = daily_forecast_days
        # v5.58：日排放量预测的基线方式（auto/prev_day/last_10_workdays/all_history/custom）
        self._baseline_mode = baseline_mode or 'auto'
        # v5.47：日排放量预测被跳过的原因（供 UI 提示，避免"无结果却不知为何"）
        self.daily_skip_reasons = []

    # ── v5.47：历史查询兼容层 ────────────────────────────────────────────
    @staticmethod
    def _query_history_safe(client, subid, subtype, codes, start, end,
                            index=1, use_corrected=False, page=1, rows=1000):
        """
        安全调用 client.query_history，屏蔽两个实现的签名差异。

        仓库里存在两份 query_history：
          api_client.py          (subid, subtype, codes, start, end, index, use_corrected)
          multi_account_api.py   (subid, subtype, codes, start, end, index, page, rows, use_corrected)

        两者第 7/8 个位置参数含义不同。此前用位置参数传 use_corrected，
        在多账号 client 上会被当成 page（False→page=0），导致服务端分页异常、
        只返回 0~2 行，表现为"日排放量预测无数据"。
        这里统一改为按名字传参，并按实际签名裁剪不支持的参数。
        """
        import inspect

        fn = client.query_history
        kwargs = {'index': index, 'use_corrected': use_corrected}

        try:
            params = inspect.signature(fn).parameters
            if 'page' in params:
                kwargs['page'] = page
            if 'rows' in params:
                kwargs['rows'] = rows
        except (TypeError, ValueError):
            # 拿不到签名时保守处理：按最小参数集调用
            pass

        try:
            return fn(subid, subtype, codes, start, end, **kwargs)
        except TypeError:
            # 兼容只接受最小签名的实现
            return fn(subid, subtype, codes, start, end,
                      index=index, use_corrected=use_corrected)

    @staticmethod
    def _aggregate_hour_rows_to_daily(hour_rows):
        """
        把小时数据行按日期聚合成日均值行（日数据缺失时的兜底数据源）。

        返回结构与日数据一致：每行含 'DateTime'(yyyy-MM-dd) 与各 val_<code> 均值。
        """
        from collections import defaultdict
        import re

        groups = defaultdict(list)
        for r in hour_rows or []:
            m = re.match(r'(\d{4}-\d{2}-\d{2})', str(r.get('DateTime', '')))
            if not m:
                continue
            groups[m.group(1)].append(r)

        out = []
        for day in sorted(groups.keys()):
            rows = groups[day]
            agg = {'DateTime': day}
            # 收集该日出现过的所有 val_* 键
            val_keys = set()
            for r in rows:
                for k in r.keys():
                    if k.startswith('val_'):
                        val_keys.add(k)
            for vk in val_keys:
                vals = []
                for r in rows:
                    v = r.get(vk)
                    if v in (None, '', '--'):
                        continue
                    try:
                        vals.append(float(v))
                    except (ValueError, TypeError):
                        pass
                agg[vk] = (sum(vals) / len(vals)) if vals else None
            # v5.60：按日汇总排放量 emis_{code} = Σ(小时浓度×小时累计流量)/分母。
            # 注意流量是期间累计量，日均值无物理意义；排放量必须逐小时累加。
            from param_units import (
                is_concentration_param, calc_emission_mass, FLOW_CODES,
                extract_emission_mass,
            )
            _day_flow_code = None
            for vk in sorted(val_keys):
                if vk[4:] in FLOW_CODES:
                    _day_flow_code = vk[4:]
                    break
            if _day_flow_code:
                # v5.66：当日总流量 = Σ 逐时流量（m³）。
                # 小时数据里 val_flow 是"该小时通过量"，日均值没有物理意义；
                # 计算限值封顶/预警反推必须用**当日累计流量**，否则会低估 24 倍，
                # 导致预测被错误封顶、浓度反推虚高误报红色预警。
                _flow_total = 0.0
                for r in rows:
                    try:
                        _fv = float(r.get(f'val_{_day_flow_code}'))
                    except (ValueError, TypeError):
                        continue
                    if _fv > 0:
                        _flow_total += _fv
                if _flow_total > 0:
                    agg[f'flowsum_{_day_flow_code}'] = _flow_total
                for vk in sorted(val_keys):
                    _c = vk[4:]
                    if _c == _day_flow_code or not is_concentration_param(_c):
                        continue
                    _total = 0.0
                    _valid_h = 0
                    _srv_hits = 0
                    for r in rows:
                        # v5.79：服务端小时行自带「排放量(kg)」时优先采用——
                        # 官网该值按分钟积分（短时峰值远超小时均值×流量的结果），
                        # 自行按小时重算会显著低估（实测 11 时 0.902 vs 0.1155）。
                        _m = extract_emission_mass(r, _c, _day_flow_code)
                        if _m is not None:
                            _srv_hits += 1
                        else:
                            _m = calc_emission_mass(
                                r.get(vk), r.get(f'val_{_day_flow_code}'), _c)
                        if _m is not None:
                            _total += _m
                            _valid_h += 1
                    agg[f'emis_{_c}'] = _total if _total > 0 else None
                    # v5.77：记录该天有效小时数——整天/大半天缺数时不能把
                    # 排放量当作 0 计入日均（否则会把基准拉低）
                    agg[f'hours_{_c}'] = _valid_h
                    # 记录取值来源，便于在日志中核对是否命中服务端排放量
                    agg[f'emis_src_{_c}'] = 'server' if _srv_hits else 'calc'
            out.append(agg)
        return out

    @staticmethod
    def _extract_flow_value(rows, code_list):
        """
        从历史/实时数据行中提取该排口的期间累计流量（m³）。

        排放量 = 实测浓度 × 期间累计流量（kg），而接口只返回浓度，
        故需在此取流量。取**最新**一个非空 val_{flow} 值
        （rows 按时间升序，故从尾部取）。

        Returns:
            (flow_value, flow_code)：任一为空表示无法计算排放量
        """
        from param_units import find_flow_code, pick_flow_code
        # v5.63：优先按数据可用性选流量 code（492/494/495 可能只有一个有值）
        flow_code = pick_flow_code(rows, code_list) or find_flow_code(code_list)
        if not flow_code or not rows:
            return None, flow_code
        for r in reversed(list(rows)):
            v = r.get(f'val_{flow_code}')
            if v in (None, '', '--'):
                continue
            try:
                return float(v), flow_code
            except (ValueError, TypeError):
                continue
        return None, flow_code

    def run(self):
        """后台线程执行：遍历所有排放口，执行预测，返回全量预测结果"""
        import time as _time
        import traceback

        def _get_cached(sub_key, ttl, fetch_fn, *args, **kwargs):
            now = _time.time()
            lock = getattr(self, '_cache_lock', None)
            if lock:
                lock.acquire()
            try:
                entry = self._api_data_cache.get(sub_key)
                if entry is not None:
                    ts, data = entry
                    if now - ts < ttl:
                        return data
            finally:
                if lock:
                    lock.release()
            data = fetch_fn(*args, **kwargs)
            if lock:
                lock.acquire()
            try:
                self._api_data_cache[sub_key] = (now, data)
            finally:
                if lock:
                    lock.release()
            return data

        all_predictions = []
        self.daily_skip_reasons = []
        total_subs = len(self.grouped_data)
        logger.debug(f"[PRED_WORKER] 开始预测，共 {total_subs} 个排放口，类型: {self.pred_type}")
        
        for unique_key, sub_data in self.grouped_data.items():
            subid = sub_data.get('subid', unique_key)
            sub_type = sub_data.get('subtype', '')
            subtype_code = self._get_subtype_code(sub_type)
            subname = sub_data.get('subname', '')
            ent_name = sub_data.get('ent_name', '')

            # 尝试两种键格式获取监测项目代码
            cache_key_tuple = (subid, subname, subtype_code)
            cache_key_str = f"{subid}_{subtype_code}"
            lock = getattr(self, '_cache_lock', None)
            if lock:
                lock.acquire()
            try:
                codes = (self._sub_itemcodes_cache.get(cache_key_tuple)
                         or self._sub_itemcodes_cache.get(cache_key_str))
            finally:
                if lock:
                    lock.release()

            # 如果缓存中没有，尝试主动获取
            if not codes and self._get_sub_itemcodes:
                try:
                    logger.debug(f"[PRED_WORKER] {subname}: 缓存中无监测项目代码，尝试获取...")
                    codes = self._get_sub_itemcodes(subid, subname, subtype_code)
                    if codes:
                        # 更新缓存
                        if lock:
                            lock.acquire()
                        try:
                            self._sub_itemcodes_cache[cache_key_str] = codes
                        finally:
                            if lock:
                                lock.release()
                        logger.debug(f"[PRED_WORKER] {subname}: 成功获取监测项目代码: {codes}")
                    else:
                        logger.debug(f"[PRED_WORKER] {subname}: 获取监测项目代码返回空")
                except Exception as e:
                    logger.warning(f"[PRED_WORKER] {subname}: 获取监测项目代码失败: {e}")
                    import traceback
                    logger.warning(f"[PRED_WORKER] 详细错误: {traceback.format_exc()}")
            
            if not codes:
                logger.debug(f"[PRED_WORKER] {subname}: 无监测项目代码，尝试从当前排放口数据提取...")
                # 备用方案：从当前排放口 sub_data 的 params 中直接提取 code
                codes_set = set()
                for p in sub_data.get('params', []) or []:
                    c = p.get('code')
                    if c is not None:
                        try:
                            codes_set.add(str(int(float(c))))
                        except (ValueError, TypeError):
                            codes_set.add(str(c))
                if codes_set:
                    codes = ','.join(sorted(codes_set, key=lambda x: int(x) if x.isdigit() else 0))
                    logger.debug(f"[PRED_WORKER] {subname}: 从sub_data提取codes: {codes}")
                else:
                    logger.debug(f"[PRED_WORKER] {subname}: 无监测项目代码，跳过")
                    logger.debug(f"[PRED_WORKER] 可用键: {list(self._sub_itemcodes_cache.keys())[:5]}...")
                    continue

            code_list = [c.strip() for c in codes.split(',') if c.strip()]
            code_to_name = {code: self._code_to_name_map.get(code, code) for code in code_list}
            logger.debug(f"[PRED_WORKER] {subname}: 监测项目 {code_list}")

            # 本排放口是否存在命中「用户选中预测参数」的监测项。
            # 用于修复：当用户只勾选标准污染物（二氧化硫/氮氧化物/颗粒物等）时，
            # 鼎鑫/冠锌这类纯 VOCs/流量监测口（参数全是非标准项）不会被整口静默丢弃。
            if self.prediction_params:
                port_has_match = any(
                    nm in self.prediction_params for nm in code_to_name.values())
            else:
                port_has_match = False

            client_info = self.multi_client.get_client_by_subid(subid)
            if not client_info:
                logger.debug(f"[PRED_WORKER] {subname}: 无客户端信息，跳过")
                continue
            client = client_info["client"]

            try:
                is_water = self._is_water_sub(sub_type)
                # 判断是否为热电厂——热电厂使用折算数据(showUpload=1)，其他企业使用实测数据
                use_corrected = '热电' in ent_name
                if use_corrected:
                    logger.debug(f"[PRED_WORKER] {ent_name}/{subname}: 热电厂，使用折算数据")
                logger.debug(f"[PRED_WORKER] {subname}: 类型={'废水' if is_water else '废气'}")
                
                if "小时数据预测" in self.pred_type:
                    if is_water:
                        # 废水：只获取一种数据
                        cache_key = f"{subid}_today_hour_{codes}"
                        result = _get_cached(cache_key, 55,
                                             client.get_today_hour_data, subid, subtype_code, codes,
                                             False)
                        rows = result.get('rows', [])
                        corrected_rows = []
                    else:
                        # 废气：热电厂同时获取实测和折算数据，其他只获取实测数据
                        if use_corrected:
                            # 热电厂：同时获取实测和折算
                            cache_key_actual = f"{subid}_minute_{codes}"
                            cache_key_corrected = f"{subid}_minute_{codes}_corrected"
                            result_actual = _get_cached(cache_key_actual, 40,
                                                        client.get_minute_data_current_hour, subid, subtype_code, codes,
                                                        False)
                            result_corrected = _get_cached(cache_key_corrected, 40,
                                                           client.get_minute_data_current_hour, subid, subtype_code, codes,
                                                           True)
                            rows = result_actual.get('rows', [])
                            corrected_rows = result_corrected.get('rows', [])
                        else:
                            # 非热电厂：只获取实测数据
                            cache_key = f"{subid}_minute_{codes}"
                            result = _get_cached(cache_key, 40,
                                                client.get_minute_data_current_hour, subid, subtype_code, codes,
                                                False)
                            rows = result.get('rows', [])
                            corrected_rows = []
                    horizon = self.prediction_horizon

                    for code in code_list:
                        param_name = code_to_name.get(code, code)
                        if self.prediction_params and param_name not in self.prediction_params:
                            # 若该排放口存在其它命中选中项的参数，则仅跳过本参数；
                            # 若整口零命中（如鼎鑫纯 VOCs/流量监测口），仍预测其全部参数，
                            # 避免整口被静默丢弃导致用户看不到该排放口。
                            if port_has_match:
                                logger.debug(f"[PRED_WORKER] {subname}/{param_name}: 不在预测参数列表中，跳过")
                                continue
                        val_key = f"val_{code}"
                        
                        # 对于热电厂废气，使用折算数据预测，同时记录实测数据
                        if use_corrected and corrected_rows:
                            # 热电厂：使用折算数据进行预测
                            # 尝试多种可能的折算字段名
                            def get_corrected_value(row, code):
                                """从行数据中获取折算值，尝试多种字段名"""
                                for key in [f'cvt_{code}', f'Corrected_{code}', f'val_{code}', 'Cvt', 'Corrected', 'cvt']:
                                    val = row.get(key)
                                    if val is not None and val != '':
                                        try:
                                            return float(val)
                                        except (ValueError, TypeError):
                                            pass
                                return None
                            
                            corrected_values = []
                            for r in corrected_rows:
                                cvt_val = get_corrected_value(r, code)
                                if cvt_val is not None and cvt_val != 0:
                                    corrected_values.append(cvt_val)
                            
                            actual_values = []
                            for r in rows:
                                val = r.get(val_key)
                                if val is not None and val != '':
                                    try:
                                        actual_values.append(float(val))
                                    except (ValueError, TypeError):
                                        pass
                            
                            if corrected_values:
                                # IQR 异常值过滤
                                if len(corrected_values) >= 4:
                                    sv = sorted(corrected_values)
                                    q1 = sv[len(sv) // 4]
                                    q3 = sv[3 * len(sv) // 4]
                                    iqr = q3 - q1
                                    lo = q1 - 3.0 * iqr
                                    hi = q3 + 3.0 * iqr
                                    inp = [v for v in corrected_values if lo <= v <= hi]
                                    input_values = inp if inp else corrected_values
                                else:
                                    input_values = corrected_values
                                
                                # 记录实测数据用于显示
                                has_actual_data = len(actual_values) > 0
                                logger.debug(f"[PRED_WORKER] {subname}/{param_name}: 热电厂，使用折算数据预测 ({len(input_values)}点)，实测数据({len(actual_values)}点)")
                            else:
                                logger.debug(f"[PRED_WORKER] {subname}/{param_name}: 热电厂无折算数据，跳过")
                                continue
                        else:
                            # 非热电厂或废水：使用实测数据
                            raw_values = [float(r.get(val_key)) for r in rows
                                          if r.get(val_key) not in (None, '', 0)]
                            logger.debug(f"[PRED_WORKER] {subname}/{param_name}: 获取到 {len(raw_values)} 个有效数据点")
                            if not raw_values:
                                logger.debug(f"[PRED_WORKER] {subname}/{param_name}: 无有效数据，跳过")
                                continue
                            
                            # IQR 异常值过滤
                            if len(raw_values) >= 4:
                                sv = sorted(raw_values)
                                q1 = sv[len(sv) // 4]
                                q3 = sv[3 * len(sv) // 4]
                                iqr = q3 - q1
                                lo = q1 - 3.0 * iqr
                                hi = q3 + 3.0 * iqr
                                inp = [v for v in raw_values if lo <= v <= hi]
                                input_values = inp if inp else raw_values
                            else:
                                input_values = raw_values
                            has_actual_data = False

                        if is_water:
                            from data_processor import predict_day_average, get_warning_level as _gwl2
                            day_res = predict_day_average(input_values, with_trend=True)
                            day_pred = day_res.get('predicted')
                            future_seq = []
                            for offset, label in [(0, '当前小时'), (1, '+1小时'),
                                                   (2, '+2小时'), (3, '+3小时')][:horizon + 1]:
                                future_seq.append({
                                    'hour_offset': offset, 'label': label,
                                    'predicted': day_pred,
                                    'confidence': round(day_res.get('confidence', 0) * (0.85 ** offset), 2),
                                    'trend': day_res.get('trend', 'stable'),
                                    'trend_rate': 0,
                                    'data_points': day_res.get('data_points', 0),
                                    'data_completeness': day_res.get('data_completeness', 0),
                                })
                        else:
                            # ── 干预状态机判断（替代简单的 already_warned）────────────
                            # 根据最近数据趋势自动识别干预状态，而非仅看当前是否超标
                            cur_mean = sum(input_values) / len(input_values) if input_values else 0
                            threshold = self.thresholds.get(param_name, 0) if param_name in self.thresholds else 0
                            # v5.62：阈值可能是 (下限, 上限) 元组，必须取上限后再比较，
                            # 否则 tuple > int 抛 TypeError，整个排放口预测被跳过
                            if isinstance(threshold, (tuple, list)):
                                threshold = threshold[1] if len(threshold) > 1 else threshold[0]
                            try:
                                threshold = float(threshold)
                            except (TypeError, ValueError):
                                threshold = 0

                            # 更新干预状态机，获取干预参数
                            if cur_mean > 0 and threshold > 0:
                                import time
                                intervention_params = self._intervention_sm.update(
                                    subname=subname,
                                    param=param_name,
                                    cur_value=cur_mean,
                                    threshold=threshold,
                                    current_time=time.time()
                                )
                            else:
                                intervention_params = None

                            from data_processor import predict_future_hours as _pfh
                            future_seq = _pfh(input_values, horizon=horizon,
                                            intervention_params=intervention_params,
                                            accumulate_feedback=True,
                                            apply_correction=True,
                                            horizon_type='小时')

                        level_order = {"正常": 0, "黄色预警": 1, "橙色预警": 2, "红色预警": 3}
                        max_level = "正常"
                        for fh in future_seq:
                            fval = fh.get('predicted')
                            if fval is None:
                                continue
                            lv = self._get_wl(fval, param_name, self.thresholds)
                            if level_order.get(lv, 0) > level_order.get(max_level, 0):
                                max_level = lv
                        if input_values and param_name in self.thresholds:
                            cur_avg = sum(input_values) / len(input_values)
                            cur_actual = self._get_wl(cur_avg, param_name, self.thresholds)
                            if cur_actual == "正常" and max_level == "红色预警":
                                max_level = "橙色预警"
                                for fh in future_seq:
                                    if fh.get('predicted') is not None:
                                        lv = self._get_wl(fh['predicted'], param_name, self.thresholds)
                                        if lv == "红色预警":
                                            fh['warning_level_cap'] = "橙色预警"

                        cur_item = future_seq[0] if future_seq else {}
                        # v5.49：流量值用于预测排放量计算（浓度×流量）
                        _flow_val, _flow_code = self._extract_flow_value(rows, code_list)
                        all_predictions.append({
                            'ent_name': ent_name, 'subname': subname,
                            'param': param_name,
                            'cur_pred': cur_item.get('predicted'),
                            'future_preds': future_seq,
                            'trend': cur_item.get('trend', 'stable'),
                            'trend_rate': cur_item.get('trend_rate', 0),
                            'confidence': cur_item.get('confidence', 0),
                            'data_points': cur_item.get('data_points', 0),
                            'warning_level': max_level,
                            'is_warning': max_level != "正常",
                            'pred_type': '小时预测',
                            'predicted': cur_item.get('predicted'),
                            'flow_value': _flow_val,
                            'flow_code': _flow_code,
                            'use_corrected': use_corrected,  # 标记是否使用折算数据
                            'is_thermal_power': use_corrected and not is_water,  # 标记是否为热电厂废气
                        })
                elif "日排放量预测" in self.pred_type:
                    # ── v5.46 新增：日污染物排放量预测 ─────────────────────
                    # 数据源：拉取最近 N 天的「日数据」(index=2)，逐参数做加权趋势外推。
                    # 与「当日均值预测」的区别：后者基于当天小时数据内推当日均值，
                    # 前者基于历史每日排放量外推未来若干天的每日排放量。
                    from datetime import datetime as _dt, timedelta as _td
                    days_back = max(30, self.daily_forecast_days * 2)
                    # v5.61：自定义基准若指定了历史时段，查询窗口需覆盖起始日
                    if self._baseline_mode == 'custom':
                        try:
                            _bl = _get_bl_custom_cfg()
                            if _bl.get('range_enabled') and _bl.get('range_start'):
                                _rs = _dt.strptime(_bl['range_start'][:16],
                                                   '%Y-%m-%d %H:%M')
                                _need = (_dt.now() - _rs).days + 3
                                days_back = max(days_back, min(366, _need))
                                logger.debug(
                                    f"[PRED_WORKER] 自定义时段基线，历史窗口扩至 {days_back} 天")
                        except Exception:  # noqa - 配置异常用默认窗口
                            pass
                    _end = _dt.now()
                    _start = _end - _td(days=days_back)
                    _start_str = _start.strftime('%Y-%m-%d 00:00')
                    _end_str = _end.strftime('%Y-%m-%d 23:59')

                    # v5.83 更正：index=2 日接口可用（v5.78 误判为恒空，根因是
                    # 查询参数带时间后缀；api_client 现已剥离后缀，传裸日期）。
                    # 探测逻辑保留为防御：万一服务端返回空，降级小时聚合。
                    global _DAILY_API_AVAILABLE
                    rows = []
                    daily_source = '日数据'
                    if _DAILY_API_AVAILABLE is False:
                        logger.debug(
                            f"[PRED_WORKER] {subname}: 已知日数据接口不可用，"
                            f"跳过 index=2 查询")
                    else:
                        # 日数据缓存 TTL 较长（10 分钟）：日数据不会分钟级变化
                        cache_key = f"{subid}_daily_{days_back}_{codes}{'_corrected' if use_corrected else ''}"
                        result = _get_cached(
                            cache_key, 600,
                            lambda *a, **kw: self._query_history_safe(client, *a, **kw),
                            subid, subtype_code, codes, _start_str, _end_str,
                            index=2, use_corrected=use_corrected, page=1, rows=1000)
                        rows = result.get('rows', []) or []
                        if not rows and _DAILY_API_AVAILABLE is None:
                            _DAILY_API_AVAILABLE = False
                            logger.info(
                                "[PRED_WORKER] 服务端日数据接口(index=2)返回空，"
                                "本运行期改用小时数据聚合（官网日数据可通过"
                                "「导入官网日数据」功能直接采用）")

                    # ── v5.47 兜底：日数据为空/不足时，用小时数据聚合为日均值 ──
                    # 部分排口（尤其 VOCs/废水）服务端不落日数据，仅有小时数据。
                    # 若直接放弃会表现为"无预测结果"，这里降级聚合以保证功能可用。
                    if len(rows) < 3:
                        hour_result = _get_cached(
                            f"{subid}_hour_{days_back}_{codes}{'_corrected' if use_corrected else ''}",
                            300,
                            lambda *a, **kw: self._query_history_safe(client, *a, **kw),
                            subid, subtype_code, codes, _start_str, _end_str,
                            index=1, use_corrected=use_corrected, page=1, rows=5000)
                        hour_rows = hour_result.get('rows', []) or []
                        if hour_rows:
                            rows = self._aggregate_hour_rows_to_daily(hour_rows)
                            daily_source = '小时数据聚合'
                            logger.debug(
                                f"[PRED_WORKER] {subname}: 日数据不足，"
                                f"改用小时数据聚合得到 {len(rows)} 天")

                    if not rows:
                        self.daily_skip_reasons.append(
                            f"{subname}：无日数据（服务端未返回历史记录）")
                        logger.debug(f"[PRED_WORKER] {subname}: 无日数据，跳过日排放量预测")
                        continue
                    # 服务端可能返回乱序，统一按时间升序排列（外推依赖时间顺序）
                    rows = sorted(rows, key=lambda r: str(r.get('DateTime', '')))

                    horizon_days = self.daily_forecast_days
                    from data_processor import (
                        predict_daily_emission, forecast_daily_dates,
                        get_warning_level as _gwl4,
                    )
                    from param_units import (
                        is_concentration_param, find_flow_code,
                        calc_emission_mass, extract_emission_mass,
                        get_concentration_divisor, pick_flow_code,
                    )
                    future_dates = forecast_daily_dates(horizon_days)
                    # v5.60：排放量计算的流量参数（日累计 m³）
                    # v5.63：按数据可用性挑选，避免选中无值的 492 导致 0 天数据
                    flow_code = pick_flow_code(rows, code_list) or find_flow_code(code_list)

                    for code in code_list:
                        param_name = code_to_name.get(code, code)
                        if self.prediction_params and param_name not in self.prediction_params:
                            if port_has_match:
                                continue
                        # v5.60：日排放量预测只针对浓度类污染物（SO2/NOx/颗粒物/
                        # VOCs/COD/氨氮等），排除含氧量/流量/流速/烟温/烟压/
                        # 湿度/水温/pH 等过程参数——这些参数没有"排放量"概念。
                        if not is_concentration_param(code):
                            continue
                        if not flow_code:
                            self.daily_skip_reasons.append(
                                f"{subname}/{param_name}：该排口无流量参数，无法计算排放量")
                            continue

                        val_key = f"val_{code}"
                        emis_key = f"emis_{code}"
                        daily_values = []   # 每日排放量（kg）
                        daily_dates = []
                        daily_flows = []    # 每日累计流量（用于预警反推浓度）
                        daily_hours = []    # v5.77：每日有效小时数（小时聚合来源）
                        _emis_src = set()   # v5.79：排放量取值来源（server/calc）
                        for r in rows:
                            # 排放量取值优先级：
                            #   1) 小时聚合行已按日汇总的 emis_{code}（Σ小时排放）
                            #   2) 服务端排放量字段（extract_emission_mass）
                            #   3) 日浓度 × 日累计流量 换算
                            mass = None
                            if daily_source == '小时数据聚合':
                                raw_m = r.get(emis_key)
                                if raw_m not in (None, '', '--'):
                                    try:
                                        mass = float(raw_m)
                                    except (ValueError, TypeError):
                                        mass = None
                            if mass is None:
                                mass = extract_emission_mass(r, code, flow_code)
                            if mass is None:
                                mass = calc_emission_mass(
                                    r.get(val_key), r.get(f'val_{flow_code}'), code)
                            # v5.77：小时聚合来源需校验该天有效小时数——
                            # 完全缺数（0 或极少小时）的 0 值不能计入日均，
                            # 否则会把基准拉低。正数视为已监测的真实排��。
                            _vh = None
                            if daily_source == '小时数据聚合' and mass is not None:
                                try:
                                    _vh = int(float(r.get(f'hours_{code}', 0)))
                                except (ValueError, TypeError):
                                    _vh = None
                                if mass == 0 and _vh is not None and _vh < 12:
                                    logger.debug(
                                        f"[PRED_DAILY] {subname}/{param_name}: "
                                        f"{r.get('DateTime')} 有效小时仅 {_vh} 且排放为0，跳过")
                                    continue
                            # v5.76：0 排放是有效的真实值（停产/达标零排放），
                            # 应计入日均；只排除无数据（None）
                            if mass is not None and mass >= 0:
                                daily_values.append(float(mass))
                                daily_dates.append(r.get('DateTime'))
                                # v5.66：当日累计流量（m³）——小时聚合行用逐时累加，
                                # 日数据行本身即当期累计量
                                _flow_day = None
                                try:
                                    if daily_source == '小时数据聚合':
                                        _flow_day = float(
                                            r.get(f'flowsum_{flow_code}'))
                                    else:
                                        _flow_day = float(
                                            r.get(f'val_{flow_code}'))
                                except (ValueError, TypeError):
                                    _flow_day = None
                                if _flow_day is not None and _flow_day <= 0:
                                    _flow_day = None
                                daily_flows.append(_flow_day)
                                daily_hours.append(_vh)
                                if daily_source == '小时数据聚合':
                                    _emis_src.add(
                                        r.get(f'emis_src_{code}') or 'calc')
                        # v5.63：剔除"今天"这个未过完的日期——其排放量只累计了
                        # 几个小时，会把基线（上一天）严重拉低。保留前 2 天以上数据。
                        try:
                            _today = _dt.now().strftime('%Y-%m-%d')
                            if (daily_dates and len(daily_values) >= 4
                                    and str(daily_dates[-1])[:10] == _today):
                                daily_values.pop()
                                daily_dates.pop()
                                daily_flows.pop()
                                daily_hours.pop()
                                logger.debug(
                                    f"[PRED_WORKER] {subname}/{param_name}: "
                                    f"剔除未过完的当天数据，保留 {len(daily_values)} 天")
                        except Exception:  # noqa
                            pass

                        # v5.77：小时聚合来源下，剔除"有效小时很少且排放量远低于
                        # 中位数"的天——这类天典型是缺数，会把日均显著拉低。
                        if (daily_source == '小时数据聚合'
                                and len(daily_values) >= 4):
                            try:
                                import statistics as _st
                                _med = _st.median(daily_values)
                                if _med > 0:
                                    _keep = [
                                        (v, d, f, h) for v, d, f, h in zip(
                                            daily_values, daily_dates,
                                            daily_flows, daily_hours)
                                        if (h is None or h >= 18
                                            or v >= _med * 0.3)
                                    ]
                                    if len(_keep) >= 3:
                                        dropped = len(daily_values) - len(_keep)
                                        if dropped > 0:
                                            daily_values = [x[0] for x in _keep]
                                            daily_dates = [x[1] for x in _keep]
                                            daily_flows = [x[2] for x in _keep]
                                            daily_hours = [x[3] for x in _keep]
                                            logger.debug(
                                                f"[PRED_WORKER] {subname}/{param_name}: "
                                                f"剔除 {dropped} 个缺数天，"
                                                f"保留 {len(daily_values)} 天")
                            except Exception:  # noqa
                                pass

                        # v5.78：优先使用「官网导出日数据」导入的日排放量（t→kg）。
                        # 官网日数据含短时峰值/人工补录，只有直接采用才能与网页
                        # 逐日一致；小时聚合作为兜底。
                        try:
                            from web_daily_import import get_store as _gw
                            _wv, _wd = _gw().get_series(
                                ent_name, subname, param_name,
                                _start.strftime('%Y-%m-%d'),
                                _end.strftime('%Y-%m-%d'))
                        except Exception:
                            _wv, _wd = [], []
                        if len(_wv) >= 3:
                            daily_values = [float(v) for v in _wv]
                            daily_dates = list(_wd)
                            daily_flows = [None] * len(daily_values)
                            daily_hours = [24] * len(daily_values)
                            daily_source = '官网导入'
                            logger.info(
                                f"[PRED_DAILY] {subname}/{param_name}: "
                                f"使用官网导入日排放量 {len(_wv)} 天"
                                f"（合计 {sum(daily_values):.3f} kg）")

                        # 至少需要 3 天历史才有外推意义
                        if len(daily_values) < 3:
                            reason = (f"{subname}/{param_name}：历史排放量仅 "
                                      f"{len(daily_values)} 天（{daily_source}），不足 3 天")
                            self.daily_skip_reasons.append(reason)
                            logger.debug(
                                f"[PRED_WORKER] {subname}/{param_name}: "
                                f"日排放量仅 {len(daily_values)} 天，不足以预测")
                            continue

                        # 预警仍按浓度口径：用最近有值的日流量把 kg 反推回 mg/m³
                        divisor = get_concentration_divisor(code)
                        flow_ref = None
                        for f in reversed(daily_flows):
                            if f:
                                flow_ref = f
                                break
                        conc_threshold = self.thresholds.get(param_name)
                        if isinstance(conc_threshold, tuple):
                            conc_threshold = conc_threshold[1]   # 元组取上限
                        # 排放量封顶（kg）= 浓度限值(mg/m³) × 参考日流量(m³) / 分母
                        kg_threshold = None
                        if conc_threshold and flow_ref and divisor:
                            kg_threshold = conc_threshold * flow_ref / divisor

                        fc = predict_daily_emission(
                            daily_values, horizon_days=horizon_days,
                            threshold=kg_threshold,
                            dates=daily_dates,
                            baseline_mode=self._baseline_mode,
                            accumulate_feedback=True,
                            apply_correction=True,
                            horizon_type='日排放量',
                            # v5.78：官网导入的序列直接取日均作基准，
                            # 不再套用「上一天+工作日」组合
                            baseline_override=(
                                sum(daily_values) / len(daily_values)
                                if daily_source == '官网导入' else None),
                            baseline_override_label=(
                                f'官网导入日均({len(daily_values)}天)'
                                if daily_source == '官网导入' else ''))
                        if fc.get('predicted') is None:
                            continue

                        future_daily = fc.get('future_daily', [])
                        # v5.64：最近一天实测排放量（kg），用于表格对照，
                        # 让用户一眼看出"预测值到底是不是同一口径"
                        last_actual = daily_values[-1] if daily_values else None
                        last_actual_date = str(daily_dates[-1])[:10] if daily_dates else ''
                        # v5.63：诊断日志——便于核对日预测的数值口径（排放量 kg/天）
                        logger.info(
                            f"[PRED_DAILY] {subname}/{param_name} 排放量(kg/天) "
                            f"天数={len(daily_values)} 最近一天={daily_values[-1]:.3f} "
                            f"日均基线={fc.get('baseline')} "
                            f"排放量来源={'/'.join(sorted(_emis_src)) or daily_source} "
                            f"参与天数={fc.get('baseline_days')} "
                            f"合计={fc.get('baseline_total')} "
                            f"校准后={fc.get('predicted')} "
                            f"趋势={fc.get('trend')}({fc.get('trend_rate')}%/天) "
                            f"D+1={future_daily[0] if future_daily else None} "
                            f"D+N={future_daily[-1] if future_daily else None} "
                            f"流量code={flow_code} 参考流量={flow_ref} "
                            f"基线方式={fc.get('baseline_mode')} 来源={daily_source} "
                            f"近5天={[round(v, 3) for v in daily_values[-5:]]}")
                        # 取预测期内的最高预警等级（排放量 ÷ 日流量 → 浓度口径）
                        wl = "正常"
                        level_order = {"正常": 0, "黄色预警": 1,
                                       "橙色预警": 2, "红色预警": 3}
                        for dval in future_daily:
                            if dval is None or not flow_ref or not divisor:
                                continue
                            conc_equiv = dval * divisor / flow_ref
                            lv = _gwl4(conc_equiv, param_name, self.thresholds)
                            if level_order.get(lv, 0) > level_order.get(wl, 0):
                                wl = lv

                        all_predictions.append({
                            'ent_name': ent_name, 'subname': subname,
                            'param': param_name,
                            'cur_pred': fc.get('predicted'),
                            'predicted': fc.get('predicted'),
                            'future_daily': future_daily,
                            'future_dates': future_dates,
                            'confidences': fc.get('confidences', []),
                            'trend': fc.get('trend', 'stable'),
                            'trend_rate': fc.get('trend_rate', 0),
                            'confidence': fc.get('confidence', 0),
                            'data_points': fc.get('data_points', 0),
                            'warning_level': wl,
                            'is_warning': wl != "正常",
                            'pred_type': '日排放量预测',
                            # v5.67：实际使用的基线描述（含自定义时间周期），供表格/导出
                            'baseline_label': fc.get('baseline_mode', ''),
                            # v5.76：纯基线（= 参与时段的日排放平均值，未叠加自学习偏差），
                            # 供与网页查询核对；预测值仍用 predicted
                            'baseline_value': fc.get('baseline'),
                            'baseline_days': fc.get('baseline_days'),
                            'baseline_total': fc.get('baseline_total'),
                            'baseline_mode_key': self._baseline_mode,
                            # v5.60：结果为排放量(kg/天)，供表格/导出区分口径
                            'is_emission': True,
                            'flow_ref': flow_ref,
                            'divisor': divisor,
                            # v5.64：最近一天实测排放量(kg)，表格「最近实测」列对照
                            'last_actual': last_actual,
                            'last_actual_date': last_actual_date,
                            # v5.49：流量值用于排放量计算（小时预测口径仍用）
                            'flow_value': self._extract_flow_value(rows, code_list)[0],
                            'flow_code': self._extract_flow_value(rows, code_list)[1],
                            # v5.47：标注数据来源，便于用户判断可信度
                            'data_source': daily_source,
                        })
                else:
                    cache_key = f"{subid}_today_hour_{codes}{'_corrected' if use_corrected else ''}"
                    result = _get_cached(cache_key, 55,
                                         client.get_today_hour_data, subid, subtype_code, codes,
                                         use_corrected)
                    rows = result.get('rows', [])
                    from data_processor import predict_day_average as _pda, get_warning_level as _gwl3
                    for code in code_list:
                        param_name = code_to_name.get(code, code)
                        if self.prediction_params and param_name not in self.prediction_params:
                            # 与小时预测一致：整口零命中选中项时仍预测全部参数，避免整口被静默丢弃
                            if port_has_match:
                                continue
                        val_key = f"val_{code}"
                        hour_values = [float(r.get(val_key)) for r in rows if r.get(val_key)]
                        if not hour_values:
                            continue
                        pred_res = _pda(hour_values, with_trend=True)
                        predicted = pred_res.get('predicted')
                        wl = _gwl3(predicted, param_name, self.thresholds) if predicted else "正常"
                        all_predictions.append({
                            'ent_name': ent_name, 'subname': subname,
                            'param': param_name, 'cur_pred': predicted,
                            'predicted': predicted,
                            'trend': pred_res.get('trend', 'stable'),
                            'trend_rate': pred_res.get('trend_rate', 0),
                            'confidence': pred_res.get('confidence', 0),
                            'warning_level': wl,
                            'is_warning': wl != "正常",
                            'pred_type': '日均预测',
                            # v5.49：流量值用于排放量计算
                            'flow_value': self._extract_flow_value(rows, code_list)[0],
                            'flow_code': self._extract_flow_value(rows, code_list)[1],
                        })
            except Exception as e:
                # v5.47：异常不能被静默吞掉。此前失败只在 debug 日志留痕，
                # 界面表现为"无预测结果"且无任何原因，无法定位问题。
                error_detail = traceback.format_exc()
                logger.error(f"[PRED_WORKER] 排放口 {subname} 预测失败: {e}")
                logger.debug(f"[PRED_WORKER] 详细错误: {error_detail}")
                # 摘要（异常类型+首行）上报到 UI，让用户知道"为什么没数据"
                first_line = next(
                    (ln.strip() for ln in error_detail.strip().splitlines()
                     if ln.strip() and not ln.strip().startswith('Traceback')),
                    str(e))
                self.daily_skip_reasons.append(f"{subname}：预测异常（{first_line}）")

        logger.debug(f"[PRED_WORKER] 预测完成，共生成 {len(all_predictions)} 条预测结果")
        self.prediction_done.emit(all_predictions)

    @staticmethod
    def _is_warning_level_not_normal(value, param_name, thresholds):
        from data_processor import get_warning_level as _gwl
        return _gwl(value, param_name, thresholds) != "正常"

    @staticmethod
    def _get_wl(value, param_name, thresholds):
        from data_processor import get_warning_level as _gwl
        return _gwl(value, param_name, thresholds)


class RefreshDataWorker(QThread):
    """后台刷新取数线程（v5.38 性能优化）。

    原 _do_refresh_data 在主线程同步执行：
      multi_client.get_all_realtime_data()（内部 ThreadPoolExecutor 但阻塞等待全部返回）
      + parse_realtime_data + merge_corrected_data_into_grouped（热电厂排口同步联网取折算值）。
    网络慢时 UI 完全冻结。本类把"取数 + 解析分组 + 折算合并"三个纯计算/网络步骤
    移入后台线程，完成后通过 data_ready 信号把结果传回主线程，主线程只做 UI 更新。
    """
    data_ready = pyqtSignal(object)    # payload = (grouped_data, grouped_data_for_warning)
    fetch_failed = pyqtSignal(str)     # 失败消息

    def __init__(self, multi_client, parent=None):
        super().__init__(parent)
        self._multi_client = multi_client

    def run(self):
        """后台执行取数 + 折算合并"""
        import traceback
        try:
            realtime_data = self._multi_client.get_all_realtime_data()
            if not realtime_data.get('rows') or len(realtime_data.get('rows', [])) == 0:
                self.fetch_failed.emit("数据获取失败或无数据")
                return

            # 解析并按排放口分组
            grouped_data = parse_realtime_data(realtime_data)

            # 热电厂折算数据注入（预警系统和实时监控都使用）
            grouped_data_for_warning = merge_corrected_data_into_grouped(
                grouped_data, self._multi_client, None
            )

            self.data_ready.emit((grouped_data, grouped_data_for_warning))
        except Exception as e:
            traceback.print_exc()
            self.fetch_failed.emit(f"刷新数据异常: {e}")


class AbnormalScanWorker(QThread):
    """v5.69：后台扫描近24小时超标/故障/异常/预警数据。

    逐企业逐排口查询小时历史数据（index=1），按 state_/status_ 标记分类，
    并合并预警系统历史；结果写入 AbnormalStore（去重），通过信号回主线程提示。
    """
    scan_finished = pyqtSignal(list, int, str)  # (本次记录列表, 新增条数, 错误信息)

    def __init__(self, multi_client, warning_history, store, hours=24, parent=None):
        super().__init__(parent)
        self._multi_client = multi_client
        self._warning_history = warning_history or []
        self._store = store
        self._hours = hours

    def run(self):
        try:
            records = scan_all(self._multi_client, self._warning_history, self._hours)
            added = self._store.add_records(records)
            self.scan_finished.emit(records, added, '')
        except Exception as e:
            self.scan_finished.emit([], 0, str(e))


# ==================== 版本检测 ====================
def get_app_version():
    """根据程序名判断版本"""
    app_name = os.path.basename(sys.executable if getattr(sys, 'frozen', False) else sys.argv[0]).lower()
    if 'v1' in app_name or 'version1' in app_name:
        return 1
    elif 'v2' in app_name or 'version2' in app_name:
        return 2
    elif 'v3' in app_name or 'version3' in app_name:
        return 3
    return 1  # 默认版本一


# ==================== 在线版本检测（升级提示）====================
class VersionCheckWorker(QThread):
    """后台线程：查询 GitHub 仓库最新 tag，发现新版本则发信号。

    在独立线程中用 urllib 拉取 tags（带超时），不阻塞 UI；网络失败/离线时
    静默放弃，绝不影响主程序使用。
    """
    update_available = pyqtSignal(str, str)  # (latest_version_str, current_version_str)
    finished = pyqtSignal()

    def __init__(self, current_version, api_url, parent=None):
        super().__init__(parent)
        self._current = current_version
        self._api_url = api_url

    @staticmethod
    def _parse_version(tag: str):
        """'v5.56' / '5.56' -> (5, 56)，无法解析返回 None。"""
        t = tag.strip()
        if t.lower().startswith('v'):
            t = t[1:]
        parts = t.split('.')
        try:
            return tuple(int(p) for p in parts)
        except (ValueError, TypeError):
            return None

    def run(self):
        import json
        import ssl
        import urllib.request
        try:
            req = urllib.request.Request(
                self._api_url,
                headers={'User-Agent': 'GZ-Monitor-VersionCheck'})
            ctx = ssl.create_default_context()
            with urllib.request.urlopen(req, timeout=6, context=ctx) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            best = None
            for item in data:
                name = item.get('name', '')
                v = self._parse_version(name)
                if v is not None and (best is None or v > best[0]):
                    best = (v, name)
            if best is None:
                return
            cur = self._parse_version(self._current)
            if cur is not None and best[0] > cur:
                self.update_available.emit(best[1], 'v' + self._current)
        except Exception:
            # 离线 / 超时 / 解析失败：静默忽略，不弹任何提示
            pass
        finally:
            self.finished.emit()


# ==================== 登录对话框 ====================
class LoginDialog(QDialog):
    login_success = pyqtSignal(str)  # username

    def __init__(self, parent=None, version=1):
        super().__init__(parent)
        self.version = version
        self.accounts = load_accounts()
        self.current_password = ""
        self.api_client = GZApiClient()
        self.login_progress_label = QLabel("")  # 用于显示多账户登录进度
        self.setWindowTitle("GZ安环 - 一键登录")
        # v5.56：原 600x500 高度不足，账户表格被挤压只剩表头、标题被裁顶，加大窗口
        self.setFixedSize(640, 720)
        self.setStyleSheet(f"""
            QDialog {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['bg_dark']}, stop:1 {COLORS['bg_card']});
                color: {COLORS['text_primary']};
            }}
            QGroupBox {{
                border: 2px solid {COLORS['border']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 10px;
                font-weight: bold;
                color: {COLORS['text_primary']};
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 5px;
                color: {COLORS['accent']};
            }}
            QTableWidget {{
                background-color: {COLORS['bg_input']};
                border: 1px solid {COLORS['border']};
                border-radius: 4px;
                gridline-color: {COLORS['border']};
            }}
            QTableWidget::item {{
                padding: 8px;
                border: none;
            }}
            QTableWidget::item:selected {{
                background-color: {COLORS['primary']};
                color: white;
            }}
            QHeaderView::section {{
                background-color: {COLORS['bg_dark']};
                color: {COLORS['text_primary']};
                padding: 8px;
                border: 1px solid {COLORS['border']};
                border-bottom: 2px solid {COLORS['primary']};
                font-weight: bold;
            }}
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['primary']}, stop:1 {COLORS['secondary']});
                color: white;
                border: none;
                border-radius: 6px;
                padding: 12px 24px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['secondary']}, stop:1 {COLORS['primary']});
            }}
            QPushButton:pressed {{
                background: {COLORS['primary']};
            }}
            QPushButton:disabled {{
                background: {COLORS['border']};
                color: {COLORS['text_secondary']};
            }}
        """)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout()
        # v5.56：窗口加高后适当压缩间距，保证所有元素完整显示
        layout.setSpacing(12)
        layout.setContentsMargins(30, 24, 30, 24)

        # Logo区域 - 增加视觉冲击力
        logo_container = QWidget()
        logo_layout = QVBoxLayout(logo_container)
        logo_layout.setSpacing(5)

        logo_label = QLabel("GZ安环监测系统")
        logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # v5.56：32pt 在固定窗口内被垂直裁顶，降到 24pt 并减小内边距
        logo_label.setFont(QFont("Microsoft YaHei", 24, QFont.Weight.Bold))
        logo_label.setStyleSheet(f"""
            color: {COLORS['secondary']};
            background: transparent;
            padding: 4px;
        """)
        logo_layout.addWidget(logo_label)

        version_label = QLabel(f"版本 v{APP_RELEASE_VERSION} | 多企业一键登录")
        version_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        version_label.setStyleSheet(f"""
            color: {COLORS['accent']};
            background: {COLORS['bg_input']};
            padding: 8px 16px;
            border-radius: 15px;
            font-size: 12px;
        """)
        logo_layout.addWidget(version_label)

        layout.addWidget(logo_container)

        # 账户列表展示 - 美化
        account_group = QGroupBox("已配置企业账户（共{}家）".format(len(self.accounts)))
        account_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['primary']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
                color: {COLORS['text_primary']};
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 5px;
                color: {COLORS['secondary']};
            }}
        """)
        account_layout = QVBoxLayout()

        account_list_widget = QTableWidget()
        # v5.54：企业名称与密码可直接在登录前编辑，避免输错密码被服务端锁定
        account_list_widget.setColumnCount(3)
        account_list_widget.setHorizontalHeaderLabels(["企业名称", "密码", "登录状态"])
        # v5.71：名称列独占剩余宽度，密码/状态列按内容自适应，
        # 避免三列 Stretch 平分把长企业名挤成省略号（如"山东冠洲鼎鑫板材科技有限公司"）
        account_list_widget.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch)
        account_list_widget.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents)
        account_list_widget.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents)
        account_list_widget.setColumnWidth(0, 300)
        account_list_widget.setRowCount(len(self.accounts))
        # v5.56：账户行被挤压不可见——给表格最小高度、固定行高并启用换行
        account_list_widget.setMinimumHeight(210)
        account_list_widget.verticalHeader().setDefaultSectionSize(40)
        account_list_widget.setWordWrap(True)
        account_list_widget.setMaximumHeight(265)
        account_list_widget.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        # 允许双击编辑企业名称与密码
        account_list_widget.setEditTriggers(
            QTableWidget.EditTrigger.DoubleClicked |
            QTableWidget.EditTrigger.EditKeyPressed)
        account_list_widget.horizontalHeader().setStyleSheet(f"""
            QHeaderView::section {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {COLORS['primary']}, stop:1 {COLORS['secondary']});
                color: white;
                padding: 10px;
                border: none;
                border-radius: 4px;
                font-weight: bold;
            }}
        """)

        for idx, account in enumerate(self.accounts):
            name_item = QTableWidgetItem(account.get('name', ''))
            name_item.setFont(QFont("Microsoft YaHei", 10))
            name_item.setToolTip(
                f"企业全称：{account.get('name', '')}\n双击可修改企业账号名称")
            pwd_item = QTableWidgetItem(account.get('password', ''))
            pwd_item.setFont(QFont("Microsoft YaHei", 10))
            pwd_item.setToolTip("双击可修改密码（明文保存在本地配置）")
            status_item = QTableWidgetItem("● 待登录")
            status_item.setForeground(QColor(COLORS['text_secondary']))
            status_item.setFont(QFont("Microsoft YaHei", 9))
            status_item.setFlags(status_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            account_list_widget.setItem(idx, 0, name_item)
            account_list_widget.setItem(idx, 1, pwd_item)
            account_list_widget.setItem(idx, 2, status_item)

        account_layout.addWidget(account_list_widget)
        account_group.setLayout(account_layout)
        layout.addWidget(account_group)

        # 账号编辑提示
        edit_tip = QLabel("💡 登录前可双击「企业名称」「密码」直接修改，改完点「保存账号修改」")
        edit_tip.setStyleSheet(f"color: {COLORS['text_secondary']}; font-size: 11px;")
        layout.addWidget(edit_tip)

        # 保存账号修改按钮
        self.save_btn = QPushButton("💾 保存账号修改")
        self.save_btn.setFont(QFont("Microsoft YaHei", 11, QFont.Weight.Bold))
        self.save_btn.setMinimumHeight(38)
        self.save_btn.clicked.connect(self._save_account_edits)
        self.save_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['bg_input']};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px;
                padding: 8px 16px;
            }}
            QPushButton:hover {{ border-color: {COLORS['accent']}; }}
        """)
        layout.addWidget(self.save_btn)

        # 保存引用以便更新状态
        self.account_list_widget = account_list_widget

        # 登录进度显示
        self.status_label = QLabel("点击下方按钮一键登录所有企业账户")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setStyleSheet(f"""
            color: {COLORS['accent']};
            background: {COLORS['bg_input']};
            padding: 12px;
            border-radius: 6px;
            border: 1px solid {COLORS['border']};
        """)
        layout.addWidget(self.status_label)

        # 登录按钮 - 更大更醒目
        self.login_btn = QPushButton("一键登录所有企业")
        self.login_btn.setFont(QFont("Microsoft YaHei", 14, QFont.Weight.Bold))
        self.login_btn.setMinimumHeight(55)
        self.login_btn.setStyleSheet(f"""
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {COLORS['primary']}, stop:1 {COLORS['secondary']});
                color: white;
                border: 2px solid {COLORS['secondary']};
                border-radius: 10px;
                padding: 15px 30px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {COLORS['secondary']}, stop:1 {COLORS['primary']});
                border-color: {COLORS['primary']};
            }}
            QPushButton:pressed {{
                background: {COLORS['primary']};
            }}
        """)
        layout.addWidget(self.login_btn)

        # 添加空格
        layout.addStretch()

        # 注：已移除添加/管理账户按钮，仅使用内置企业账户

        self.setLayout(layout)

    def set_login_progress(self, message):
        """设置登录进度消息"""
        self.status_label.setText(f"⏳ {message}")
        self.status_label.setStyleSheet(f"""
            color: {COLORS['accent']};
            background: {COLORS['bg_input']};
            padding: 12px;
            border-radius: 6px;
            border: 1px solid {COLORS['accent']};
        """)
        QApplication.processEvents()

        # 更新账户列表状态
        if self.account_list_widget.rowCount() > 0:
            for row in range(self.account_list_widget.rowCount()):
                status_item = self.account_list_widget.item(row, 2)
                if status_item:
                    status_item.setText("● 登录中...")
                    status_item.setForeground(QColor(COLORS['accent']))

    def set_login_result(self, success, message):
        """设置登录结果"""
        if success:
            self.status_label.setText(f"✅ {message}")
            self.status_label.setStyleSheet(f"""
                color: {COLORS['success']};
                background: {COLORS['bg_input']};
                padding: 12px;
                border-radius: 6px;
                border: 2px solid {COLORS['success']};
                font-weight: bold;
            """)

            # 更新所有账户状态为已登录
            if self.account_list_widget.rowCount() > 0:
                for row in range(self.account_list_widget.rowCount()):
                    status_item = self.account_list_widget.item(row, 2)
                    if status_item:
                        status_item.setText("● 已登录")
                        status_item.setForeground(QColor(COLORS['success']))
        else:
            self.status_label.setText(f"❌ {message}")
            self.status_label.setStyleSheet(f"""
                color: {COLORS['warning']};
                background: {COLORS['bg_input']};
                padding: 12px;
                border-radius: 6px;
                border: 2px solid {COLORS['warning']};
                font-weight: bold;
            """)

    def _do_login(self):
        """执行登录（单账户登录模式，已弃用，保留兼容）"""
        # 新版本使用main.py中的多账户登录流程
        # 这里只保留空实现作为兼容
        pass

    def _save_account_edits(self):
        """把表格中编辑过的企业名称/密码写回本地配置（登录前可修改）。

        v5.97: 企业名称与密码同时清空 → 视为删除该账户并清理其登录
        失败/密码错误缓存，不再保留「旧名称+空密码」的僵尸账户反复发起
        无效登录；修改密码或企业名称时同样清除旧缓存，允许新凭据立即重试。
        """
        from account_manager import save_accounts
        from multi_account_api import clear_login_failures, clear_bad_password
        removed_names = []
        cred_changed_names = []
        for row in range(self.account_list_widget.rowCount()):
            name_item = self.account_list_widget.item(row, 0)
            pwd_item = self.account_list_widget.item(row, 1)
            if row < len(self.accounts):
                new_name = (name_item.text().strip() if name_item else "")
                new_pwd = (pwd_item.text() if pwd_item else "")
                old_name = self.accounts[row].get('name', '')
                old_pwd = self.accounts[row].get('password', '')
                if not new_name and not new_pwd:
                    # 名称+密码都清空 → 用户意图是删除该账户（v5.97）
                    removed_names.append(old_name)
                    continue
                if new_name and new_name != old_name:
                    # 改名：旧名下的失败计数/密码错误黑名单一并清理
                    clear_login_failures(old_name)
                    clear_bad_password(old_name)
                if new_name:
                    self.accounts[row]['name'] = new_name
                if new_pwd != old_pwd:
                    cred_changed_names.append(self.accounts[row].get('name', ''))
                self.accounts[row]['password'] = new_pwd
        for _rn in removed_names:
            self.accounts[:] = [a for a in self.accounts if a.get('name') != _rn]
            clear_login_failures(_rn)
            clear_bad_password(_rn)
            print(f">>> [v5.97] 表格中已删除账户并清理登录缓存: {_rn}")
        for _cn in cred_changed_names:
            if _cn:
                clear_login_failures(_cn)
                clear_bad_password(_cn)
        if save_accounts(self.accounts):
            QMessageBox.information(self, "已保存",
                                    "账号名称/密码已保存到本地配置，\n"
                                    "点击「一键登录所有企业」将使用修改后的信息登录。")
        else:
            QMessageBox.warning(self, "保存失败", "账号配置保存失败，请检查写入权限。")

    def _change_password(self):
        """修改当前账户密码"""
        username = self.account_combo.currentText()
        if not self._verify_current_password():
            return

        new_pass, ok = self._get_new_password()
        if ok and new_pass:
            for acc in self.accounts:
                if acc['name'] == username:
                    acc['password'] = new_pass
                    break
            save_accounts(self.accounts)
            self.current_password = new_pass
            QMessageBox.information(self, "成功", "密码修改成功！")

    def _verify_current_password(self):
        """验证当前密码"""
        current = self.password_edit.text().strip()
        if current != self.current_password:
            QMessageBox.warning(self, "错误", "当前密码输入错误！")
            return False
        return True

    def _get_new_password(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("修改密码")
        layout = QFormLayout()
        new_edit = QLineEdit()
        new_edit.setEchoMode(QLineEdit.EchoMode.Password)
        confirm_edit = QLineEdit()
        confirm_edit.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addRow("新密码:", new_edit)
        layout.addRow("确认密码:", confirm_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        dialog.setLayout(layout)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            new = new_edit.text().strip()
            confirm = confirm_edit.text().strip()
            if not new:
                QMessageBox.warning(self, "错误", "新密码不能为空！")
                return None, False
            if new != confirm:
                QMessageBox.warning(self, "错误", "两次密码不一致！")
                return None, False
            return new, True
        return None, False

    def _add_account(self):
        """添加新账户（版本2）"""
        from config import VERSION2_ADD_PASS, BUILTIN_ACCOUNTS

        if self.version == 2:
            # 检查是否达到上限
            builtin_names = [a['name'] for a in BUILTIN_ACCOUNTS]
            current_extra = [a for a in self.accounts if a['name'] not in builtin_names]
            if len(current_extra) >= 2:
                QMessageBox.warning(self, "提示", "版本二最多可添加2个额外账户！")
                return

            # 验证权限密码
            pass_input, ok = self._get_permission_password("添加账户", VERSION2_ADD_PASS)
            if not ok or not pass_input:
                return

        dialog = QDialog(self)
        dialog.setWindowTitle("添加账户")
        dialog.setFixedSize(400, 200)
        layout = QFormLayout()
        name_edit = QLineEdit()
        pass_edit = QLineEdit()
        pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addRow("企业名称:", name_edit)
        layout.addRow("密码:", pass_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        dialog.setLayout(layout)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            name = name_edit.text().strip()
            password = pass_edit.text().strip()
            if name and password:
                self.accounts.append({"name": name, "password": password})
                save_accounts(self.accounts)
                self.account_combo.addItem(name)
                QMessageBox.information(self, "成功", "账户添加成功！")

    def _manage_accounts(self):
        """管理账户（版本3）"""
        from config import VERSION3_MANAGE_PASS

        pass_input, ok = self._get_permission_password("账户管理", VERSION3_MANAGE_PASS)
        if not ok or not pass_input:
            return

        # 显示管理对话框
        # v5.97: 先记录删除前的公司名单，对话框关闭后对比找出被删除的公司，
        # 同步清理其登录失败/密码错误缓存，从根源上避免残留凭据继续登录。
        from multi_account_api import clear_login_failures, clear_bad_password
        _names_before = {a.get('name') for a in self.accounts}
        dialog = AccountManageDialog(self.accounts, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            for _name in (_names_before - {a.get('name') for a in self.accounts}):
                if _name:
                    clear_login_failures(_name)
                    clear_bad_password(_name)
                    print(f">>> [v5.97] 已删除账户并清理登录缓存: {_name}")
            save_accounts(self.accounts)
            self.account_combo.clear()
            self.account_combo.addItems([a['name'] for a in self.accounts])

    def _get_permission_password(self, title, expected):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout()
        label = QLabel("请输入权限密码:")
        edit = QLineEdit()
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(label)
        layout.addWidget(edit)
        layout.addWidget(buttons)
        dialog.setLayout(layout)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            return edit.text().strip(), edit.text().strip() == expected
        return None, False


class AccountManageDialog(QDialog):
    """账户管理对话框（版本3）"""

    def __init__(self, accounts: list, parent=None):
        super().__init__(parent)
        self.accounts = accounts
        self.setWindowTitle("账户管理")
        self.setFixedSize(680, 450)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout()
        self.table = QTableWidget()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["企业名称", "密码", "操作"])
        # v5.71：名称列占大头、其余按内容自适应，长企业名不再被省略号截断
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setWordWrap(True)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self._load_table()
        layout.addWidget(self.table)

        # 添加按钮
        add_btn = QPushButton("添加账户")
        add_btn.clicked.connect(self._add_account)
        layout.addWidget(add_btn)

        self.setLayout(layout)

    def _load_table(self):
        self.table.setRowCount(len(self.accounts))
        for row, acc in enumerate(self.accounts):
            name_item = QTableWidgetItem(acc['name'])
            name_item.setToolTip(f"企业全称：{acc['name']}")
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, QTableWidgetItem(acc['password']))

            del_btn = QPushButton("删除")
            del_btn.clicked.connect(lambda _, r=row: self._delete_account(r))
            self.table.setCellWidget(row, 2, del_btn)
        self.table.resizeRowsToContents()

    def _add_account(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("添加账户")
        dialog.setFixedSize(400, 200)
        layout = QFormLayout()
        name_edit = QLineEdit()
        pass_edit = QLineEdit()
        pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addRow("企业名称:", name_edit)
        layout.addRow("密码:", pass_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        dialog.setLayout(layout)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            name = name_edit.text().strip()
            password = pass_edit.text().strip()
            if name and password:
                self.accounts.append({"name": name, "password": password})
                self._load_table()

    def _delete_account(self, row):
        reply = QMessageBox.question(self, "确认", "确定删除此账户？",
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            del self.accounts[row]
            self._load_table()


# ==================== 主窗口 ====================
class MainWindow(QMainWindow):
    def __init__(self, multi_client: GZMultiAccountClient):
        """
        主窗口
        multi_client: GZMultiAccountClient实例，包含所有登录的企业账户
        """
        try:
            super().__init__()
            self.multi_client = multi_client
        except Exception as e:
            print(f"[ERROR] MainWindow初始化失败: {e}")
            import traceback
            traceback.print_exc()
            raise
        # 收集所有企业名称
        ent_names = list(multi_client.clients.keys())
        self.username = ", ".join(ent_names) if len(ent_names) <= 3 else f"{ent_names[0]}等{len(ent_names)}家企业"
        self.version = get_app_version()
        self.warning_system = WarningSystem()
        self.thresholds = load_warn_thresholds()

        # ── 干预状态机（基于历史趋势自动识别干预状态和强度）─────────────────
        self._intervention_sm = get_intervention_state_machine()
        self.refresh_interval = 1200000  # 默认1200秒（20分钟）刷新

        # 需要预测的参数列表（空列表 = 预测全部参数）
        self.prediction_params = []  # 空列表表示不过滤，预测所有参数

        # v5.58：自定义基线配置（用户自主设置）。启动时从磁盘加载并下发到
        # data_processor，保证『⚙ 自定义基线』跨重启保持。
        try:
            from data_processor import set_custom_baseline
            set_custom_baseline(_get_bl_custom_cfg())
        except Exception:  # noqa - 不阻塞主界面启动
            pass

        # v5.58：程序退出时强制落盘校准样本（自学习结果不丢失）
        try:
            import atexit
            from prediction_calibrator import flush_now
            atexit.register(flush_now)
        except Exception:  # noqa
            pass

        # ── 缓存与内存管理 ────────────────────────────────────────────────────
        # 预测结果缓存：用于增量更新对比，key=(ent_name, subname, param)，有上限
        self._pred_result_cache: dict = {}
        self._pred_cache_max = 200          # 最多缓存200条预测结果

        # API数据缓存：避免同一个subid重复请求分钟/小时数据，TTL=60秒
        self._api_data_cache: dict = {}     # key=(subid, data_type), value=(timestamp, data)
        self._api_cache_ttl = 60            # 秒

        # 排放口代码缓存（已有）
        self._sub_itemcodes_cache = {}

        # v5.53：多线程共享缓存锁，防止刷新/预测 worker 与主线程并发读写 dict 导致崩溃
        self._cache_lock = threading.RLock()

        # ── 内存管理 ──────────────────────────────────────────────────────────
        self._gc_counter = 0              # GC计数器，每N次刷新执行一次GC
        self._gc_interval = 10             # 每10次刷新执行一次垃圾回收
        self._memory_threshold_mb = 500    # 内存阈值，超过时强制GC（仅提醒）

        logger.info(f"主窗口初始化完成，企业: {self.username}")

        # 预测自动更新相关
        self.auto_update_prediction = True  # 默认开启自动更新预测
        self.prediction_update_interval = 60000  # 预测更新间隔1分钟
        self.prediction_timer = QTimer()
        self.prediction_timer.timeout.connect(self._auto_update_prediction)

        # 声音报警开关（默认开启）
        self.sound_alarm_enabled = True
        # 声音类型（默认 beep1）
        self.sound_alarm_type = 'beep1'

        # v5.91：微信推送 + 系统托盘后台监测
        try:
            from push_service import PushService
            self._push_service = PushService()
        except Exception as e:
            logger.warning('推送服务初始化失败: %s', e)
            self._push_service = None
        self._force_exit = False
        self._tray = None
        self._init_tray()

        # 未来小时预测数（小时数据预测时向后预测几个小时，默认3小时）
        self.prediction_horizon = 3

        # v5.46：日排放量预测的未来天数（默认7天）
        self.daily_forecast_days = 7

        # ── 三项优化（T01）：历史缓存 / 对比图状态 ──────────────────
        # 必须放在 _init_ui() 之前：_init_ui 内部会读取 self._pred_chart_mode（同排口多参数 同参数多排口）
        self._history_cache = {}                  # 历史数据缓存（24h TTL），供后台 worker 共享写回
        self._pred_chart_mode = "同排口多参数"     # 对比模式：同排口多参数 / 同参数多排口
        self._pred_chart_normalize = False        # 是否归一化
        self._pred_chart_loading = False          # 预测图加载态
        self._pred_chart_dirty = False            # 预测图按需重绘脏标记
        self._pred_chart_visible = False          # 预测图所在 tab 是否可见
        self._prediction_dirty = False            # 预测触发脏标记（T04 消费）
        self._last_pred_horizon = -1              # 上次预测 horizon（用于预测表列重建判断）
        self._baseline_mode = 'auto'              # v5.58 日排放量基线模式
        self._last_predictions = []               # v5.58 最近一次预测结果（导出用）
        self._refresh_last_flush = 0.0            # 上次真正刷新时间（节流用，T04）
        self._refresh_timer_coalesce = None       # 节流合并定时器（T04）
        self._hist_worker = None                  # 后台历史取数 worker
        self._hist_results = {}                   # 历史取数结果累加 {subid: {...}}
        # v5.38: 实时刷新后台取数 worker（防线程堆积 + 生命周期安全）
        self._refresh_worker = None               # 后台刷新 worker 引用（防止 QThread 运行时被析构）
        self._refresh_worker_running = False      # 后台刷新是否在途（防刷新风暴）
        # v5.38: 按需预测并发上限（同一时刻最多 2 个），超限直接跳过不排队
        self._ondemand_sem = threading.BoundedSemaphore(2)

        self._init_ui()
        self._setup_warning()
        self._setup_menu()
        # v5.33 修复 Win7「登录后啥也不显示就退了」的症状：
        # 历史实现里 _refresh_data() 在 __init__ 主线程同步执行，里面会走
        # multi_client.get_all_realtime_data() 同步 HTTP API。Win10 上快到看不出问题，
        # 但 Win7 / 慢网络 / 等鉴权 cookie 时会阻塞主线程几十秒甚至几分钟，导致
        # QTimer.singleShot 调度的 show_main_window 回调进不去 → 主窗口永远不显示 →
        # 任务管理器看到「进程在 / CPU=0 / 不显示」。
        # 修复：先让主窗口 show 出来，再异步触发首次刷新；首屏画完后再去取数。
        try:
            from main import _write_crash_log
            _write_crash_log('MAIN_WINDOW_INIT_OK',
                             f'init_ui done, defer refresh_data to next event loop tick\n')
        except Exception:
            pass
        QTimer.singleShot(0, self._refresh_data)

        # 三项优化 T04：启动预测自动更新定时器（预测由 60s 定时器统一触发，避免与首屏刷新聚集）
        if self.auto_update_prediction and not self.prediction_timer.isActive():
            self.prediction_timer.start(self.prediction_update_interval)

        # 设置自动刷新定时器（三项优化 T01：统一走 _schedule_refresh 入口）
        self.refresh_timer = QTimer()
        self.refresh_timer.timeout.connect(self._schedule_refresh)
        self.refresh_timer.start(self.refresh_interval)

        # 实时表差量渲染器（必须在 _init_ui 之后，依赖 _init_ui 中创建的 realtime_table）
        self._rt_diff = TableDiff(self.realtime_table)

        # v5.69：异常记录存储 + 登录后自动扫描近24小时异常数据（超标/故障/异常/预警）
        self.abnormal_store = AbnormalStore()
        self._abnormal_scan_running = False
        self._abnormal_scanned_once = False
        # v5.74：进主窗口即刷新页签角标，日常在其他页签也能看到未处理数量
        self._update_abnormal_tab_badge()
        QTimer.singleShot(3000, self._start_abnormal_scan)   # 登录进主窗口后自动扫描
        self.abnormal_scan_timer = QTimer()
        self.abnormal_scan_timer.timeout.connect(self._start_abnormal_scan)
        self.abnormal_scan_timer.start(30 * 60 * 1000)       # 每30分钟自动复扫

    def _init_ui(self):
        self.setWindowTitle(f"GZ安环监测系统 - {self.username}")
        self.setMinimumSize(1920, 1080)  # 优化窗口大小,确保显示完整
        self.resize(1920, 1080)  # 设置默认窗口大小

        # 应用主窗口样式
        self.setStyleSheet(f"""
            QMainWindow {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['bg_dark']}, stop:1 {COLORS['bg_card']});
            }}
            QGroupBox {{
                border: 2px solid {COLORS['border']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
                color: {COLORS['text_primary']};
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 8px;
                color: {COLORS['secondary']};
            }}
            QTabWidget::pane {{
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                background: {COLORS['bg_card']};
            }}
            QTabBar::tab {{
                background: {COLORS['bg_input']};
                color: {COLORS['text_secondary']};
                padding: 12px 24px;
                margin-right: 4px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                font-weight: bold;
            }}
            QTabBar::tab:selected {{
                background: {COLORS['primary']};
                color: white;
            }}
            QTabBar::tab:hover {{
                background: {COLORS['secondary']};
                color: white;
            }}
            QTableWidget {{
                background-color: {COLORS['bg_input']};
                border: 1px solid {COLORS['border']};
                border-radius: 4px;
                gridline-color: {COLORS['border']};
            }}
            QTableWidget::item {{
                padding: 8px;
            }}
            QTableWidget::item:selected {{
                background-color: {COLORS['primary']};
                color: white;
            }}
            QHeaderView::section {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {COLORS['primary']}, stop:1 {COLORS['secondary']});
                color: white;
                padding: 10px;
                border: none;
                border-radius: 4px;
                font-weight: bold;
            }}
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['primary']}, stop:1 {COLORS['secondary']});
                color: white;
                border: none;
                border-radius: 6px;
                padding: 8px 16px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['secondary']}, stop:1 {COLORS['primary']});
            }}
            QLabel {{
                color: {COLORS['text_primary']};
            }}
            QComboBox {{
                background: {COLORS['bg_input']};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
                border-radius: 4px;
                padding: 6px;
                min-width: 120px;
            }}
            QComboBox::drop-down {{
                border: none;
            }}
            QComboBox::down-arrow {{
                color: {COLORS['accent']};
            }}
            QComboBox QAbstractItemView {{
                background: {COLORS['bg_dark']};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
                selection-background-color: {COLORS['primary']};
                selection-color: white;
            }}
        """)

        # 主布局
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QHBoxLayout(central_widget)
        main_layout.setSpacing(0)
        main_layout.setContentsMargins(15, 15, 15, 15)

        # ── 左侧容器（收起按钮 + 列表面板）──────────────────────────────────
        left_container = QWidget()
        left_container_layout = QHBoxLayout(left_container)
        left_container_layout.setSpacing(4)
        left_container_layout.setContentsMargins(0, 0, 0, 0)

        # 收起/展开按钮（竖向细条，贴右边）
        self.toggle_btn = QPushButton("◀")
        self.toggle_btn.setFixedWidth(18)
        self.toggle_btn.setSizePolicy(
            self.toggle_btn.sizePolicy().horizontalPolicy(),
            self.toggle_btn.sizePolicy().verticalPolicy()
        )
        self.toggle_btn.setToolTip("收起/展开企业列表")
        self.toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['primary']};
                color: white;
                border: none;
                border-radius: 3px;
                font-size: 9px;
                font-weight: bold;
                padding: 0px;
            }}
            QPushButton:hover {{
                background: {COLORS['secondary']};
            }}
        """)
        self.toggle_btn.clicked.connect(self._toggle_left_panel)

        # 左侧：排放口列表面板
        self.left_panel = QGroupBox("企业排口概览")
        self.left_panel.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['primary']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 8px;
                color: {COLORS['secondary']};
            }}
        """)
        left_panel_inner = QVBoxLayout()
        self.sub_list = QTableWidget()
        self.sub_list.setColumnCount(2)
        self.sub_list.setHorizontalHeaderLabels(["排放口 (企业名称)", "监测状态"])
        self.sub_list.horizontalHeader().setStretchLastSection(False)  # 取消自动拉伸
        self.sub_list.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)  # 支持手动调整列宽
        self.sub_list.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.sub_list.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.sub_list.setWordWrap(True)
        self.sub_list.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.sub_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.sub_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.sub_list.itemClicked.connect(self._on_sub_selected)
        # 添加滚动条，确保所有排放口都能显示
        self.sub_list.setMinimumHeight(600)
        # 设置列的初始宽度
        self.sub_list.setColumnWidth(0, 350)  # 排放口列初始宽度
        self.sub_list.setColumnWidth(1, 100)   # 监测状态列初始宽度
        # 确保表头文字完整显示，不自动换行
        self.sub_list.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.sub_list.horizontalHeader().setMinimumSectionSize(80)  # 最小列宽
        self.sub_list.verticalHeader().setVisible(False)
        left_panel_inner.addWidget(self.sub_list)
        self.left_panel.setLayout(left_panel_inner)

        # 设置左侧面板宽度
        self.left_panel.setMinimumWidth(420)
        self.left_panel.setMaximumWidth(420)

        # 组装左侧容器：列表 + 收起按钮
        left_container_layout.addWidget(self.left_panel)
        left_container_layout.addWidget(self.toggle_btn)

        main_layout.addWidget(left_container)

        # 右侧：主内容区
        self.right_panel = QTabWidget()
        right_tab_style = f"""
            QTabWidget::pane {{
                border: 2px solid {COLORS['primary']};
                border-radius: 10px;
                background: {COLORS['bg_card']};
            }}
        """
        self.right_panel.setStyleSheet(right_tab_style)

        # Tab 1: 实时监控
        self.realtime_tab = self._create_realtime_tab()
        self.right_panel.addTab(self.realtime_tab, "📊 实时监控")

        # Tab 2: 历史数据
        self.history_tab = self._create_history_tab()
        self.right_panel.addTab(self.history_tab, "📈 历史数据")

        # Tab 3: 数据预测
        self.prediction_tab = self._create_prediction_tab()
        self.right_panel.addTab(self.prediction_tab, "🔮 数据预测")

        # Tab 4: 异常记录（v5.69：超标/故障/异常/预警 记录、查询与导出）
        self.abnormal_tab = self._create_abnormal_tab()
        self.right_panel.addTab(self.abnormal_tab, "⚠️ 异常记录")

        # Tab 5: 预警设置
        self.settings_tab = self._create_settings_tab()
        self.right_panel.addTab(self.settings_tab, "⚙️ 系统设置")

        # 添加tab切换事件处理，确保图表在切换时正确显示
        self.right_panel.currentChanged.connect(self._on_tab_changed)

        # 右侧添加到主布局
        main_layout.addWidget(self.right_panel, 1)  # 右侧自动拉伸

        # 状态栏
        self.statusBar().setStyleSheet(f"""
            QStatusBar {{
                background: {COLORS['bg_dark']};
                color: {COLORS['text_primary']};
                border-top: 2px solid {COLORS['primary']};
                padding: 5px;
            }}
        """)
        self._update_status_bar()

        # v5.57：启动后异步检测 GitHub 上是否有新版本，旧版运行也能收到升级提示
        self._start_version_check()

    def _create_realtime_tab(self):
        """创建实时监控标签页"""
        widget = QWidget()
        layout = QVBoxLayout()
        layout.setSpacing(15)
        layout.setContentsMargins(15, 15, 15, 15)

        # 工具栏
        toolbar_widget = QWidget()
        toolbar = QHBoxLayout(toolbar_widget)
        toolbar.setContentsMargins(0, 0, 0, 0)

        self.last_update_label = QLabel("最后更新: --")
        self.last_update_label.setStyleSheet(f"""
            color: {COLORS['accent']};
            font-size: 14px;
            font-weight: bold;
            padding: 8px 16px;
            background: {COLORS['bg_input']};
            border-radius: 6px;
            border-left: 3px solid {COLORS['accent']};
        """)
        toolbar.addWidget(self.last_update_label)
        toolbar.addStretch()

        refresh_btn = QPushButton("🔄 立即刷新")
        refresh_btn.setMinimumWidth(120)
        refresh_btn.setMinimumHeight(35)
        refresh_btn.clicked.connect(self._refresh_data)
        refresh_btn.setStyleSheet(f"""
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['primary']}, stop:1 {COLORS['secondary']});
                color: white;
                border: none;
                border-radius: 6px;
                padding: 10px 20px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['secondary']}, stop:1 {COLORS['primary']});
            }}
        """)
        toolbar.addWidget(refresh_btn)

        layout.addWidget(toolbar_widget)

        # 排放口信息标题
        self.sub_info_label = QLabel("请选择排放口查看实时数据")
        self.sub_info_label.setStyleSheet(f"""
            color: {COLORS['accent']};
            font-size: 16px;
            font-weight: bold;
            padding: 12px 16px;
            background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                stop:0 {COLORS['bg_dark']}, stop:1 {COLORS['bg_card']});
            border-radius: 8px;
            border: 2px solid {COLORS['primary']};
        """)
        layout.addWidget(self.sub_info_label)

        # 数据表格
        table_group = QGroupBox("📊 实时监测数据")
        table_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['primary']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 8px;
                color: {COLORS['secondary']};
            }}
        """)
        table_layout = QVBoxLayout()

        self.realtime_table = QTableWidget()
        # v5.49：新增「排放量」列（接口不返回排放量，由 浓度×流量 计算得出）；
        # 原「单位」列此前写死为空字符串，现改为填充真实单位。
        self.realtime_table.setColumnCount(8)
        self.realtime_table.setHorizontalHeaderLabels(
            ["监测参数", "实测浓度", "折算浓度", "单位",
             "排放量(kg)", "排放标准", "折算状态", "监测状态"])
        self.realtime_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.realtime_table.setWordWrap(True)
        self.realtime_table.verticalHeader().setDefaultSectionSize(32)
        self.realtime_table.setStyleSheet(f"""
            QTableWidget {{
                background: {COLORS['bg_input']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px;
                gridline-color: {COLORS['border']};
            }}
            QTableWidget::item {{
                padding: 10px;
                font-size: 13px;
            }}
        """)
        table_layout.addWidget(self.realtime_table)
        table_group.setLayout(table_layout)
        layout.addWidget(table_group)

        # 预警状态
        warning_group = QGroupBox("🚨 预警信息")
        warning_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['warning']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 8px;
                color: {COLORS['warning']};
            }}
        """)
        warning_layout = QVBoxLayout()

        self.warning_list = QLabel("✅ 暂无预警")
        self.warning_list.setStyleSheet(f"""
            color: {COLORS['success']};
            padding: 15px;
            background: {COLORS['bg_dark']};
            border-radius: 6px;
            border: 1px solid {COLORS['border']};
            font-size: 14px;
        """)
        self.warning_list.setWordWrap(True)
        warning_layout.addWidget(self.warning_list)
        warning_group.setLayout(warning_layout)
        layout.addWidget(warning_group)

        widget.setLayout(layout)
        return widget

    def _create_history_tab(self):
        """创建历史数据标签页"""
        widget = QWidget()
        # 使用 stretch=0 固定查询栏，stretch=1 让两个内容区自动填充
        layout = QVBoxLayout()
        layout.setSpacing(8)
        layout.setContentsMargins(15, 15, 15, 15)

        # ── 查询条件（固定高度，不拉伸）───────────────────────────────────
        query_group = QGroupBox("🔍 查询条件")
        query_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['accent']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 8px;
                color: {COLORS['accent']};
            }}
        """)
        # 使用两行布局：第一行为主要条件，第二行为快捷按钮
        query_v_layout = QVBoxLayout()
        query_v_layout.setSpacing(6)

        # ── 第一行：排放口 + 时间类型 + 时间范围 + 操作按钮 ────────────────
        query_layout = QHBoxLayout()
        query_layout.setSpacing(8)

        query_layout.addWidget(QLabel("排放口:"))
        self.history_sub_combo = QComboBox()
        self.history_sub_combo.setMinimumWidth(220)
        query_layout.addWidget(self.history_sub_combo)

        query_layout.addWidget(QLabel("数据类型:"))
        self.time_type_combo = QComboBox()
        self.time_type_combo.setMinimumWidth(90)
        self.time_type_combo.addItems(["分钟数据", "小时数据", "日数据", "月数据", "季度数据", "年数据"])
        self.time_type_combo.setCurrentIndex(1)  # 默认小时数据
        self.time_type_combo.currentIndexChanged.connect(self._on_time_type_changed)
        query_layout.addWidget(self.time_type_combo)

        # 开始时间
        _dt_style = f"""
            background: {COLORS['bg_input']};
            color: {COLORS['text_primary']};
            border: 1px solid {COLORS['border']};
            border-radius: 4px;
            padding: 4px;
        """
        self._start_lbl = QLabel("开始:")
        query_layout.addWidget(self._start_lbl)
        self.start_date = QDateEdit()
        self.start_date.setDate(QDate.currentDate().addDays(-7))
        self.start_date.setDisplayFormat("yyyy-MM-dd")
        self.start_date.setCalendarPopup(True)
        self.start_date.setStyleSheet(f"QDateEdit {{ {_dt_style} }}")
        query_layout.addWidget(self.start_date)

        self.start_time = QTimeEdit()
        self.start_time.setTime(QTime(0, 0))
        self.start_time.setDisplayFormat("HH:mm")
        self.start_time.setStyleSheet(f"QTimeEdit {{ {_dt_style} }}")
        query_layout.addWidget(self.start_time)

        # 结束时间
        self._end_lbl = QLabel("结束:")
        query_layout.addWidget(self._end_lbl)
        self.end_date = QDateEdit()
        self.end_date.setDate(QDate.currentDate())
        self.end_date.setDisplayFormat("yyyy-MM-dd")
        self.end_date.setCalendarPopup(True)
        self.end_date.setStyleSheet(f"QDateEdit {{ {_dt_style} }}")
        query_layout.addWidget(self.end_date)

        self.end_time = QTimeEdit()
        self.end_time.setTime(QTime(23, 59))
        self.end_time.setDisplayFormat("HH:mm")
        self.end_time.setStyleSheet(f"QTimeEdit {{ {_dt_style} }}")
        query_layout.addWidget(self.end_time)

        query_btn = QPushButton("🔍 查询")
        query_btn.clicked.connect(self._query_history)
        query_btn.setMinimumWidth(75)
        query_layout.addWidget(query_btn)

        export_btn = QPushButton("📥 导出Excel")
        export_btn.clicked.connect(self._export_history)
        export_btn.setMinimumWidth(95)
        query_layout.addWidget(export_btn)

        query_v_layout.addLayout(query_layout)

        # ── 第二行：快捷时间范围按钮 ─────────────────────────────────────
        quick_layout = QHBoxLayout()
        quick_layout.setSpacing(6)
        quick_layout.addWidget(QLabel("快速选择:"))

        _quick_btn_style = f"""
            QPushButton {{
                background: {COLORS.get('bg_input', '#2c3e50')};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
                border-radius: 4px;
                padding: 3px 10px;
                font-size: 12px;
            }}
            QPushButton:hover {{
                background: {COLORS['accent']};
                color: white;
            }}
        """
        quick_ranges = [
            ("今天",    "today"),
            ("昨天",    "yesterday"),
            ("近7天",   "7d"),
            ("近30天",  "30d"),
            ("本月",    "this_month"),
            ("上月",    "last_month"),
            ("本季度",  "this_quarter"),
            ("本年",    "this_year"),
            ("上一年",  "last_year"),
        ]
        for label, key in quick_ranges:
            btn = QPushButton(label)
            btn.setStyleSheet(_quick_btn_style)
            btn.setFixedHeight(24)
            btn.clicked.connect(lambda _, k=key: self._quick_set_time_range(k))
            quick_layout.addWidget(btn)

        quick_layout.addStretch()
        query_v_layout.addLayout(quick_layout)

        query_group.setLayout(query_v_layout)
        # 查询栏固定高度，不参与弹性分配
        query_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(query_group, 0)

        # ── 表格区域（含折叠标题栏）────────────────────────────────────────
        self.table_section = QWidget()
        self.table_section.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        table_section_layout = QVBoxLayout(self.table_section)
        table_section_layout.setSpacing(4)
        table_section_layout.setContentsMargins(0, 0, 0, 0)

        # 表格折叠标题栏
        table_header_bar = QWidget()
        table_header_bar.setFixedHeight(32)
        table_header_bar.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['primary']};
                border-radius: 6px;
            }}
        """)
        table_header_bar_layout = QHBoxLayout(table_header_bar)
        table_header_bar_layout.setContentsMargins(12, 0, 12, 0)
        table_header_bar_layout.setSpacing(6)

        table_title_lbl = QLabel("📋 历史数据表格")
        table_title_lbl.setStyleSheet("color: white; font-weight: bold; font-size: 13px; background: transparent;")
        self.table_toggle_btn = QPushButton("▲ 收起")
        self.table_toggle_btn.setFixedSize(70, 22)
        self.table_toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255,255,255,0.15);
                color: white;
                border: 1px solid rgba(255,255,255,0.4);
                border-radius: 4px;
                font-size: 11px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: rgba(255,255,255,0.3);
            }}
        """)
        self.table_toggle_btn.clicked.connect(self._toggle_history_table)
        table_header_bar_layout.addWidget(table_title_lbl)
        table_header_bar_layout.addStretch()
        table_header_bar_layout.addWidget(self.table_toggle_btn)

        # 表格内容区（可折叠）
        self.table_content = QWidget()
        self.table_content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        table_content_layout = QVBoxLayout(self.table_content)
        table_content_layout.setContentsMargins(0, 4, 0, 0)
        table_content_layout.setSpacing(0)

        # 数据表格
        table_group = QGroupBox()
        table_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['primary']};
                border-radius: 6px;
                margin-top: 0px;
                padding-top: 6px;
            }}
        """)
        table_inner = QVBoxLayout()
        table_inner.setContentsMargins(6, 6, 6, 6)
        table_inner.setSpacing(4)
        self.history_table = QTableWidget()
        self.history_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.history_table.setStyleSheet(f"""
            QTableWidget {{
                background: {COLORS['bg_input']};
                border: none;
                border-radius: 4px;
            }}
        """)
        table_inner.addWidget(self.history_table)

        # 分页工具栏
        page_bar = QHBoxLayout()
        page_bar.setContentsMargins(0, 2, 0, 2)

        self.page_prev_btn = QPushButton("◀ 上一页")
        self.page_prev_btn.setFixedWidth(90)
        self.page_prev_btn.setEnabled(False)
        self.page_prev_btn.clicked.connect(self._history_prev_page)
        self.page_prev_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['primary']};
                color: white;
                border-radius: 4px;
                padding: 4px 8px;
            }}
            QPushButton:disabled {{ background: {COLORS['border']}; color: #666; }}
        """)

        self.page_info_label = QLabel("第 0 页 / 共 0 页  (共 0 条)")
        self.page_info_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_info_label.setStyleSheet(f"color: {COLORS['text_primary']}; font-size: 12px;")

        self.page_next_btn = QPushButton("下一页 ▶")
        self.page_next_btn.setFixedWidth(90)
        self.page_next_btn.setEnabled(False)
        self.page_next_btn.clicked.connect(self._history_next_page)
        self.page_next_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['primary']};
                color: white;
                border-radius: 4px;
                padding: 4px 8px;
            }}
            QPushButton:disabled {{ background: {COLORS['border']}; color: #666; }}
        """)

        page_bar.addStretch()
        page_bar.addWidget(self.page_prev_btn)
        page_bar.addWidget(self.page_info_label)
        page_bar.addWidget(self.page_next_btn)
        page_bar.addStretch()
        table_inner.addLayout(page_bar)

        table_group.setLayout(table_inner)
        table_content_layout.addWidget(table_group)

        table_section_layout.addWidget(table_header_bar)
        table_section_layout.addWidget(self.table_content, 1)  # 内容区弹性撑满
        layout.addWidget(self.table_section, 1)

        # ── 图表区域（含折叠标题栏）────────────────────────────────────────
        self.chart_section = QWidget()
        self.chart_section.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        chart_section_layout = QVBoxLayout(self.chart_section)
        chart_section_layout.setSpacing(4)
        chart_section_layout.setContentsMargins(0, 0, 0, 0)

        # 图表折叠标题栏
        chart_header_bar = QWidget()
        chart_header_bar.setFixedHeight(32)
        chart_header_bar.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['secondary']};
                border-radius: 6px;
            }}
        """)
        chart_header_bar_layout = QHBoxLayout(chart_header_bar)
        chart_header_bar_layout.setContentsMargins(12, 0, 12, 0)
        chart_header_bar_layout.setSpacing(6)

        chart_title_lbl = QLabel("📈 数据趋势图")
        chart_title_lbl.setStyleSheet("color: white; font-weight: bold; font-size: 13px; background: transparent;")
        self.chart_toggle_btn = QPushButton("▲ 收起")
        self.chart_toggle_btn.setFixedSize(70, 22)
        self.chart_toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255,255,255,0.15);
                color: white;
                border: 1px solid rgba(255,255,255,0.4);
                border-radius: 4px;
                font-size: 11px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: rgba(255,255,255,0.3);
            }}
        """)
        self.chart_toggle_btn.clicked.connect(self._toggle_history_chart)
        chart_header_bar_layout.addWidget(chart_title_lbl)
        chart_header_bar_layout.addStretch()
        chart_header_bar_layout.addWidget(self.chart_toggle_btn)

        # 图表内容区（可折叠）
        self.chart_content = QWidget()
        self.chart_content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        chart_content_layout = QVBoxLayout(self.chart_content)
        chart_content_layout.setContentsMargins(0, 4, 0, 0)
        chart_content_layout.setSpacing(0)

        chart_group = QGroupBox()
        chart_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['secondary']};
                border-radius: 6px;
                margin-top: 0px;
                padding-top: 6px;
            }}
        """)
        chart_inner = QVBoxLayout()
        chart_inner.setContentsMargins(6, 6, 6, 6)
        self.chart_widget = ChartWidget()
        self.chart_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        # 去掉 setMinimumHeight，让图表自由伸缩
        chart_inner.addWidget(self.chart_widget)
        chart_group.setLayout(chart_inner)
        chart_content_layout.addWidget(chart_group)

        chart_section_layout.addWidget(chart_header_bar)
        chart_section_layout.addWidget(self.chart_content, 1)  # 内容区弹性撑满
        layout.addWidget(self.chart_section, 1)

        widget.setLayout(layout)
        return widget

    def _create_prediction_tab(self):
        """创建数据预测标签页"""
        widget = QWidget()
        layout = QVBoxLayout()
        layout.setSpacing(8)
        layout.setContentsMargins(15, 15, 15, 15)

        # ── 控制栏（固定高度，不拉伸）─────────────────────────────────────
        pred_group = QGroupBox("🔮 预测设置")
        pred_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['accent']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 8px;
                color: {COLORS['accent']};
            }}
        """)
        pred_layout = QHBoxLayout()
        pred_layout.setSpacing(12)

        # 预测类型
        pred_layout.addWidget(QLabel("预测类型:"))
        self.pred_type_combo = QComboBox()
        # v5.46 新增「日排放量预测」：基于历史每日排放量外推未来 N 天
        self.pred_type_combo.addItems(["小时数据预测", "当日均值预测", "日排放量预测"])
        self.pred_type_combo.currentIndexChanged.connect(self._on_pred_type_changed)
        self.pred_type_combo.setToolTip(
            "小时数据预测：外推未来数小时\n"
            "当日均值预测：预测当日均值\n"
            "日排放量预测：基于历史日排放量预测未来每日排放量")
        pred_layout.addWidget(self.pred_type_combo)

        pred_layout.addSpacing(10)

        # 预测指标选择按钮
        param_btn = QPushButton("📊 预测指标")
        param_btn.setToolTip("选择需要预测的指标（不选则预测全部）")
        param_btn.setMinimumWidth(100)
        param_btn.clicked.connect(self._show_prediction_params_dialog)
        pred_layout.addWidget(param_btn)

        pred_layout.addSpacing(10)

        # 开始预测按钮
        self.pred_btn = QPushButton("🚀 开始预测")
        self.pred_btn.clicked.connect(self._run_prediction)
        self.pred_btn.setMinimumWidth(120)
        pred_layout.addWidget(self.pred_btn)

        pred_layout.addSpacing(10)

        # v5.58 新增：导出预测结果
        self.export_pred_btn = QPushButton("📥 导出预测")
        self.export_pred_btn.setMinimumWidth(110)
        self.export_pred_btn.setToolTip("将当前预测结果导出为 Excel（含未来逐日/逐时预测）")
        self.export_pred_btn.clicked.connect(self._export_prediction)
        pred_layout.addWidget(self.export_pred_btn)

        pred_layout.addSpacing(10)

        # v5.78：导入官网导出的历史数据（排放量 t → kg），作为日预测基准
        self.import_web_daily_btn = QPushButton("📄 导入官网日数据")
        self.import_web_daily_btn.setMinimumWidth(140)
        self.import_web_daily_btn.setToolTip(
            "选择官网「历史数据」导出的 Excel(.xls/.xlsx)，"
            "软件读取「排放量(t)」列并换算为 kg，作为日排放量预测基准，"
            "可与网页逐日核对")
        self.import_web_daily_btn.clicked.connect(self._import_web_daily)
        pred_layout.addWidget(self.import_web_daily_btn)

        pred_layout.addSpacing(10)

        # v5.58 新增：自学习校准状态指示
        self.pred_calib_label = QLabel("🧠 自学习: 0样本")
        self.pred_calib_label.setStyleSheet(
            f"color: {COLORS['text_secondary']}; font-size: 12px; padding: 4px 6px;")
        self.pred_calib_label.setToolTip("预测算法根据实际数据自动校准：样本越多，预测越准")
        pred_layout.addWidget(self.pred_calib_label)

        pred_layout.addSpacing(10)

        # 自动更新开关
        chk_style = f"""
            QCheckBox {{
                color: {COLORS['text_primary']};
                font-size: 14px;
                font-weight: bold;
                padding: 8px;
            }}
            QCheckBox::indicator {{
                width: 20px; height: 20px;
            }}
            QCheckBox::indicator:checked {{
                background: {COLORS['primary']};
                border: 2px solid {COLORS['primary']};
            }}
        """
        self.auto_update_checkbox = QCheckBox("🔄 自动更新")
        self.auto_update_checkbox.setChecked(self.auto_update_prediction)
        self.auto_update_checkbox.setStyleSheet(chk_style)
        self.auto_update_checkbox.stateChanged.connect(self._on_auto_update_changed)
        pred_layout.addWidget(self.auto_update_checkbox)

        pred_layout.addSpacing(10)

        # 声音报警开关
        self.sound_alarm_checkbox = QCheckBox("🔔 声音报警")
        self.sound_alarm_checkbox.setChecked(self.sound_alarm_enabled)
        self.sound_alarm_checkbox.setStyleSheet(chk_style)
        self.sound_alarm_checkbox.stateChanged.connect(self._on_sound_alarm_changed)
        pred_layout.addWidget(self.sound_alarm_checkbox)

        # 声音类型下拉框
        self.sound_type_combo = QComboBox()
        self.sound_type_combo.addItems(["叮咚（提示音）", "滴滴（急促音）", "警报（连续音）"])
        self.sound_type_combo.setCurrentIndex(0)
        self.sound_type_combo.setToolTip("选择预警声音类型")
        self.sound_type_combo.setFixedWidth(120)
        self.sound_type_combo.currentIndexChanged.connect(self._on_sound_type_changed)
        pred_layout.addWidget(self.sound_type_combo)

        pred_layout.addSpacing(15)

        # 预测未来小时数（仅小时预测模式有效）
        self._pred_horizon_label = QLabel("预测未来:")
        pred_layout.addWidget(self._pred_horizon_label)
        self.pred_horizon_combo = QComboBox()
        self.pred_horizon_combo.addItems(["1小时", "2小时", "3小时"])
        self.pred_horizon_combo.setCurrentIndex(self.prediction_horizon - 1)
        self.pred_horizon_combo.currentIndexChanged.connect(self._on_pred_horizon_changed)
        self.pred_horizon_combo.setToolTip("小时数据预测时，向后预测几个小时")
        pred_layout.addWidget(self.pred_horizon_combo)

        pred_layout.addSpacing(10)

        # v5.46 新增：日排放量预测的未来天数（仅「日排放量预测」模式有效）
        self.daily_horizon_label = QLabel("预测天数:")
        pred_layout.addWidget(self.daily_horizon_label)
        self.daily_horizon_combo = QComboBox()
        self.daily_horizon_combo.addItems(["3天", "7天", "15天", "30天"])
        self.daily_horizon_combo.setCurrentIndex(1)   # 默认 7 天
        self.daily_horizon_combo.setFixedWidth(90)
        self.daily_horizon_combo.setToolTip("日排放量预测时，向后预测未来多少天")
        self.daily_horizon_combo.currentIndexChanged.connect(
            self._on_daily_horizon_changed)
        pred_layout.addWidget(self.daily_horizon_combo)

        # v5.46：默认隐藏，仅在选中「日排放量预测」时显示
        self.daily_horizon_label.setVisible(False)
        self.daily_horizon_combo.setVisible(False)

        # v5.58 新增：基线方式选择（仅「日排放量预测」模式有效）
        self.baseline_mode_label = QLabel("基线方式:")
        pred_layout.addWidget(self.baseline_mode_label)
        self.baseline_mode_combo = QComboBox()
        # 顺序即映射；默认第0项 = 上一天 + 前10个工作日
        self.baseline_mode_combo.addItems([
            "上一天+前10个工作日", "仅上一天", "仅前10个工作日",
            "全部历史", "⚙ 自定义..."])
        self.baseline_mode_combo.setCurrentIndex(0)
        self.baseline_mode_combo.setFixedWidth(160)
        self.baseline_mode_combo.setToolTip("日排放量预测的基线取值方式（默认采用上一天与前10个工作日数据）")
        self.baseline_mode_combo.currentIndexChanged.connect(
            self._on_baseline_mode_changed)
        pred_layout.addWidget(self.baseline_mode_combo)

        # v5.58 新增：自定义基线配置按钮（点开后设置上一天/前N工作日/全部历史）
        self.baseline_custom_btn = QPushButton("⚙ 基准设置")
        self.baseline_custom_btn.setFixedWidth(90)
        self.baseline_custom_btn.setToolTip("自主设置基线取值（上一天 / 前N个工作日 / 全部历史 / 自由时间段 任意设置）")
        self.baseline_custom_btn.clicked.connect(self._open_baseline_custom_dialog)
        pred_layout.addWidget(self.baseline_custom_btn)

        # 默认隐藏，仅在选中「日排放量预测」时显示
        self.baseline_mode_label.setVisible(False)
        self.baseline_mode_combo.setVisible(False)
        self.baseline_custom_btn.setVisible(False)

        pred_layout.addStretch()
        pred_group.setLayout(pred_layout)
        pred_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(pred_group, 0)

        # ── 预测结果区域（含折叠标题栏）───────────────────────────────────
        self.pred_result_section = QWidget()
        self.pred_result_section.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        pred_result_layout = QVBoxLayout(self.pred_result_section)
        pred_result_layout.setSpacing(4)
        pred_result_layout.setContentsMargins(0, 0, 0, 0)

        # 折叠标题栏
        pred_result_header = QWidget()
        pred_result_header.setFixedHeight(32)
        pred_result_header.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['primary']};
                border-radius: 6px;
            }}
        """)
        pred_result_header_layout = QHBoxLayout(pred_result_header)
        pred_result_header_layout.setContentsMargins(12, 0, 12, 0)
        pred_result_header_layout.setSpacing(6)

        pred_result_title = QLabel("📊 预测结果（全部排放口）")
        pred_result_title.setStyleSheet("color: white; font-weight: bold; font-size: 13px; background: transparent;")
        self.pred_result_toggle_btn = QPushButton("▲ 收起")
        self.pred_result_toggle_btn.setFixedSize(70, 22)
        self.pred_result_toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255,255,255,0.15);
                color: white;
                border: 1px solid rgba(255,255,255,0.4);
                border-radius: 4px;
                font-size: 11px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: rgba(255,255,255,0.3);
            }}
        """)
        self.pred_result_toggle_btn.clicked.connect(self._toggle_pred_result)
        pred_result_header_layout.addWidget(pred_result_title)
        pred_result_header_layout.addStretch()
        pred_result_header_layout.addWidget(self.pred_result_toggle_btn)

        # 内容区（可折叠）
        self.pred_result_content = QWidget()
        self.pred_result_content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        pred_result_content_layout = QVBoxLayout(self.pred_result_content)
        pred_result_content_layout.setContentsMargins(0, 4, 0, 0)
        pred_result_content_layout.setSpacing(0)

        result_group = QGroupBox()
        result_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['primary']};
                border-radius: 6px;
                margin-top: 0px;
                padding-top: 6px;
            }}
        """)
        result_inner = QVBoxLayout()
        result_inner.setContentsMargins(6, 6, 6, 6)
        result_inner.setSpacing(4)

        # 结果表格（列头由 _rebuild_pred_table_columns 在预测执行前动态生成）
        self.pred_table = QTableWidget()
        self.pred_table.setColumnCount(0)
        self.pred_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.pred_table.setStyleSheet(f"""
            QTableWidget {{
                background: {COLORS['bg_input']};
                border: none;
                border-radius: 4px;
                gridline-color: {COLORS['border']};
                font-size: 13px;
            }}
            QHeaderView::section {{
                background: {COLORS['bg_card']};
                color: {COLORS['text_primary']};
                padding: 6px;
                border: 1px solid {COLORS['border']};
                font-weight: bold;
            }}
            QTableWidget::item {{
                padding: 4px 8px;
                color: {COLORS['text_primary']};
            }}
        """)
        result_inner.addWidget(self.pred_table)

        # 旧的 label 保留（日均预测时展示额外信息）
        self.pred_result_label = QLabel('点击"开始预测"查看预测结果（将对所有排放口的所有参数进行预测）')
        self.pred_result_label.setWordWrap(True)
        self.pred_result_label.setStyleSheet(f"""
            color: {COLORS['text_secondary']};
            padding: 8px 15px;
            font-size: 12px;
        """)
        result_inner.addWidget(self.pred_result_label)

        result_group.setLayout(result_inner)
        pred_result_content_layout.addWidget(result_group)

        pred_result_layout.addWidget(pred_result_header)
        pred_result_layout.addWidget(self.pred_result_content, 1)
        # v5.20：结果区紧凑，趋势图区占比更大（1:2 拉伸比）
        layout.addWidget(self.pred_result_section, 1)

        # ── 预测图表区域（含折叠标题栏）───────────────────────────────────
        self.pred_chart_section = QWidget()
        self.pred_chart_section.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        pred_chart_layout = QVBoxLayout(self.pred_chart_section)
        pred_chart_layout.setSpacing(4)
        pred_chart_layout.setContentsMargins(0, 0, 0, 0)

        # 折叠标题栏
        pred_chart_header = QWidget()
        pred_chart_header.setFixedHeight(32)
        pred_chart_header.setStyleSheet(f"""
            QWidget {{
                background: {COLORS['secondary']};
                border-radius: 6px;
            }}
        """)
        pred_chart_header_layout = QHBoxLayout(pred_chart_header)
        pred_chart_header_layout.setContentsMargins(12, 0, 12, 0)
        pred_chart_header_layout.setSpacing(6)

        pred_chart_title = QLabel("📈 预测趋势图")
        pred_chart_title.setStyleSheet("color: white; font-weight: bold; font-size: 13px; background: transparent;")

        # 三项优化 T02：原单参数下拉框 pred_chart_param_combo 已移除，
        # 改为下方内容区的可勾选"对比参数"面板（多指标叠加，见 pred_compare_panel）。


        self.pred_chart_toggle_btn = QPushButton("▲ 收起")
        self.pred_chart_toggle_btn.setFixedSize(70, 22)
        self.pred_chart_toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255,255,255,0.15);
                color: white;
                border: 1px solid rgba(255,255,255,0.4);
                border-radius: 4px;
                font-size: 11px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: rgba(255,255,255,0.3);
            }}
        """)
        self.pred_chart_toggle_btn.clicked.connect(self._toggle_pred_chart)
        pred_chart_header_layout.addWidget(pred_chart_title)
        self.pred_chart_selected_label = QLabel("已选 0 项")
        self.pred_chart_selected_label.setStyleSheet(
            "color: white; font-size: 12px; background: transparent; padding: 0 10px;")
        pred_chart_header_layout.addWidget(self.pred_chart_selected_label)
        pred_chart_header_layout.addSpacing(12)
        pred_chart_header_layout.addStretch()
        pred_chart_header_layout.addWidget(self.pred_chart_toggle_btn)

        # 内容区（可折叠）
        self.pred_chart_content = QWidget()
        self.pred_chart_content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        pred_chart_content_layout = QVBoxLayout(self.pred_chart_content)
        pred_chart_content_layout.setContentsMargins(0, 4, 0, 0)
        pred_chart_content_layout.setSpacing(0)

        # v5.21：选择器 + 趋势图改用垂直 QSplitter，用户可拖拽调大小
        chart_splitter = QSplitter(Qt.Vertical)
        chart_splitter.setHandleWidth(6)
        chart_splitter.setChildrenCollapsible(False)
        self._pred_chart_splitter = chart_splitter
        pred_chart_content_layout.addWidget(chart_splitter, 1)

        # ── v5.20 三项优化 T06：嵌页式双栏"对比参数"选择器（搜索+分类）────────────
        # 取代原横向扁平 QListWidget（指标全挤一行、无法搜索分类）
        self.pred_compare_panel = QWidget()
        compare_layout = QHBoxLayout(self.pred_compare_panel)
        compare_layout.setContentsMargins(4, 4, 4, 4)
        compare_layout.setSpacing(8)

        # 中间：v5.25 下拉式多选选择器（按钮「对比参数 (N) ▾」+ 浮层勾选）
        self.param_picker = ParamPickerPanel()
        self.param_picker.selected_changed.connect(self._on_compare_params_changed)
        compare_layout.addWidget(self.param_picker, 1)

        # 右侧：模式 + 归一化（紧凑的侧栏）
        side_bar = QWidget()
        side_layout = QVBoxLayout(side_bar)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(6)
        side_bar.setMinimumWidth(150)
        side_bar.setMaximumWidth(200)

        # 模式开关：同排口多参数 / 同参数多排口
        mode_lbl = QLabel("对比模式:")
        mode_lbl.setStyleSheet(f"color: {COLORS['text_primary']}; font-size: 11px;")
        side_layout.addWidget(mode_lbl)
        self.pred_mode_combo = QComboBox()
        self.pred_mode_combo.addItems(["同排口多参数", "同参数多排口"])
        self.pred_mode_combo.setCurrentText(self._pred_chart_mode)
        self.pred_mode_combo.setFixedHeight(26)
        self.pred_mode_combo.setStyleSheet(f"""
            QComboBox {{
                background: {COLORS['bg_input']};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
                border-radius: 4px;
                padding: 0 6px;
                font-size: 12px;
            }}
        """)
        self.pred_mode_combo.currentTextChanged.connect(self._on_pred_mode_changed)
        side_layout.addWidget(self.pred_mode_combo)

        # 归一化按钮
        self.pred_normalize_btn = QPushButton("归一化: 关")
        self.pred_normalize_btn.setCheckable(True)
        self.pred_normalize_btn.setFixedHeight(28)
        self.pred_normalize_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['bg_input']};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
                border-radius: 4px;
                font-size: 12px;
                padding: 0 8px;
            }}
            QPushButton:checked {{
                background: {COLORS['primary']};
                color: white;
                font-weight: bold;
            }}
            QPushButton:hover {{ background: {COLORS['secondary']}; }}
        """)
        self.pred_normalize_btn.toggled.connect(self._on_normalize_toggled)
        side_layout.addWidget(self.pred_normalize_btn)
        side_layout.addStretch()

        compare_layout.addWidget(side_bar, 0)

        # 保留外部"全选 / 反选 / 清空"按钮命名（仅兼容旧引用），但绑定到
        # param_picker 的同义方法 —— 避免改动 pred_select_all_btn 等多余控件。
        self.pred_select_all_btn = None  # 已合并到 ParamPickerPanel 内
        self.pred_invert_btn = None
        self.pred_clear_btn = None

        chart_splitter.addWidget(self.pred_compare_panel)

        chart_group = QGroupBox()
        chart_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['secondary']};
                border-radius: 6px;
                margin-top: 0px;
                padding-top: 6px;
            }}
        """)
        chart_inner = QVBoxLayout()
        chart_inner.setContentsMargins(6, 6, 6, 6)
        self.pred_chart = ChartWidget()
        self.pred_chart.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        chart_inner.addWidget(self.pred_chart)
        chart_group.setLayout(chart_inner)
        chart_splitter.addWidget(chart_group)

        # v5.21：默认趋势图占大头（≈140:600），选择器可全折叠、趋势图不可折叠
        chart_splitter.setStretchFactor(0, 0)
        chart_splitter.setStretchFactor(1, 1)
        chart_splitter.setCollapsible(0, True)
        chart_splitter.setCollapsible(1, False)
        chart_splitter.setSizes([140, 600])

        pred_chart_layout.addWidget(pred_chart_header)
        pred_chart_layout.addWidget(self.pred_chart_content, 1)
        # v5.20：与上面对应，趋势图区获得更大空间（1:2 拉伸比）
        layout.addWidget(self.pred_chart_section, 2)

        widget.setLayout(layout)
        return widget

    def _create_settings_tab(self):
        """创建系统设置标签页"""
        widget = QWidget()
        layout = QVBoxLayout()
        layout.setSpacing(20)
        layout.setContentsMargins(20, 20, 20, 20)

        # 自动刷新设置
        refresh_group = QGroupBox("⚡ 自动刷新设置")
        refresh_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['secondary']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 8px;
                color: {COLORS['secondary']};
            }}
        """)
        refresh_layout = QVBoxLayout()
        refresh_layout.setSpacing(15)

        # 刷新时间设置
        time_layout = QHBoxLayout()
        time_layout.addWidget(QLabel("刷新间隔:"))

        self.refresh_spinbox = QSpinBox()
        self.refresh_spinbox.setRange(10, 3600)  # 10秒到1小时
        self.refresh_spinbox.setValue(int(self.refresh_interval / 1000))
        self.refresh_spinbox.setSuffix(" 秒")
        self.refresh_spinbox.setStyleSheet(f"""
            QSpinBox {{
                background: {COLORS['bg_input']};
                color: {COLORS['text_primary']};
                border: 2px solid {COLORS['border']};
                border-radius: 6px;
                padding: 8px;
                font-size: 14px;
                font-weight: bold;
            }}
            QSpinBox::up-button, QSpinBox::down-button {{
                background: {COLORS['primary']};
                border: none;
                border-radius: 4px;
                width: 20px;
            }}
            QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
                background: {COLORS['secondary']};
            }}
        """)
        time_layout.addWidget(self.refresh_spinbox)

        time_layout.addStretch()

        apply_refresh_btn = QPushButton("应用设置")
        apply_refresh_btn.clicked.connect(self._apply_refresh_settings)
        apply_refresh_btn.setMinimumWidth(120)
        time_layout.addWidget(apply_refresh_btn)

        refresh_layout.addLayout(time_layout)

        # 说明文本
        info_label = QLabel("💡 提示: 设置数据自动刷新的时间间隔。")
        info_label.setStyleSheet(f"""
            color: {COLORS['text_secondary']};
            padding: 10px;
            background: {COLORS['bg_input']};
            border-radius: 4px;
            border-left: 3px solid {COLORS['accent']};
        """)
        refresh_layout.addWidget(info_label)

        refresh_group.setLayout(refresh_layout)
        layout.addWidget(refresh_group)

        # 预警阈值设置
        threshold_group = QGroupBox("🚨 预警阈值设置")
        threshold_group.setStyleSheet(f"""
            QGroupBox {{
                border: 2px solid {COLORS['warning']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 8px;
                color: {COLORS['warning']};
            }}
        """)
        threshold_layout = QVBoxLayout()
        self.threshold_table = QTableWidget()
        self.threshold_table.setColumnCount(4)
        self.threshold_table.setHorizontalHeaderLabels(["参数名称", "下限", "上限", "操作"])
        self.threshold_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.threshold_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.threshold_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.threshold_table.setColumnWidth(3, 80)
        self.threshold_table.setStyleSheet(f"""
            QTableWidget {{
                background: {COLORS['bg_input']};
                border: 2px solid {COLORS['border']};
                border-radius: 6px;
            }}
        """)
        threshold_layout.addWidget(self.threshold_table)
        threshold_group.setLayout(threshold_layout)
        layout.addWidget(threshold_group)

        # 保存按钮和预警历史按钮
        save_layout = QHBoxLayout()
        save_layout.addStretch()

        save_btn = QPushButton("💾 保存所有设置")
        save_btn.setFont(QFont("Microsoft YaHei", 11, QFont.Weight.Bold))
        save_btn.setMinimumWidth(200)
        save_btn.setMinimumHeight(45)
        save_btn.clicked.connect(self._save_thresholds)
        save_btn.setStyleSheet(f"""
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {COLORS['primary']}, stop:1 {COLORS['secondary']});
                color: white;
                border: 2px solid {COLORS['secondary']};
                border-radius: 10px;
                padding: 12px 30px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {COLORS['secondary']}, stop:1 {COLORS['primary']});
            }}
        """)
        save_layout.addWidget(save_btn)

        history_btn = QPushButton("📋 查看预警历史")
        history_btn.setFont(QFont("Microsoft YaHei", 11, QFont.Weight.Bold))
        history_btn.setMinimumWidth(200)
        history_btn.setMinimumHeight(45)
        history_btn.clicked.connect(self._show_warning_history)
        history_btn.setStyleSheet(f"""
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {COLORS['warning']}, stop:1 {COLORS['primary']});
                color: white;
                border: 2px solid {COLORS['primary']};
                border-radius: 10px;
                padding: 12px 30px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {COLORS['primary']}, stop:1 {COLORS['warning']});
            }}
        """)
        save_layout.addWidget(history_btn)

        layout.addLayout(save_layout)

        # 今日预警统计
        stats_layout = QHBoxLayout()
        stats_layout.addStretch()

        today_count = self.warning_system.get_warning_count_today()
        self.today_warning_label = QLabel(f"📊 今日预警次数: {today_count}")
        self.today_warning_label.setStyleSheet(f"""
            color: {COLORS['text_primary']};
            font-size: 14px;
            padding: 10px 20px;
            background: {COLORS['bg_input']};
            border-radius: 6px;
            border: 1px solid {COLORS['border']};
        """)
        stats_layout.addWidget(self.today_warning_label)

        # 保存标签引用以便后续更新
        self._today_warning_label = self.today_warning_label

        layout.addLayout(stats_layout)

        layout.addStretch()

        self._load_thresholds()
        widget.setLayout(layout)
        return widget

    def _apply_refresh_settings(self):
        """应用刷新设置"""
        interval_seconds = self.refresh_spinbox.value()
        self.refresh_interval = interval_seconds * 1000

        # 重启定时器
        self.refresh_timer.stop()
        self.refresh_timer.start(self.refresh_interval)

        self._update_status_bar()
        QMessageBox.information(self, "设置成功",
                               f"自动刷新间隔已更新为 {interval_seconds} 秒")

    def _check_memory(self):
        """检查并管理内存使用"""
        import psutil
        try:
            process = psutil.Process()
            memory_info = process.memory_info()
            memory_mb = memory_info.rss / 1024 / 1024

            if memory_mb > self._memory_threshold_mb:
                logger.warning(f"[MEMORY] 内存使用较高: {memory_mb:.1f}MB，执行GC")
                gc.collect()

            # 清理过期缓存
            self._cleanup_expired_cache()

            # 记录内存使用（仅在debug模式）
            if memory_mb > 100:
                logger.debug(f"[MEMORY] 当前内存: {memory_mb:.1f}MB")
        except ImportError:
            # psutil 未安装，静默跳过
            pass
        except Exception as e:
            logger.debug(f"[MEMORY] 内存检查失败: {e}")

    def _cleanup_expired_cache(self):
        """清理过期的缓存数据"""
        now = time.time()
        # v5.53：worker 线程可能并发写入，遍历 + 删除必须持锁，
        # 否则会抛 "dictionary changed size during iteration"。
        lock = getattr(self, '_cache_lock', None)
        if lock:
            lock.acquire()
        try:
            # 清理API缓存
            expired_keys = [
                k for k, v in self._api_data_cache.items()
                if now - v[0] > self._api_cache_ttl
            ]
            for k in expired_keys:
                self._api_data_cache.pop(k, None)

            # 限制API缓存大小
            if len(self._api_data_cache) > 500:
                sorted_keys = sorted(self._api_data_cache, key=lambda k: self._api_data_cache[k][0])
                for k in sorted_keys[:len(sorted_keys) // 3]:
                    self._api_data_cache.pop(k, None)
        finally:
            if lock:
                lock.release()

        # 清理预测结果缓存
        if len(self._pred_result_cache) > self._pred_cache_max:
            sorted_keys = sorted(self._pred_result_cache, key=lambda k: self._pred_result_cache[k].get('_time', 0))
            for k in sorted_keys[:len(sorted_keys) // 3]:
                self._pred_result_cache.pop(k, None)

    def _update_status_bar(self):
        """更新状态栏信息（含当前 EXE 文件的生成时间，便于确认是否更新到最新版）"""
        interval_seconds = int(self.refresh_interval / 1000)
        try:
            exe_path = sys.executable
            _gen = datetime.fromtimestamp(os.path.getmtime(exe_path))
            exe_info = f"📦 {os.path.basename(exe_path)} 生成于 {_gen.strftime('%Y-%m-%d %H:%M')}"
        except Exception:
            exe_info = ""
        self.statusBar().showMessage(
            f"✓ 已登录: {self.username} | "
            f"📊 版本 v{APP_RELEASE_VERSION} | "
            f"🔄 自动刷新: {interval_seconds}秒 | "
            f"{exe_info} | "
            f"📡 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        )

    def _setup_warning(self):
        """设置预警系统回调"""
        self.warning_system.set_warning_callback(self._on_warning_callback)

    def _on_warning_callback(self, warnings_detail, is_warning, max_level="正常"):
        """预警回调（支持多级预警）"""
        # 更新今日预警次数
        today_count = self.warning_system.get_warning_count_today()
        if hasattr(self, '_today_warning_label'):
            self._today_warning_label.setText(f"📊 今日预警次数: {today_count}")

        # v5.95：推送无条件调用——全部恢复正常时 warnings_detail 为空，
        # 由推送状态机把「上轮有、本轮消失」的参数判为恢复并发恢复摘要。
        # 旧版仅在 is_warning 时调用：恢复永远不推，且状态滞留会让
        # 下次同级超标漏推（lvl == prev）。推送在后台线程，失败不阻断。
        if self._push_service is not None:
            try:
                self._push_service.push(warnings_detail, max_level)
            except Exception as e:
                logger.warning('预警推送失败: %s', e)

        if is_warning:
            # 根据最高预警等级设置颜色
            if max_level == "红色预警":
                border_color = "#dc2626"  # 红色
                text_color = "#dc2626"
                icon = "🔴"
            elif max_level == "橙色预警":
                border_color = "#ea580c"  # 橙色
                text_color = "#ea580c"
                icon = "🟠"
            else:  # 黄色预警
                border_color = "#ca8a04"  # 黄色
                text_color = "#ca8a04"
                icon = "🟡"

            text = f"{icon} {max_level}触发:\n\n"
            for w in warnings_detail:
                level_emoji = {
                    "红色预警": "🔴",
                    "橙色预警": "🟠",
                    "黄色预警": "🟡"
                }.get(w.get('level', ''), "")

                wtype = w.get('type', 'realtime')
                if wtype == 'realtime':
                    type_tag = "[实时]"
                elif 'prediction' in wtype:
                    pred_label = wtype.replace('prediction_', '')
                    type_tag = f"[预测·{pred_label}]"
                else:
                    type_tag = ""

                text += f"  {level_emoji} {w.get('ent_name', '')} - {w['subname']}  {type_tag}\n"
                text += f"      {w['param']}: {w['value']} (阈值: {w['threshold']})\n"
                text += f"      等级: {w['level']} | {w.get('datetime', '')}\n\n"

            self.warning_list.setText(text)
            self.warning_list.setStyleSheet(f"""
                color: {text_color};
                padding: 15px;
                background: {COLORS['bg_dark']};
                border-radius: 6px;
                border: 3px solid {border_color};
                font-size: 14px;
                font-weight: bold;
            """)
        else:
            self.warning_list.setText("✅ 暂无预警")
            self.warning_list.setStyleSheet(f"""
                color: {COLORS['success']};
                padding: 15px;
                background: {COLORS['bg_dark']};
                border-radius: 6px;
                border: 1px solid {COLORS['border']};
                font-size: 14px;
            """)

    def _toggle_left_panel(self):
        """切换左侧企业列表的显示/隐藏"""
        if self.left_panel.isVisible():
            self.left_panel.hide()
            self.toggle_btn.setText("▶")
            self.toggle_btn.setToolTip("点击展开企业列表")
        else:
            self.left_panel.show()
            self.toggle_btn.setText("◀")
            self.toggle_btn.setToolTip("点击收起企业列表")

    def _toggle_history_table(self):
        """切换历史数据表格的显示/隐藏"""
        if self.table_content.isVisible():
            # 收起：隐藏内容，将整个 section 压缩到只剩标题栏
            self.table_content.hide()
            self.table_section.setMaximumHeight(40)
            self.table_section.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.table_toggle_btn.setText("▼ 展开")
        else:
            # 展开：显示内容，解除高度限制，恢复弹性撑满
            self.table_content.show()
            self.table_section.setMaximumHeight(16777215)  # QWIDGETSIZE_MAX
            self.table_section.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.table_toggle_btn.setText("▲ 收起")

    def _toggle_history_chart(self):
        """切换历史数据趋势图的显示/隐藏"""
        if self.chart_content.isVisible():
            # 收起：隐藏内容，将整个 section 压缩到只剩标题栏
            self.chart_content.hide()
            self.chart_section.setMaximumHeight(40)
            self.chart_section.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.chart_toggle_btn.setText("▼ 展开")
        else:
            # 展开：显示内容，解除高度限制，恢复弹性撑满
            self.chart_content.show()
            self.chart_section.setMaximumHeight(16777215)  # QWIDGETSIZE_MAX
            self.chart_section.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.chart_toggle_btn.setText("▲ 收起")

    def _toggle_pred_result(self):
        """切换预测结果表格的显示/隐藏"""
        if self.pred_result_content.isVisible():
            # 收起
            self.pred_result_content.hide()
            self.pred_result_section.setMaximumHeight(40)
            self.pred_result_section.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.pred_result_toggle_btn.setText("▼ 展开")
        else:
            # 展开
            self.pred_result_content.show()
            self.pred_result_section.setMaximumHeight(16777215)
            self.pred_result_section.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.pred_result_toggle_btn.setText("▲ 收起")

    def _toggle_pred_chart(self):
        """切换预测趋势图的显示/隐藏"""
        if self.pred_chart_content.isVisible():
            # 收起
            self.pred_chart_content.hide()
            self.pred_chart_section.setMaximumHeight(40)
            self.pred_chart_section.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.pred_chart_toggle_btn.setText("▼ 展开")
        else:
            # 展开
            self.pred_chart_content.show()
            self.pred_chart_section.setMaximumHeight(16777215)
            self.pred_chart_section.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.pred_chart_toggle_btn.setText("▲ 收起")

    def _on_tab_changed(self, index):
        """tab切换事件处理，确保图表正确显示（v5.53：加异常护栏）"""
        try:
            self._on_tab_changed_impl(index)
        except BaseException as e:
            logger.error(f"tab切换处理异常: {e}", exc_info=True)

    def _on_tab_changed_impl(self, index):
        # 切换到历史数据tab时，仅在数据有更新（脏标记）时重绘曲线，避免每次切换都
        # 同步重跑 matplotlib 导致页面卡顿
        if index == 1:  # 历史数据tab
            if getattr(self, '_history_chart_dirty', False):
                all_rows = getattr(self, '_history_all_rows', [])
                display_params = getattr(self, '_history_display_params', [])
                codes = getattr(self, '_history_codes', '')
                if all_rows and display_params and codes:
                    try:
                        self._display_history_chart(all_rows, display_params, codes)
                        self._history_chart_dirty = False
                    except Exception as e:
                        print(f"[ERROR] 切换tab时显示曲线失败: {e}")

        # 切换到预测tab时，如果有预测数据则重新显示
        elif index == 2:  # 预测tab
            if hasattr(self, 'pred_chart') and self.pred_chart:
                # 触发图表重绘
                self.pred_chart.update()

        # 切换到异常记录tab时刷新表格（数据可能已被后台扫描更新）
        elif index == 3:  # 异常记录tab
            try:
                self._refresh_abnormal_table()
            except Exception as e:
                logger.warning(f"刷新异常记录表失败: {e}")

    # ── v5.69：异常记录（近24小时 超标/故障/异常/预警）────────────────────────
    def _start_abnormal_scan(self):
        """启动后台异常扫描（登录后自动 + 定时 + 手动按钮共用）"""
        try:
            if self._abnormal_scan_running:
                return
            clients = getattr(self.multi_client, 'clients', None) or {}
            if not clients:
                # v5.71：登录尚未就绪时短间隔重试（最多 6 次 / 30 秒内），
                # 避免 3 秒那次静默跳过后要干等 30 分钟的定时复扫
                retries = getattr(self, '_abnormal_scan_pending_retries', 0)
                if retries < 6:
                    self._abnormal_scan_pending_retries = retries + 1
                    QTimer.singleShot(5000, self._start_abnormal_scan)
                return   # 未登录任何企业，暂不扫描
            self._abnormal_scan_pending_retries = 0
            self._abnormal_scan_running = True
            if hasattr(self, 'abnormal_status_label'):
                self.abnormal_status_label.setText("⏳ 正在扫描近24小时异常数据...")
            warning_history = getattr(self.warning_system, 'warning_history', [])
            self._abnormal_worker = AbnormalScanWorker(
                self.multi_client, warning_history, self.abnormal_store, hours=24)
            self._abnormal_worker.scan_finished.connect(self._on_abnormal_scan_finished)
            self._abnormal_worker.finished.connect(self._on_abnormal_scan_worker_finished)
            self._abnormal_worker.start()
        except Exception as e:
            self._abnormal_scan_running = False
            logger.error(f"启动异常扫描失败: {e}", exc_info=True)

    def _on_abnormal_scan_worker_finished(self):
        """扫描线程结束清理引用"""
        self._abnormal_scan_running = False
        w = getattr(self, '_abnormal_worker', None)
        self._abnormal_worker = None
        if w is not None:
            try:
                w.deleteLater()
            except Exception:
                pass

    def _on_abnormal_scan_finished(self, records, added, error):
        """扫描完成：更新状态、刷新表格、有新增异常时主动弹窗提示"""
        try:
            self._abnormal_scanned_once = True
            records = records or []
            counts = {}
            for r in records:
                counts[r.get('type', '')] = counts.get(r.get('type', ''), 0) + 1
            if error:
                logger.warning(f"异常扫描失败: {error}")
                if hasattr(self, 'abnormal_status_label'):
                    self.abnormal_status_label.setText(f"❌ 扫描失败: {error}")
                return

            # v5.71：先刷新表格、再写扫描状态，避免被 _refresh_abnormal_table
            # 的「筛选结果 N 条」覆盖掉「✅ 扫描完成」
            self._refresh_abnormal_table()
            if hasattr(self, 'abnormal_status_label'):
                unmarked = self.abnormal_store.unmarked_count()
                if counts:
                    summary = '  '.join(f"{k}:{v}" for k, v in sorted(counts.items()))
                    self.abnormal_status_label.setText(
                        f"✅ 扫描完成（近24小时）：{summary}｜新增 {added} 条"
                        f"｜官网未标记 {unmarked} 条")
                else:
                    self.abnormal_status_label.setText("✅ 扫描完成：近24小时无异常数据")

            # 主动提示：有新增异常才弹窗，避免打扰。
            # v5.71：明细统计的是「本次扫描命中的全部记录」，标题相应区分
            # 「共发现 / 其中新增」，不再与 added 口径混淆。
            if added > 0:
                ent_counts = {}
                for r in records:
                    ent = r.get('ent', '')
                    ent_counts[ent] = ent_counts.get(ent, 0) + 1
                lines = ['  '.join(f"{k} {v}条" for k, v in sorted(counts.items()))]
                for ent, cnt in ent_counts.items():
                    lines.append(f"  • {ent}：{cnt}条")
                QMessageBox.information(
                    self, "异常数据提示",
                    f"近24小时扫描共发现 {len(records)} 条异常记录，"
                    f"其中新增 {added} 条"
                    f"（官网未标记 {self.abnormal_store.unmarked_count()} 条）：\n"
                    + "\n".join(lines)
                    + "\n\n（明细为本次扫描命中的全部记录，含此前已记录项）"
                      "\n标记状态以官网「日常工作 → 数据标记」为准，"
                      "请到「⚠️ 异常记录」页签查看，支持导出。")
        except BaseException as e:
            logger.error(f"异常扫描结果处理失败: {e}", exc_info=True)

    def _create_abnormal_tab(self):
        """创建异常记录标签页（v5.69）"""
        widget = QWidget()
        layout = QVBoxLayout()
        layout.setSpacing(10)
        layout.setContentsMargins(15, 15, 15, 15)

        # ── 工具栏：扫描按钮 + 条件筛选 ─────────────────────────────────────
        toolbar_widget = QWidget()
        toolbar = QHBoxLayout(toolbar_widget)
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(8)

        scan_btn = QPushButton("🔄 立即扫描")
        scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        scan_btn.clicked.connect(self._start_abnormal_scan)
        scan_btn.setStyleSheet(f"""
            QPushButton {{
                background: {COLORS['primary']}; color: white; border: none;
                border-radius: 6px; padding: 8px 16px; font-size: 13px; font-weight: bold;
            }}
            QPushButton:hover {{ background: {COLORS['secondary']}; }}
        """)
        toolbar.addWidget(scan_btn)

        toolbar.addWidget(QLabel("企业:"))
        self.abnormal_ent_combo = QComboBox()
        self.abnormal_ent_combo.setMinimumWidth(200)
        self.abnormal_ent_combo.addItem("全部企业", "")
        toolbar.addWidget(self.abnormal_ent_combo)

        toolbar.addWidget(QLabel("类型:"))
        self.abnormal_type_combo = QComboBox()
        self.abnormal_type_combo.addItem("全部类型", "")
        for t in ALL_TYPES:
            self.abnormal_type_combo.addItem(t, t)
        toolbar.addWidget(self.abnormal_type_combo)

        toolbar.addWidget(QLabel("时间:"))
        self.abnormal_start_dt = QDateTimeEdit(QDateTime.currentDateTime().addDays(-1))
        self.abnormal_end_dt = QDateTimeEdit(QDateTime.currentDateTime())
        for dt_edit in (self.abnormal_start_dt, self.abnormal_end_dt):
            dt_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
            dt_edit.setCalendarPopup(True)
            toolbar.addWidget(dt_edit)

        query_btn = QPushButton("🔍 查询")
        query_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        query_btn.clicked.connect(self._refresh_abnormal_table)
        toolbar.addWidget(query_btn)

        export_xlsx_btn = QPushButton("📥 导出Excel")
        export_xlsx_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        export_xlsx_btn.clicked.connect(lambda: self._export_abnormal('excel'))
        toolbar.addWidget(export_xlsx_btn)

        export_csv_btn = QPushButton("📄 导出CSV")
        export_csv_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        export_csv_btn.clicked.connect(lambda: self._export_abnormal('csv'))
        toolbar.addWidget(export_csv_btn)

        toolbar.addStretch()
        layout.addWidget(toolbar_widget)

        # ── 第二行：官网标记筛选（v5.75：只读，标记以官网"数据标记"为准）──────
        handle_widget = QWidget()
        handle_bar = QHBoxLayout(handle_widget)
        handle_bar.setContentsMargins(0, 0, 0, 0)
        handle_bar.setSpacing(8)

        handle_bar.addWidget(QLabel("官网标记:"))
        self.abnormal_marked_combo = QComboBox()
        self.abnormal_marked_combo.addItem("全部", "")
        self.abnormal_marked_combo.addItem("⏳ 官网未标记", "unmarked")
        self.abnormal_marked_combo.addItem("✅ 官网已标记", "marked")
        self.abnormal_marked_combo.currentIndexChanged.connect(
            self._refresh_abnormal_table)
        handle_bar.addWidget(self.abnormal_marked_combo)

        self.abnormal_unmarked_label = QLabel("")
        self.abnormal_unmarked_label.setStyleSheet(
            f"color: {COLORS['text_secondary']}; font-size: 12px;")
        handle_bar.addWidget(self.abnormal_unmarked_label)

        hint_label = QLabel("标记状态只读，来源：官网「日常工作 → 数据标记」")
        hint_label.setStyleSheet(
            f"color: {COLORS['text_secondary']}; font-size: 12px;")
        handle_bar.addWidget(hint_label)

        handle_bar.addStretch()
        layout.addWidget(handle_widget)

        # ── 状态标签 ────────────────────────────────────────────────────────
        self.abnormal_status_label = QLabel("点击「立即扫描」或等待自动扫描（登录后3秒 + 每30分钟）")
        self.abnormal_status_label.setStyleSheet(
            f"color: {COLORS['accent']}; font-size: 13px; font-weight: bold;")
        layout.addWidget(self.abnormal_status_label)

        # ── 记录表 ──────────────────────────────────────────────────────────
        self.abnormal_table = QTableWidget()
        headers = ["时间", "企业", "排放口", "参数", "类型", "官网标记", "数值",
                   "单位", "标准值", "原始标记", "说明", "记录时间"]
        self.abnormal_table.setColumnCount(len(headers))
        self.abnormal_table.setHorizontalHeaderLabels(headers)
        self.abnormal_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents)
        self.abnormal_table.horizontalHeader().setStretchLastSection(True)
        self.abnormal_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.abnormal_table.setAlternatingRowColors(True)
        self.abnormal_table.verticalHeader().setVisible(False)
        # v5.75：保留多选（方便批量查看/复制），但不提供任何本地标记操作
        self.abnormal_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        self.abnormal_table.setSelectionMode(
            QTableWidget.SelectionMode.ExtendedSelection)
        self.abnormal_table.setStyleSheet(f"""
            QTableWidget {{
                background: {COLORS['bg_card']};
                alternate-background-color: {COLORS['bg_dark']};
                gridline-color: {COLORS['border']};
                color: {COLORS['text_primary']};
            }}
            QHeaderView::section {{
                background: {COLORS['primary']}; color: white;
                padding: 6px; border: none; font-weight: bold;
            }}
        """)
        layout.addWidget(self.abnormal_table, 1)
        widget.setLayout(layout)
        return widget

    # 各类型在表格中的颜色（与官网口径一致：超标红/故障紫/停产灰）
    _ABNORMAL_TYPE_COLORS = {
        '超标': '#e74c3c',
        '故障': '#c678dd',
        '停产': '#888888',
        '异常': '#e67e22',
        '预警': '#f1c40f',
    }

    def _update_abnormal_tab_badge(self):
        """v5.74：异常记录页签标题带未处理数量，日常在其他页签也能一眼看到"""
        try:
            if not hasattr(self, 'abnormal_tab') or not hasattr(self, 'abnormal_store'):
                return
            idx = self.right_panel.indexOf(self.abnormal_tab)
            if idx < 0:
                return
            n = self.abnormal_store.unmarked_count()
            title = f"⚠️ 异常记录 ({n})" if n > 0 else "⚠️ 异常记录"
            if self.right_panel.tabText(idx) != title:
                self.right_panel.setTabText(idx, title)
            self.right_panel.setTabToolTip(
                idx, f"官网未标记异常 {n} 条（标记在官网「日常工作 → 数据标记」处理）"
                if n > 0 else "全部已由官网标记")
        except Exception as e:
            logger.debug(f"更新异常页签角标失败: {e}")

    def _abnormal_marked_filter(self):
        """当前「官网标记」筛选值：None=全部 / False=未标记 / True=已标记"""
        combo = getattr(self, 'abnormal_marked_combo', None)
        if combo is None:
            return None
        data = combo.currentData()
        if data == 'marked':
            return True
        if data == 'unmarked':
            return False
        return None

    def _refresh_abnormal_table(self):
        """按当前筛选条件刷新异常记录表"""
        if not hasattr(self, 'abnormal_table'):
            return
        try:
            ent = self.abnormal_ent_combo.currentData() or ''
            rtype = self.abnormal_type_combo.currentData() or ''
            start = self.abnormal_start_dt.dateTime().toString("yyyy-MM-dd HH:mm")
            end = self.abnormal_end_dt.dateTime().toString("yyyy-MM-dd HH:mm")
            records = self.abnormal_store.query(
                ent=ent, rtype=rtype, start=start, end=end,
                marked=self._abnormal_marked_filter())
            self._abnormal_current = records

            # 同步企业下拉选项（首次或企业变化时）
            ents = []
            for r in self.abnormal_store.records:
                e = r.get('ent', '')
                if e and e not in ents:
                    ents.append(e)
            current_ent = self.abnormal_ent_combo.currentData() or ''
            if ents != [self.abnormal_ent_combo.itemText(i)
                        for i in range(1, self.abnormal_ent_combo.count())]:
                self.abnormal_ent_combo.blockSignals(True)
                while self.abnormal_ent_combo.count() > 1:
                    self.abnormal_ent_combo.removeItem(1)
                for e in ents:
                    self.abnormal_ent_combo.addItem(e, e)
                idx = self.abnormal_ent_combo.findData(current_ent)
                self.abnormal_ent_combo.setCurrentIndex(idx if idx >= 0 else 0)
                self.abnormal_ent_combo.blockSignals(False)

            self.abnormal_table.setUpdatesEnabled(False)
            self.abnormal_table.setRowCount(len(records))
            for row_idx, r in enumerate(records):
                # v5.75：标记状态只读，取自官网"日常工作-数据标记"
                marked = bool(r.get('marked'))
                mark_text = r.get('mark_text', '')
                vals = [
                    r.get('time', ''),
                    r.get('ent', ''),
                    r.get('subname', ''),
                    r.get('param', ''),
                    r.get('type', ''),
                    '✅ 已标记' if marked else '⏳ 待标记',   # 官网标记
                    str(r.get('value', '')) if r.get('value', '') != '' else '--',
                    r.get('unit', ''),
                    str(r.get('std', '')) if r.get('std', '') != '' else '--',
                    (r.get('state_raw', '') + ('/' + r.get('status_raw', '')
                     if r.get('status_raw', '') else '')),
                    r.get('desc', ''),
                    r.get('detected_at', ''),
                ]
                type_color = QColor(self._ABNORMAL_TYPE_COLORS.get(
                    r.get('type', ''), COLORS['text_primary']))
                for col, text in enumerate(vals):
                    item = QTableWidgetItem(text)
                    if col == 5:       # 官网标记列
                        item.setForeground(QColor('#2ecc71' if marked else '#e67e22'))
                        item.setToolTip(
                            f"官网数据标记：{mark_text}"
                            if marked else
                            "官网尚未标记。请在官网「日常工作 → 数据标记」"
                            "处理后，此处会同步显示（软件内不可修改）")
                    elif col == 4:     # 类型列着色
                        item.setForeground(type_color)
                    elif marked:
                        # 官网已标记的整行淡化，便于一眼区分
                        item.setForeground(QColor('#7f8c8d'))
                    elif r.get('type') == '超标':
                        item.setForeground(QColor(self._ABNORMAL_TYPE_COLORS['超标']))
                    self.abnormal_table.setItem(row_idx, col, item)
            self.abnormal_table.setUpdatesEnabled(True)
            self.abnormal_table.resizeRowsToContents()

            if hasattr(self, 'abnormal_status_label') and records is not None:
                total_all = len(self.abnormal_store.records)
                unmarked = self.abnormal_store.unmarked_count()
                self.abnormal_status_label.setText(
                    f"筛选结果 {len(records)} 条 / 记录总数 {total_all} 条"
                    f"（官网未标记 {unmarked} 条，时间范围 {start} ~ {end}）")
            if hasattr(self, 'abnormal_unmarked_label'):
                unmarked = self.abnormal_store.unmarked_count()
                self.abnormal_unmarked_label.setText(
                    f"官网未标记 {unmarked} 条" if unmarked else "全部已标记")
                self.abnormal_unmarked_label.setStyleSheet(
                    "color: #e67e22; font-size: 12px; font-weight: bold;"
                    if unmarked else "color: #2ecc71; font-size: 12px;")
            # v5.74：同步页签角标（扫描完成/查询/切页后都会走到这里）
            self._update_abnormal_tab_badge()
        except BaseException as e:
            logger.error(f"刷新异常记录表异常: {e}", exc_info=True)

    def _export_abnormal(self, fmt: str = 'excel'):
        """导出当前筛选的异常记录为 Excel / CSV"""
        records = getattr(self, '_abnormal_current', None)
        if records is None:
            # 未点过查询时按当前条件现查一次
            try:
                ent = self.abnormal_ent_combo.currentData() or ''
                rtype = self.abnormal_type_combo.currentData() or ''
                start = self.abnormal_start_dt.dateTime().toString("yyyy-MM-dd HH:mm")
                end = self.abnormal_end_dt.dateTime().toString("yyyy-MM-dd HH:mm")
                records = self.abnormal_store.query(
                    ent=ent, rtype=rtype, start=start, end=end,
                    marked=self._abnormal_marked_filter())
            except Exception:
                records = []
        if not records:
            QMessageBox.warning(self, "提示", "当前筛选条件下暂无异常记录，请先查询或扫描")
            return

        default_name = f"异常记录_{datetime.now().strftime('%Y%m%d_%H%M')}.{fmt if fmt == 'csv' else 'xlsx'}"
        file_path, _ = QFileDialog.getSaveFileName(
            self, "导出异常记录", default_name,
            "Excel Files (*.xlsx)" if fmt == 'excel' else "CSV Files (*.csv)")
        if not file_path:
            return
        try:
            rows = [{
                '时间': r.get('time', ''),
                '企业': r.get('ent', ''),
                '排放口': r.get('subname', ''),
                '参数': r.get('param', ''),
                '类型': r.get('type', ''),
                '官网标记状态': '已标记' if r.get('marked') else '未标记',  # v5.75
                '官网标记内容': r.get('mark_text', ''),
                '数值': r.get('value', ''),
                '单位': r.get('unit', ''),
                '标准值': r.get('std', ''),
                '原始标记': (r.get('state_raw', '') + ('/' + r.get('status_raw', '')
                            if r.get('status_raw', '') else '')),
                '说明': r.get('desc', ''),
                '记录时间': r.get('detected_at', ''),
            } for r in records]
            # v5.95：纯 openpyxl/csv 写出（去掉 pandas 依赖）
            headers = list(rows[0].keys()) if rows else []
            if fmt == 'csv':
                _save_table_to_csv(file_path, headers, rows)
            else:
                _save_table_to_xlsx(file_path, headers, rows)
            _unmarked = sum(1 for r in records if not r.get('marked'))
            QMessageBox.information(
                self, "导出成功",
                f"已导出 {len(records)} 条异常记录（官网未标记 {_unmarked} 条、"
                f"已标记 {len(records) - _unmarked} 条）到：\n{file_path}")
        except Exception as e:
            QMessageBox.critical(self, "导出失败", f"导出异常记录失败: {e}")

    def _refresh_data(self):
        """刷新实时数据（全局异常保护，防止未捕获异常导致QTimer停止或程序崩溃）"""
        try:
            self._do_refresh_data()
        except Exception as e:
            logger.error(f"刷新数据异常: {e}", exc_info=True)
            # 不弹窗，只记录日志，避免干扰用户；QTimer会继续触发下次刷新
        except BaseException as e:
            # 捕获 MemoryError、SystemError 等非 Exception 子类
            logger.critical(f"刷新数据严重异常(BaseException): {e}", exc_info=True)
            # 尝试GC释放内存
            try:
                gc.collect()
            except Exception:
                pass

    def _schedule_refresh(self):
        """刷新统一入口（三项优化 T04：250ms 节流合并）。

        所有手动/定时器刷新都走这里。250ms 内的多次调用会被合并为一次，
        避免刷新风暴导致界面卡顿。真正的刷新在 ``_flush_refresh()`` 中执行。
        """
        if self._refresh_timer_coalesce is None:
            self._refresh_timer_coalesce = QTimer()
            self._refresh_timer_coalesce.setSingleShot(True)
            self._refresh_timer_coalesce.timeout.connect(self._flush_refresh)
        self._refresh_timer_coalesce.start(THROTTLE_MS)

    def _flush_refresh(self):
        """节流合并后真正执行的刷新（T04）"""
        self._refresh_data()

    def _do_refresh_data(self):
        """实际的数据刷新逻辑（v5.38: 取数+折算合并移入后台线程，主线程只做 UI 更新）"""
        self.last_update_label.setText(f"最后更新: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        self._update_status_bar()

        # ── 内存管理：定期执行垃圾回收（保留在主线程） ───────────────────────
        self._gc_counter += 1
        if self._gc_counter >= self._gc_interval:
            self._gc_counter = 0
            self._check_memory()

        # ── v5.38: 防止刷新风暴：上一轮后台取数仍在跑则跳过本次，绝不堆积线程 ──
        if getattr(self, '_refresh_worker_running', False):
            logger.info("后台刷新仍在进行，跳过本次刷新（防线程堆积）")
            return
        rw = getattr(self, '_refresh_worker', None)
        if rw is not None:
            try:
                if rw.isRunning():
                    logger.info("后台刷新仍在进行，跳过本次刷新（防线程堆积）")
                    return
            except RuntimeError:
                self._refresh_worker = None

        self._refresh_worker_running = True
        worker = RefreshDataWorker(self.multi_client)
        worker.data_ready.connect(self._on_refresh_data_ready)
        worker.fetch_failed.connect(self._on_refresh_fetch_failed)
        worker.finished.connect(self._on_refresh_worker_finished)
        self._refresh_worker = worker
        worker.start()

    def _on_refresh_data_ready(self, payload):
        """后台取数完成：在主线程更新 UI（v5.38）

        v5.53：捕获 BaseException —— 该槽由 worker 信号触发，槽内未捕获异常
        会被 PyQt5 转成 qFatal 直接终止进程。
        """
        try:
            grouped_data, grouped_data_for_warning = payload
            # 实时监控和预警系统都使用包含折算值的数据（主线程更新，供预测 worker 等读取）
            self.current_grouped_data = grouped_data_for_warning

            # 更新排放口列表
            self._update_sub_list(grouped_data)

            # 检查预警（使用包含折算值的数据）
            self.warning_system.check_and_alert(grouped_data_for_warning, self.thresholds)

            # 如果有选中的排放口，显示其数据
            if hasattr(self, 'selected_subid'):
                self._show_sub_realtime(self.selected_subid)

            # 三项优化 T04：预测改由 prediction_timer(60s) 统一触发，
            # 不再在每次数据刷新内叠加调用，避免重复预测导致卡顿

            logger.info(f"数据刷新完成，共 {len(grouped_data)} 个排放口")
        except BaseException as e:
            logger.error(f"刷新数据后处理异常: {e}", exc_info=True)
            try:
                from main import _write_crash_log
                _write_crash_log('REFRESH_UI_ERROR', traceback.format_exc())
            except Exception:
                pass

    def _on_refresh_fetch_failed(self, msg):
        """后台取数失败：仅提示，不弹窗阻塞定时器（v5.38）"""
        try:
            self.last_update_label.setText(
                f"最后更新: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ({msg})")
            logger.warning(f"获取实时数据失败: {msg}")
        except Exception:
            pass

    def _on_refresh_worker_finished(self):
        """后台刷新线程结束：清理引用，允许下一次刷新（v5.38）"""
        try:
            self._refresh_worker_running = False
            w = getattr(self, '_refresh_worker', None)
            self._refresh_worker = None
            if w is not None:
                try:
                    w.deleteLater()
                except Exception:
                    pass
        except BaseException as e:
            logger.error(f"刷新线程清理异常: {e}", exc_info=True)

    def _update_sub_list(self, grouped_data):
        """更新排放口列表（支持多企业）"""
        self.sub_list.setUpdatesEnabled(False)
        self.sub_list.setRowCount(len(grouped_data))
        for idx, (unique_key, data) in enumerate(grouped_data.items()):
            ent_name = data.get('ent_name', '')
            subname = data.get('subname', '')
            status = data.get('status', '未知')

            # 显示格式：企业名称 - 排口名称
            display_text = f"{ent_name} - {subname}" if ent_name else subname
            name_item = QTableWidgetItem(display_text)
            name_item.setToolTip(display_text)
            self.sub_list.setItem(idx, 0, name_item)
            status_item = QTableWidgetItem(status)
            status_item.setForeground(QColor(COLORS['success']) if status == '正常' else QColor(COLORS['warning']))
            self.sub_list.setItem(idx, 1, status_item)

            # 同时更新历史查询的下拉框
            exists = self.history_sub_combo.findData(unique_key)
            if exists == -1:
                self.history_sub_combo.addItem(display_text, unique_key)
        self.sub_list.setUpdatesEnabled(True)
        self.sub_list.resizeRowsToContents()

    def _on_sub_selected(self, item):
        """排放口选择事件（itemClicked 信号槽，需异常护栏：槽内未捕获异常会被 PyQt5 qFatal 杀进程）"""
        try:
            self._on_sub_selected_impl(item)
        except BaseException:
            logger.exception("[REALTIME] 排放口切换处理异常（已忽略，避免闪退）")
            try:
                from main import _write_crash_log
                _write_crash_log('SUB_SELECT_ERROR', traceback.format_exc())
            except Exception:
                pass

    def _on_sub_selected_impl(self, item):
        """排放口选择事件（实际实现）"""
        row = item.row()
        text_item = self.sub_list.item(row, 0)
        if text_item:
            display_text = text_item.text()
            # 从grouped_data中找到对应的unique_key
            for unique_key, data in getattr(self, 'current_grouped_data', {}).items():
                ent_name = data.get('ent_name', '')
                subname = data.get('subname', '')
                expected_text = f"{ent_name} - {subname}" if ent_name else subname
                if expected_text == display_text:
                    self.selected_subid = data.get('subid', unique_key)
                    self.selected_unique_key = unique_key
                    self.selected_subtype = data.get('subtype', '')
                    self.selected_ent_name = ent_name
                    self._show_sub_realtime(unique_key)
                    break

    def _show_sub_realtime(self, unique_key):
        """显示指定排放口的实时数据（自动补全实时接口未返回的参数）"""
        if not hasattr(self, 'current_grouped_data'):
            return

        sub_data = self.current_grouped_data.get(unique_key, {})
        params = sub_data.get('params', [])
        sub_type = sub_data.get('subtype', '')
        ent_name = sub_data.get('ent_name', '')
        subname = sub_data.get('subname', '')
        subtype_name = sub_data.get('subtype', '')
        subid = sub_data.get('subid', '')

        # 更新排放口标题
        title = f"📊 {ent_name} - {subname} ({subtype_name})"
        self.sub_info_label.setText(title)

        # ── 第一步：获取该排口真实 itemCode 列表（用于过滤/补全） ────────
        subtype_code = get_subtype_code(sub_type)
        try:
            codes_str = self._get_sub_itemcodes(subid, subname, subtype_code)
        except Exception:
            codes_str = ''
        code_list = [c.strip() for c in codes_str.split(',') if c.strip()] if codes_str else []

        # 构建 code <-> 中文名 映射（只基于该排口的 itemCode）
        code_to_name_local = {code: CODE_TO_NAME.get(code, code) for code in code_list}
        # 中文名 -> code（反向）
        name_to_code_local = {}
        for code, cname in code_to_name_local.items():
            # 优先保留第一个映射（避免多对一覆盖）
            if cname not in name_to_code_local:
                name_to_code_local[cname] = code

        # ── 第二步：确定该排口"应当显示"的参数列表 ──────────────────────
        # 从 GAS_PARAMS_DISPLAY / WATER_PARAMS_DISPLAY 中，只保留该排口 itemCode 里
        # 实际存在的参数（code_to_name_local 的值域），避免显示无关参数
        base_display_params = get_display_params_for_sub(sub_type)
        if code_list:
            # 只保留"在本排口 itemCode 里有对应 code"的参数
            # 同时也保留实时接口已返回的参数（name 包含 base_display_params 中某项）
            itemcode_names = set(code_to_name_local.values())  # 本排口所有参数的中文名
            display_params = [
                d for d in base_display_params
                if d in itemcode_names or any(d in n for n in itemcode_names)
            ]
            if not display_params:
                display_params = base_display_params  # 回退到全量（itemCode获取失败时）
        else:
            display_params = base_display_params

        # ── 第三步：从实时数据筛选已返回的参数（排除"监测中"等无效字符串值） ──
        # 实时值为字符串（如"监测中"）时视为无效，不显示实时值但保留该行占位
        filtered_params = []
        for p in params:
            pname = p.get('name', '')
            if not any(d in pname for d in display_params):
                continue
            val = p.get('value')
            # 若值是字符串且不是数字，视为无效（如"监测中"）
            if isinstance(val, str):
                try:
                    float(val)
                except (ValueError, TypeError):
                    val = None  # 标记为无效，后续用历史补充
            p_copy = dict(p)
            p_copy['value'] = val
            filtered_params.append(p_copy)

        # ── 第四步：找出实时数据中未覆盖的参数，用历史数据补充 ────────────
        covered_display = set()
        for p in filtered_params:
            pname = p.get('name', '')
            if p.get('value') is not None:  # 只有值有效才算已覆盖
                for d in display_params:
                    if d in pname:
                        covered_display.add(d)

        missing_display = [d for d in display_params if d not in covered_display]

        # ── 第三步（补充）：热电厂废气获取折算数据 ──────────────────────
        is_thermal_power = '热电' in ent_name and not is_water_sub(sub_type)
        corrected_values = {}  # code -> 折算值
        corrected_standards = {}  # code -> 折算排放标准（用于预警判断）

        # 打印调试信息
        logger.debug(f"[REALTIME] {ent_name}/{subname}: sub_type='{sub_type}', is_water={is_water_sub(sub_type)}, is_thermal={is_thermal_power}")
        logger.debug(f"[REALTIME] {ent_name}/{subname}: codes_str='{codes_str}', code_list={code_list}")
        logger.debug(f"[REALTIME] {ent_name}/{subname}: filtered_params codes={[(p.get('code'), type(p.get('code')).__name__) for p in filtered_params]}")

        # 如果 codes_str 为空，从实时数据直接提取 code（备用方案）
        if not codes_str and is_thermal_power:
            codes_from_realtime = set()
            for p in params:
                c = p.get('code')
                if c is not None:
                    try:
                        codes_from_realtime.add(str(int(float(c))))
                    except (ValueError, TypeError):
                        codes_from_realtime.add(str(c))
            codes_str = ','.join(sorted(codes_from_realtime, key=lambda x: int(x) if x.isdigit() else 0))
            code_list = list(codes_from_realtime)
            logger.debug(f"[REALTIME] {ent_name}/{subname}: 从实时数据提取codes_str='{codes_str}'")

        if is_thermal_power and codes_str:
            try:
                client_info = self.multi_client.get_client_by_subid(subid)
                if client_info:
                    _client = client_info["client"]
                    # 获取折算数据（showUpload=1）
                    logger.debug(f"[REALTIME] {ent_name}/{subname}: 正在获取折算数据, codes={codes_str}")
                    corrected_result = _client.get_minute_data_current_hour(subid, subtype_code, codes_str, True)
                    logger.debug(f"[REALTIME] {ent_name}/{subname}: API返回={corrected_result.get('rows', [])[:1] if corrected_result.get('rows') else '空'}")
                    corrected_rows = corrected_result.get('rows', [])
                    if corrected_rows:
                        # 取最新一条数据
                        latest = corrected_rows[0]
                        logger.debug(f"[REALTIME] {ent_name}/{subname}: 折算原始数据keys={list(latest.keys())}")
                        # 打印第一条数据的部分值
                        for k, v in list(latest.items())[:10]:
                            logger.debug(f"[REALTIME] {ent_name}/{subname}:   {k} = {v}")
                        for code in code_list:
                            # 尝试多种可能的折算字段名
                            found = False
                            for key in [f'cvt_{code}', f'Corrected_{code}', f'val_{code}', 'Cvt', 'Corrected', 'cvt']:
                                if key in latest:
                                    cvt_val = latest.get(key)
                                    if cvt_val is not None and cvt_val != '':
                                        try:
                                            corrected_values[code] = float(cvt_val)
                                            logger.debug(f"[REALTIME] {ent_name}/{subname}: code={code}, key={key}, val={cvt_val}")
                                            found = True
                                        except (ValueError, TypeError):
                                            pass
                                        break
                            if not found:
                                logger.debug(f"[REALTIME] {ent_name}/{subname}: code={code} 未找到折算字段")
                            # 同时获取折算排放标准
                            std_key = f'stand_{code}'
                            if std_key in latest:
                                std_val = latest.get(std_key)
                                if std_val is not None and std_val != '' and std_val != '-9999':
                                    try:
                                        corrected_standards[code] = float(std_val)
                                        logger.debug(f"[REALTIME] {ent_name}/{subname}: code={code}, 折算标准={std_val}")
                                    except (ValueError, TypeError):
                                        pass
                        logger.debug(f"[REALTIME] {ent_name}/{subname}: 获取到 {len(corrected_values)} 个折算值, {len(corrected_standards)} 个折算标准")
                        logger.debug(f"[REALTIME] {ent_name}/{subname}: corrected_values keys={list(corrected_values.keys())}")
                    else:
                        logger.debug(f"[REALTIME] {ent_name}/{subname}: 折算数据为空，error={corrected_result.get('error', '无')}")
            except Exception as e:
                logger.warning(f"[WARN] 获取热电厂折算数据失败: {e}")

        # v5.53：hist_latest 提到 if 之外声明 —— 流量参数可能不在 display_params 里，
        # 此时排口列表没有流量行，需要用这份补充历史数据兜底算排放量。
        hist_latest = {}
        hist_latest_time = {}
        if missing_display and codes_str:
            # 查最近2小时历史（分钟数据 index=-1），取最新有效分钟值
            try:
                from datetime import datetime as _dt, timedelta as _td
                client_info = self.multi_client.get_client_by_subid(subid)
                if client_info:
                    _client = client_info["client"]
                    _end   = _dt.now()
                    _start = _end - _td(hours=2)
                    _result = _client.query_history(
                        subid, subtype_code, codes_str,
                        _start.strftime('%Y-%m-%d %H:%M'),
                        _end.strftime('%Y-%m-%d %H:%M'),
                        index=-1, page=1, rows=120
                    )
                    hist_rows = _result.get('rows', [])
                    if hist_rows:
                        # 从最新到最旧逐行取值，取第一个有值的
                        _hist_time_raw = ''
                        for h_row in reversed(hist_rows):
                            if not _hist_time_raw:
                                _tr = h_row.get('DateTime', '')
                                if _tr:
                                    # 格式化时间：取 HH:MM（去掉秒和日期）
                                    try:
                                        if ' ' in _tr:
                                            _tpart = _tr.split(' ')[-1]
                                        else:
                                            _tpart = _tr
                                        _parts = _tpart.split(':')
                                        _hist_time_raw = f"{_parts[0]}:{_parts[1]}" if len(_parts) >= 2 else _tr
                                    except Exception:
                                        _hist_time_raw = _tr
                            for code in code_list:
                                vk = f"val_{code}"
                                hv = h_row.get(vk)
                                if hv is not None and code not in hist_latest:
                                    hist_latest[code] = hv
                                    hist_latest_time[code] = _hist_time_raw
            except Exception as e:
                print(f"[WARN] 补充历史数据失败: {e}")

            # 将缺失参数补充进 filtered_params（注意：code不在itemCode里的跳过，不显示）
            for missing_name in missing_display:
                code = name_to_code_local.get(missing_name)
                if not code:
                    # 该参数不在本排口的 itemCode 里 → 跳过，不显示
                    continue

                hist_val = hist_latest.get(code)
                # 从实时数据的 params 里找标准值
                std_val = ''
                for p in params:
                    if p.get('code') == code:
                        std_val = p.get('std', '')
                        break
                    # 也尝试通过 name 匹配
                    if missing_name in p.get('name', ''):
                        std_val = p.get('std', '')
                        break

                filtered_params.append({
                    'name': missing_name,
                    'code': code,
                    'value': hist_val,
                    'std': std_val,
                    'is_exceed': False,
                    '_is_hist': hist_val is not None,
                    '_is_补充': True,
                    '_hist_time': hist_latest_time.get(code, ''),
                })

        # ── 渲染表格（三项优化 T03：差量更新包裹，消除整表重绘闪烁）──────
        # v5.49 列顺序: 0=监测参数, 1=实测浓度, 2=折算浓度, 3=单位,
        #              4=排放量(kg), 5=排放标准, 6=折算状态, 7=监测状态
        # 排放量 = 浓度 × 流量（见 param_units 模块）
        from param_units import (
            get_param_unit, calc_emission_rate, find_flow_code,
            format_emission_rate, is_concentration_param,
            extract_emission_mass,
        )
        # 找出本排口的流量参数 code（排放量计算的乘数来源）
        flow_code = find_flow_code(code_list)
        # 从实时/补充数据中取流量值
        flow_value = None
        for p in filtered_params:
            try:
                pc = str(int(float(p.get('code', ''))))
            except (ValueError, TypeError):
                pc = str(p.get('code', '')).strip()
            if flow_code and pc == flow_code:
                fv = p.get('value')
                if fv not in (None, '', '--'):
                    try:
                        flow_value = float(fv)
                    except (ValueError, TypeError):
                        flow_value = None
                    # 服务端用 -9999 表示无效值
                    if flow_value is not None and flow_value <= 0:
                        flow_value = None
                break
        # v5.53：兜底 —— 排口列表里没有流量行（流量参数不在 display_params 中）时，
        # 用补充历史数据里的流量值，否则所有浓度参数的排放量都会显示 "--"。
        if flow_value is None and flow_code and hist_latest:
            _hf = hist_latest.get(flow_code)
            if _hf not in (None, '', '--'):
                try:
                    flow_value = float(_hf)
                    if flow_value <= 0:
                        flow_value = None
                except (ValueError, TypeError):
                    flow_value = None
        if flow_code and flow_value is None:
            logger.debug(f"[REALTIME] {ent_name}/{subname}: 流量参数 code={flow_code} 无有效值，排放量显示 --")

        self.realtime_table.setUpdatesEnabled(False)
        if not filtered_params:
            # 三项优化 T05：空状态占位，避免整表空白造成"卡死"误判
            self.realtime_table.setRowCount(1)
            ph = QTableWidgetItem(EMPTY_PLACEHOLDER)
            ph.setForeground(QColor("#888888"))
            self.realtime_table.setItem(0, 0, ph)
            self.realtime_table.setUpdatesEnabled(True)
            return
        self.realtime_table.setRowCount(len(filtered_params))
        for row, param in enumerate(filtered_params):
            name       = param.get('name', '')
            code_raw   = param.get('code', '')
            # 统一转换为纯数字字符串格式（去掉 .0 后缀）
            try:
                code = str(int(float(code_raw)))
            except (ValueError, TypeError):
                code = str(code_raw).strip()
            value      = param.get('value')       # 实测值
            corrected  = corrected_values.get(code)  # 折算值
            std        = param.get('std', '')
            is_exceed  = param.get('is_exceed', False)
            is_hist    = param.get('_is_hist', False)    # 来自历史数据
            is_补充    = param.get('_is_补充', False)    # 实时接口未返回

            self.realtime_table.setItem(row, 0, QTableWidgetItem(name))

            # ── 实测浓度列 ──────────────────────────────────────────────
            # v5.53：-9999 等哨兵值统一显示 '--'，不当作真实数值
            if value is not None:
                try:
                    if float(value) <= -9998:
                        value = None
                except (ValueError, TypeError):
                    pass
            if value is not None:
                val_text = str(value) + ("  (历史)" if is_hist else "")
            else:
                val_text = "--"
            value_item = QTableWidgetItem(val_text)
            if is_exceed:
                value_item.setForeground(QColor(COLORS['warning']))
            elif is_hist:
                value_item.setForeground(QColor("#aaaaaa"))
            self.realtime_table.setItem(row, 1, value_item)

            # ── 折算浓度列（热电厂废气显示，其他留空）──────────────────
            if is_thermal_power:
                if corrected is not None:
                    cvt_text = f"{corrected:.2f}"
                else:
                    cvt_text = "--"
                cvt_item = QTableWidgetItem(cvt_text)
                # 折算值超标时标红（优先使用折算标准判断）
                try:
                    # 优先使用服务端返回的折算标准
                    cvt_std = corrected_standards.get(code, std)
                    if cvt_std:
                        cvt_std_val = float(cvt_std) if isinstance(cvt_std, str) else cvt_std
                        if cvt_std_val > 0 and corrected is not None and corrected > cvt_std_val:
                            cvt_item.setForeground(QColor(COLORS['warning']))
                    elif std:
                        std_val = float(std) if std else 0
                        if std_val > 0 and corrected is not None and corrected > std_val:
                            cvt_item.setForeground(QColor(COLORS['warning']))
                except (ValueError, TypeError):
                    pass
                self.realtime_table.setItem(row, 2, cvt_item)
            else:
                self.realtime_table.setItem(row, 2, QTableWidgetItem("--"))

            # ── 单位列 ─────────────────────────────────────────────────
            # v5.49：此前写死为空字符串；现填充真实单位
            unit = get_param_unit(code)
            self.realtime_table.setItem(row, 3, QTableWidgetItem(unit if unit else "--"))

            # ── 排放量列（v5.49 新增）────────────────────────────────
            # 排放量 = 浓度 × 期间累计流量。浓度优先用折算值（热电厂），
            # 否则用实测值。该排口无流量参数、或本参数非浓度类时显示 "--"。
            # v5.50：先试服务端字段（实时接口文档未记录，防御性兼容），
            # 取不到再按公式计算。
            emis_val = extract_emission_mass(param, code)
            if emis_val is None and is_concentration_param(code) and flow_value:
                # v5.51：排放量用**实测值**，不用折算值。
                # 网页端实证（2026-10-13 截图）：SO2 实测13.7×127021/1e6=1.74
                # 与网页一致；若用折算14.5 则得 1.84，不符。
                base_conc = value
                if base_conc is not None:
                    emis_val = calc_emission_rate(base_conc, flow_value, code)
            self.realtime_table.setItem(
                row, 4, QTableWidgetItem(format_emission_rate(emis_val)))

            # ── 排放标准列 ─────────────────────────────────────────────
            # 热电厂废气显示折算标准，其他显示实测标准
            if is_thermal_power and corrected_standards.get(code):
                display_std = corrected_standards.get(code, std)
            else:
                display_std = std
            self.realtime_table.setItem(row, 5, QTableWidgetItem(str(display_std) if display_std else str(std)))

            # ── 折算状态列（热电厂废气显示折算是否超标）────────────────
            if is_thermal_power:
                if corrected is not None:
                    try:
                        # 优先使用服务端返回的折算标准
                        cvt_std = corrected_standards.get(code, std)
                        if cvt_std:
                            cvt_std_val = float(cvt_std) if isinstance(cvt_std, str) else cvt_std
                            if cvt_std_val > 0:
                                cvt_exceed = corrected > cvt_std_val
                                cvt_status_text = "超标" if cvt_exceed else "正常"
                                cvt_status_color = QColor(COLORS['warning']) if cvt_exceed else QColor(COLORS['success'])
                            else:
                                cvt_status_text = "正常"
                                cvt_status_color = QColor(COLORS['success'])
                        elif std:
                            std_val = float(std)
                            if std_val > 0:
                                cvt_exceed = corrected > std_val
                                cvt_status_text = "超标" if cvt_exceed else "正常"
                                cvt_status_color = QColor(COLORS['warning']) if cvt_exceed else QColor(COLORS['success'])
                            else:
                                cvt_status_text = "正常"
                                cvt_status_color = QColor(COLORS['success'])
                        else:
                            cvt_status_text = "正常"
                            cvt_status_color = QColor(COLORS['success'])
                    except (ValueError, TypeError):
                        cvt_status_text = "--"
                        cvt_status_color = QColor("#888888")
                else:
                    cvt_status_text = "--"
                    cvt_status_color = QColor("#888888")
                cvt_status_item = QTableWidgetItem(cvt_status_text)
                cvt_status_item.setForeground(cvt_status_color)
                self.realtime_table.setItem(row, 6, cvt_status_item)
            else:
                self.realtime_table.setItem(row, 6, QTableWidgetItem("--"))

            # ── 监测状态列 ─────────────────────────────────────────────
            # v5.69：官网返回的故障/停产标记优先展示（历史补充参数带 data_state）
            if param.get('data_state') == '故障':
                status_text = "故障"
                status_color = QColor("#c678dd")
            elif param.get('data_state') == '停产':
                status_text = "停产"
                status_color = QColor("#888888")
            elif is_补充 and value is None:
                status_text = "暂无数据"
                status_color = QColor("#888888")
            elif is_hist:
                _ht = param.get('_hist_time', '')
                status_text = f"{_ht}历史" if _ht else "历史参考"
                status_color = QColor("#aaaaaa")
            else:
                # 热电厂废气：优先用折算值判断，其次用实测值
                if is_thermal_power:
                    thermal_exceed = False
                    if corrected is not None:
                        try:
                            cvt_std = corrected_standards.get(code, std)
                            std_val = float(cvt_std) if cvt_std else (float(std) if std else 0)
                            thermal_exceed = (std_val > 0 and corrected > std_val)
                        except (ValueError, TypeError):
                            thermal_exceed = is_exceed
                    else:
                        thermal_exceed = is_exceed
                    status_text = "超标" if thermal_exceed else "正常"
                    status_color = QColor(COLORS['warning']) if thermal_exceed else QColor(COLORS['success'])
                else:
                    status_text = "超标" if is_exceed else "正常"
                    status_color = QColor(COLORS['warning']) if is_exceed else QColor(COLORS['success'])
            status_item = QTableWidgetItem(status_text)
            status_item.setForeground(status_color)
            self.realtime_table.setItem(row, 7, status_item)
        self.realtime_table.setUpdatesEnabled(True)
        self.realtime_table.resizeRowsToContents()

    def _on_time_type_changed(self, index):
        """数据类型切换时，智能显示/隐藏时分控件，并调整默认时间范围"""
        # 0=分钟, 1=小时, 2=日, 3=月, 4=季度, 5=年
        need_time = index in (0, 1)   # 分钟和小时需要时分控件
        self.start_time.setVisible(need_time)
        self.end_time.setVisible(need_time)

        today = QDate.currentDate()
        if index == 0:    # 分钟 → 默认今天
            self.start_date.setDate(today)
            self.end_date.setDate(today)
        elif index == 1:  # 小时 → 默认近7天
            self.start_date.setDate(today.addDays(-7))
            self.end_date.setDate(today)
        elif index == 2:  # 日 → 默认近30天
            self.start_date.setDate(today.addDays(-30))
            self.end_date.setDate(today)
        elif index == 3:  # 月 → 默认近6个月
            self.start_date.setDate(today.addMonths(-6))
            self.end_date.setDate(today)
        elif index == 4:  # 季度 → 默认近1年
            self.start_date.setDate(today.addMonths(-12))
            self.end_date.setDate(today)
        elif index == 5:  # 年 → 默认近3年
            self.start_date.setDate(today.addYears(-3))
            self.end_date.setDate(today)

    def _quick_set_time_range(self, key):
        """快捷设置时间范围"""
        today = QDate.currentDate()
        tt_idx = self.time_type_combo.currentIndex()  # 当前数据类型

        if key == "today":
            self.start_date.setDate(today)
            self.end_date.setDate(today)
            self.start_time.setTime(QTime(0, 0))
            self.end_time.setTime(QTime(23, 59))
        elif key == "yesterday":
            yesterday = today.addDays(-1)
            self.start_date.setDate(yesterday)
            self.end_date.setDate(yesterday)
            self.start_time.setTime(QTime(0, 0))
            self.end_time.setTime(QTime(23, 59))
        elif key == "7d":
            self.start_date.setDate(today.addDays(-6))
            self.end_date.setDate(today)
        elif key == "30d":
            self.start_date.setDate(today.addDays(-29))
            self.end_date.setDate(today)
        elif key == "this_month":
            self.start_date.setDate(QDate(today.year(), today.month(), 1))
            self.end_date.setDate(today)
            # 若是月/季度/年数据，自动切换类型
            if tt_idx <= 1:  # 分钟/小时 → 切日数据
                self.time_type_combo.setCurrentIndex(2)
        elif key == "last_month":
            first_this = QDate(today.year(), today.month(), 1)
            last_month_end = first_this.addDays(-1)
            last_month_start = QDate(last_month_end.year(), last_month_end.month(), 1)
            self.start_date.setDate(last_month_start)
            self.end_date.setDate(last_month_end)
            if tt_idx <= 1:
                self.time_type_combo.setCurrentIndex(2)
        elif key == "this_quarter":
            month = today.month()
            quarter_start_month = ((month - 1) // 3) * 3 + 1
            self.start_date.setDate(QDate(today.year(), quarter_start_month, 1))
            self.end_date.setDate(today)
            self.time_type_combo.setCurrentIndex(4)   # 切到季度数据
        elif key == "this_year":
            self.start_date.setDate(QDate(today.year(), 1, 1))
            self.end_date.setDate(today)
            self.time_type_combo.setCurrentIndex(5)   # 切到年数据
        elif key == "last_year":
            last_year = today.year() - 1
            self.start_date.setDate(QDate(last_year, 1, 1))
            self.end_date.setDate(QDate(last_year, 12, 31))
            self.time_type_combo.setCurrentIndex(5)

    def _query_history(self):
        """查询历史数据（支持分钟/小时/日/月/季度/年）"""
        unique_key = self.history_sub_combo.currentData()
        if not unique_key:
            QMessageBox.warning(self, "提示", "请选择排放口")
            return

        tt_idx = self.time_type_combo.currentIndex()
        # index: -1=分钟, 1=小时, 2=日, 3=月  （API 不直接支持季度/年，用月数据后端聚合）
        index_map = {0: -1, 1: 1, 2: 2, 3: 3, 4: 3, 5: 3}
        index = index_map.get(tt_idx, 1)
        # v5.80：服务端「流量(m3)」为 m³/h，分钟数据算排放量须 ×1/60
        self._history_time_scale = (1.0 / 60.0) if tt_idx == 0 else 1.0
        time_type_label = ["分钟数据", "小时数据", "日数据", "月数据", "季度数据", "年数据"][tt_idx]

        # v5.18: 日/月数据曾因带时间后缀返回空(index=2/3)，改为查小时数据后客户端聚合
        # v5.83：根因已修（api_client 对 index=2 剥离时间后缀），预测基准已改回
        # 服务端日数据；历史页维持小时聚合口径不变（月数据接口未验证，保持现状）
        _original_index = index
        # v5.89 数据来源原则：历史数据一律以官网服务端返回为准，禁止本地重算。
        # 日/月数据直接查服务端 index=2/3（服务端已提供权威 val_/ex_ 字段，
        # 且会对维护/标记数据修正，见 2026-11-21 实测：10-23 小时脏值 1.88亿，
        # 服务端日数据 ex_220=0.00130t 已修正）。
        # 旧版强制转小时数据再本地聚合成日，会把小时脏数据 Σ 进去，且用
        # 「浓度均值×流量均值」等本地推导替代服务端权威排放量——现已废弃。
        # 季度/年仍由月数据后端聚合（服务端无对应粒度接口）。
        print(f"[DEBUG] 历史查询 index={index}（直接使用服务端数据，不本地重算）")

        # 构造时间字符串
        start_date = self.start_date.date().toString("yyyy-MM-dd")
        end_date   = self.end_date.date().toString("yyyy-MM-dd")

        if tt_idx in (0, 1):  # 分钟/小时：带时分
            start_time = self.start_time.time().toString("HH:mm")
            end_time   = self.end_time.time().toString("HH:mm")
            start = f"{start_date} {start_time}"
            end   = f"{end_date} {end_time}"
        else:  # 日/月/季度/年：只用日期
            start = f"{start_date} 00:00"
            end   = f"{end_date} 23:59"

        # 获取排放口信息
        sub_data = self.current_grouped_data.get(unique_key, {})
        sub_type = sub_data.get('subtype', '')
        subid = sub_data.get('subid', unique_key)
        subtype_code = get_subtype_code(sub_type)
        subname = sub_data.get('subname', '')
        ent_name = sub_data.get('ent_name', '')

        # 判断是否为热电厂废气
        is_thermal_power = '热电' in ent_name and not is_water_sub(sub_type)

        # 获取监测项目代码 - 使用GetSubs接口获取itemCode
        try:
            codes = self._get_sub_itemcodes(subid, subname, subtype_code)
        except Exception as e:
            QMessageBox.warning(self, "查询失败", f"获取监测项目代码失败:\n{str(e)}")
            return

        if not codes:
            QMessageBox.warning(self, "提示", "无法获取监测项目代码")
            return

        # 获取显示参数列表（用于表格展示）
        display_params = get_display_params_for_sub(sub_type)

        # 查询（自动分页获取全量数据）
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            all_rows = []
            all_corrected_rows = []  # 折算数据
            current_page = 1
            page_size = 1000  # 每页请求1000条
            total = 0

            while True:
                # 请求当前页
                try:
                    result = self.multi_client.query_history(
                        subid, subtype_code, codes, start, end, index,
                        page=current_page, rows=page_size
                    )
                    # 如果是热电厂废气，同时获取折算数据
                    if is_thermal_power:
                        result_corrected = self.multi_client.query_history(
                            subid, subtype_code, codes, start, end, index,
                            page=current_page, rows=page_size, use_corrected=True
                        )
                except Exception as e:
                    QMessageBox.warning(self, "查询失败", f"第 {current_page} 页请求失败:\n{str(e)}")
                    return

                # 检查返回结果格式
                if not isinstance(result, dict):
                    QMessageBox.warning(self, "查询失败", f"第 {current_page} 页返回格式错误:\n{str(result)[:200]}")
                    return

                page_rows = result.get('rows', [])
                page_total = result.get('total', 0)

                # 收集折算数据
                if is_thermal_power and 'result_corrected' in dir():
                    page_corrected = result_corrected.get('rows', [])
                    all_corrected_rows.extend(page_corrected)

                # 第一页时记录 total
                if current_page == 1:
                    total = page_total

                # 打印调试信息
                print(f"[DEBUG] 第 {current_page} 页: 返回 {len(page_rows)} 条, total={page_total}")

                # 累加数据
                all_rows.extend(page_rows)

                # 判断是否还有下一页
                # 条件1: 本次返回的条数少于请求的条数（说明是最后一页）
                # 条件2: 已获取的条数 >= total（说明已经全部获取完毕）
                if len(page_rows) < page_size or len(all_rows) >= total:
                    break

                current_page += 1
                # 最多请求10页，防止无限循环
                if current_page > 10:
                    print(f"[DEBUG] 已请求10页，停止分页")
                    break

            # 打印最终统计
            print(f"[DEBUG] 历史数据查询完成: start={start}, end={end}, index={index}")
            print(f"[DEBUG] 服务端 total={total}, 实际获取={len(all_rows)} 条")

            # v5.89 数据来源原则：历史数据（分钟/小时/日/月）一律直接采用
            # 服务端返回值，不再本地重算。季度/年因服务端无对应粒度接口，
            # 由下方 _aggregate_to_quarter_or_year 基于月数据聚合（唯一例外）。
            print(f"[DEBUG] 历史数据 {len(all_rows)} 条直接采用服务端原值（未本地重算）")
            # 日/月/年查询调试：打印第一行数据的DateTime和前3个字段
            if all_rows:
                _sample = all_rows[0]
                _dt = _sample.get('DateTime', 'N/A')
                _keys = [k for k in _sample.keys() if not k.startswith('stand_') and not k.startswith('state_')][:5]
                print(f"[DEBUG] 首行时间={_dt}, 字段={_keys}")
            else:
                print(f"[DEBUG] 未返回任何数据行，请检查时间范围或index参数")

            # ── 季度/年数据：将月数据在客户端聚合 ────────────────────────
            if tt_idx in (4, 5) and all_rows:
                all_rows = self._aggregate_to_quarter_or_year(all_rows, codes, tt_idx)
                print(f"[DEBUG] 聚合后 {time_type_label} 共 {len(all_rows)} 条")

            # ── 热电厂废气：将折算数据合并到主数据 ───────────────────────
            if is_thermal_power and all_corrected_rows:
                print(f"[DEBUG] 合并折算数据: {len(all_corrected_rows)} 条")
                # 按时间戳建立折算数据索引
                corrected_index = {}
                for cr in all_corrected_rows:
                    dt = cr.get('DateTime', '')
                    if dt:
                        corrected_index[dt] = cr
                # 将折算值添加到主数据行
                for row in all_rows:
                    dt = row.get('DateTime', '')
                    if dt and dt in corrected_index:
                        cr = corrected_index[dt]
                        # 为每个code添加折算字段
                        for code in codes.split(','):
                            code = code.strip()
                            if code:
                                cvt_key = f'cvt_{code}'
                                if cvt_key in cr:
                                    row[cvt_key] = cr[cvt_key]

            # 保存全量数据，供分页和导出使用
            self._history_all_rows = all_rows
            self._history_display_params = display_params
            self._history_codes = codes
            self._history_time_type_label = time_type_label   # 供导出使用
            self._history_is_thermal_power = is_thermal_power   # 标记是否热电厂废气

            # 分页参数
            self._history_page_size = 50
            self._history_current_page = 1

            # 显示第一页
            self._render_history_page()

            # 显示曲线（全量数据）：仅在历史页当前可见时立即绘制，否则标记脏、
            # 待用户切到该页时再绘制（避免后台隐藏绘制 + 切页二次绘制造成卡顿）
            self._history_chart_dirty = bool(all_rows)
            if all_rows and self.right_panel.currentIndex() == 1:
                try:
                    self._display_history_chart(all_rows, display_params, codes)
                    self._history_chart_dirty = False
                except Exception as e:
                    print(f"[ERROR] 显示曲线失败: {e}")
                    # 曲线显示失败不影响表格，只打印日志

            # 提示用户查询结果
            msg = f"查询完成！\n\n数据类型: {time_type_label}\n时间范围: {start} ~ {end}\n获取数据: {len(all_rows)} 条"
            if total > 0 and total != len(all_rows) and tt_idx not in (4, 5):
                msg += f"\n服务端总数: {total} 条"
            if len(all_rows) == 0:
                QMessageBox.information(self, "查询结果", msg)

        except Exception as e:
            import traceback
            error_detail = traceback.format_exc()
            print(f"[ERROR] 历史数据查询异常:\n{error_detail}")
            QMessageBox.critical(self, "查询失败", f"查询历史数据时发生错误:\n{str(e)}")
        finally:
            QApplication.restoreOverrideCursor()

    def _aggregate_to_quarter_or_year(self, rows, codes_str, tt_idx):
        """将月粒度数据聚合为季度/年粒度（取均值），返回聚合后的行列表"""
        from collections import defaultdict
        import re

        code_list = [c.strip() for c in codes_str.split(',') if c.strip()]

        def get_period_key(dt_str):
            """根据 DateTime 字段提取分组 key"""
            # DateTime 格式通常是 "2025-03" 或 "2025-03-01 00:00"
            m = re.match(r'(\d{4})-(\d{2})', dt_str or '')
            if not m:
                return None
            year, month = int(m.group(1)), int(m.group(2))
            if tt_idx == 4:  # 季度
                q = (month - 1) // 3 + 1
                return f"{year}年 Q{q}"
            else:  # 年
                return f"{year}年"

        # 按 period_key 分组
        groups = defaultdict(list)
        for row in rows:
            key = get_period_key(row.get('DateTime', ''))
            if key:
                groups[key].append(row)

        # 对每组计算均值
        aggregated = []
        for period_key in sorted(groups.keys()):
            group_rows = groups[period_key]
            agg_row = {'DateTime': period_key}
            for code in code_list:
                vk = f"val_{code}"
                vals = [float(r[vk]) for r in group_rows if r.get(vk) not in (None, '', '--')]
                agg_row[vk] = round(sum(vals) / len(vals), 4) if vals else None
            aggregated.append(agg_row)

        return aggregated

    def _aggregate_hour_to_day_month(self, rows, codes_str, target_index):
        """将小时数据聚合为日(index=2)/月(index=3)数据（官网口径）。

        v5.87 数据一致性修复——官网口径（经服务端日数据 ex_ 字段与官网导出
        xls 逐日交叉验证，2026-11-21）：
          · 浓度类参数：取小时值**均值**（日均浓度）
          · 流量参数(210/492/494/495)：取小时值**求和**（期间累计量 m³）
            实测 Σ小时val_494=623=服务端日数据val_494；Σ小时val_210=699920
            =日数据val_210，证实流量为求和口径（旧版取均值，低估 24 倍）。
          · 排放量 emis_{code}：Σ逐小时排放量（小时 ex_ 为 kg，与服务端日
            数据 ex_×1000 一致：Σ小时ex_383=1.822kg≈日ex_383 0.00182t）。
        旧版对所有字段一律取均值且不算 emis_，导致历史表格排放量列回退到
        「浓度均值×流量均值/1000」=0.253kg，而官网/服务端为 6.09kg（24 倍差）。
        """
        from collections import defaultdict
        import re

        code_list = [c.strip() for c in codes_str.split(',') if c.strip()]
        from param_units import (
            is_concentration_param, calc_emission_mass, FLOW_CODES,
            extract_emission_mass,
        )

        def get_group_key(dt_str):
            """从 DateTime 提取分组 key"""
            dt_str = dt_str or ''
            if target_index == 2:  # 日数据：按 yyyy-MM-dd 分组
                m = re.match(r'(\d{4}-\d{2}-\d{2})', dt_str)
                return m.group(1) if m else None
            else:  # 月数据：按 yyyy-MM 分组
                m = re.match(r'(\d{4}-\d{2})', dt_str)
                return m.group(1) if m else None

        # 按日期/月份分组
        groups = defaultdict(list)
        for row in rows:
            key = get_group_key(row.get('DateTime', ''))
            if key:
                groups[key].append(row)

        # 对每组聚合：浓度取均值、流量求和、排放量求和
        aggregated = []
        for group_key in sorted(groups.keys()):
            group_rows = groups[group_key]
            agg_row = {'DateTime': group_key}
            # 先确定本排口的流量 code（用于排放量计算与流量求和展示）
            flow_code = None
            for c in code_list:
                if c in FLOW_CODES:
                    flow_code = c
                    break
            for code in code_list:
                vk = f"val_{code}"
                vals = []
                for r in group_rows:
                    v = r.get(vk)
                    if v is not None and v != '' and v != '--':
                        try:
                            vals.append(float(v))
                        except (ValueError, TypeError):
                            pass
                if not vals:
                    agg_row[vk] = None
                elif code in FLOW_CODES:
                    # 流量：期间累计量 → 求和（与服务端日数据一致）
                    agg_row[vk] = round(sum(vals), 4)
                else:
                    # 浓度/其他：取均值
                    agg_row[vk] = round(sum(vals) / len(vals), 4)
                # 保留标准值和状态（取第一行的）
                sk = f"stand_{code}"
                if sk in group_rows[0]:
                    agg_row[sk] = group_rows[0].get(sk)
                stk = f"state_{code}"
                if stk in group_rows[0]:
                    agg_row[stk] = group_rows[0].get(stk)
            # 计算 emis_{code} = Σ逐小时排放量（与 _aggregate_hour_rows_to_daily 同口径）
            if flow_code:
                for c in code_list:
                    if c == flow_code or not is_concentration_param(c):
                        continue
                    total = 0.0
                    hits = 0
                    for r in group_rows:
                        m = extract_emission_mass(r, c, flow_code)
                        if m is None:
                            m = calc_emission_mass(
                                r.get(f'val_{c}'), r.get(f'val_{flow_code}'), c)
                        if m is not None:
                            total += m
                            hits += 1
                    agg_row[f'emis_{c}'] = total if total > 0 else None
                    agg_row[f'hours_{c}'] = hits
            aggregated.append(agg_row)

        return aggregated

    def _render_history_page(self):
        """按当前页码渲染历史数据表格，并更新分页控件状态"""
        rows = getattr(self, '_history_all_rows', [])
        display_params = getattr(self, '_history_display_params', [])
        codes = getattr(self, '_history_codes', '')
        page_size = getattr(self, '_history_page_size', 50)
        current_page = getattr(self, '_history_current_page', 1)

        total = len(rows)
        total_pages = max(1, (total + page_size - 1) // page_size)
        current_page = max(1, min(current_page, total_pages))
        self._history_current_page = current_page

        start_idx = (current_page - 1) * page_size
        end_idx = min(start_idx + page_size, total)
        page_rows = rows[start_idx:end_idx]

        self._display_history_table(page_rows, display_params, codes)

        # 更新分页控件
        self.page_info_label.setText(
            f"第 {current_page} 页 / 共 {total_pages} 页  (共 {total} 条)"
        )
        self.page_prev_btn.setEnabled(current_page > 1)
        self.page_next_btn.setEnabled(current_page < total_pages)

    def _history_prev_page(self):
        """上一页"""
        self._history_current_page = getattr(self, '_history_current_page', 1) - 1
        self._render_history_page()

    def _history_next_page(self):
        """下一页"""
        self._history_current_page = getattr(self, '_history_current_page', 1) + 1
        self._render_history_page()

    def _get_sub_itemcodes(self, subid: str, subname: str, subtype_code: str) -> str:
        """
        获取排口的监测项目代码列表
        首先尝试从缓存获取，如果没有则调用API获取
        如果API返回的itemCode为空，则从实时数据中提取C0001_ITEM_CODE
        """
        # 检查缓存
        cache_key = f"{subid}_{subtype_code}"
        _lock = getattr(self, '_cache_lock', None)
        if _lock:
            _lock.acquire()
        try:
            if hasattr(self, '_sub_itemcodes_cache') and cache_key in self._sub_itemcodes_cache:
                return self._sub_itemcodes_cache[cache_key]
        finally:
            if _lock:
                _lock.release()

        # 根据subid找到对应的client和username
        client_info = self.multi_client.get_client_by_subid(subid)
        if not client_info:
            print(f"[WARNING] 无法根据subid找到对应的client: subid={subid}")
            return ""
        client = client_info["client"]
        username = client_info["username"]

        # 调用API获取企业列表
        ent_list = client.get_enterprise_list(subtype_code)
        if not ent_list:
            print(f"[WARNING] 无法获取企业列表, 尝试从实时数据提取itemCode: subtype_code={subtype_code}")
            # 备用方案: 从实时数据中提取itemCode
            return self._extract_itemcodes_from_realtime(client, subid, cache_key)

        # 找到当前登录的企业ID
        ent_id = None
        for ent in ent_list:
            ent_name = ent.get('name', '')
            # 尝试多种匹配方式:
            # 1. 完全匹配
            if ent_name == username or ent_name == client.enterprise_name:
                ent_id = ent.get('id')
                print(f"[DEBUG] 企业完全匹配: username={username}, ent_name={ent_name}")
                break
            # 2. 包含匹配（处理API返回的企业名称与配置不完全一致的情况）
            if username in ent_name or ent_name in username:
                ent_id = ent.get('id')
                print(f"[DEBUG] 企业包含匹配: username={username}, ent_name={ent_name}")
                break
            # 3. 去空格后匹配
            if ent_name.replace(' ', '') == username.replace(' ', '') or \
               ent_name.replace(' ', '') == client.enterprise_name.replace(' ', ''):
                ent_id = ent.get('id')
                print(f"[DEBUG] 企业去空格匹配: username={username}, ent_name={ent_name}")
                break

        if not ent_id:
            # 如果没找到，打印调试信息
            print(f"[WARNING] 未找到匹配的企业, username={username}, enterprise_name={client.enterprise_name}")
            print(f"[DEBUG] 企业列表: {[(e.get('name'), e.get('id')) for e in ent_list]}")
            # 尝试使用第一个企业
            if ent_list:
                ent_id = ent_list[0].get('id')
                print(f"[DEBUG] 使用第一个企业: {ent_list[0].get('name')}, id={ent_id}")

        if not ent_id:
            print(f"[WARNING] 无法获取企业ID, 尝试从实时数据提取itemCode")
            return self._extract_itemcodes_from_realtime(client, subid, cache_key)

        # 获取排口列表
        subs = client.get_sub_list(ent_id, subtype_code)
        if not subs:
            print(f"[WARNING] 无法获取排口列表, 尝试从实时数据提取itemCode")
            return self._extract_itemcodes_from_realtime(client, subid, cache_key)

        # 找到对应的排口并获取itemCode
        # 注意：subid可能是浮点数（如1716.0），需要转换为整数比较
        try:
            subid_int = int(float(subid))
        except (ValueError, TypeError):
            subid_int = None

        for sub in subs:
            sub_info_id = sub.get('id', '')
            sub_info_name = sub.get('name', '')

            # 尝试通过ID匹配
            match_by_id = False
            if subid_int is not None:
                try:
                    sub_info_id_int = int(float(sub_info_id))
                    if sub_info_id_int == subid_int:
                        match_by_id = True
                except (ValueError, TypeError):
                    pass

            # 尝试通过名称匹配
            match_by_name = sub_info_name == subname

            if match_by_id or match_by_name:
                itemcode = sub.get('itemCode', '')
                if itemcode:
                    # 缓存结果
                    if not hasattr(self, '_sub_itemcodes_cache'):
                        self._sub_itemcodes_cache = {}
                    if _lock:
                        _lock.acquire()
                    try:
                        self._sub_itemcodes_cache[cache_key] = itemcode
                    finally:
                        if _lock:
                            _lock.release()
                    print(f"[DEBUG] 从排口列表获取itemCode: {itemcode}")
                    return itemcode
                else:
                    print(f"[WARNING] 排口itemCode为空, 尝试从实时数据提取: {subname}")
                    # 备用方案: 从实时数据中提取itemCode
                    return self._extract_itemcodes_from_realtime(client, subid, cache_key)

        print(f"[WARNING] 未找到匹配的排口, 尝试从实时数据提取itemCode")
        # 备用方案: 从实时数据中提取itemCode
        return self._extract_itemcodes_from_realtime(client, subid, cache_key)

    def _extract_itemcodes_from_realtime(self, client, subid: str, cache_key: str) -> str:
        """
        从实时数据中提取监测项目代码（备用方案）
        当API返回的itemCode为空时使用
        """
        try:
            # 获取实时数据
            realtime_resp = client.get_realtime_data()
            realtime_data = realtime_resp.get('rows', []) if isinstance(realtime_resp, dict) else []

            if not realtime_data:
                print(f"[ERROR] 实时数据为空, 无法提取itemCode")
                return ""

            # 转换subid为整数比较
            try:
                subid_int = int(float(subid))
            except (ValueError, TypeError):
                print(f"[ERROR] 无法转换subid为整数: {subid}")
                return ""

            # 筛选当前排口的数据
            sub_data = []
            for row in realtime_data:
                row_subid = row.get('C0007_SUBSTATION_ID', '')
                try:
                    row_subid_int = int(float(row_subid))
                    if row_subid_int == subid_int:
                        sub_data.append(row)
                except (ValueError, TypeError):
                    pass

            if not sub_data:
                print(f"[ERROR] 未找到排口 {subid} 的实时数据")
                return ""

            # 提取所有不同的C0001_ITEM_CODE
            itemcodes = set()
            for row in sub_data:
                item_code = row.get('C0001_ITEM_CODE')
                if item_code is not None:
                    # 转换为整数去重
                    try:
                        itemcode_int = int(float(item_code))
                        itemcodes.add(str(itemcode_int))
                    except (ValueError, TypeError):
                        pass

            if itemcodes:
                # 排序并转换为逗号分隔的字符串
                itemcode_str = ','.join(sorted(itemcodes, key=lambda x: int(x) if x.isdigit() else 0))
                # 缓存结果
                if not hasattr(self, '_sub_itemcodes_cache'):
                    self._sub_itemcodes_cache = {}
                _lock = getattr(self, '_cache_lock', None)
                if _lock:
                    _lock.acquire()
                try:
                    self._sub_itemcodes_cache[cache_key] = itemcode_str
                finally:
                    if _lock:
                        _lock.release()
                print(f"[DEBUG] 从实时数据提取itemCode: {itemcode_str} (共{len(itemcodes)}个监测项目)")
                return itemcode_str
            else:
                print(f"[ERROR] 实时数据中没有找到C0001_ITEM_CODE字段")
                return ""

        except Exception as e:
            print(f"[ERROR] 从实时数据提取itemCode时发生异常: {str(e)}")
            return ""

    def _display_history_table(self, rows, display_params, codes_str):
        """显示历史数据表格"""
        # 解析codes字符串，提取代码列表
        code_list = [c.strip() for c in codes_str.split(',') if c.strip()]

        # 构建代码到名称的映射
        from data_processor import CODE_TO_NAME
        from param_units import (
            get_param_unit, calc_emission_rate, find_flow_code,
            format_emission_rate, is_concentration_param,
            extract_emission_mass, pick_flow_code, EMISSION_UNIT,
        )
        code_to_display = {code: CODE_TO_NAME.get(code, code) for code in code_list}

        # 检查是否为热电厂废气
        is_thermal_power = getattr(self, '_history_is_thermal_power', False)

        # 只显示有代码的参数（名称与单位分开保存，避免单位重复拼接）
        display_param_names = []     # 纯参数名：非甲烷总烃
        display_param_units = []     # 单位：mg/m³ / m³ / ℃ …
        display_param_codes = []
        for code in code_list:
            if not code:
                continue
            display_param_names.append(code_to_display.get(code, code))
            display_param_units.append(get_param_unit(code))
            display_param_codes.append(code)

        # v5.49：本排口流量参数 code（排放量 = 浓度 × 流量）
        # v5.63：改为按数据可用性挑选（492 无值时自动用 494/495），
        # 否则总排口这类多流量参数排口排放量整列为 '--'
        flow_code = pick_flow_code(rows, code_list) or find_flow_code(code_list)
        # v5.89：供排放量列回退时的量级校验（正常走服务端 ex_，此处仅兜底）
        self._history_flow_code = flow_code

        # v5.65：表头改写为「参数名+字段(单位)」的清晰形式，
        # 例如「非甲烷总烃实测(mg/m³)」「非甲烷总烃排放量(kg)」，
        # 彻底消除「(mg/m³)(mg/m³)(kg)(排放量)」这类重复堆叠。
        def _hdr_measured(name, unit):
            return f"{name}实测({unit})" if unit else f"{name}实测"

        def _hdr_corrected(name, unit):
            return f"{name}折算({unit})" if unit else f"{name}折算"

        def _hdr_emission(name, code):
            if is_concentration_param(code):
                return f"{name}排放量({EMISSION_UNIT})"
            return f"{name}排放量"

        # v5.65：动态列布局——只有"浓度类"参数才生成「折算/排放量」列；
        # 流量、温度、含氧量、流速、湿度、压力等过程参数只保留实测列，
        # 避免出现「烟气流量排放量」这类没有物理意义的列。
        col_plan = []      # [(code, base_col, with_cvt, with_emis)]
        headers = ["时间"]
        col = 1
        for name, unit, code in zip(display_param_names, display_param_units,
                                    display_param_codes):
            conc = is_concentration_param(code)
            with_cvt = bool(is_thermal_power) and conc
            with_emis = conc
            headers.append(_hdr_measured(name, unit))
            if with_cvt:
                headers.append(_hdr_corrected(name, unit))
            if with_emis:
                headers.append(_hdr_emission(name, code))
            col_plan.append((code, col, with_cvt, with_emis))
            col += 1 + int(with_cvt) + int(with_emis)
        total_cols = col

        self.history_table.setColumnCount(total_cols)
        self.history_table.setHorizontalHeaderLabels(headers)

        # 设置列宽：时间列固定宽度，其他列按内容自适应，文字换行避免截断
        self.history_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.history_table.setColumnWidth(0, 150)  # 时间列固定150像素
        self.history_table.setWordWrap(True)
        for i in range(1, total_cols):
            self.history_table.horizontalHeader().setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        self.history_table.horizontalHeader().setMinimumSectionSize(70)

        # 取本行流量值（同一时间点的流量）
        def _row_flow(r):
            if not flow_code:
                return None
            fv = r.get(f"val_{flow_code}")
            if fv in (None, '', '--'):
                return None
            try:
                v = float(fv)
            except (ValueError, TypeError):
                return None
            # 服务端用 -9999/0 表示无效流量
            return v if v > 0 else None

        # v5.53：服务端用 -9999 表示"无效/未监测"，直接展示会像脏数据，
        # 统一显示 '--'（同时避免污染排放量计算）。
        def _fmt_val(v):
            if v in (None, '', '--'):
                return '--'
            try:
                if float(v) <= -9998:      # -9999 / -99999 等哨兵值
                    return '--'
            except (ValueError, TypeError):
                pass
            return str(v)

        self.history_table.setUpdatesEnabled(False)
        self.history_table.setRowCount(len(rows))
        for row_idx, row in enumerate(rows):
            self.history_table.setItem(row_idx, 0, QTableWidgetItem(row.get('DateTime', '')))
            # v5.65：按 col_plan 动态填列（浓度类才有 折算/排放量 列）
            for code, base_col, with_cvt, with_emis in col_plan:
                val = row.get(f"val_{code}")
                # v5.69：按官网口径对实测值着色——超标红/故障紫/停产灰
                val_item = QTableWidgetItem(_fmt_val(val))
                try:
                    _cls = classify_data_state(
                        row.get(f"state_{code}", ''),
                        row.get(f"status_{code}", ''))
                    if _cls == '故障':
                        val_item.setForeground(QColor("#c678dd"))
                    elif _cls == '停产':
                        val_item.setForeground(QColor("#888888"))
                    elif _cls == '超标':
                        val_item.setForeground(QColor(COLORS['warning']))
                except Exception:
                    pass
                self.history_table.setItem(row_idx, base_col, val_item)
                c = base_col + 1
                if with_cvt:
                    self.history_table.setItem(
                        row_idx, c,
                        QTableWidgetItem(_fmt_val(row.get(f"cvt_{code}"))))
                    c += 1
                if with_emis:
                    # v5.89 数据来源原则：历史排放量一律取服务端权威值，禁止本地重算。
                    # 服务端 ex_{code}：小时/分钟=kg 直读；日/月=吨（×1000→kg）。
                    # 单位换算（t→kg）不是"重算"，只是单位归一，与官网口径一致。
                    _tt = getattr(self, '_history_time_type_label', '')
                    _is_day_or_month = _tt in ('日数据', '月数据', '季度数据', '年数据')
                    emis = None
                    _ex = row.get(f'ex_{code}')
                    if _ex not in (None, '', '--'):
                        try:
                            _ev = float(_ex)
                            if _ev > 0:
                                # 日/月服务端 ex_ 为吨 → kg；小时/分钟已是 kg
                                emis = _ev * 1000.0 if _is_day_or_month else _ev
                        except (ValueError, TypeError):
                            emis = None
                    # 仅当服务端 ex_ 确实缺失时（如季度/年聚合行无 ex_），
                    # 才回退到服务端或gex_ / 聚合 emis_；仍不自行用浓度×流量重算。
                    if emis is None:
                        emis = extract_emission_mass(row, code,
                                                     getattr(self, '_history_flow_code', None))
                    if emis is None:
                        _raw_e = row.get(f'emis_{code}')
                        if _raw_e not in (None, '', '--'):
                            try:
                                emis = float(_raw_e)
                            except (ValueError, TypeError):
                                emis = None
                    self.history_table.setItem(
                        row_idx, c, QTableWidgetItem(format_emission_rate(emis)))
        self.history_table.setUpdatesEnabled(True)
        self.history_table.resizeRowsToContents()


    def _display_history_chart(self, rows, display_params, codes_str):
        """显示历史数据曲线图"""
        # 解析codes字符串
        code_list = [c.strip() for c in codes_str.split(',') if c.strip()]

        # 构建代码到名称的映射
        from data_processor import CODE_TO_NAME
        code_to_display = {code: CODE_TO_NAME.get(code, code) for code in code_list}

        # 检查是否为热电厂废气
        is_thermal_power = getattr(self, '_history_is_thermal_power', False)

        times = [r.get('DateTime', '') for r in rows]

        def _to_point(v):
            """v5.53：'-9999' 等哨兵值不画点，避免曲线被拉到负值区。"""
            if v in (None, '', '--'):
                return None
            try:
                fv = float(v)
            except (ValueError, TypeError):
                return None
            return None if fv <= -9998 else fv

        series_list = []
        for code in code_list:
            # 实测曲线
            values = []
            for row in rows:
                val_key = f"val_{code}"
                values.append(_to_point(row.get(val_key)))
            series_list.append({"name": code_to_display.get(code, code) + "(实测)", "data": values})

            # 折算曲线（仅热电厂废气）
            if is_thermal_power:
                cvt_values = []
                for row in rows:
                    cvt_key = f"cvt_{code}"
                    cvt_values.append(_to_point(row.get(cvt_key)))
                series_list.append({"name": code_to_display.get(code, code) + "(折算)", "data": cvt_values})

        self.chart_widget.plot_series(times, series_list, title="历史数据曲线")

    def _export_history(self):
        """导出历史数据到 Excel（带数据类型标识，完整格式）"""
        all_rows = getattr(self, '_history_all_rows', None)
        if not all_rows:
            QMessageBox.warning(self, "提示", "暂无数据，请先查询历史数据")
            return

        # 构建默认文件名
        time_type_label = getattr(self, '_history_time_type_label', '历史数据')
        subname = ""
        unique_key = self.history_sub_combo.currentData()
        if unique_key and hasattr(self, 'current_grouped_data'):
            sd = self.current_grouped_data.get(unique_key, {})
            ent  = sd.get('ent_name', '')
            name = sd.get('subname', '')
            subname = f"{ent}-{name}" if ent else name

        start_str = self.start_date.date().toString("yyyyMMdd")
        end_str   = self.end_date.date().toString("yyyyMMdd")
        default_name = f"{subname}_{time_type_label}_{start_str}~{end_str}.xlsx" if subname \
                       else f"{time_type_label}_{start_str}~{end_str}.xlsx"

        file_path, _ = QFileDialog.getSaveFileName(
            self, "导出Excel", default_name, "Excel Files (*.xlsx)"
        )
        if not file_path:
            return

        try:
            # v5.95：纯 openpyxl 写出（去掉 pandas 依赖），样式逻辑保持不变
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
            from openpyxl.utils import get_column_letter

            codes_str = getattr(self, '_history_codes', '')
            code_list = [c.strip() for c in codes_str.split(',') if c.strip()]
            from data_processor import CODE_TO_NAME
            from param_units import (
                get_param_unit, is_concentration_param, extract_emission_mass,
                pick_flow_code,
            )
            code_to_display = {code: CODE_TO_NAME.get(code, code) for code in code_list}
            # v5.89：导出与界面同源——排放量直接取服务端 ex_，不本地重算。
            flow_code = pick_flow_code(all_rows, code_list)
            _export_tt = getattr(self, '_history_time_type_label', '')
            _export_day_or_month = _export_tt in ('日数据', '月数据', '季度数据', '年数据')

            # 构建数据记录
            records = []
            for row in all_rows:
                record = {"时间": row.get('DateTime', '')}
                for code in code_list:
                    name = code_to_display.get(code, code)
                    unit = get_param_unit(code)
                    val = row.get(f"val_{code}")
                    if val in (None, '', '--', '-9999', -9999):
                        val = ""
                    mkey = f"{name}实测({unit})" if unit else f"{name}实测"
                    record[mkey] = val
                    if is_concentration_param(code):
                        # v5.89：历史排放量一律取服务端权威值，禁止本地重算。
                        # 服务端 ex_{code}：日/月=吨(×1000→kg)、小时/分钟=kg。
                        mass = None
                        _ex = row.get(f'ex_{code}')
                        if _ex not in (None, '', '--'):
                            try:
                                _ev = float(_ex)
                                if _ev > 0:
                                    mass = _ev * 1000.0 if _export_day_or_month else _ev
                            except (ValueError, TypeError):
                                mass = None
                        if mass is None:
                            mass = extract_emission_mass(row, code, flow_code)
                        record[f"{name}排放量(kg)"] = (
                            round(mass, 6) if mass is not None else "")
                records.append(record)

            headers = list(records[0].keys()) if records else []

            # 写入 Excel 并美化格式（结构：1 行标题、3 行表头、4 行起数据）
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = time_type_label[:31]

            # ── 第1行：大标题 ────────────────────────────────────────
            ws.merge_cells(start_row=1, start_column=1,
                           end_row=1, end_column=max(1, len(headers)))
            title_cell = ws.cell(row=1, column=1)
            title_cell.value = (
                f"{subname}  {time_type_label}  "
                f"{self.start_date.date().toString('yyyy-MM-dd')} ~ "
                f"{self.end_date.date().toString('yyyy-MM-dd')}"
            )
            title_cell.font      = Font(bold=True, size=13, color="FFFFFF")
            title_cell.fill      = PatternFill("solid", fgColor="2C3E50")
            title_cell.alignment = Alignment(horizontal="center", vertical="center")
            ws.row_dimensions[1].height = 28

            # ── 第3行：表头美化 ─────────────────────────────────────
            header_fill   = PatternFill("solid", fgColor="3498DB")
            header_font   = Font(bold=True, color="FFFFFF", size=11)
            header_align  = Alignment(horizontal="center", vertical="center", wrap_text=True)
            thin_border   = Border(
                left=Side(style='thin'), right=Side(style='thin'),
                top=Side(style='thin'),  bottom=Side(style='thin')
            )
            for col_idx, col_name in enumerate(headers, 1):
                cell = ws.cell(row=3, column=col_idx, value=col_name)
                cell.font      = header_font
                cell.fill      = header_fill
                cell.alignment = header_align
                cell.border    = thin_border

            # ── 数据行：交替背景色 + 边框 ─────────────────────────
            fill_even = PatternFill("solid", fgColor="EAF4FB")
            fill_odd  = PatternFill("solid", fgColor="FFFFFF")
            data_align = Alignment(horizontal="center", vertical="center")
            for row_idx, record in enumerate(records, 4):
                fill = fill_even if (row_idx % 2 == 0) else fill_odd
                for col_idx in range(1, len(headers) + 1):
                    cell = ws.cell(row=row_idx, column=col_idx,
                                   value=record.get(headers[col_idx - 1], ''))
                    cell.fill      = fill
                    cell.alignment = data_align
                    cell.border    = thin_border

            # ── 自动列宽 ────────────────────────────────────────────
            for col_idx, col_name in enumerate(headers, 1):
                col_letter = get_column_letter(col_idx)
                max_len = max(
                    len(str(col_name)),
                    *[len(str(r.get(col_name, ''))) for r in records[:50]]
                ) if records else len(str(col_name))
                ws.column_dimensions[col_letter].width = min(max_len + 4, 30)

            wb.save(file_path)

            QMessageBox.information(
                self, "导出成功",
                f"已导出 {len(records)} 条 {time_type_label} 到:\n{file_path}"
            )
        except ImportError as e:
            QMessageBox.critical(self, "导出失败", f"缺少依赖模块: {str(e)}\n请联系管理员")
        except PermissionError:
            QMessageBox.warning(self, "导出失败", f"文件被占用，请关闭后重试:\n{file_path}")
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.warning(self, "导出失败", f"导出时发生错误:\n{str(e)}")

    def _import_web_daily(self):
        """v5.78：导入官网导出的历史数据，排放量(t)→kg 作为日预测基准

        v5.83 更正：客户端日接口(index=2)已可用（裸日期），但服务端日行只有
        「日均浓度×日累计流量」，官网日「排放量」是分钟级积分——NMHC 等波动
        大的参数在峰值天会明显高于浓度×流量（实测 11-02 达 1.67 倍）。因此
        导入官网日数据仍是唯一能与官网逐日完全一致的基准来源。
        """
        path, _ = QFileDialog.getOpenFileName(
            self, "选择官网导出的历史数据文件", "",
            "Excel 文件 (*.xls *.xlsx);;所有文件 (*.*)")
        if not path:
            return
        try:
            from web_daily_import import import_file, get_store
            n = import_file(path)
            store = get_store()
            total = store.matched_count()
            partial = getattr(store, 'last_import_partial', 0)
            tip = (f"已解析 {n} 个「日期-参数」排放量数据点，"
                   f"当前共 {total} 组「企业/排口/参数」序列。\n\n"
                   "排放量已按 1 t = 1000 kg 换算。\n")
            if partial:
                # v5.82：部分天（如仅 00-06、07-23）只有半天数据，混入
                # 日均会显著拉低基准，故只记录、不参与基准，并明确告知用户。
                tip += (f"注意：已忽略 {partial} 个不完整日（小时/分钟导出"
                        f"未覆盖全天，例如只有 00-06 或 07-23），"
                        f"避免半天数据拉低日均基准；这些数值仍保留可供查看。\n"
                        f"需要完整日排放量，请在官网导出「日数据」。\n")
            if n == 0:
                tip += "本次未新增完整日数据，基准保持不变。\n"
            tip += ("\n重新点击「🚀 开始预测」后，日排放量基准将直接使用"
                    "官网数据，可与网页逐日核对。")
            QMessageBox.information(self, "导入完成", tip)
        except ImportError as e:
            QMessageBox.critical(
                self, "导入失败",
                f"缺少解析依赖：{e}\n官网导出的 .xls 需要 xlrd 库。")
        except Exception as e:
            QMessageBox.warning(self, "导入失败", f"无法解析该文件：\n{e}")

    def _export_prediction(self):
        """v5.58 导出最近一次预测结果到 Excel（含自学习/基线信息）。

        生成 3 个 sheet：
          - 预测汇总：每个（企业/排放口/参数）一行（当前/基线值、趋势、置信度、预警、数据来源）
          - 小时预测明细：逐小时展开（+0h/+1h/...+Nh 预测值与置信度）
          - 日排放量明细：逐日展开（未来每天日期与预测值）
        """
        preds = getattr(self, '_last_predictions', None)
        if not preds:
            QMessageBox.warning(self, "提示",
                                "暂无预测结果可导出，请先点击「🚀 开始预测」")
            return

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"预测结果_{ts}.xlsx"
        file_path, _ = QFileDialog.getSaveFileName(
            self, "导出预测结果", default_name, "Excel Files (*.xlsx)")
        if not file_path:
            return

        try:
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
            from openpyxl.utils import get_column_letter

            wb = openpyxl.Workbook()

            header_fill = PatternFill("solid", fgColor="3498DB")
            header_font = Font(bold=True, color="FFFFFF", size=11)
            title_font = Font(bold=True, size=13, color="FFFFFF")
            title_fill = PatternFill("solid", fgColor="2C3E50")
            center = Alignment(horizontal="center", vertical="center", wrap_text=True)
            thin = Side(style='thin')
            border = Border(left=thin, right=thin, top=thin, bottom=thin)
            fill_even = PatternFill("solid", fgColor="EAF4FB")

            # —— 自学习统计 ——
            def _calib_stats():
                try:
                    from prediction_calibrator import get_stats
                    return get_stats()
                except Exception:
                    return {"samples": 0, "groups": 0}
            calib = _calib_stats()
            # v5.67：基线方式改为可读描述（含自定义时间周期），不再写 auto/custom
            base_mode = self._baseline_mode_desc()

            # ── Sheet1 预测汇总 ──
            ws1 = wb.active
            ws1.title = "预测汇总"
            sum_headers = ["企业", "排放口", "参数", "预测类型", "当前/基线预测值",
                           "数值单位", "趋势", "趋势率(%)", "置信度", "预警等级",
                           "数据来源", "基线方式/时间周期", "自学习样本"]
            ws1.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(sum_headers))
            t1 = ws1.cell(row=1, column=1)
            t1.value = (f"GZ安环监测 — 预测结果汇总（导出时间 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}）"
                        f"  自学习累计样本：{calib.get('samples', 0)}"
                        f"  基准方式：{base_mode}")
            t1.font = title_font
            t1.fill = title_fill
            t1.alignment = center
            for ci, h in enumerate(sum_headers, 1):
                c = ws1.cell(row=3, column=ci, value=h)
                c.font = header_font
                c.fill = header_fill
                c.alignment = center
                c.border = border
            r = 4
            for p in preds:
                src = p.get('data_source', '')
                # v5.65：明确数值单位——日排放量预测为 kg/天，小时/日均预测为浓度单位
                if p.get('pred_type') == '日排放量预测':
                    val_unit = 'kg/天'
                else:
                    val_unit = ''
                    try:
                        from data_processor import NAME_TO_CODE as _N2C
                        from param_units import get_param_unit as _gpu
                        _c = _N2C.get(p.get('param', ''))
                        if _c:
                            val_unit = _gpu(_c)
                    except Exception:  # noqa
                        val_unit = ''
                row_vals = [
                    p.get('ent_name', ''), p.get('subname', ''), p.get('param', ''),
                    p.get('pred_type', ''),
                    p.get('cur_pred') if p.get('cur_pred') is not None else p.get('predicted'),
                    val_unit,
                    p.get('trend', ''), p.get('trend_rate', 0),
                    p.get('confidence', 0), p.get('warning_level', ''),
                    src,
                    # 日预测用该行实际所用的基线（含时间段），其他类型留空
                    p.get('baseline_label') or (
                        base_mode if p.get('pred_type') == '日排放量预测' else ''),
                    calib.get('samples', 0),
                ]
                for ci, v in enumerate(row_vals, 1):
                    c = ws1.cell(row=r, column=ci, value=v)
                    c.alignment = center
                    c.border = border
                    if r % 2 == 0:
                        c.fill = fill_even
                r += 1
            for ci in range(1, len(sum_headers) + 1):
                ws1.column_dimensions[get_column_letter(ci)].width = 16
            ws1.column_dimensions[get_column_letter(11)].width = 22

            # ── Sheet2 小时预测明细 ──
            hourly = [p for p in preds if p.get('pred_type') == '小时数据预测'
                      and p.get('future_preds')]
            if hourly:
                ws2 = wb.create_sheet("小时预测明细")
                step_labels = []
                for p in hourly:
                    for s in p.get('future_preds', []):
                        lbl = s.get('label', f"+{s.get('hour_offset','?')}h")
                        if lbl not in step_labels:
                            step_labels.append(lbl)
                # v5.65：小时明细是**浓度**预测，表头明确标注并给出单位列
                h_headers = ["企业", "排放口", "参数", "浓度单位"] + \
                            [f"{l}预测浓度" for l in step_labels] + \
                            [f"{l}置信度" for l in step_labels] + \
                            ["趋势", "趋势率(%)", "预警等级"]
                self._write_pred_sheet(ws2, h_headers, hourly, "小时预测明细",
                                       step_labels, kind='hourly', title_font=title_font,
                                       title_fill=title_fill, header_fill=header_fill,
                                       header_font=header_font, center=center,
                                       border=border, fill_even=fill_even,
                                       get_column_letter=get_column_letter)

            # ── Sheet3 日排放量明细 ──
            daily = [p for p in preds if p.get('pred_type') == '日排放量预测'
                     and p.get('future_daily')]
            if daily:
                ws3 = wb.create_sheet("日排放量明细")
                day_labels = []
                for p in daily:
                    for d in (p.get('future_dates') or []):
                        if d not in day_labels:
                            day_labels.append(d)
                d_headers = ["企业", "排放口", "参数", "基线(日均排放量 kg)",
                             "参与天数", "排放量合计(kg)",
                             "最近实测(kg)", "趋势", "趋势率(%)",
                             "基线置信度", "基线方式/时间周期"] + \
                            [f"{d}排放量(kg)" for d in day_labels] + ["预警等级", "数据来源"]
                self._write_pred_sheet(ws3, d_headers, daily, "日排放量预测明细",
                                       day_labels, kind='daily', title_font=title_font,
                                       title_fill=title_fill, header_fill=header_fill,
                                       header_font=header_font, center=center,
                                       border=border, fill_even=fill_even,
                                       get_column_letter=get_column_letter)

            wb.save(file_path)
            QMessageBox.information(
                self, "导出成功",
                f"已导出 {len(preds)} 条预测结果到:\n{file_path}\n"
                f"（含小时/日预测明细与自学习统计）")
        except ImportError as e:
            QMessageBox.critical(self, "导出失败", f"缺少依赖模块: {str(e)}\n请联系管理员")
        except PermissionError:
            QMessageBox.warning(self, "导出失败", f"文件被占用，请关闭后重试:\n{file_path}")
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.warning(self, "导出失败", f"导出时发生错误:\n{str(e)}")

    def _write_pred_sheet(self, ws, headers, preds, sheet_title, step_labels, kind,
                          title_font, title_fill, header_fill, header_font,
                          center, border, fill_even, get_column_letter):
        """辅助：把小时/日预测明细写入指定 sheet（统一表头/样式）。"""
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
        t = ws.cell(row=1, column=1)
        t.value = f"GZ安环监测 — {sheet_title}（导出时间 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}）"
        t.font = title_font
        t.fill = title_fill
        t.alignment = center
        for ci, h in enumerate(headers, 1):
            c = ws.cell(row=3, column=ci, value=h)
            c.font = header_font
            c.fill = header_fill
            c.alignment = center
            c.border = border
        r = 4
        for p in preds:
            if kind == 'hourly':
                # v5.65：增加「浓度单位」列，与"预测浓度"表头对应
                _u = ''
                try:
                    from data_processor import NAME_TO_CODE as _N2C2
                    from param_units import get_param_unit as _gpu2
                    _c2 = _N2C2.get(p.get('param', ''))
                    if _c2:
                        _u = _gpu2(_c2)
                except Exception:  # noqa
                    _u = ''
                base = [p.get('ent_name', ''), p.get('subname', ''),
                        p.get('param', ''), _u]
                step_vals = []
                conf_vals = []
                fmap = {s.get('label'): s for s in p.get('future_preds', [])}
                for lbl in step_labels:
                    s = fmap.get(lbl, {})
                    step_vals.append(s.get('predicted'))
                    conf_vals.append(s.get('confidence'))
                tail = [p.get('trend', ''), p.get('trend_rate', 0), p.get('warning_level', '')]
                row_vals = base + step_vals + conf_vals + tail
            else:  # daily
                fd = p.get('future_daily', [])
                fd_dates = p.get('future_dates', [])
                _bv = p.get('baseline_value')
                base = [p.get('ent_name', ''), p.get('subname', ''), p.get('param', ''),
                        # v5.76：基线列写纯日均值（与网页核对），预测值在后面的日期列
                        _bv if _bv is not None else p.get('predicted'),
                        p.get('baseline_days'), p.get('baseline_total'),
                        p.get('last_actual'),
                        p.get('trend', ''), p.get('trend_rate', 0),
                        p.get('confidence', 0),
                        # v5.67：该行实际基线方式（含自定义时间段）
                        p.get('baseline_label', '')]
                day_vals = []
                for d in step_labels:
                    idx = fd_dates.index(d) if d in fd_dates else -1
                    day_vals.append(fd[idx] if 0 <= idx < len(fd) else None)
                tail = [p.get('warning_level', ''), p.get('data_source', '')]
                row_vals = base + day_vals + tail
            for ci, v in enumerate(row_vals, 1):
                c = ws.cell(row=r, column=ci, value=v)
                c.alignment = center
                c.border = border
                if r % 2 == 0:
                    c.fill = fill_even
            r += 1
        for ci in range(1, len(headers) + 1):
            ws.column_dimensions[get_column_letter(ci)].width = 14

    def _on_pred_type_changed(self, index):
        """预测类型改变 —— 清空旧结果"""
        self.pred_table.setRowCount(0)
        self.pred_result_label.setText('点击"开始预测"查看预测结果（将对所有排放口的所有参数进行预测）')
        self.pred_chart.clear()

        # v5.46：按预测类型切换"预测未来小时数 / 预测天数"两组控件的可见性，
        # 避免出现两个语义冲突的设置项同时可见。
        is_daily = (self.pred_type_combo.currentText() == "日排放量预测")
        is_hourly = (self.pred_type_combo.currentText() == "小时数据预测")
        for w in (getattr(self, 'daily_horizon_label', None),
                  getattr(self, 'daily_horizon_combo', None)):
            if w is not None:
                w.setVisible(is_daily)
        # 「预测未来:」标签与小时下拉框同属一组
        if getattr(self, '_pred_horizon_label', None) is not None:
            self._pred_horizon_label.setVisible(is_hourly)
        if getattr(self, 'pred_horizon_combo', None) is not None:
            self.pred_horizon_combo.setVisible(is_hourly)
        # v5.58：基线方式选择仅在「日排放量预测」时可见
        for w in (getattr(self, 'baseline_mode_label', None),
                  getattr(self, 'baseline_mode_combo', None),
                  getattr(self, 'baseline_custom_btn', None)):
            if w is not None:
                w.setVisible(is_daily)

    def _on_daily_horizon_changed(self, index):
        """预测天数改变（3/7/15/30 天）"""
        days = [3, 7, 15, 30][index] if 0 <= index < 4 else 7
        self.daily_forecast_days = days
        # 清空表格，提示用户重新预测
        self.pred_table.setRowCount(0)
        self.pred_result_label.setText(
            f'已切换为预测未来 {days} 天的每日排放量，请点击"开始预测"更新结果')
        print(f"[INFO] 日排放量预测天数: {days}")

    def _baseline_mode_desc(self) -> str:
        """v5.67：把当前基线设置翻译成可读描述（含自定义时间周期）。

        用于预测结果提示与导出（Excel），避免只显示 auto/custom 这类内部值。
        """
        mode = getattr(self, '_baseline_mode', 'auto')
        if mode == 'prev_day':
            return '仅上一天'
        if mode == 'last_10_workdays':
            return '仅前10个工作日'
        if mode == 'all_history':
            return '全部历史(加权)'
        if mode == 'custom':
            cfg = _get_bl_custom_cfg()
            if cfg.get('range_enabled') and cfg.get('range_start'):
                return (f"自定义时间段 {cfg.get('range_start', '')}"
                        f" 至 {cfg.get('range_end', '')}")
            parts = []
            if cfg.get('use_prev_day'):
                parts.append('上一天')
            n = int(cfg.get('use_last_n_workdays') or 0)
            if n > 0:
                parts.append(f'前{n}个工作日')
            if cfg.get('use_all_history'):
                parts.append('全部历史(加权)')
            return '自定义(' + ('+'.join(parts) if parts else '未选来源') + ')'
        return '上一天+前10个工作日'

    def _on_baseline_mode_changed(self, index):
        """v5.58 基线方式改变，映射为内部模式并提示重算。"""
        # 与下拉框顺序保持一致；第4项（⚙ 自定义...）映射到 'custom'
        mode_map = ['auto', 'prev_day', 'last_10_workdays', 'all_history', 'custom']
        self._baseline_mode = mode_map[index] if 0 <= index < len(mode_map) else 'auto'
        self.pred_table.setRowCount(0)
        label = self._baseline_mode_desc()
        self.pred_result_label.setText(
            f'已切换基线方式为「{label}」，请点击"开始预测"更新结果')
        print(f"[INFO] 日排放量基线方式: {self._baseline_mode} / {label}")

    def _open_baseline_custom_dialog(self):
        """v5.58 打开自定义基线设置对话框：用户自主设置基线取值。

        可选：上一天实测值 / 前N个工作日均值 / 全部历史加权，任意组合；
        N 由用户自由设定（1~60）。
        v5.61：新增「自由时间段」——可精确选择 年月日时 至 年月日时，
        该区间内（按日）的日均排放量直接作为基线，优先于以上组合。
        配置持久化到 data/baseline_custom.json。
        """
        try:
            from PyQt5.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout,
                                         QCheckBox, QSpinBox, QLabel,
                                         QPushButton, QDateTimeEdit)
            from PyQt5.QtCore import QDateTime
        except Exception:
            return
        cfg = _get_bl_custom_cfg()
        dlg = QDialog(self)
        dlg.setWindowTitle("⚙ 自定义基线设置")
        dlg.setMinimumWidth(470)
        vbox = QVBoxLayout(dlg)

        tip = QLabel("基线 = 预测未来每日排放量的起始参照值。\n"
                     "可勾选以下来源组合；勾选「自由时间段」时以其为准：")
        tip.setWordWrap(True)
        vbox.addWidget(tip)

        cb_prev = QCheckBox("取【上一天】实测值")
        cb_prev.setChecked(bool(cfg.get('use_prev_day')))
        vbox.addWidget(cb_prev)

        hbox_wd = QHBoxLayout()
        cb_wd = QCheckBox("取前")
        cb_wd.setChecked(cfg.get('use_last_n_workdays', 0) > 0)
        spin_wd = QSpinBox()
        spin_wd.setRange(1, 60)
        spin_wd.setValue(cfg.get('use_last_n_workdays', 10) or 10)
        spin_wd.setEnabled(cb_wd.isChecked())
        cb_wd.toggled.connect(spin_wd.setEnabled)
        label_wd = QLabel("个工作日均值")
        hbox_wd.addWidget(cb_wd)
        hbox_wd.addWidget(spin_wd)
        hbox_wd.addWidget(label_wd)
        hbox_wd.addStretch()
        vbox.addLayout(hbox_wd)

        cb_all = QCheckBox("取【全部历史】加权基线（早期数据权重更低）")
        cb_all.setChecked(bool(cfg.get('use_all_history')))
        vbox.addWidget(cb_all)

        # ── v5.61：自由时间段（精确到分钟）──────────────────────────────
        vbox.addSpacing(8)
        cb_range = QCheckBox("自由时间段（该区间内日均排放量作为基线）")
        cb_range.setChecked(bool(cfg.get('range_enabled')))
        vbox.addWidget(cb_range)

        dt_fmt = "yyyy-MM-dd HH:mm"
        now_dt = QDateTime.currentDateTime()
        start_dt = now_dt.addDays(-10)
        if cfg.get('range_start'):
            _p = QDateTime.fromString(cfg['range_start'], dt_fmt)
            if _p.isValid():
                start_dt = _p
        end_dt = now_dt
        if cfg.get('range_end'):
            _p = QDateTime.fromString(cfg['range_end'], dt_fmt)
            if _p.isValid():
                end_dt = _p

        ed_start = QDateTimeEdit(start_dt)
        ed_start.setDisplayFormat(dt_fmt)
        ed_start.setCalendarPopup(True)
        ed_end = QDateTimeEdit(end_dt)
        ed_end.setDisplayFormat(dt_fmt)
        ed_end.setCalendarPopup(True)
        for w in (ed_start, ed_end):
            w.setEnabled(cb_range.isChecked())
        cb_range.toggled.connect(ed_start.setEnabled)
        cb_range.toggled.connect(ed_end.setEnabled)

        hbox_r1 = QHBoxLayout()
        hbox_r1.addWidget(QLabel("起始："))
        hbox_r1.addWidget(ed_start)
        vbox.addLayout(hbox_r1)
        hbox_r2 = QHBoxLayout()
        hbox_r2.addWidget(QLabel("截止："))
        hbox_r2.addWidget(ed_end)
        vbox.addLayout(hbox_r2)

        hint = QLabel("提示：历史排放量按日统计，时分仅用于确定起止日；"
                      "查询窗口会自动扩展到起始日。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#888;")
        vbox.addWidget(hint)

        vbox.addSpacing(12)
        btn_box = QHBoxLayout()
        btn_ok = QPushButton("确定")
        btn_cancel = QPushButton("取消")
        btn_box.addStretch()
        btn_box.addWidget(btn_ok)
        btn_box.addWidget(btn_cancel)
        vbox.addLayout(btn_box)

        def _on_ok():
            new_cfg = {
                'use_prev_day': cb_prev.isChecked(),
                'use_last_n_workdays': spin_wd.value() if cb_wd.isChecked() else 0,
                'use_all_history': cb_all.isChecked(),
                'range_enabled': cb_range.isChecked(),
                'range_start': ed_start.dateTime().toString(dt_fmt),
                'range_end': ed_end.dateTime().toString(dt_fmt),
            }
            # 时间段启用时校验起止顺序
            if cb_range.isChecked():
                from PyQt5.QtWidgets import QMessageBox
                if ed_start.dateTime() > ed_end.dateTime():
                    QMessageBox.warning(dlg, "时间范围有误",
                                        "起始时间不能晚于截止时间，请调整后重试。")
                    return
            _save_bl_custom_cfg(new_cfg)
            try:
                from data_processor import set_custom_baseline
                set_custom_baseline(new_cfg)
            except Exception:  # noqa
                pass
            # 若当前已选自定义基线，立即刷新提示文字
            if getattr(self, '_baseline_mode', 'auto') == 'custom':
                self._on_baseline_mode_changed(self.baseline_mode_combo.currentIndex())
            dlg.accept()

        btn_ok.clicked.connect(_on_ok)
        btn_cancel.clicked.connect(dlg.reject)
        dlg.exec_()

    def _on_sound_alarm_changed(self, state):
        """声音报警开关状态改变"""
        self.sound_alarm_enabled = (state == 2)
        self.warning_system.set_sound_enabled(self.sound_alarm_enabled)
        status = "已开启 🔔" if self.sound_alarm_enabled else "已关闭 🔕"
        print(f"[INFO] 声音报警 {status}")
        # 若当前已有预测结果，更新底部提示文字
        if self.pred_table.rowCount() > 0:
            old_text = self.pred_result_label.text()
            # 替换声音状态片段
            import re as _re
            old_text = _re.sub(r'声音报警：.*', f'声音报警：{status}', old_text)
            self.pred_result_label.setText(old_text)

    def _on_sound_type_changed(self, index):
        """声音类型下拉框改变"""
        type_map = {0: 'beep1', 1: 'beep2', 2: 'beep3'}
        self.sound_alarm_type = type_map.get(index, 'beep1')
        self.warning_system.set_sound_type(self.sound_alarm_type)
        print(f"[INFO] 声音类型切换为: {self.sound_alarm_type}")

    def _on_pred_horizon_changed(self, index):
        """预测未来小时数改变（1/2/3小时）"""
        self.prediction_horizon = index + 1   # index 0→1h, 1→2h, 2→3h
        # 清空表格，提示用户重新预测
        self.pred_table.setRowCount(0)
        self.pred_result_label.setText(
            f'已切换为预测未来 {self.prediction_horizon} 小时，请点击"开始预测"更新结果')
        print(f"[INFO] 预测未来小时数: {self.prediction_horizon}h")

    def _show_prediction_params_dialog(self):
        """显示预测指标选择对话框"""
        import traceback
        
        try:
            print("[DEBUG] 开始显示预测指标对话框")
            # CODE_TO_NAME 已在文件顶部导入，直接使用
            if 'CODE_TO_NAME' not in globals():
                QMessageBox.warning(self, "错误", "CODE_TO_NAME 未定义")
                return
            
            # 获取所有可用参数
            all_params = list(CODE_TO_NAME.values())
            all_params.sort()  # 按字母排序
            print(f"[DEBUG] 加载了 {len(all_params)} 个参数")
        except Exception as e:
            error_msg = f"无法加载参数列表: {str(e)}\n{traceback.format_exc()}"
            print(f"[ERROR] {error_msg}")
            QMessageBox.warning(self, "错误", f"无法加载参数列表: {str(e)}")
            return
        
        try:
            # 创建对话框
            dialog = QDialog(self)
            dialog.setWindowTitle("选择预测指标")
            dialog.setMinimumWidth(400)
            dialog.setMinimumHeight(500)
            
            layout = QVBoxLayout()
            layout.setSpacing(15)
            layout.setContentsMargins(20, 20, 20, 20)
            
            # 标题
            title = QLabel("请选择需要预测的指标：")
            title.setStyleSheet("font-size: 16px; font-weight: bold; color: #2c3e50;")
            layout.addWidget(title)
            
            # 提示
            hint = QLabel("不勾选任何指标 = 预测所有指标")
            hint.setStyleSheet("color: #7f8c8d; font-size: 12px;")
            layout.addWidget(hint)
            
            # 复选框列表（使用滚动区域）
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setMinimumHeight(350)
            
            checkbox_widget = QWidget()
            checkbox_layout = QVBoxLayout(checkbox_widget)
            checkbox_layout.setSpacing(8)
            
            checkboxes = {}
            for param in all_params:
                try:
                    cb = QCheckBox(param)
                    cb.setStyleSheet("""
                        QCheckBox {
                            font-size: 14px;
                            padding: 5px;
                        }
                        QCheckBox::indicator {
                            width: 18px;
                            height: 18px;
                        }
                    """)
                    # 如果该参数已在预测列表中，默认选中
                    if param in self.prediction_params:
                        cb.setChecked(True)
                    checkbox_layout.addWidget(cb)
                    checkboxes[param] = cb
                except Exception as e:
                    print(f"[ERROR] 创建复选框失败 {param}: {e}")
                    continue
            
            checkbox_layout.addStretch()
            scroll.setWidget(checkbox_widget)
            layout.addWidget(scroll)
            
            # 按钮区域
            btn_layout = QHBoxLayout()
            btn_layout.addStretch()
            
            select_all_btn = QPushButton("全选")
            select_all_btn.setMinimumWidth(80)
            select_all_btn.setStyleSheet("""
                QPushButton {
                    background: #3498db;
                    color: white;
                    border: none;
                    border-radius: 4px;
                    padding: 8px 16px;
                    font-size: 13px;
                }
                QPushButton:hover {
                    background: #2980b9;
                }
            """)
            select_all_btn.clicked.connect(lambda: [cb.setChecked(True) for cb in checkboxes.values()])
            btn_layout.addWidget(select_all_btn)
            
            clear_btn = QPushButton("清空")
            clear_btn.setMinimumWidth(80)
            clear_btn.setStyleSheet("""
                QPushButton {
                    background: #95a5a6;
                    color: white;
                    border: none;
                    border-radius: 4px;
                    padding: 8px 16px;
                    font-size: 13px;
                }
                QPushButton:hover {
                    background: #7f8c8d;
                }
            """)
            clear_btn.clicked.connect(lambda: [cb.setChecked(False) for cb in checkboxes.values()])
            btn_layout.addWidget(clear_btn)
            
            btn_layout.addSpacing(10)
            
            ok_btn = QPushButton("确定")
            ok_btn.setMinimumWidth(80)
            ok_btn.setStyleSheet("""
                QPushButton {
                    background: #27ae60;
                    color: white;
                    border: none;
                    border-radius: 4px;
                    padding: 8px 16px;
                    font-size: 13px;
                }
                QPushButton:hover {
                    background: #229954;
                }
            """)
            btn_layout.addWidget(ok_btn)
            
            cancel_btn = QPushButton("取消")
            cancel_btn.setMinimumWidth(80)
            cancel_btn.setStyleSheet("""
                QPushButton {
                    background: #e74c3c;
                    color: white;
                    border: none;
                    border-radius: 4px;
                    padding: 8px 16px;
                    font-size: 13px;
                }
                QPushButton:hover {
                    background: #c0392b;
                }
            """)
            btn_layout.addWidget(cancel_btn)
            
            layout.addLayout(btn_layout)
            
            dialog.setLayout(layout)
            
            # 按钮事件
            ok_btn.clicked.connect(dialog.accept)
            cancel_btn.clicked.connect(dialog.reject)
            
            print("[DEBUG] 显示对话框")
            # 显示对话框
            result = dialog.exec_()
            print(f"[DEBUG] 对话框结果: {result}")
            
            if result == QDialog.Accepted:
                print("[DEBUG] 用户点击确定")
                # 获取选中的参数
                selected = [param for param, cb in checkboxes.items() if cb.isChecked()]
                
                # 更新预测参数列表
                self.prediction_params = selected
                
                # 显示结果
                if not selected:
                    msg = "已设置为预测所有指标"
                    self.pred_result_label.setText(
                        f'点击"开始预测"查看预测结果（将对所有排放口的所有参数进行预测）')
                else:
                    msg = f"已选择 {len(selected)} 个预测指标: {', '.join(selected[:5])}"
                    if len(selected) > 5:
                        msg += f" 等..."
                    self.pred_result_label.setText(
                        f'已选择 {len(selected)} 个预测指标，点击"开始预测"查看结果')
                
                print(f"[INFO] {msg}")
                
                # 清空旧结果，让用户重新预测
                self.pred_table.setRowCount(0)
                self.pred_chart.clear()
                
                # 自动重新预测（使用用户选择的参数）
                if hasattr(self, 'current_grouped_data') and self.current_grouped_data:
                    self._run_prediction(silent=True, predict_all_params=False)
                    
        except Exception as e:
            error_msg = f"预测指标对话框出错: {str(e)}\n{traceback.format_exc()}"
            print(f"[ERROR] {error_msg}")
            QMessageBox.critical(self, "错误", f"预测指标对话框出错:\n{str(e)}\n\n请查看控制台获取详细信息。")

    def _on_auto_update_changed(self, state):
        """自动更新状态改变"""
        self.auto_update_prediction = (state == 2)  # 2表示选中
        if self.auto_update_prediction:
            self.prediction_timer.start(self.prediction_update_interval)
            print("预测自动更新已开启")
        else:
            self.prediction_timer.stop()
            print("预测自动更新已暂停")

    def _auto_update_prediction(self):
        """自动更新预测数据（prediction_timer 定时器槽，v5.53：加异常护栏）"""
        if not self.auto_update_prediction:
            return
        try:
            self._run_prediction(silent=True)
        except BaseException as e:
            logger.error(f"自动更新预测失败: {e}", exc_info=True)

    def _run_prediction(self, silent=False, predict_all_params=True):
        """运行预测 —— 遍历所有排放口，预测全量参数（异步模式，API调用在后台线程）

        Args:
            silent: 是否静默模式（不显示等待光标）
            predict_all_params: 是否预测所有参数（True=预测所有，False=使用用户选择的参数）
        """
        # ── Win7 诊断：记录进入预测流程前的状态 ────────────────────────────
        try:
            from main import _write_crash_log
            import sys as _sys
            dpr = 1.0
            try:
                from PyQt5.QtWidgets import QApplication
                _app = QApplication.instance()
                if _app and _app.primaryScreen():
                    dpr = _app.primaryScreen().devicePixelRatio()
            except Exception:
                pass
            _write_crash_log('PRED_BEGIN', (
                f'silent={silent}, predict_all={predict_all_params}\n'
                f'  pred_type_combo={getattr(self, "pred_type_combo", None) and self.pred_type_combo.currentText()!r}\n'
                f'  horizon={getattr(self, "prediction_horizon", "?")}\n'
                f'  has_data={bool(getattr(self, "current_grouped_data", None))}\n'
                f'  primaryScreen dpr={dpr}\n'
                f'  python={_sys.version.split()[0]}\n'
            ))
        except Exception:
            pass
        if not hasattr(self, 'current_grouped_data') or not self.current_grouped_data:
            if not silent:
                QMessageBox.warning(self, "提示", "暂无排放口数据，请先刷新数据")
            return

        # 防止重复启动：上一个 worker 尚未结束时跳过
        if hasattr(self, '_pred_worker') and self._pred_worker is not None:
            try:
                if self._pred_worker.isRunning():
                    print("[PRED] 上一次预测尚未完成，跳过本次请求")
                    return
            except RuntimeError:
                # worker 已被删除，重置引用
                self._pred_worker = None

        pred_type = self.pred_type_combo.currentText()
        # 显示等待光标（主线程立即返回，不阻塞）
        if not silent:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

        # 默认预测所有参数（不传prediction_params或传空列表）
        # 只有从预测指标对话框点击确定时才使用用户选择的参数
        params_to_predict = [] if predict_all_params else self.prediction_params
        print(f"[PRED] 启动预测，类型: {pred_type}, 预测参数: {'全部' if predict_all_params else params_to_predict}")

        # 启动后台线程执行预测
        print(f"[PRED] 启动预测，缓存状态: {hasattr(self, '_sub_itemcodes_cache')} keys={list(self._sub_itemcodes_cache.keys()) if hasattr(self, '_sub_itemcodes_cache') else 'N/A'}")
        self._pred_worker = PredictionWorker(
            grouped_data=self.current_grouped_data,
            multi_client=self.multi_client,
            prediction_horizon=self.prediction_horizon,
            prediction_params=params_to_predict,
            pred_type=pred_type,
            thresholds=self.thresholds,
            sub_itemcodes_cache=self._sub_itemcodes_cache,
            api_data_cache=self._api_data_cache,
            thresholds_cache=getattr(self, '_thresholds_cache', {}),
            get_subtype_code_fn=get_subtype_code,
            is_water_sub_fn=is_water_sub,
            code_to_name_map=CODE_TO_NAME,
            intervention_sm=getattr(self, '_intervention_sm', None),
            get_sub_itemcodes_fn=self._get_sub_itemcodes,
            daily_forecast_days=getattr(self, 'daily_forecast_days', 7),
            cache_lock=self._cache_lock,
            baseline_mode=getattr(self, '_baseline_mode', 'auto'),
        )
        self._pred_worker.prediction_done.connect(
            lambda preds: self._on_prediction_worker_done(preds, pred_type, silent)
        )
        # v5.47：预测完成后把"被跳过的原因"从 worker 传到 UI，用于空结果提示
        def _capture_reasons():
            self._last_daily_skip_reasons = list(
                getattr(self._pred_worker, 'daily_skip_reasons', []) or [])
        self._pred_worker.finished.connect(_capture_reasons)
        self._pred_worker.finished.connect(self._pred_worker.deleteLater)
        self._pred_worker.start()

    def _on_prediction_worker_done(self, all_predictions, pred_type, silent):
        """后台线程完成后在主线程执行UI更新。

        v5.53：整体异常护栏。此槽由预测定时器（默认 60s）触发，
        PyQt5 在槽内未捕获异常时会调用 qFatal → abort() 直接杀进程，
        表现为"运行约 1 分钟后闪退"且 crash.log 无 CLEAN_EXIT。
        这里捕获 BaseException（含 MemoryError/SystemError），记日志后不再上抛。
        """
        try:
            self._on_prediction_worker_done_impl(all_predictions, pred_type, silent)
        except BaseException:
            logger.exception("[PRED] 预测结果 UI 更新异常（已忽略，避免闪退）")
            try:
                from main import _write_crash_log
                _write_crash_log('PRED_UI_ERROR', traceback.format_exc())
            except Exception:
                pass
            try:
                QApplication.restoreOverrideCursor()
            except Exception:
                pass

    def _on_prediction_worker_done_impl(self, all_predictions, pred_type, silent):
        """后台线程完成后在主线程执行UI更新（实际实现，由外层护栏调用）"""
        # ── Win7 诊断：定位静默崩溃环节 ─────────────────────────────────────
        try:
            from main import _write_crash_log
            import threading
            cur = threading.current_thread()
            is_main = (cur is threading.main_thread())
            _write_crash_log('PRED_STEP',
                             f'worker_done entered; thread={cur.name} '
                             f'is_main_thread={is_main} n_preds={len(all_predictions) if all_predictions else 0}\n')
        except Exception:
            pass
        QApplication.restoreOverrideCursor()

        # 调试日志
        print(f"[PRED] 预测完成，类型: {pred_type}, 结果数量: {len(all_predictions)}")
        if all_predictions:
            print(f"[PRED] 第一条预测: {all_predictions[0]}")
        else:
            print("[PRED] 警告: 预测结果为空！")

        # v5.58：保存最近一次预测结果，供「📥 导出预测」使用
        try:
            self._last_predictions = list(all_predictions) if all_predictions else []
        except Exception:  # noqa
            self._last_predictions = []
        # v5.58：刷新自学习样本计数标签
        try:
            from prediction_calibrator import get_stats
            _st = get_stats()
            lbl = getattr(self, 'pred_calib_label', None)
            if lbl is not None:
                lbl.setText(f"🧠 自学习: {_st.get('samples', 0)}样本 / "
                            f"{_st.get('groups', 0)}组已校准")
        except Exception:  # noqa
            pass

        # ── 预测增量检查：对比指纹，有变化才重建UI ─────────────────────────
        def _pred_fingerprint(preds):
            fp = {}
            for p in preds:
                key = (p.get('ent_name', ''), p.get('subname', ''),
                       p.get('param', ''), p.get('pred_type', ''))
                cur_val = p.get('cur_pred') or p.get('predicted')
                fp[key] = round(cur_val, 4) if cur_val is not None else None
            return fp

        cur_fp = _pred_fingerprint(all_predictions)
        prev_fp = getattr(self, '_last_pred_fingerprint', {})
        ui_changed = (cur_fp != prev_fp)
        print(f"[PRED] UI需要更新: {ui_changed}")

        # ── 显示结果 ────────────────────────────────────────────────────────
        if ui_changed:
            if "小时数据预测" in pred_type:
                self._show_hour_prediction_table(all_predictions)
            elif "日排放量预测" in pred_type:
                self._show_daily_emission_table(all_predictions)
            else:
                self._show_day_prediction_table(all_predictions)
        else:
            print("[PRED] 预测数据无变化，跳过UI重建")
        self._last_pred_fingerprint = cur_fp

        # ── 对预测超标触发声音报警 ──────────────────────────────────────────
        from data_processor import get_warning_level as _gwl
        pred_warn_items = []
        for p in all_predictions:
            future_seq = p.get('future_preds', [])
            param_name = p.get('param', '')
            if future_seq:
                for fh in future_seq:
                    fval = fh.get('predicted')
                    if fval is None:
                        continue
                    flevel = _gwl(fval, param_name, self.thresholds)
                    cap = fh.get('warning_level_cap')
                    if cap is not None:
                        level_order2 = {"正常": 0, "黄色预警": 1, "橙色预警": 2, "红色预警": 3}
                        flevel = cap if level_order2.get(cap, 0) >= level_order2.get(flevel, 0) else flevel
                    if flevel != '正常':
                        pred_warn_items.append({
                            'ent_name':     p.get('ent_name', ''),
                            'subname':      p.get('subname', ''),
                            'param':        param_name,
                            'predicted':    fval,
                            'warning_level': flevel,
                            'pred_type':    fh.get('label', '预测'),
                            'confidence':   fh.get('confidence', 1.0),
                        })
            elif p.get('is_warning'):
                # v5.46：日排放量预测逐日上报超标项，让声音报警覆盖新功能
                daily_seq = p.get('future_daily', [])
                if daily_seq:
                    _dates = p.get('future_dates', [])
                    for _i, _dval in enumerate(daily_seq):
                        if _dval is None:
                            continue
                        _dlevel = _gwl(_dval, param_name, self.thresholds)
                        if _dlevel != '正常':
                            _confs = p.get('confidences', [])
                            pred_warn_items.append({
                                'ent_name':     p.get('ent_name', ''),
                                'subname':      p.get('subname', ''),
                                'param':        param_name,
                                'predicted':    _dval,
                                'warning_level': _dlevel,
                                'pred_type':    (_dates[_i] if _i < len(_dates)
                                                 else f'+{_i+1}天'),
                                'confidence':   (_confs[_i] if _i < len(_confs) else 0.5),
                            })
                else:
                    pred_warn_items.append({
                        'ent_name':     p.get('ent_name', ''),
                        'subname':      p.get('subname', ''),
                        'param':        param_name,
                        'predicted':    p.get('predicted'),
                        'warning_level': p.get('warning_level', '正常'),
                        'pred_type':    p.get('pred_type', '预测'),
                        'confidence':   p.get('confidence', 1.0),
                    })

        if pred_warn_items:
            self.warning_system.check_and_alert_predictions(pred_warn_items, self.thresholds)
        else:
            self.warning_system.check_and_alert_predictions([], self.thresholds)

        # 如果开启了自动更新，启动定时器
        if self.auto_update_prediction and not self.prediction_timer.isActive():
            self.prediction_timer.start(self.prediction_update_interval)

    def _get_cached_api_result(self, cache_key: str, ttl: int, fetch_fn, *args, **kwargs):
        """
        API结果缓存：同一 cache_key 在 ttl 秒内返回缓存结果，避免重复请求。
        返回 (rows, from_cache)
        """
        now = time.time()
        lock = getattr(self, '_cache_lock', None)
        if lock:
            lock.acquire()
        try:
            entry = self._api_data_cache.get(cache_key)
            if entry is not None:
                ts, data = entry
                if now - ts < ttl:
                    return data, True
        finally:
            if lock:
                lock.release()
        # 缓存过期或不存在，重新请求
        data = fetch_fn(*args, **kwargs)
        if lock:
            lock.acquire()
        try:
            self._api_data_cache[cache_key] = (now, data)
            # 防止缓存无限膨胀
            if len(self._api_data_cache) > 500:
                # 删除最老的1/3条目
                sorted_keys = sorted(self._api_data_cache, key=lambda k: self._api_data_cache[k][0])
                for k in sorted_keys[:166]:
                    self._api_data_cache.pop(k, None)
        finally:
            if lock:
                lock.release()
        return data, False

    def _do_prediction_for_sub(self, client, subid, subtype_code, codes,
                                code_list, code_to_name, pred_type,
                                subname='', ent_name=''):
        """对单个排放口执行预测，返回预测列表"""
        predictions = []
        from data_processor import check_threshold, get_warning_level

        if "小时数据预测" in pred_type:
            # 废水排口（氨氮、COD等）上报频率为小时级，分钟数据无意义；
            # 改用今日小时数据作为预测基础，避免读到流量等无关字段产生虚假趋势。
            is_water = is_water_sub(sub_type)
            if is_water:
                # 废水小时数据：TTL=55秒（更新间隔比刷新周期稍短即可）
                cache_key = f"{subid}_today_hour_{codes}"
                result, _ = self._get_cached_api_result(
                    cache_key, 55,
                    client.get_today_hour_data, subid, subtype_code, codes
                )
            else:
                # 废气分钟数据：TTL=40秒
                # 判断是否为热电厂废气（企业名含"热电"且非废水）
                is_thermal_gas = '热电' in ent_name and not is_water_sub(sub_type)
                cache_key = f"{subid}_minute_{codes}_cvt{int(is_thermal_gas)}"
                result, _ = self._get_cached_api_result(
                    cache_key, 40,
                    client.get_minute_data_current_hour, subid, subtype_code, codes,
                    use_corrected=is_thermal_gas  # 热电厂使用折算数据
                )
            rows = result.get('rows', [])

            horizon = getattr(self, 'prediction_horizon', 3)

            for code in code_list:
                param_name = code_to_name.get(code, code)
                # prediction_params 为空则不过滤，预测全部参数
                if self.prediction_params and param_name not in self.prediction_params:
                    continue

                # 获取值：折算数据优先使用 cvt_{code} 字段
                val_key = f"val_{code}"
                cvt_key = f"cvt_{code}"
                
                # 对于热电厂废气，优先使用折算值
                if is_thermal_gas:
                    raw_values = []
                    for r in rows:
                        v = r.get(cvt_key)
                        if v is None or v == '' or v == 0:
                            v = r.get(val_key)  # 备用使用实测值
                        if v not in (None, '', 0):
                            try:
                                raw_values.append(float(v))
                            except (ValueError, TypeError):
                                pass
                else:
                    raw_values = [float(r.get(val_key)) for r in rows if r.get(val_key) not in (None, '', 0)]
                
                if not raw_values:
                    continue

                # 异常值过滤：用 IQR 方法剔除离群点，防止单个异常值拉偏趋势
                if len(raw_values) >= 4:
                    sorted_v = sorted(raw_values)
                    q1 = sorted_v[len(sorted_v) // 4]
                    q3 = sorted_v[3 * len(sorted_v) // 4]
                    iqr = q3 - q1
                    lo = q1 - 3.0 * iqr
                    hi = q3 + 3.0 * iqr
                    filtered = [v for v in raw_values if lo <= v <= hi]
                    input_values = filtered if filtered else raw_values
                else:
                    input_values = raw_values

                # 废水参数（小时数据）用 predict_day_average 更合适，
                # 废气分钟数据仍用 predict_future_hours
                if is_water:
                    from data_processor import predict_day_average, get_warning_level as _gwl2
                    day_res   = predict_day_average(input_values, with_trend=True)
                    day_pred  = day_res.get('predicted')
                    # 构造与 future_seq 格式相同的结构，方便后续统一处理
                    future_seq = []
                    for offset, label in [(0, '当前小时'), (1, '+1小时'), (2, '+2小时'), (3, '+3小时')][:horizon + 1]:
                        future_seq.append({
                            'hour_offset': offset,
                            'label': label,
                            'predicted': day_pred,
                            'confidence': round(day_res.get('confidence', 0) * (0.85 ** offset), 2),
                            'trend': day_res.get('trend', 'stable'),
                            'trend_rate': 0,
                            'data_points': day_res.get('data_points', 0),
                            'data_completeness': day_res.get('data_completeness', 0),
                        })
                else:
                    # ── 干预状态机判断（替代简单的 already_warned）─────────────────
                    # 根据最近数据趋势自动识别干预状态，而非仅看当前是否超标
                    cur_mean = sum(input_values) / len(input_values) if input_values else 0
                    threshold = self.thresholds.get(param_name, 0) if param_name in self.thresholds else 0
                    # v5.62：同 run() 内修复——元组阈值取上限，避免 TypeError
                    if isinstance(threshold, (tuple, list)):
                        threshold = threshold[1] if len(threshold) > 1 else threshold[0]
                    try:
                        threshold = float(threshold)
                    except (TypeError, ValueError):
                        threshold = 0

                    # 更新干预状态机，获取干预参数
                    if cur_mean > 0 and threshold > 0:
                        import time as _time
                        intervention_params = self._intervention_sm.update(
                            subname=subname,
                            param=param_name,
                            cur_value=cur_mean,
                            threshold=threshold,
                            current_time=_time.time()
                        )
                    else:
                        intervention_params = None

                    # 预测当前小时 + 未来 horizon 小时（共 horizon+1 条）
                    # 传入阈值参数，使预测上限更合理（超标后不会无限增长）
                    future_seq = predict_future_hours(input_values, horizon=horizon,
                                                      intervention_params=intervention_params,
                                                      threshold=threshold)

                # 取每个时间点的预警等级，求最高
                level_order = {"正常": 0, "黄色预警": 1, "橙色预警": 2, "红色预警": 3}
                max_level   = "正常"
                for fh in future_seq:
                    fval = fh.get('predicted')
                    if fval is None:
                        continue
                    lv = get_warning_level(fval, param_name, self.thresholds)
                    if level_order.get(lv, 0) > level_order.get(max_level, 0):
                        max_level = lv

                # ── 实时锚定约束 ────────────────────────────────────────────────
                # 当前实际数据均值若尚未超标（正常），则预测预警等级上限为橙色。
                # 纯粹靠趋势外推不允许直接触发红色预警，避免从正常跳红造成误报。
                if input_values and param_name in self.thresholds:
                    cur_avg = sum(input_values) / len(input_values)
                    cur_actual_level = get_warning_level(cur_avg, param_name, self.thresholds)
                    if cur_actual_level == "正常" and max_level == "红色预警":
                        max_level = "橙色预警"
                        # 同步压制各时间点的预测等级
                        for fh in future_seq:
                            if fh.get('predicted') is not None:
                                lv = get_warning_level(fh['predicted'], param_name, self.thresholds)
                                if lv == "红色预警":
                                    fh['warning_level_cap'] = "橙色预警"

                is_warning = (max_level != "正常")
                cur_item   = future_seq[0]   # 当前小时
                cur_pred   = cur_item.get('predicted')

                predictions.append({
                    'ent_name':    ent_name,
                    'subname':     subname,
                    'param':       param_name,
                    # 当前小时（兼容旧字段）
                    'cur_pred':    cur_pred,
                    # 完整的未来多小时序列，供表格填充
                    'future_preds': future_seq,        # [{hour_offset, label, predicted, confidence, ...}]
                    'trend':       cur_item.get('trend', 'stable'),
                    'trend_rate':  cur_item.get('trend_rate', 0),
                    'confidence':  cur_item.get('confidence', 0),
                    'data_points': cur_item.get('data_points', 0),
                    'warning_level': max_level,
                    'is_warning':  is_warning,
                    'pred_type':   '小时预测',
                    # 用于预警系统（取当前小时预测值）
                    'predicted':   cur_pred,
                })

        else:  # 当日均值预测
            cache_key = f"{subid}_today_hour_{codes}"
            result, _ = self._get_cached_api_result(
                cache_key, 55,
                client.get_today_hour_data, subid, subtype_code, codes
            )
            rows = result.get('rows', [])

            for code in code_list:
                param_name = code_to_name.get(code, code)
                if self.prediction_params and param_name not in self.prediction_params:
                    continue

                val_key = f"val_{code}"
                hour_values = [float(r.get(val_key)) for r in rows if r.get(val_key)]
                if not hour_values:
                    continue

                pred_result   = predict_day_average(hour_values, with_trend=True)
                predicted     = pred_result.get('predicted')
                warning_level = get_warning_level(predicted, param_name, self.thresholds) if predicted is not None else "正常"
                is_warning    = (warning_level != "正常")

                predictions.append({
                    'ent_name':    ent_name,
                    'subname':     subname,
                    'param':       param_name,
                    'cur_pred':    predicted,
                    'next_pred':   None,   # 日均预测无"下一小时"
                    'trend':       pred_result.get('trend', 'stable'),
                    'trend_rate':  pred_result.get('trend_rate', 0),
                    'confidence':  pred_result.get('confidence', 0),
                    'next_confidence': 0,
                    'data_points': pred_result.get('data_points', 0),
                    'warning_level': warning_level,
                    'is_warning':  is_warning,
                    'pred_type':   '日均预测',
                    'predicted':   predicted,
                    'method':      pred_result.get('method', 'unknown'),
                })

        return predictions

    def _auto_refresh_prediction(self):
        """自动刷新预测数据（切换排放口时触发，静默模式）"""
        try:
            self._run_prediction(silent=True)
        except BaseException as e:
            logger.error(f"自动刷新预测失败: {e}", exc_info=True)

    # ── 预测结果表格显示 ────────────────────────────────────────────────────

    @staticmethod
    def _fmt_pred_val(val):
        """格式化预测数值"""
        if val is None:
            return "—"
        try:
            return f"{float(val):.2f}"
        except (TypeError, ValueError):
            return "—"

    @staticmethod
    def _trend_text(trend, trend_rate):
        """趋势文字"""
        if trend == 'up':
            return f"↑ 上升 {trend_rate:+.1f}%"
        elif trend == 'down':
            return f"↓ 下降 {trend_rate:+.1f}%"
        return "→ 平稳"

    @staticmethod
    def _calc_pred_emission(concentration, flow, param_name):
        """
        预测排放量 = 预测浓度 × 期间累计流量（kg）。

        预测结果只带参数名（如"二氧化硫"），不带 code，
        故先通过 NAME_TO_CODE 反查 code，再交给 param_units 换算。
        非浓度类参数（pH/温度/流速等）返回 None。

        Args:
            concentration: 预测浓度值
            flow:          该排口流量值（m³/h）
            param_name:    参数中文名
        """
        if concentration is None or not flow:
            return None
        from data_processor import NAME_TO_CODE
        from param_units import calc_emission_rate, is_concentration_param
        code = NAME_TO_CODE.get(param_name)
        if code is None or not is_concentration_param(code):
            return None
        return calc_emission_rate(concentration, flow, code)

    @staticmethod
    def _warning_level_color(level):
        """预警等级 → 背景色"""
        return {
            '黄色预警': '#7a6a00',
            '橙色预警': '#7a3d00',
            '红色预警': '#7a0000',
        }.get(level, None)

    def _rebuild_pred_table_columns(self, horizon: int):
        """
        根据 horizon 动态重建 pred_table 的列结构。
        固定列：企业/排放口 | 参数 | 排放量 | 趋势 | 当前置信度 | 预警状态
        动态列（插在参数之后）：当前小时 | +1小时 | +2小时 | …
        """
        # v5.49：新增「排放量(kg)」列（接口不返回排放量，由 预测浓度×流量 计算）
        pred_labels = ["当前小时"] + [f"+{i}小时" for i in range(1, horizon + 1)]
        headers = ["企业/排放口", "参数"] + pred_labels + \
                  ["排放量(kg)", "趋势", "置信度", "预警状态"]
        ncols = len(headers)

        self.pred_table.setColumnCount(ncols)
        self.pred_table.setHorizontalHeaderLabels(headers)

        hh = self.pred_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in range(1, ncols):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)

        # 应用样式
        from PyQt5.QtGui import QColor
        self.pred_table.setStyleSheet(f"""
            QTableWidget {{
                background: {COLORS['bg_input']};
                border: 2px solid {COLORS['border']};
                border-radius: 6px;
                gridline-color: {COLORS['border']};
                font-size: 13px;
            }}
            QHeaderView::section {{
                background: {COLORS['bg_card']};
                color: {COLORS['text_primary']};
                padding: 6px;
                border: 1px solid {COLORS['border']};
                font-weight: bold;
            }}
            QTableWidget::item {{
                padding: 4px 8px;
                color: {COLORS['text_primary']};
            }}
        """)
        return pred_labels   # 返回动态列标签，便于填值时索引

    def _fill_pred_table(self, predictions, horizon: int = 0):
        """
        将预测列表填充到 self.pred_table 表格中。

        horizon > 0 时（小时预测）：动态列 = 当前小时 + 未来 horizon 小时
        horizon == 0 时（日均预测）：仅1列「当日均值预测」

        每行预测数据结构:
          - 小时预测：含 'future_preds' 字段（predict_future_hours 返回）
          - 日均预测：含 'cur_pred' / 'predicted' 字段
        """
        from PyQt5.QtCore import Qt
        from PyQt5.QtGui import QColor
        from PyQt5.QtWidgets import QTableWidgetItem
        # v5.46 性能修复：把原先位于「每行循环内」的 import 提到函数入口，
        # 避免 N 行预测就重复执行 N 次模块查找（sys.modules 命中仍需加锁开销）。
        from data_processor import get_warning_level

        self.pred_table.setUpdatesEnabled(False)
        self.pred_table.setRowCount(0)

        if not predictions:
            self.pred_table.setUpdatesEnabled(True)
            self.pred_table.viewport().update()
            self.pred_result_label.setText("暂无预测结果")
            return

        # ── 1. 构建列头（三项优化 T03：仅当 horizon 变化时才重建列结构）──
        if horizon > 0:
            if horizon != self._last_pred_horizon:
                pred_labels = self._rebuild_pred_table_columns(horizon)
                self._last_pred_horizon = horizon
            else:
                pred_labels = ["当前小时"] + [f"+{i}小时" for i in range(1, horizon + 1)]
        else:
            # 日均预测：只有1个预测列
            if 0 != self._last_pred_horizon:
                pred_labels = self._rebuild_pred_table_columns(0)
                self._last_pred_horizon = 0
            else:
                pred_labels = ["当前小时"]
            # 将"当前小时"列头改为"当日均值预测"
            self.pred_table.setHorizontalHeaderItem(
                2, QTableWidgetItem("当日均值预测"))

        total_pred_cols = len(pred_labels)     # 预测值列数
        # 列索引：企业/排放口=0, 参数=1, 预测值[2…2+total_pred_cols-1],
        #         排放量, 趋势, 置信度, 预警状态
        col_emis  = 2 + total_pred_cols
        col_trend = col_emis + 1
        col_conf  = col_trend + 1
        col_warn  = col_conf  + 1

        # 预警状态文字映射
        warn_text_map = {
            '正常':     '✅ 正常',
            '黄色预警': '⚠ 黄色预警',
            '橙色预警': '🔶 橙色预警',
            '红色预警': '🚨 红色预警',
        }

        # v5.49：排放量计算（预测浓度 × 该排口流量）
        from param_units import (
            calc_emission_rate, format_emission_rate, is_concentration_param,
        )
        _emis_flow = None
        _emis_code = None
        for p in predictions:
            if p.get('flow_value'):
                _emis_flow = p['flow_value']
                break

        self.pred_table.setRowCount(len(predictions))

        for row_idx, p in enumerate(predictions):
            # ── 列0：企业/排放口 ─────────────────────────────────────────────
            ent = p.get('ent_name', '')
            sub = p.get('subname', '')
            col0_text = f"{ent}\n{sub}" if ent else sub
            item0 = QTableWidgetItem(col0_text)
            item0.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            # v5.48：窗口较窄列被压缩时，悬停可看完整名称
            item0.setToolTip(col0_text.replace('\n', ' / '))
            self.pred_table.setItem(row_idx, 0, item0)

            # ── 列1：参数 ────────────────────────────────────────────────────
            # v5.65：小时预测值为**浓度**，参数名后附单位，避免与排放量(kg)混淆
            _pname = p.get('param', '')
            _punit = ''
            try:
                from data_processor import NAME_TO_CODE as _N2C
                from param_units import get_param_unit as _gpu
                _pcode = _N2C.get(_pname)
                if _pcode:
                    _punit = _gpu(_pcode)
            except Exception:  # noqa
                _punit = ''
            item1 = QTableWidgetItem(f"{_pname}({_punit})" if _punit else _pname)
            item1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.pred_table.setItem(row_idx, 1, item1)

            # ── 动态预测值列（列2 … 2+total_pred_cols-1）────────────────────
            if horizon > 0:
                # 小时预测：从 future_preds 列表取值
                future_seq = p.get('future_preds', [])
                for fi, fh_item in enumerate(future_seq[:total_pred_cols]):
                    fval = fh_item.get('predicted')
                    fconf = fh_item.get('confidence', 0)
                    cell_text = self._fmt_pred_val(fval)
                    if fval is not None and fconf > 0:
                        cell_text += f"\n({fconf*100:.0f}%)"
                    # 对单个时间点也做预警着色标记（文字颜色）
                    fi_level = get_warning_level(fval, p.get('param', ''), self.thresholds) if fval is not None else "正常"
                    fi_item = QTableWidgetItem(cell_text)
                    fi_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    # 超标单元格加深色背景（比整行高亮更细粒度）
                    fi_bg = self._warning_level_color(fi_level)
                    if fi_bg:
                        fi_item.setBackground(QColor(fi_bg))
                    self.pred_table.setItem(row_idx, 2 + fi, fi_item)
                # 如果 future_seq 长度不足（数据不够），剩余列填"—"
                for fi in range(len(future_seq), total_pred_cols):
                    item_dash = QTableWidgetItem("—")
                    item_dash.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.pred_table.setItem(row_idx, 2 + fi, item_dash)
            else:
                # 日均预测：只有1列
                cur_val = p.get('cur_pred') if 'cur_pred' in p else p.get('predicted')
                item_d = QTableWidgetItem(self._fmt_pred_val(cur_val))
                item_d.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.pred_table.setItem(row_idx, 2, item_d)

            # ── 排放量列（v5.49 新增）──────────────────────────────────
            # 排放量 = 预测浓度 × 该排口流量。浓度取首个预测值（当前小时/日均值）。
            # 非浓度参数（pH/温度/流速等）或该排口无流量时显示 "--"。
            emis_text = "--"
            if _emis_flow:
                code_for_emis = p.get('flow_code')   # 占位：见下方按 code 判断
                # 用参数名反查是否浓度类：直接尝试计算，calc 内部会校验
                emis_val = None
                # 取该行的基准预测浓度
                if horizon > 0:
                    base_pred = p.get('predicted')
                else:
                    base_pred = p.get('cur_pred') if 'cur_pred' in p else p.get('predicted')
                if base_pred is not None:
                    # 通过预测结果里的 flow_code 找到对应浓度参数的换算分母：
                    # 这里用参数名匹配单位表（预测结果不带 code，用名称兜底）
                    emis_val = self._calc_pred_emission(
                        base_pred, _emis_flow, p.get('param', ''))
                emis_text = format_emission_rate(emis_val)
            item_e = QTableWidgetItem(emis_text)
            item_e.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.pred_table.setItem(row_idx, col_emis, item_e)

            # ── 趋势列 ───────────────────────────────────────────────────────
            trend      = p.get('trend', 'stable')
            trend_rate = p.get('trend_rate', 0)
            item_t = QTableWidgetItem(self._trend_text(trend, trend_rate))
            item_t.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.pred_table.setItem(row_idx, col_trend, item_t)

            # ── 置信度列 ─────────────────────────────────────────────────────
            confidence = p.get('confidence', 0)
            item_c = QTableWidgetItem(f"{confidence*100:.0f}%")
            item_c.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.pred_table.setItem(row_idx, col_conf, item_c)

            # ── 预警状态列 ───────────────────────────────────────────────────
            warn_level = p.get('warning_level', '正常')
            item_w = QTableWidgetItem(warn_text_map.get(warn_level, warn_level))
            item_w.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.pred_table.setItem(row_idx, col_warn, item_w)

            # ── 整行背景着色（预警行高亮） ───────────────────────────────────
            bg_hex = self._warning_level_color(warn_level)
            if bg_hex:
                bg = QColor(bg_hex)
                for col in [0, 1, col_emis, col_trend, col_conf, col_warn]:
                    cell = self.pred_table.item(row_idx, col)
                    if cell:
                        cell.setBackground(bg)

        # ── 底部统计文字 ─────────────────────────────────────────────────────
        warn_count = sum(1 for p in predictions if p.get('is_warning'))
        total = len(predictions)
        if warn_count:
            summary = f"共 {total} 条预测，其中 {warn_count} 条存在超标风险 ⚠  |  声音报警：{'已开启 🔔' if self.sound_alarm_enabled else '已关闭 🔕'}"
        else:
            summary = f"共 {total} 条预测，未来 {horizon if horizon else 0} 小时内全部正常 ✅"
        self.pred_result_label.setText(summary)
        self.pred_table.setUpdatesEnabled(True)
        self.pred_table.viewport().update()

    def _show_hour_prediction_table(self, predictions):
        """显示小时预测结果（动态多小时列）"""
        horizon = getattr(self, 'prediction_horizon', 3)
        self._fill_pred_table(predictions, horizon=horizon)
        if predictions:
            self._show_prediction_chart(predictions, "小时数据预测")
        else:
            self.pred_chart.clear()

    def _show_day_prediction_table(self, predictions):
        """显示日均预测结果（单列，无多小时）"""
        self._fill_pred_table(predictions, horizon=0)
        if predictions:
            self._show_prediction_chart(predictions, "当日均值预测")
        else:
            self.pred_chart.clear()

    # ── v5.46：日污染物排放量预测展示 ────────────────────────────────────
    def _show_daily_emission_table(self, predictions):
        """显示日排放量预测结果。

        表格列结构：
          企业/排放口 | 参数 | 历史基线 | D+1 … D+N | 趋势 | 置信度 | 预警状态

        其中 D+N 列为动态列，数量随「预测天数」设置变化。
        超标单元格以底色高亮，与小时/日均预测保持一致的视觉语言。
        """
        from PyQt5.QtCore import Qt
        from PyQt5.QtGui import QColor
        from PyQt5.QtWidgets import QTableWidgetItem
        from data_processor import get_warning_level

        table = self.pred_table
        table.setUpdatesEnabled(False)
        table.setRowCount(0)

        if not predictions:
            # v5.47：空结果必须说明原因，而不是只显示"暂无预测结果"
            reasons = getattr(self, '_last_daily_skip_reasons', []) or []
            if reasons:
                shown = "；".join(reasons[:3])
                if len(reasons) > 3:
                    shown += f"；等共 {len(reasons)} 项"
                tip = f"暂无预测结果 —— {shown}"
            else:
                tip = ("暂无预测结果 —— 未获取到足够的历史日数据"
                       "（每个参数至少需要 3 天历史记录）")
            self.pred_result_label.setText(tip)
            self.pred_chart.clear()
            table.setUpdatesEnabled(True)
            table.viewport().update()
            return

        # 预测天数：取实际结果里最长的序列，避免用户中途改天数导致列错位
        max_days = 1
        for p in predictions:
            max_days = max(max_days, len(p.get('future_daily', []) or []))

        # ── 构建列头（仅当天数变化时重建列结构）─────────────────────────
        # v5.63：表头显式标注口径——基线/逐日预测均为排放量 kg/天
        labels = ["企业/排放口", "参数", "历史基线(kg)", "最近实测(kg)"] + \
                 [f"D+{i}(kg)" for i in range(1, max_days + 1)] + \
                 ["趋势", "置信度", "预警状态"]
        if max_days != getattr(self, '_last_daily_days', -1):
            table.setColumnCount(len(labels))
            table.setHorizontalHeaderLabels(labels)
            table.horizontalHeader().setSectionResizeMode(
                0, QHeaderView.ResizeMode.Fixed)
            # v5.48：150px 放不下"山东冠洲股份有限公司"这类 10 字企业名+排口名，
            # 加宽到 230px；同时开启文字换行，超长时自动折行而不截断。
            table.setColumnWidth(0, 230)
            table.setWordWrap(True)
            for i in range(1, len(labels)):
                table.horizontalHeader().setSectionResizeMode(
                    i, QHeaderView.ResizeMode.Stretch)
            self._last_daily_days = max_days
        else:
            for i, lb in enumerate(labels):
                table.setHorizontalHeaderItem(i, QTableWidgetItem(lb))

        # v5.49：列索引因新增「日均排放量」列整体后移
        col_emis  = 3
        col_trend = 4 + max_days
        col_conf = col_trend + 1
        col_warn = col_conf + 1

        warn_text_map = {
            '正常': '✅ 正常',
            '黄色预警': '⚠ 黄色预警',
            '橙色预警': '🔶 橙色预警',
            '红色预警': '🚨 红色预警',
        }

        table.setRowCount(len(predictions))

        for row_idx, p in enumerate(predictions):
            ent = p.get('ent_name', '')
            sub = p.get('subname', '')
            col0_text = f"{ent}\n{sub}" if ent else sub
            item0 = QTableWidgetItem(col0_text)
            item0.setTextAlignment(Qt.AlignmentFlag.AlignVCenter |
                                   Qt.AlignmentFlag.AlignLeft)
            # v5.48：悬停显示完整企业/排口名，兜底极端长名
            item0.setToolTip(col0_text.replace('\n', ' / '))
            table.setItem(row_idx, 0, item0)

            item1 = QTableWidgetItem(p.get('param', ''))
            item1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row_idx, 1, item1)

            # ── 历史基线（v5.76：纯日排放平均值，与网页查询同口径）──────────
            # 旧版显示 predicted（基线×自学习偏差），与"选中时段日均"对不上；
            # 现优先显示 baseline_value（未校准），预测列仍显示校准后的值。
            _bl_val = p.get('baseline_value')
            base_val = _bl_val if _bl_val is not None else p.get('predicted')
            item_b = QTableWidgetItem(self._fmt_pred_val(base_val))
            item_b.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if p.get('is_emission'):
                _days = p.get('baseline_days')
                _total = p.get('baseline_total')
                _tip = [f"基线方式：{p.get('baseline_label', '') or '--'}"]
                if _days:
                    _tip.append(f"参与天数：{_days} 天")
                if _total:
                    _tip.append(f"排放量合计：{_total:.3f} kg")
                    if _days:
                        _tip.append(f"日均 = {_total:.3f} ÷ {_days} "
                                    f"= {_total / _days:.3f} kg/天")
                _tip.append("口径：参与时段内每日排放量（kg/天）的算术平均，"
                            "与网页历史查询同口径")
                _tip.append("注：官网导出「排放量」单位为吨(t)，1 t = 1000 kg，"
                            "换算后即可逐日对照")
                if p.get('data_source'):
                    _tip.append(f"数据来源：{p.get('data_source')}")
                item_b.setToolTip("\n".join(_tip))
            table.setItem(row_idx, 2, item_b)

            # ── 最近实测列（v5.64：替代原「日均排放量」重复列）──────────
            # 日排放量预测的数值单位是 kg/天，此列显示最近一天的**实测**排放量，
            # 方便直接对照"预测值是否与实测同一口径"。
            emis_text = "--"
            _flow = p.get('flow_value')
            if p.get('is_emission'):
                _la = p.get('last_actual')
                if _la is not None:
                    emis_text = f"{_la:.3f}"
            elif base_val is not None and _flow:
                from param_units import (
                    calc_emission_mass, is_concentration_param,
                )
                from data_processor import NAME_TO_CODE
                _code = NAME_TO_CODE.get(p.get('param', ''))
                if _code and is_concentration_param(_code):
                    _mass = calc_emission_mass(base_val, _flow, _code)
                    if _mass is not None:
                        emis_text = f"{_mass:.3f}"
            item_e = QTableWidgetItem(emis_text)
            item_e.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if p.get('is_emission') and p.get('last_actual_date'):
                item_e.setToolTip(
                    f"{p['last_actual_date']} 实测排放量（kg）")
            table.setItem(row_idx, col_emis, item_e)

            # ── 逐日预测值（超标单元格加深色底）────────────────────────
            future_daily = p.get('future_daily', []) or []
            confs = p.get('confidences', []) or []
            param_name = p.get('param', '')
            for di in range(max_days):
                if di < len(future_daily):
                    dval = future_daily[di]
                    dconf = confs[di] if di < len(confs) else 0
                    txt = self._fmt_pred_val(dval)
                    if dval is not None and dconf > 0:
                        txt += f"\n({dconf*100:.0f}%)"
                    # v5.60：排放量(kg)反推回浓度口径再做预警分级
                    if dval is not None:
                        if (p.get('is_emission') and p.get('flow_ref')
                                and p.get('divisor')):
                            level = get_warning_level(
                                dval * p['divisor'] / p['flow_ref'],
                                param_name, self.thresholds)
                        else:
                            level = get_warning_level(dval, param_name,
                                                      self.thresholds)
                    else:
                        level = "正常"
                else:
                    dval = None
                    txt = "—"
                    level = "正常"
                it = QTableWidgetItem(txt)
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                bg_hex = self._warning_level_color(level)
                if bg_hex:
                    it.setBackground(QColor(bg_hex))
                # v5.49：D+N 列起始索引因新增排放量列而后移一位
                table.setItem(row_idx, col_emis + 1 + di, it)

            # ── 趋势 / 置信度 / 预警状态 ───────────────────────────────
            item_t = QTableWidgetItem(
                self._trend_text(p.get('trend', 'stable'),
                                 p.get('trend_rate', 0)))
            item_t.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row_idx, col_trend, item_t)

            item_c = QTableWidgetItem(
                f"{p.get('confidence', 0)*100:.0f}%")
            item_c.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row_idx, col_conf, item_c)

            warn_level = p.get('warning_level', '正常')
            item_w = QTableWidgetItem(
                warn_text_map.get(warn_level, warn_level))
            item_w.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row_idx, col_warn, item_w)

            bg_hex = self._warning_level_color(warn_level)
            if bg_hex:
                bg = QColor(bg_hex)
                for col in (0, 1, col_emis, col_trend, col_conf, col_warn):
                    cell = table.item(row_idx, col)
                    if cell:
                        cell.setBackground(bg)

        warn_count = sum(1 for p in predictions if p.get('is_warning'))
        total = len(predictions)
        # v5.67：底部提示带出实际基线方式（含自定义时间周期）
        _bl_desc = ''
        try:
            _bl_desc = predictions[0].get('baseline_label', '') if predictions else ''
        except Exception:  # noqa
            _bl_desc = ''
        if warn_count:
            summary = (f"共 {total} 条日排放量预测，其中 {warn_count} 条存在超标风险 ⚠"
                       f"  |  基准：{_bl_desc}"
                       f"  |  声音报警：{'已开启 🔔' if self.sound_alarm_enabled else '已关闭 🔕'}")
        else:
            summary = (f"共 {total} 条日排放量预测，未来 {max_days} 天全部正常 ✅"
                       f"  |  基准：{_bl_desc}")
        self.pred_result_label.setText(summary)
        table.setUpdatesEnabled(True)
        # v5.48：企业/排口名换行后行高需自适应，否则折行文字仍会被裁剪
        table.resizeRowsToContents()
        table.viewport().update()

        # ── 趋势图 ─────────────────────────────────────────────────────
        self._draw_daily_emission_chart(predictions)

    def _draw_daily_emission_chart(self, predictions):
        """绘制日排放量预测趋势图。

        复用现有 ChartWidget：X 轴为 D+1…D+N，每个「排放口-参数」一条曲线，
        一次绘制后由顶部复选框控制显隐（与历史/预测图交互一致）。
        """
        if not predictions:
            try:
                self.pred_chart.clear()
            except Exception:
                pass
            return

        # 以最长序列作为公共时间轴
        max_days = max(len(p.get('future_daily', []) or []) for p in predictions)
        if max_days <= 0:
            try:
                self.pred_chart.clear()
            except Exception:
                pass
            return
        dates = predictions[0].get('future_dates', []) or []
        if len(dates) < max_days:
            from data_processor import forecast_daily_dates
            dates = forecast_daily_dates(max_days)
        times = [dates[i][5:] if i < len(dates) else f"D+{i+1}"
                 for i in range(max_days)]   # 只取 MM-DD，节省 X 轴空间

        # 曲线数量保护：过多曲线既看不清也拖慢渲染
        MAX_CURVES = 12
        series_list = []
        hidden = 0
        for p in predictions:
            if len(series_list) >= MAX_CURVES:
                hidden += 1
                continue
            ent = p.get('ent_name', '')
            sub = p.get('subname', '')
            label = f"{ent}-{sub}-{p.get('param', '')}" if ent \
                else f"{sub}-{p.get('param', '')}"
            vals = list(p.get('future_daily', []) or [])
            # 补齐到公共长度
            if len(vals) < max_days:
                vals += [None] * (max_days - len(vals))
            series_list.append({"name": label, "data": vals})

        title = f"日排放量预测趋势（未来 {max_days} 天）"
        if hidden:
            title += f"（已隐藏 {hidden} 条）"

        try:
            # 默认勾选前 5 条，保证首屏即可看到曲线而非空白
            self.pred_chart.plot_series(
                times=times,
                series_list=series_list,
                title=title,
                selected_names={s["name"] for s in series_list[:5]},
            )
            self.pred_chart._auto_scale()
            self.pred_chart.canvas.draw_idle()
        except Exception as e:
            print(f"[ERROR] 绘制日排放量预测趋势图失败: {e}")
            import traceback
            traceback.print_exc()

    def _get_supported_params_for_visible_subs(self):
        """收集当前可见排口（subs）真正支持的参数名称（去重，按 CODE_TO_NAME 的 key 顺序排列）。

        下拉框应展示当前企业所有排口支持的完整参数列表，而不只是已被预测过的参数。
        返回空列表表示无法获取（交由调用方兜底）。
        """
        if not getattr(self, 'current_grouped_data', None):
            return []

        supported = set()
        cache = getattr(self, '_sub_itemcodes_cache', {}) or {}
        for uk, sd in self.current_grouped_data.items():
            subid = sd.get('subid', uk)
            sub_type = sd.get('subtype', '')
            subtype_code = get_subtype_code(sub_type)
            subname = sd.get('subname', '')

            # 优先使用已缓存的监测项目代码，避免重复 API 调用
            cache_key = f"{subid}_{subtype_code}"
            codes = cache.get(cache_key) if isinstance(cache, dict) else None
            if not codes:
                try:
                    codes = self._get_sub_itemcodes(subid, subname, subtype_code)
                except Exception:
                    codes = ''
            if not codes:
                continue

            code_list = [c.strip() for c in codes.split(',') if c.strip()]
            for code in code_list:
                name = CODE_TO_NAME.get(code)
                if name:
                    supported.add(name)

        if not supported:
            return []

        # 按 CODE_TO_NAME 的 key 顺序输出（同名参数只取首次出现的 code，完成去重）
        ordered = []
        seen = set()
        for code in CODE_TO_NAME.keys():
            name = CODE_TO_NAME[code]
            if name in supported and name not in seen:
                seen.add(name)
                ordered.append(name)
        return ordered

    def _show_prediction_chart(self, predictions, title):
        """显示预测趋势图 —— 缓存全量预测数据，更新参数下拉框（展示全部支持参数），然后按选中参数绘图"""
        # 缓存全量预测结果和标题，供下拉框切换时复用
        self._pred_chart_all_predictions = predictions
        self._pred_chart_title = title

        # ── 更新下拉框：展示当前可见排口真正支持的全部参数（不论是否被预测）────
        supported_params = self._get_supported_params_for_visible_subs()
        if not supported_params:
            # 兜底：按原逻辑仅展示被预测过的参数，避免下拉框为空
            supported_params = []
            for p in predictions:
                pname = p.get('param', '')
                if pname and pname not in supported_params:
                    supported_params.append(pname)

        # 三项优化 T02：用可勾选"对比参数"面板替代原单参数下拉框
        self._populate_compare_list(supported_params)

        # 触发多指标对比绘制（保留单次预测点叠加逻辑）
        self._draw_pred_chart_multi(self._get_checked_compare_params(), self._pred_chart_mode)

    def _draw_pred_chart_for_param(self, param_name):
        """按指定参数，把所有支持该参数的排放口的历史曲线 + 预测值画在同一张图上。

        若该参数尚未被预测（例如用户在"选择预测指标"中只勾选了部分参数），
        则实时触发按需预测（不影响用户已选指标与预测表）：先展示历史曲线，
        预测完成后自动刷新并加入预测点。
        """
        predictions = getattr(self, '_pred_chart_all_predictions', []) or []
        title       = getattr(self, '_pred_chart_title', '预测趋势图')

        if not param_name:
            self.pred_chart.clear()
            return

        # 建立 (ent_name, subname) -> 预测记录 的索引，便于按排放口取预测值
        pred_by_sub = {}
        for p in predictions:
            if p.get('param') == param_name:
                key = (p.get('ent_name', ''), p.get('subname', ''))
                pred_by_sub[key] = p

        # 该参数没有任何预测结果，但存在可见排口 => 按需发起后台预测
        if not pred_by_sub and getattr(self, 'current_grouped_data', None):
            self._request_on_demand_prediction(param_name)

        from datetime import datetime, timedelta

        end_time   = datetime.now()
        start_time = end_time - timedelta(hours=24)
        start_str  = start_time.strftime("%Y-%m-%d %H:%M")
        end_str    = end_time.strftime("%Y-%m-%d %H:%M")

        # 遍历所有支持该参数的排放口，组成一条曲线
        series_list  = []
        common_times = None   # 用最长的时间轴作为公共 X 轴

        grouped = getattr(self, 'current_grouped_data', {}) or {}
        for uk, sd in grouped.items():
            subname  = sd.get('subname', '')
            ent_name = sd.get('ent_name', '')
            subid    = sd.get('subid', uk)
            sub_type = sd.get('subtype', '')
            subtype_code = get_subtype_code(sub_type)

            # 获取该排放口的监测项目代码
            try:
                codes = self._get_sub_itemcodes(subid, subname, subtype_code)
            except Exception:
                codes = None
            if not codes:
                continue

            # 找出 param_name 对应的 code（该排口不支持此参数则跳过）
            code_list    = [c.strip() for c in codes.split(',') if c.strip()]
            code_to_name = {code: CODE_TO_NAME.get(code, code) for code in code_list}
            target_code  = None
            for c, name in code_to_name.items():
                if name == param_name:
                    target_code = c
                    break
            if not target_code:
                continue

            # 获取 client
            client_info = self.multi_client.get_client_by_subid(subid)
            if not client_info:
                continue
            client = client_info["client"]

            try:
                result = client.query_history(
                    subid, subtype_code, codes,
                    start_str, end_str, index=1, page=1, rows=100
                )
                history_rows = result.get('rows', [])
            except Exception as e:
                print(f"[WARN] 获取 {subname} 历史数据失败: {e}")
                history_rows = []

            val_key = f"val_{target_code}"

            if history_rows:
                times_this  = [r.get('DateTime', '') for r in history_rows]
                values_hist = [float(r.get(val_key)) if r.get(val_key) else None
                               for r in history_rows]
            else:
                times_this  = []
                values_hist = []

            # 预测值（命中缓存则取，否则待按需预测完成后刷新）
            pred = pred_by_sub.get((ent_name, subname))
            pred_val = None
            if pred:
                pred_val = pred.get('predicted') if pred.get('predicted') is not None else pred.get('cur_pred')

            # 拼接时间轴和数据（历史 + "预测"标注点）
            times_with_pred  = times_this + ["预测"]
            values_with_pred = values_hist + [pred_val]

            if common_times is None or len(times_with_pred) > len(common_times):
                common_times = times_with_pred

            # 曲线名称：多企业时加企业名，单企业只显示排放口名
            curve_label = f"{ent_name}-{subname}" if ent_name else subname

            series_list.append({
                "name": curve_label,
                "data": values_with_pred,
                "times": times_with_pred,   # 保留各自的时间轴，ChartWidget 会用 name 匹配
            })

        if not series_list:
            # 无历史、无预测：清空图表
            self.pred_chart.clear()
            return

        # 如果各排放口时间轴长度不一致，对齐到最长时间轴（尾部补 None）
        max_len = max(len(s["times"]) for s in series_list)
        for s in series_list:
            diff = max_len - len(s["data"])
            if diff > 0:
                s["data"] = s["data"] + [None] * diff
        if common_times and len(common_times) < max_len:
            common_times = common_times + [""] * (max_len - len(common_times))

        chart_title = f"{title} — {param_name}（各排放口对比）"
        if not pred_by_sub:
            # 预测生成中，标题追加提示
            chart_title += "（预测生成中…）"
        try:
            self.pred_chart.plot_series(
                times=common_times or [],
                series_list=[{"name": s["name"], "data": s["data"]} for s in series_list],
                title=chart_title
            )
        except Exception as e:
            print(f"[ERROR] 绘制预测趋势图失败: {e}")
            import traceback
            traceback.print_exc()

    def _request_on_demand_prediction(self, param_name):
        """对尚未预测的参数发起后台按需预测。

        仅刷新趋势图缓存，不会修改 self.prediction_params，也不重建预测表。

        重要：本函数会被图表组装循环按"缺失参数"逐个调用，一次可能并发发起多个
        不同参数的预测。因此必须用 dict 保留所有在途 worker 的 Python 引用，
        绝不能覆盖单一槽位——否则上一个仍在运行的 QThread 会因引用计数归零被
        C++ 析构，触发 qFatal("QThread: Destroyed while thread is still running") 而闪退。
        """
        if not getattr(self, 'current_grouped_data', None):
            return
        # 按参数名保留在途 worker 引用，防止运行时被销毁
        workers = getattr(self, '_pred_ondemand_workers', None)
        if workers is None:
            workers = {}
            self._pred_ondemand_workers = workers

        # 同一参数已在跑则跳过（避免重复发起）
        existing = workers.get(param_name)
        if existing is not None:
            try:
                if existing.isRunning():
                    return
            except RuntimeError:
                # 对象已被销毁，清理后允许重建
                workers.pop(param_name, None)

        # v5.38: 并发上限——同一时刻最多 2 个按需预测 worker，超限直接跳过。
        # 按需预测只是锦上添花（补全缺失参数的预测点），跳过不影响已显示曲线，
        # 下次刷新/交互会再补；绝不阻塞排队，避免 Win7 老机器线程堆积卡顿。
        if not self._ondemand_sem.acquire(blocking=False):
            print(f"[PRED] 按需预测并发已满(2)，跳过: {param_name}")
            return

        pred_type = getattr(self, '_pred_chart_title', '小时数据预测') or '小时数据预测'
        self._on_demand_param = param_name

        try:
            worker = PredictionWorker(
                grouped_data=self.current_grouped_data,
                multi_client=self.multi_client,
                prediction_horizon=self.prediction_horizon,
                prediction_params=[param_name],
                pred_type=pred_type,
                thresholds=self.thresholds,
                sub_itemcodes_cache=self._sub_itemcodes_cache,
                api_data_cache=self._api_data_cache,
                thresholds_cache=getattr(self, '_thresholds_cache', {}),
                get_subtype_code_fn=get_subtype_code,
                is_water_sub_fn=is_water_sub,
                code_to_name_map=CODE_TO_NAME,
                intervention_sm=getattr(self, '_intervention_sm', None),
                get_sub_itemcodes_fn=self._get_sub_itemcodes,
                cache_lock=self._cache_lock,
                baseline_mode=getattr(self, '_baseline_mode', 'auto'),
            )
            # 用默认参数 pn=param_name 固化闭包，避免循环变量延迟绑定
            worker.prediction_done.connect(
                lambda preds, pn=param_name: self._on_ondemand_prediction_done(preds, pn)
            )

            # 完成后：先从 dict 移除引用，再 deleteLater（此时线程已 finished，析构安全）
            def _cleanup(w=worker, pn=param_name):
                try:
                    self._pred_ondemand_workers.pop(pn, None)
                except Exception:
                    pass
                try:
                    w.deleteLater()
                except Exception:
                    pass
                # v5.38: 释放并发槽位，允许下一个缺失参数发起按需预测
                try:
                    self._ondemand_sem.release()
                except Exception:
                    pass

            worker.finished.connect(_cleanup)
            workers[param_name] = worker
            worker.start()
            print(f"[PRED] 按需预测已发起: {param_name}")
        except Exception as e:
            # 发起失败：释放并发槽位，避免信号量泄漏
            try:
                self._ondemand_sem.release()
            except Exception:
                pass
            print(f"[ERROR] 按需预测发起失败: {e}")

    def _on_ondemand_prediction_done(self, new_preds, param_name):
        """按需预测完成：合并进趋势图缓存（仅刷新缓存，不触发整图重绘）。

        v5.37 修复：此前这里会调用 _draw_pred_chart_multi 做完整重绘
        （chart_widget.plot_series 内部 self.figure.clear() 全清，再按 selected_names
        重建）。而预测完成后几秒内会有多个在途按需 worker 陆续完成，
        每次完成的自动重绘把"刚显示几秒的预测曲线"清成空白，表现为
        "曲线出现几秒后消失"。现改为仅合并预测点进缓存，由下一次正常刷新
        （prediction_timer 60s / 用户交互 / _on_compare_params_changed）带上新预测点，
        绝不主动清空已显示的趋势图。
        """
        try:
            existing = getattr(self, '_pred_chart_all_predictions', []) or []
            # 用新结果替换该参数的旧预测，避免重复
            merged = [p for p in existing if p.get('param') != param_name]
            merged.extend(new_preds)
            self._pred_chart_all_predictions = merged
            # v5.37: 不再调用 _draw_pred_chart_multi（会清空已显示的趋势图）。
            # 新预测点将在下一次正常刷新时出现在图上。
        except Exception as e:
            print(f"[ERROR] 按需预测结果处理失败: {e}")
            import traceback
            traceback.print_exc()

    # ══════════════════════════════════════════════════════════════════════════
    # 三项优化 T02：多指标对比 UI + 后台取数（替代原单参数下拉框）
    # ══════════════════════════════════════════════════════════════════════════

    def _populate_compare_list(self, params):
        """用可见排口支持的参数填充可勾选对比面板（v5.20 ParamPickerPanel）。

        保留已有勾选；面板首次为空时默认全勾选（给出初始图表）。
        """
        picker = getattr(self, 'param_picker', None)
        if picker is None:
            return
        prev_checked = set(picker.get_selected())
        auto_check_all = (len(prev_checked) == 0)
        picker.set_available_params(params)
        if prev_checked:
            picker.set_selected(prev_checked)
        elif auto_check_all:
            picker.set_selected(list(params))

    def _get_checked_compare_params(self):
        """返回当前勾选的对比参数名列表（v5.20 改用 ParamPickerPanel）。"""
        picker = getattr(self, 'param_picker', None)
        if picker is None:
            return []
        return picker.get_selected()

    def _update_selected_count_label(self):
        """刷新趋势图标题栏的「已选 N 项」统计（v5.21）。"""
        try:
            n = len(self._get_checked_compare_params())
            self.pred_chart_selected_label.setText(f"已选 {n} 项")
        except Exception:
            pass

    def _on_compare_params_changed(self, selected=None):
        """勾选变化：重算并触发取数/重绘。

        v5.20: selected_changed 信号已传入选中列表；旧兼容路径仍接受无参调用。
        """
        if selected is None:
            selected = self._get_checked_compare_params()
        self._draw_pred_chart_multi(list(selected), self._pred_chart_mode)
        self._update_selected_count_label()

    def _on_pred_mode_changed(self, mode):
        """模式切换：记录并重绘。"""
        self._pred_chart_mode = mode
        checked = self._get_checked_compare_params()
        self._draw_pred_chart_multi(checked, mode)
        self._update_selected_count_label()

    def _on_normalize_toggled(self, flag):
        """归一化开关：记录并重绘。"""
        self._pred_chart_normalize = bool(flag)
        try:
            self.pred_normalize_btn.setText(f"归一化: {'开' if flag else '关'}")
        except Exception:
            pass
        checked = self._get_checked_compare_params()
        self._draw_pred_chart_multi(checked, self._pred_chart_mode)
        self._update_selected_count_label()

    def _select_all_params(self):
        picker = getattr(self, 'param_picker', None)
        if picker is None:
            return
        picker.select_all()
        # param_picker 自身会 emit selected_changed，_on_compare_params_changed 已绑定

    def _invert_params(self):
        picker = getattr(self, 'param_picker', None)
        if picker is None:
            return
        picker.invert()

    def _clear_params(self):
        picker = getattr(self, 'param_picker', None)
        if picker is None:
            return
        picker.clear_selection()

    def _build_hist_tasks(self, checked_params, mode):
        """按 docs/system_design.md §5 裁定生成 sub_tasks（按 sub 聚合）。

        每个 sub 仅发起 1 次历史请求（取全量 codes），本地按 params 拆分多参数。
        Returns: list[dict]，元素含 subid/subtype_code/codes/params/start/end/
                 index/use_corrected/subname/ent_name。
        """
        grouped = getattr(self, 'current_grouped_data', {}) or {}
        if not grouped or not checked_params:
            return []
        checked_set = set(checked_params)

        # ── 确定参与对比的排口集合 ──────────────────────────────────────────
        if mode == "同排口多参数":
            target = None
            sel = getattr(self, 'selected_subid', None)
            if sel is not None:
                for uk, sd in grouped.items():
                    if sd.get('subid', uk) == sel:
                        target = (uk, sd)
                        break
            if target is None:
                # 无选中排口：取首个可见排口
                for uk, sd in grouped.items():
                    target = (uk, sd)
                    break
            subs = [target] if target else []
        else:  # 同参数多排口：所有可见排口
            subs = list(grouped.items())

        sub_tasks = []
        for uk, sd in subs:
            subid = sd.get('subid', uk)
            sub_type = sd.get('subtype', '')
            subtype_code = get_subtype_code(sub_type)
            subname = sd.get('subname', '')
            ent_name = sd.get('ent_name', '')

            try:
                codes = self._get_sub_itemcodes(subid, subname, subtype_code)
            except Exception:
                codes = None
            if not codes:
                continue
            code_list = [c.strip() for c in codes.split(',') if c.strip()]
            code_to_name = {code: CODE_TO_NAME.get(code, code) for code in code_list}

            # 该排口支持且被勾选的参数 -> (code, name, axis)
            params = []
            for code, name in code_to_name.items():
                if name in checked_set:
                    params.append((code, name, classify_axis(name)))
            if not params:
                continue

            # 时间窗：近 24h（与设计 §8 一致）
            end_time = datetime.now()
            start_time = end_time - timedelta(hours=24)
            start_str = start_time.strftime("%Y-%m-%d %H:%M")
            end_str = end_time.strftime("%Y-%m-%d %H:%M")
            use_corrected = '热电' in ent_name

            sub_tasks.append({
                'subid': subid,
                'subtype_code': subtype_code,
                'codes': ','.join(code_list),
                'params': params,
                'start': start_str,
                'end': end_str,
                'index': HISTORY_INDEX,
                'use_corrected': use_corrected,
                'subname': subname,
                'ent_name': ent_name,
            })
        return sub_tasks

    def _cached_hist_payload(self, task):
        """若历史缓存命中且未过期，返回与 worker 一致的 history_result payload；否则 None。"""
        key = make_history_cache_key(
            task['subid'], task['subtype_code'], task['codes'],
            task['start'], task['end'], task['index'], task['use_corrected'])
        entry = self._history_cache.get(key)
        if entry is None:
            return None
        ts, rows = entry
        if time.time() - ts >= HISTORY_TTL:
            return None
        if not isinstance(rows, list):
            return None
        series = []
        for (code, name, axis) in task['params']:
            val_key = f"val_{code}"
            times = [r.get('DateTime', '') for r in rows]
            values = []
            for r in rows:
                v = r.get(val_key)
                if v not in (None, ''):
                    try:
                        values.append(float(v))
                    except (ValueError, TypeError):
                        values.append(None)
                else:
                    values.append(None)
            series.append({"param_name": name, "code": code,
                           "axis": axis, "times": times, "values": values})
        return {
            "subid": task['subid'], "subname": task['subname'],
            "ent_name": task['ent_name'], "subtype_code": task['subtype_code'],
            "window": f"{task['start']} ~ {task['end']}", "series": series,
        }

    def _draw_pred_chart_multi(self, checked_params, mode):
        """多指标对比主绘制入口（T02 核心）。

        流程：
          1. 生成 sub_tasks（_build_hist_tasks）
          2. 预检 _history_cache，命中者即时成 series
          3. 未命中者交给后台 HistoryFetchWorker 取数（取消上一个未完成 worker）
          4. history_result 累加 / fetch_finished 时组装 left+right series、归一化、
             追加预测点 -> pred_chart.plot_series -> canvas.draw_idle()
        全程后台取数，主线程零阻塞（消除切指标卡顿）。
        """
        grouped = getattr(self, 'current_grouped_data', {}) or {}
        if not checked_params or not grouped:
            try:
                self.pred_chart.clear()
            except Exception:
                pass
            return

        # 取消上一个未完成 worker，避免污染 _hist_results
        if self._hist_worker is not None and self._hist_worker.isRunning():
            try:
                self._hist_worker.quit()
                self._hist_worker.wait()
            except Exception:
                pass
            self._hist_worker = None

        sub_tasks = self._build_hist_tasks(checked_params, mode)
        if not sub_tasks:
            try:
                self.pred_chart.clear()
            except Exception:
                pass
            return

        # 预检缓存，命中即时成图，未命中送 worker
        self._hist_results = {}
        uncached = []
        for task in sub_tasks:
            payload = self._cached_hist_payload(task)
            if payload is not None:
                self._hist_results[task['subid']] = payload
            else:
                uncached.append(task)

        if not uncached:
            # 全部命中缓存：直接组装绘制
            self._assemble_and_plot_pred_chart(checked_params, mode)
            return

        # 启动后台取数
        self._pred_chart_loading = True
        worker = HistoryFetchWorker(self.multi_client, uncached,
                                    self._history_cache, HISTORY_TTL)
        wref = worker
        worker.history_result.connect(self._on_hist_result)
        worker.fetch_finished.connect(
            lambda: self._on_hist_fetch_finished(checked_params, mode, wref))
        worker.finished.connect(worker.deleteLater)
        self._hist_worker = worker
        worker.start()

    def _on_hist_result(self, payload):
        """后台逐 sub 回传：累加历史 series。"""
        try:
            subid = payload.get('subid')
            if subid is not None:
                self._hist_results[subid] = payload
        except BaseException as e:
            logger.error(f"历史数据累加异常: {e}", exc_info=True)

    def _on_hist_fetch_finished(self, checked_params, mode, worker):
        """后台取数完成：组装并绘制。"""
        try:
            if self._hist_worker is not worker:
                # 已有新的取数任务，放弃本次过期结果
                return
            self._hist_worker = None
            self._pred_chart_loading = False
            self._assemble_and_plot_pred_chart(checked_params, mode)
        except BaseException as e:
            logger.error(f"预测趋势图组装异常: {e}", exc_info=True)
            try:
                from main import _write_crash_log
                _write_crash_log('PRED_CHART_ERROR', traceback.format_exc())
            except Exception:
                pass

    def _assemble_and_plot_pred_chart(self, checked_params, mode):
        """从 _hist_results 组装 left/right series、追加预测点、归一化、截断并绘制。"""
        results = getattr(self, '_hist_results', {}) or {}
        if not results:
            try:
                self.pred_chart.clear()
            except Exception:
                pass
            return

        # 预测点索引：(ent_name, subname, param) -> 预测值
        predictions = getattr(self, '_pred_chart_all_predictions', []) or []
        pred_by_sub_param = {}
        for p in predictions:
            key = (p.get('ent_name', ''), p.get('subname', ''), p.get('param', ''))
            val = p.get('predicted')
            if val is None:
                val = p.get('cur_pred')
            pred_by_sub_param[key] = val

        # 多企业消歧
        grouped = getattr(self, 'current_grouped_data', {}) or {}
        ent_names = set(sd.get('ent_name', '') for sd in grouped.values())
        multi_ent = len(ent_names) > 1

        # 组装原始曲线
        raw_curves = []  # {name, axis, data, times}
        for subid, payload in results.items():
            subname = payload.get('subname', '')
            ent_name = payload.get('ent_name', '')
            for s in payload.get('series', []):
                param = s.get('param_name', '')
                pred_val = pred_by_sub_param.get((ent_name, subname, param))
                times_cur = list(s.get('times', [])) + ["预测"]
                data_cur = list(s.get('values', [])) + [pred_val]
                label = f"{param}@{ent_name}-{subname}" if multi_ent else f"{param}@{subname}"
                raw_curves.append({
                    "name": label,
                    "axis": s.get('axis', 'left'),
                    "data": data_cur,
                    "times": times_cur,
                })

        # 触发缺失参数的按需预测（保留单次预测点叠加逻辑）
        requested = set()
        for subid, payload in results.items():
            subname = payload.get('subname', '')
            ent_name = payload.get('ent_name', '')
            for s in payload.get('series', []):
                param = s.get('param_name', '')
                if (ent_name, subname, param) not in pred_by_sub_param and param not in requested:
                    requested.add(param)
                    self._request_on_demand_prediction(param)

        if not raw_curves:
            try:
                self.pred_chart.clear()
            except Exception:
                pass
            return

        # SERIES_CAP 截断
        hidden_count = 0
        if len(raw_curves) > SERIES_CAP:
            hidden_count = len(raw_curves) - SERIES_CAP
            raw_curves = raw_curves[:SERIES_CAP]

        # 对齐到公共 X 轴（最长曲线）
        max_len = max(len(c['data']) for c in raw_curves)
        common_times = []
        for c in raw_curves:
            if len(c['data']) == max_len:
                common_times = list(c['times'])
                break
        if not common_times:
            common_times = ["" for _ in range(max_len)]
        for c in raw_curves:
            diff = max_len - len(c['data'])
            if diff > 0:
                c['data'] = c['data'] + [None] * diff
                c['times'] = c['times'] + [""] * diff

        normalize = bool(self._pred_chart_normalize)
        if normalize:
            left_series = [{"name": c['name'], "data": c['data']} for c in raw_curves]
            right_series = None
            right_ylabel = ""
        else:
            left_series = [{"name": c['name'], "data": c['data']}
                           for c in raw_curves if c['axis'] == 'left']
            right_series = [{"name": c['name'], "data": c['data']}
                            for c in raw_curves if c['axis'] == 'right']
            right_series = right_series if right_series else None
            right_ylabel = "pH / 温度 / 水温"

        title = f"{getattr(self, '_pred_chart_title', '预测趋势图')} — {mode}"
        if hidden_count > 0:
            title += f"（已隐藏 {hidden_count} 条）"

        try:
            logger.info(f"[PRED-CHART] plot_series begin: n_curves={len(raw_curves)}, mode={mode}, normalize={normalize}, "
                        f"canvas_size={self.pred_chart.canvas.width()}x{self.pred_chart.canvas.height()}, "
                        f"chart_size={self.pred_chart.width()}x{self.pred_chart.height()}")
            # v5.33 修复：把 picker 当前已选项透传给 chart_widget 的 plot_series，
            # 让 line / checkbox 与 ParamPickerPanel._selected 同步，避免出现
            # "ParamPickerPanel 已选 19 项，但 matplotlib 图表区域空白" 这个老 bug。
            # 之前 picker 与 chart 是两套独立 UI，plot 时 line 永远 visible=False、
            # checkbox 永远 unchecked，必须用户手动点复选框才有曲线。
            try:
                _selected_now = set(self._get_checked_compare_params())
            except Exception:
                _selected_now = set()
            _plotted_names = {c['name'] for c in raw_curves}
            _selected_for_chart = _selected_now & _plotted_names
            self.pred_chart.plot_series(
                times=common_times,
                series_list=left_series,
                title=title,
                right_series_list=right_series,
                right_ylabel=right_ylabel,
                normalize=normalize,
                selected_names=_selected_for_chart,
            )
            logger.info(f"[PRED-CHART] plot_series done; now draw_idle")
            # v5.33: 让命中的 line 立刻落在合理 Y 轴范围内（用户无需手动触发）
            try:
                self.pred_chart._auto_scale()
            except Exception:
                pass
            self.pred_chart.canvas.draw_idle()
            logger.info(f"[PRED-CHART] draw_idle scheduled (Win7 关崩溃点)")
        except Exception as e:
            logger.exception(f"[PRED-CHART] 绘制多指标预测趋势图失败: {e}")
            try:
                from main import _write_crash_log
                import traceback as _tb
                _write_crash_log('PRED_CHART', _tb.format_exc())
            except Exception:
                pass
            # 不再 raise，避免 Qt 事件循环在 paintEvent 中崩
            import traceback
            traceback.print_exc()

    def _load_thresholds(self):
        """加载预警阈值（支持上下限）"""
        self.threshold_table.setRowCount(len(self.thresholds))
        for row, (param_name, threshold) in enumerate(self.thresholds.items()):
            self.threshold_table.setItem(row, 0, QTableWidgetItem(param_name))
            
            # 解析阈值格式：支持单个值(上限)或元组(下限,上限)
            if isinstance(threshold, tuple):
                lower, upper = threshold
            else:
                lower, upper = None, threshold
            
            self.threshold_table.setItem(row, 1, QTableWidgetItem(str(lower) if lower is not None else "无"))
            self.threshold_table.setItem(row, 2, QTableWidgetItem(str(upper) if upper is not None else "无"))

            edit_btn = QPushButton("修改")
            edit_btn.clicked.connect(lambda _, r=row: self._edit_threshold(r))
            self.threshold_table.setCellWidget(row, 3, edit_btn)

    def _edit_threshold(self, row):
        """编辑预警阈值（支持上下限，修改后立即生效）"""
        param_name = self.threshold_table.item(row, 0).text()
        
        # 获取当前阈值
        threshold = self.thresholds.get(param_name)
        if isinstance(threshold, tuple):
            current_lower, current_upper = threshold
        else:
            current_lower, current_upper = None, threshold

        dialog = QDialog(self)
        dialog.setWindowTitle(f"修改预警阈值 - {param_name}")
        dialog.setFixedSize(350, 220)
        dialog.setStyleSheet(f"""
            QDialog {{
                background: {COLORS['bg_dark']};
                color: {COLORS['text_primary']};
            }}
            QLabel {{
                color: {COLORS['text_primary']};
                padding: 5px;
            }}
            QLineEdit {{
                background: {COLORS['bg_input']};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
                border-radius: 4px;
                padding: 8px;
            }}
        """)
        layout = QFormLayout()
        
        # 下限输入
        lower_edit = QLineEdit()
        lower_edit.setPlaceholderText("无下限请留空")
        if current_lower is not None:
            lower_edit.setText(str(current_lower))
        layout.addRow("下限值:", lower_edit)
        
        # 上限输入
        upper_edit = QLineEdit()
        upper_edit.setPlaceholderText("无上限请留空")
        if current_upper is not None:
            upper_edit.setText(str(current_upper))
        layout.addRow("上限值:", upper_edit)
        
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        dialog.setLayout(layout)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            # 解析新值
            new_lower = None
            new_upper = None
            try:
                lower_text = lower_edit.text().strip()
                if lower_text:
                    new_lower = float(lower_text)
            except ValueError:
                pass
            
            try:
                upper_text = upper_edit.text().strip()
                if upper_text:
                    new_upper = float(upper_text)
            except ValueError:
                pass
            
            # 验证：至少要有一个值
            if new_lower is None and new_upper is None:
                QMessageBox.warning(self, "错误", "下限和上限不能同时为空")
                return
            
            # 保存格式：如果只有上限，存单个值；否则存元组
            if new_lower is None:
                self.thresholds[param_name] = new_upper
            elif new_upper is None:
                self.thresholds[param_name] = new_lower
            else:
                self.thresholds[param_name] = (new_lower, new_upper)
            
            # 更新表格显示
            self.threshold_table.setItem(row, 1, QTableWidgetItem(str(new_lower) if new_lower is not None else "无"))
            self.threshold_table.setItem(row, 2, QTableWidgetItem(str(new_upper) if new_upper is not None else "无"))
            # 保存并立即生效
            if save_warn_thresholds(self.thresholds):
                print(f"[INFO] 预警阈值已更新: {param_name} = {edit.value()}")
                self._apply_thresholds_now()
            else:
                QMessageBox.warning(self, "错误", "预警阈值保存失败，请重试")

    def _apply_thresholds_now(self):
        """使用当前 self.thresholds 立即重新检查预警并刷新界面状态"""
        if not (hasattr(self, 'current_grouped_data') and self.current_grouped_data):
            print("[INFO] 暂无实时数据缓存，新阈值将在下次刷新时生效")
            return
        try:
            # 重新运行预警检查
            self.warning_system.check_and_alert(self.current_grouped_data, self.thresholds)
            # 刷新排放口列表颜色/状态
            self._update_sub_list(self.current_grouped_data)
            # 如果当前有选中排口，也刷新右侧实时数据面板
            if hasattr(self, 'selected_unique_key'):
                self._show_sub_realtime(self.selected_unique_key)
            # 更新今日预警统计
            if hasattr(self, '_today_warning_label'):
                today_count = self.warning_system.get_warning_count_today()
                self._today_warning_label.setText(f"📊 今日预警次数: {today_count}")
            print("[INFO] 新阈值已立即生效，界面已刷新")
        except Exception as e:
            print(f"[WARN] 立即应用阈值时出错: {e}")

    def _save_thresholds(self):
        """保存预警阈值 —— 从表格读回最新值（支持上下限），保存并立即生效"""
        # 1. 从表格读取所有行的最新值（用户可能直接在表格里编辑了单元格）
        for row in range(self.threshold_table.rowCount()):
            name_item = self.threshold_table.item(row, 0)
            lower_item = self.threshold_table.item(row, 1)
            upper_item = self.threshold_table.item(row, 2)
            
            if name_item:
                param_name = name_item.text().strip()
                
                # 解析下限
                new_lower = None
                if lower_item:
                    lower_text = lower_item.text().strip()
                    if lower_text and lower_text != "无":
                        try:
                            new_lower = float(lower_text)
                        except ValueError:
                            pass
                
                # 解析上限
                new_upper = None
                if upper_item:
                    upper_text = upper_item.text().strip()
                    if upper_text and upper_text != "无":
                        try:
                            new_upper = float(upper_text)
                        except ValueError:
                            pass
                
                # 保存格式：如果只有下限，存单个值（只有下限的少数参数如烟气含氧量）
                # 如果只有上限，存单个值
                # 如果上下限都有，存元组
                if new_lower is not None and new_upper is not None:
                    self.thresholds[param_name] = (new_lower, new_upper)
                elif new_lower is not None:
                    self.thresholds[param_name] = new_lower
                elif new_upper is not None:
                    self.thresholds[param_name] = new_upper

        # 2. 持久化到文件
        if save_warn_thresholds(self.thresholds):
            # 3. 立即用新阈值重新检查并刷新界面
            self._apply_thresholds_now()
            QMessageBox.information(self, "成功", "预警阈值已保存并立即生效！")
        else:
            QMessageBox.warning(self, "错误", "保存失败，请重试")

    def _setup_menu(self):
        """设置菜单栏"""
        menubar = self.menuBar()
        menubar.setStyleSheet(f"""
            QMenuBar {{
                background: {COLORS['bg_dark']};
                color: {COLORS['text_primary']};
                border-bottom: 2px solid {COLORS['primary']};
                padding: 5px;
            }}
            QMenuBar::item {{
                background: transparent;
                padding: 8px 15px;
                border-radius: 4px;
            }}
            QMenuBar::item:selected {{
                background: {COLORS['primary']};
                color: white;
            }}
            QMenu {{
                background: {COLORS['bg_card']};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
            }}
            QMenu::item {{
                padding: 8px 30px;
                border-radius: 4px;
            }}
            QMenu::item:selected {{
                background: {COLORS['primary']};
                color: white;
            }}
        """)

        # 文件菜单
        file_menu = menubar.addMenu("📁 文件")

        # 重新登录
        relogin_action = file_menu.addAction("🔄 重新登录")
        relogin_action.triggered.connect(self._relogin)

        file_menu.addSeparator()

        # 退出
        exit_action = file_menu.addAction("🚪 退出")
        exit_action.triggered.connect(self.close)

        # 设置菜单
        settings_menu = menubar.addMenu("⚙️ 设置")

        # 修改密码
        change_password_action = settings_menu.addAction("🔑 修改密码")
        change_password_action.triggered.connect(self._change_password)

        # 帮助菜单
        help_menu = menubar.addMenu("❓ 帮助")

        # 关于
        about_action = help_menu.addAction("ℹ️ 关于")
        about_action.triggered.connect(self._show_about)

        # 重看教学演示（强制触发引导，忽略首登标记）
        tutorial_action = help_menu.addAction("❓ 重看教学演示")
        tutorial_action.triggered.connect(lambda: self.start_onboarding(force=True))

        # 查看更新变化（手动入口）
        changelog_action = help_menu.addAction("📝 更新变化介绍")
        changelog_action.triggered.connect(self._show_changelog)

    def _relogin(self):
        """重新登录"""
        reply = QMessageBox.question(
            self,
            "重新登录",
            "确定要重新登录吗？\n当前窗口将关闭并重新显示登录界面。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )

        if reply == QMessageBox.StandardButton.Yes:
            # 关闭当前窗口，程序会自动显示登录界面
            self.close()
            # 重新启动登录对话框
            from main import _login_dialog, _main_window
            global _login_dialog, _main_window
            _main_window = None  # 清除引用
            _login_dialog.show()

    def _change_password(self):
        """修改密码"""
        from account_manager import load_accounts, save_accounts

        accounts = load_accounts()

        if not accounts:
            QMessageBox.information(self, "提示", "当前没有可修改的账户")
            return

        # 创建账户选择对话框
        dialog = QDialog(self)
        dialog.setWindowTitle("修改密码")
        dialog.setFixedSize(450, 300)
        dialog.setStyleSheet(f"""
            QDialog {{
                background: {COLORS['bg_dark']};
                color: {COLORS['text_primary']};
            }}
            QGroupBox {{
                border: 2px solid {COLORS['border']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 8px;
                color: {COLORS['accent']};
            }}
            QLabel {{
                color: {COLORS['text_primary']};
                padding: 5px;
            }}
            QLineEdit, QComboBox {{
                background: {COLORS['bg_input']};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
                border-radius: 4px;
                padding: 8px;
            }}
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['primary']}, stop:1 {COLORS['secondary']});
                color: white;
                border: none;
                border-radius: 6px;
                padding: 10px 20px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['secondary']}, stop:1 {COLORS['primary']});
            }}
        """)

        layout = QVBoxLayout()
        form_layout = QFormLayout()

        # 账户选择
        account_combo = QComboBox()
        for acc in accounts:
            account_combo.addItem(acc['name'])
        form_layout.addRow("选择账户:", account_combo)

        # 新密码输入
        new_password = QLineEdit()
        new_password.setEchoMode(QLineEdit.EchoMode.Password)
        form_layout.addRow("新密码:", new_password)

        # 确认密码
        confirm_password = QLineEdit()
        confirm_password.setEchoMode(QLineEdit.EchoMode.Password)
        form_layout.addRow("确认密码:", confirm_password)

        layout.addLayout(form_layout)

        # 按钮
        button_layout = QHBoxLayout()
        button_layout.addStretch()

        ok_btn = QPushButton("✓ 确认修改")
        ok_btn.setMinimumWidth(100)
        ok_btn.clicked.connect(dialog.accept)
        button_layout.addWidget(ok_btn)

        cancel_btn = QPushButton("✗ 取消")
        cancel_btn.setMinimumWidth(100)
        cancel_btn.clicked.connect(dialog.reject)
        button_layout.addWidget(cancel_btn)

        layout.addLayout(button_layout)
        dialog.setLayout(layout)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            account_idx = account_combo.currentIndex()
            new_pwd = new_password.text()
            confirm_pwd = confirm_password.text()

            if not new_pwd:
                QMessageBox.warning(self, "错误", "新密码不能为空")
                return

            if new_pwd != confirm_pwd:
                QMessageBox.warning(self, "错误", "两次输入的密码不一致")
                return

            if len(new_pwd) < 6:
                QMessageBox.warning(self, "错误", "密码长度不能少于6位")
                return

            # 更新密码
            accounts[account_idx]['password'] = new_pwd
            # v5.97: 密码已变更 → 清除该账户的登录失败计数/密码错误黑名单，
            # 允许新密码立即重新登录（旧缓存在下次登录时会因哈希不符自动失效，
            # 这里显式清理让状态立即可见）。
            try:
                from multi_account_api import clear_login_failures, clear_bad_password
                clear_login_failures(accounts[account_idx].get('name', ''))
                clear_bad_password(accounts[account_idx].get('name', ''))
            except Exception:
                pass
            if save_accounts(accounts):
                QMessageBox.information(self, "成功", "密码修改成功！")
            else:
                QMessageBox.warning(self, "错误", "密码修改失败")

    # ── 首次启动教学引导 ────────────────────────────────────────────────────
    def start_onboarding(self, force=False):
        """启动首次启动教学引导。

        force=True 时忽略首登标记，强制展示（用于「重看教学演示」菜单）。
        引导结束后通过 finished 信号调用 _on_onboarding_finished 写入标记。
        """
        # 防重复：已有引导实例则不重复创建
        if getattr(self, "_tour", None) is not None:
            return
        if not force:
            try:
                from user_data_manager import is_first_run, load_app_info
                # 首次运行 或 引导版本已过期（升级后仍需再看一次）→ 触发；
                # 否则（已看过当前版本引导）→ 不重复展示。
                if not is_first_run() and load_app_info().get("onboarding_version") == ONBOARDING_VERSION:
                    return
            except Exception:
                pass
        try:
            from onboarding import TourGuide, build_default_steps
            steps = build_default_steps(self)
            self._tour = TourGuide(self, steps)
            self._tour.finished.connect(self._on_onboarding_finished)
            self._tour.start()
        except Exception as e:
            logger.error(f"[ONBOARDING] 启动引导失败: {e}")
            self._tour = None

    def _on_onboarding_finished(self):
        """引导结束（完成或跳过）：写入首登标记并清理。"""
        try:
            from user_data_manager import mark_first_run_completed
            mark_first_run_completed(ONBOARDING_VERSION)
        except Exception as e:
            logger.error(f"[ONBOARDING] 写入首登标记失败: {e}")
        tour = getattr(self, "_tour", None)
        if tour is not None:
            try:
                self.removeEventFilter(tour)
            except Exception:
                pass
            try:
                tour.deleteLater()
            except Exception:
                pass
            self._tour = None

    def _show_about(self):
        """显示关于信息"""
        QMessageBox.information(
            self,
            "关于 GZ安环监测系统",
            f"版本：v{APP_RELEASE_VERSION}\n\n"
            f"GZ安环监测系统 - 跨电脑部署版本\n\n"
            f"功能特点：\n"
            f"• 五个企业账户一键登录\n"
            f"• 实时数据监测\n"
            f"• 历史数据查询\n"
            f"• 数据预测分析\n"
            f"• 预警阈值设置\n"
            f"• 完全便携，跨电脑使用\n\n"
            f"开发日期：2026-03-21"
        )

    # ── 更新变化介绍（v5.54） ──────────────────────────────────────────────
    def _find_changelog_path(self):
        """定位 CHANGELOG.md：onefile 打包时会在 sys._MEIPASS；源码运行时在项目根目录。"""
        import os as _os
        candidates = []
        # 1) 源码 / 工作目录（脚本所在项目根的上级）
        try:
            base = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
            candidates.append(_os.path.join(base, "CHANGELOG.md"))
        except Exception:
            pass
        # 2) onefile 临时解压目录
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(_os.path.join(meipass, "CHANGELOG.md"))
        # 3) 当前工作目录
        candidates.append(_os.path.join(_os.getcwd(), "CHANGELOG.md"))
        for p in candidates:
            if p and _os.path.exists(p):
                return p
        return None

    def _parse_latest_changelog(self):
        """解析 CHANGELOG.md 中最新一个版本段落（首个 '## v...' 到下一个 '## ' 之间）。

        返回 (title, body_md)；找不到时返回 (None, None)。
        """
        path = self._find_changelog_path()
        if not path:
            return None, None
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        except Exception:
            return None, None
        start = None
        for i, ln in enumerate(lines):
            if ln.startswith("## ") and "v" in ln[:8]:
                start = i
                break
        if start is None:
            return None, None
        end = len(lines)
        for j in range(start + 1, len(lines)):
            if lines[j].startswith("## "):
                end = j
                break
        block = lines[start:end]
        title = block[0].lstrip("# ").strip()
        body = "\n".join(block[1:]).strip()
        return title, body

    def _show_changelog(self, auto=False):
        """显示「更新变化介绍」对话框。

        auto=True 表示启动自动弹窗（用于版本变化检测），此时关闭后更新已读版本；
        auto=False 表示手动从菜单触发，不修改已读标记。
        """
        title, body = self._parse_latest_changelog()
        if not body:
            QMessageBox.information(self, "更新变化介绍",
                                    "未找到更新日志（CHANGELOG.md）。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"📝 更新变化介绍 — {title}")
        dlg.setMinimumSize(720, 480)
        dlg.setStyleSheet(f"""
            QDialog {{ background: {COLORS['bg_dark']}; color: {COLORS['text_primary']}; }}
            QLabel#Title {{ font-size: 15px; font-weight: 700; color: {COLORS['accent']}; }}
        """)
        layout = QVBoxLayout(dlg)
        t_label = QLabel(title)
        t_label.setObjectName("Title")
        layout.addWidget(t_label)
        browser = QTextBrowser(dlg)
        browser.setOpenExternalLinks(False)
        browser.setStyleSheet(f"""
            QTextBrowser {{ background: {COLORS['bg_card']}; color: {COLORS['text_primary']};
                           border: 1px solid {COLORS['border']}; border-radius: 6px;
                           padding: 8px; font-size: 13px; }}
        """)
        try:
            browser.setMarkdown(body)  # Qt >= 5.14 支持
        except Exception:
            browser.setPlainText(body)
        layout.addWidget(browser)
        btn_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        btn_box.rejected.connect(dlg.reject)
        layout.addWidget(btn_box)
        dlg.exec_()
        if auto:
            try:
                from user_data_manager import load_app_info, save_app_info
                info = load_app_info()
                info["last_changelog_version"] = APP_RELEASE_VERSION
                save_app_info(info)
            except Exception:
                pass

    def _maybe_show_changelog_on_startup(self):
        """启动检测：版本变化则自动弹出更新介绍。"""
        try:
            from user_data_manager import load_app_info
            info = load_app_info()
            last = info.get("last_changelog_version")
            if last != APP_RELEASE_VERSION:
                self._show_changelog(auto=True)
        except Exception:
            pass

    # ── v5.57：在线版本检测（升级提示）─────────────────────────────────────
    def _start_version_check(self):
        """启动后台线程检测 GitHub 最新版本，发现新版本则弹非模态提示。"""
        try:
            api_url = "https://api.github.com/repos/junkechen/gz-monitor/tags"
            self._version_worker = VersionCheckWorker(APP_RELEASE_VERSION, api_url)
            self._version_worker.update_available.connect(self._on_update_available)
            self._version_worker.finished.connect(self._version_worker.deleteLater)
            self._version_worker.start()
        except Exception:
            pass

    def _on_update_available(self, latest, current):
        """收到新版本信号：记录已通知版本，非模态提示用户前往下载。"""
        try:
            from user_data_manager import load_app_info, save_app_info
            info = load_app_info()
            if info.get("last_update_notice_version") == latest:
                return  # 同一版本已提示过，避免重复打扰
            info["last_update_notice_version"] = latest
            save_app_info(info)
        except Exception:
            pass
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setWindowTitle("发现新版本")
        msg.setText(
            f"检测到新版本 {latest}（当前 {current}）。\n\n"
            f"请前往 GitHub 仓库下载更新：\n"
            f"github.com/junkechen/gz-monitor")
        msg.setStandardButtons(QMessageBox.StandardButton.Ok)
        msg.setModal(False)  # 非模态：不打断当前操作
        msg.show()

    def _stop_pred_workers(self):
        """安全停止所有在途预测/取数线程，防止窗口关闭时 QThread 仍在运行被析构而 qFatal。"""
        # 按需预测 worker（dict 按参数名）
        workers = getattr(self, '_pred_ondemand_workers', None)
        if workers:
            for w in list(workers.values()):
                try:
                    if w.isRunning():
                        w.quit()
                except RuntimeError:
                    pass
            for w in list(workers.values()):
                try:
                    if w.isRunning():
                        w.wait(3000)
                except RuntimeError:
                    pass
            try:
                self._pred_ondemand_workers.clear()
            except Exception:
                pass
        # 主预测 worker
        pw = getattr(self, '_pred_worker', None)
        if pw is not None:
            try:
                if pw.isRunning():
                    pw.quit()
                    pw.wait(3000)
            except RuntimeError:
                pass
            self._pred_worker = None
        # 历史取数 worker
        hw = getattr(self, '_hist_worker', None)
        if hw is not None:
            try:
                if hw.isRunning():
                    hw.quit()
                    hw.wait(3000)
            except RuntimeError:
                pass
            self._hist_worker = None
        # v5.38: 后台刷新取数 worker（新增，不改变上述 v5.36 生命周期逻辑）
        rw = getattr(self, '_refresh_worker', None)
        if rw is not None:
            try:
                if rw.isRunning():
                    rw.quit()
                    rw.wait(3000)
            except RuntimeError:
                pass
            self._refresh_worker = None
        self._refresh_worker_running = False

    def _init_tray(self):
        """v5.91：系统托盘——关闭窗口最小化到托盘，右键菜单开关自启/推送。"""
        try:
            pix = QPixmap(32, 32)
            pix.fill(Qt.transparent)
            painter = QPainter(pix)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor('#2D9E60'))
            painter.drawEllipse(2, 2, 28, 28)
            painter.setBrush(QColor('#E6EDF3'))
            painter.drawEllipse(12, 12, 8, 8)
            painter.end()

            self._tray = QSystemTrayIcon(QIcon(pix), self)
            self._tray.setToolTip('GZ安环监测 · 后台运行中')
            menu = QMenu()
            show_action = menu.addAction('显示 / 隐藏主界面')
            show_action.triggered.connect(self._toggle_window)
            menu.addSeparator()

            import autostart
            self._tray_autostart = menu.addAction('开机自启后台监测')
            self._tray_autostart.setCheckable(True)
            self._tray_autostart.setChecked(autostart.is_enabled())
            self._tray_autostart.triggered.connect(self._toggle_autostart)

            from push_service import load_config
            cfg = load_config()
            self._tray_push = menu.addAction('预警推送到微信')
            self._tray_push.setCheckable(True)
            self._tray_push.setChecked(bool(cfg.get('enabled')))
            self._tray_push.triggered.connect(self._toggle_push)
            menu.addSeparator()

            quit_action = menu.addAction('退出程序')
            quit_action.triggered.connect(self._quit_app)
            self._tray.setContextMenu(menu)
            self._tray.activated.connect(self._on_tray_activated)
            self._tray.show()
        except Exception as e:
            logger.warning('系统托盘初始化失败: %s', e)
            self._tray = None

    def _toggle_window(self):
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick:
            self._toggle_window()

    def _toggle_autostart(self, checked):
        import autostart
        ok = autostart.enable() if checked else autostart.disable()
        if not ok and self._tray_autostart:
            self._tray_autostart.setChecked(not checked)

    def _toggle_push(self, checked):
        try:
            from push_service import load_config, save_config
            cfg = load_config()
            cfg['enabled'] = bool(checked)
            save_config(cfg)
        except Exception as e:
            logger.warning('切换微信推送失败: %s', e)

    def _quit_app(self):
        self._force_exit = True
        self.close()

    def closeEvent(self, event):
        """关闭事件：有托盘时最小化到后台，托盘菜单可真正退出。

        v5.96 修复后台静默退出：退出仅允许托盘菜单「退出程序」(_force_exit)。
        旧版在 _tray 不可见/缺失时直接接受关闭，叠加 QApplication 默认
        quitOnLastWindowClosed → 后台监测静默消失（用户感知为「闪退」，
        crash.log 只有 CLEAN_EXIT 无任何错误）。每条路径写 EXIT_REASON 取证。
        """
        from main import _write_crash_log
        self._stop_pred_workers()
        self.warning_system.stop_alert()

        if self._force_exit:
            _write_crash_log('EXIT_REASON', 'user quit via tray menu\n')
            if self._tray is not None:
                self._tray.hide()
            event.accept()
            return

        if self._tray is None:
            try:
                self._init_tray()   # 托盘缺失时尝试重建一次
            except Exception:
                self._tray = None

        if self._tray is not None:
            if not self._tray.isVisible():
                self._tray.show()
            self.hide()
            try:
                self._tray.showMessage(
                    'GZ安环监测', '已最小化到托盘，仍在后台监测预警',
                    QSystemTrayIcon.Information, 3000)
            except Exception:
                pass
            event.ignore()
            return

        _write_crash_log('EXIT_REASON', 'window closed but tray unavailable\n')
        event.accept()

    def _show_warning_history(self):
        """显示预警历史对话框"""
        dialog = QDialog(self)
        dialog.setWindowTitle("预警历史记录")
        dialog.setFixedSize(900, 600)
        dialog.setStyleSheet(f"""
            QDialog {{
                background: {COLORS['bg_dark']};
                color: {COLORS['text_primary']};
            }}
            QGroupBox {{
                border: 2px solid {COLORS['border']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 15px;
                font-weight: bold;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 8px;
                color: {COLORS['secondary']};
            }}
            QTableWidget {{
                background: {COLORS['bg_input']};
                border: 2px solid {COLORS['border']};
                border-radius: 6px;
            }}
            QPushButton {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['primary']}, stop:1 {COLORS['secondary']});
                color: white;
                border: none;
                border-radius: 6px;
                padding: 8px 16px;
                font-weight: bold;
            }}
            QPushButton:hover {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 {COLORS['secondary']}, stop:1 {COLORS['primary']});
            }}
        """)

        layout = QVBoxLayout()

        # 工具栏
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("📋 预警历史记录（最近100条）"))
        toolbar.addStretch()

        clear_btn = QPushButton("🗑️ 清空历史")
        clear_btn.clicked.connect(lambda: self._clear_warning_history(dialog))
        toolbar.addWidget(clear_btn)

        export_btn = QPushButton("📥 导出")
        export_btn.clicked.connect(lambda: self._export_warning_history())
        toolbar.addWidget(export_btn)

        layout.addLayout(toolbar)

        # 预警历史表格
        table = QTableWidget()
        table.setColumnCount(6)
        table.setHorizontalHeaderLabels([
            "时间", "企业", "排放口", "参数", "数值", "预警等级"
        ])
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)

        history = self.warning_system.get_warning_history(100)
        table.setRowCount(len(history))

        for row, w in enumerate(history):
            table.setItem(row, 0, QTableWidgetItem(w.get('datetime', '')))
            table.setItem(row, 1, QTableWidgetItem(w.get('ent_name', '')))
            table.setItem(row, 2, QTableWidgetItem(w.get('subname', '')))
            table.setItem(row, 3, QTableWidgetItem(w.get('param', '')))

            value_item = QTableWidgetItem(str(w.get('value', '')))
            table.setItem(row, 4, value_item)

            level_item = QTableWidgetItem(w.get('level', ''))
            # 根据预警等级设置颜色
            if w.get('level') == "红色预警":
                level_item.setForeground(QColor("#dc2626"))
            elif w.get('level') == "橙色预警":
                level_item.setForeground(QColor("#ea580c"))
            elif w.get('level') == "黄色预警":
                level_item.setForeground(QColor("#ca8a04"))
            table.setItem(row, 5, level_item)

        layout.addWidget(table)

        # 关闭按钮
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(dialog.accept)
        close_btn.setMinimumWidth(100)
        close_btn.setMaximumHeight(40)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        btn_layout.addWidget(close_btn)
        layout.addLayout(btn_layout)

        dialog.setLayout(layout)
        dialog.exec()

    def _clear_warning_history(self, dialog):
        """清空预警历史"""
        reply = QMessageBox.question(
            dialog, "确认", "确定要清空所有预警历史记录吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.warning_system.clear_history()
            dialog.accept()
            QMessageBox.information(self, "成功", "预警历史已清空")

    def _export_warning_history(self):
        """导出预警历史"""
        history = self.warning_system.get_warning_history()
        if not history:
            QMessageBox.information(self, "提示", "暂无预警历史可导出")
            return

        file_path, _ = QFileDialog.getSaveFileName(
            self, "导出预警历史", "预警历史.xlsx", "Excel Files (*.xlsx)"
        )
        if not file_path:
            return

        try:
            # v5.95：纯 openpyxl 写出（去掉 pandas 依赖）
            headers = _union_headers(history)
            _save_table_to_xlsx(file_path, headers, history)
            QMessageBox.information(self, "成功", f"已导出 {len(history)} 条预警记录到:\n{file_path}")
        except Exception as e:
            QMessageBox.warning(self, "导出失败", f"导出预警历史时发生错误:\n{str(e)}")



