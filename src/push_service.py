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


def format_message(warnings: list, max_level: str) -> tuple:
    """把预警列表排成一条推送，返回 (title, content)。"""
    title = f'GZ安环预警 {max_level}（{len(warnings)} 条）'
    lines = []
    for w in warnings[:8]:
        ent = w.get('ent_name', '')
        sub = w.get('subname', '')
        param = w.get('param', '')
        value = w.get('value', '')
        level = w.get('level', '')
        typ = w.get('type', 'realtime')
        tag = '[实时]' if typ == 'realtime' else f'[{typ}]'
        lines.append(f'{tag} {level} {ent} {sub}\n  {param}: {value}')
    if len(warnings) > 8:
        lines.append(f'……另有 {len(warnings) - 8} 条，请打开软件查看')
    return title, '\n\n'.join(lines)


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


class PushService:
    """维护已推送预警 key，只推新增；预警恢复后 key 自动移除，下次可再报。"""

    def __init__(self):
        self._pushed_keys = set()

    def push(self, warnings: list, max_level: str) -> None:
        cfg = load_config()
        if not cfg.get('enabled') or not cfg.get('token') or not warnings:
            return
        current, fresh = set(), []
        for w in warnings:
            key = '|'.join(str(w.get(k, '')) for k in
                           ('ent_name', 'subname', 'param', 'type', 'level'))
            current.add(key)
            if key not in self._pushed_keys:
                fresh.append(w)
        self._pushed_keys = current
        if not fresh:
            return
        title, content = format_message(fresh, max_level)
        threading.Thread(target=_post, args=(cfg, title, content), daemon=True).start()
