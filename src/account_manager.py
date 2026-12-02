# -*- coding: utf-8 -*-
"""
GZ安环监测系统 - 账户管理模块
支持三个版本：
  版本一：内置账户可改密码，不可新增/修改账户
  版本二：可输入权限密码3C123@后新增2个账户
  版本三：输入权限密码3C323@后自由管理
"""

import json
import os
import hashlib
from config import BUILTIN_ACCOUNTS, VERSION2_ADD_PASS, VERSION3_MANAGE_PASS


def get_config_path():
    """获取配置文件路径（EXE同目录）"""
    if hasattr(__import__('sys'), 'frozen'):
        base = os.path.dirname(__import__('sys').executable)
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, 'gz_accounts.json')


def load_accounts() -> list:
    """加载账户列表（优先读取本地配置；仅文件不存在时用内置账户）。

    v5.97: 本地配置存在但损坏时不再回退到内置账户——内置列表里可能含有
    已被用户删除的公司及其旧密码，回退会让已删账户「复活」并以失效凭据
    反复登录，导致账户被服务端锁定。损坏文件先备份后返回空列表，原始
    文件保留在原位（下次启动同样返回空列表），用户修复或重建配置后恢复。
    """
    path = get_config_path()
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                accounts = data.get('accounts') if isinstance(data, dict) else None
                if isinstance(accounts, list):
                    return accounts
        except Exception:
            pass
        # 配置损坏（JSON 解析失败 / accounts 缺失或类型异常）：
        try:
            import shutil as _sh
            import time as _t
            backup = path + '.corrupt-' + _t.strftime('%Y%m%d%H%M%S')
            _sh.copyfile(path, backup)
            print(f">>> [v5.97] 账户配置损坏，已备份到 {backup}；"
                  f"本次启动账户列表为空（不回退内置账户，防已删账户复活），"
                  f"请修复或重新添加账户")
        except Exception:
            pass
        return []
    return list(BUILTIN_ACCOUNTS)


def save_accounts(accounts: list):
    """保存账户列表到本地配置"""
    path = get_config_path()
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'accounts': accounts}, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def get_builtin_names() -> list:
    """获取内置账户名称列表"""
    return [a['name'] for a in BUILTIN_ACCOUNTS]


def verify_version2_pass(password: str) -> bool:
    return password == VERSION2_ADD_PASS


def verify_version3_pass(password: str) -> bool:
    return password == VERSION3_MANAGE_PASS


def load_warn_thresholds() -> dict:
    """加载预警阈值配置"""
    from config import DEFAULT_WARN_THRESHOLDS
    # 获取配置文件所在目录
    config_dir = os.path.dirname(get_config_path())
    path = os.path.join(config_dir, 'gz_thresholds.json')
    if os.path.exists(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return dict(DEFAULT_WARN_THRESHOLDS)


def save_warn_thresholds(thresholds: dict):
    """保存预警阈值配置"""
    # 获取配置文件所在目录
    config_dir = os.path.dirname(get_config_path())
    path = os.path.join(config_dir, 'gz_thresholds.json')
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(thresholds, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False
