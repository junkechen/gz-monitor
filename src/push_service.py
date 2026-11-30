# -*- coding: utf-8 -*-
"""v5.91 Pushplus 预警推送服务。

凭证放 exe 同目录 data/push_config.json（本地文件，不进代码仓库），
字段：enabled / token / topic，与手机 APK 预置的凭证一致。
推送在后台线程执行，失败只记日志，绝不阻断预警主流程。
"""
import json
import logging
import os
import sys
import threading
import urllib.request
from typing import Dict

logger = logging.getLogger(__name__)


def _candidate_paths():
    """优先 exe 同目录外部配置（可改），其次打包进 exe 的内置默认。"""
    if getattr(sys, 'frozen', False):
        yield os.path.join(os.path.dirname(sys.executable), 'data', 'push_config.json')
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            yield os.path.join(meipass, 'data', 'push_config.json')
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        yield os.path.join(base, 'data', 'push_config.json')


def config_path() -> str:
    """返回第一个存在的配置路径（供 save_config 写回外部文件）。"""
    for p in _candidate_paths():
        if os.path.exists(p):
            return p
    return next(_candidate_paths())


def load_config() -> dict:
    cfg = {'enabled': True, 'token': '', 'topic': ''}
    for p in _candidate_paths():
        try:
            with open(p, 'r', encoding='utf-8') as f:
                cfg.update(json.load(f))
            return cfg
        except FileNotFoundError:
            continue
        except Exception as e:
            logger.warning('读取推送配置失败 %s: %s', p, e)
    return cfg


def save_config(cfg: dict) -> None:
    """写配置（供托盘菜单开关调用），固定写 exe 外部 data 目录，不写只读内置路径。"""
    if getattr(sys, 'frozen', False):
        p = os.path.join(os.path.dirname(sys.executable), 'data', 'push_config.json')
    else:
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         'data', 'push_config.json')
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def format_message(rising: list, recovered: list, max_level: str) -> tuple:
    """把预警/恢复列表排成一条推送，返回 (title, content)。

    v5.93：新预警（或等级升级）与恢复正常合并在同一条消息里，
    减少消息条数；恢复部分只给一行摘要。
    """
    lines = []
    for w in rising[:8]:
        ent = w.get('ent_name', '')
        sub = w.get('subname', '')
        param = w.get('param', '')
        value = w.get('value', '')
        level = w.get('level', '')
        typ = w.get('type', 'realtime')
        tag = '[实时]' if typ == 'realtime' else f'[{typ}]'
        lines.append(f'{tag} {level} {ent} {sub}\n  {param}: {value}')
    if len(rising) > 8:
        lines.append(f'……另有 {len(rising) - 8} 条，请打开软件查看')
    content = '\n\n'.join(lines) if lines else ''

    if recovered:
        rec_lines = []
        for w in recovered[:8]:
            ent = w.get('ent_name', '')
            sub = w.get('subname', '')
            param = w.get('param', '')
            value = w.get('value', '')
            rec_lines.append(f'✅ {ent} {sub} {param} 已恢复正常（当前 {value}）')
        if len(recovered) > 8:
            rec_lines.append(f'……另有 {len(recovered) - 8} 项恢复正常')
        content = (content + '\n\n' if content else '') + '\n'.join(rec_lines)

    if rising:
        title = f'GZ安环预警 {max_level}（{len(rising)} 条）'
    else:
        title = f'GZ安环 · {len(recovered)} 项指标已恢复正常'
    return title, content


def _post(cfg: dict, title: str, content: str) -> None:
    body = {
        'token': cfg['token'],
        'title': title,
        'content': content,
        'template': 'txt',
    }
    if cfg.get('topic'):
        body['topic'] = cfg['topic']
    try:
        req = urllib.request.Request(
            'https://www.pushplus.plus/send',
            data=json.dumps(body).encode('utf-8'),
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            result = json.loads(r.read().decode('utf-8'))
        if result.get('code') != 200:
            logger.warning('微信推送失败: %s', result)
        else:
            logger.info('微信推送成功（流水号 %s）', result.get('data'))
    except Exception as e:
        logger.warning('微信推送异常: %s', e)


def _state_path() -> str:
    """v5.95：推送状态机持久化文件路径（与 push_config.json 同目录）。

    旧版状态仅存内存，exe 每次重启都会把现存预警全部重推一遍；
    APK 端 lastLevels 本就落盘，此处对齐（重启不重推）。
    """
    if getattr(sys, 'frozen', False):
        return os.path.join(os.path.dirname(sys.executable), 'data', 'push_state.json')
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, 'data', 'push_state.json')


_LEVEL_ORDER = {"正常": 0, "黄色预警": 1, "橙色预警": 2, "红色预警": 3}


class PushService:
    """v5.93 状态机推送：仅「等级升级」或「恢复正常」时推送。

    旧版按 (ent|sub|param|type|level) 做 key 去重：同值预警每 30~60 分钟
    周期性重报一次就重推一次，且黄→橙→红每次跳变都推新消息，打扰严重。
    新版按 (ent|sub|param) 记录上次推送等级：
    - 等级升高（新预警/升级）→ 推送
    - 降回正常 → 推送一条恢复摘要
    - 同级持续或降级 → 静默
    """

    def __init__(self):
        self._last_levels: Dict[str, int] = self._load_state()

    def _load_state(self) -> Dict[str, int]:
        try:
            with open(_state_path(), 'r', encoding='utf-8') as f:
                d = json.load(f)
            if isinstance(d, dict):
                return {str(k): int(v) for k, v in d.items()}
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning('读取推送状态失败: %s', e)
        return {}

    def _save_state(self) -> None:
        try:
            p = _state_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'w', encoding='utf-8') as f:
                json.dump(self._last_levels, f, ensure_ascii=False)
        except Exception as e:
            logger.warning('保存推送状态失败: %s', e)

    @staticmethod
    def _param_key(w: dict) -> str:
        return '|'.join(str(w.get(k, '')) for k in ('ent_name', 'subname', 'param'))

    def push(self, warnings: list, max_level: str) -> None:
        cfg = load_config()
        if not cfg.get('enabled') or not cfg.get('token'):
            return
        # v5.95：允许空 warnings——全部恢复正常时也要走状态机发恢复摘要
        #（旧版直接 return：恢复永远不推，且状态滞留导致下次同级漏推）。
        if not warnings and not self._last_levels:
            return
        old_levels = dict(self._last_levels)

        # 聚合本轮每个参数的最高等级（同参数可能同时有超标+同值多条）
        current: Dict[str, tuple] = {}
        for w in warnings:
            k = self._param_key(w)
            lvl = _LEVEL_ORDER.get(str(w.get('level', '')), 0)
            if k not in current or lvl > current[k][0]:
                current[k] = (lvl, w)

        rising, recovered = [], []
        for k, (lvl, w) in current.items():
            prev = self._last_levels.get(k, 0)
            if lvl > prev:
                rising.append(w)      # 新预警或等级升级
            elif lvl == 0 and prev > 0:
                recovered.append(dict(w, level='正常'))  # 恢复正常

        # 上一轮有、本轮数据里消失的参数 → 视为恢复正常
        for k, prev in list(self._last_levels.items()):
            if k not in current and prev > 0:
                parts = k.split('|')
                ent = parts[0] if len(parts) > 0 else ''
                sub = parts[1] if len(parts) > 1 else ''
                param = parts[2] if len(parts) > 2 else ''
                recovered.append({'ent_name': ent, 'subname': sub,
                                  'param': param, 'value': '—',
                                  'level': '正常', 'type': 'recovered'})
            if k not in current:
                del self._last_levels[k]

        # 更新状态
        for k, (lvl, _) in current.items():
            self._last_levels[k] = lvl

        if self._last_levels != old_levels:
            self._save_state()   # v5.95：状态落盘，重启不重推

        if not rising and not recovered:
            return
        title, content = format_message(rising, recovered, max_level)
        threading.Thread(target=_post, args=(cfg, title, content), daemon=True).start()
