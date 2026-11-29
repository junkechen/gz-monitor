# -*- coding: utf-8 -*-
"""v5.91 Windows 开机自启（用户级 HKCU Run，不碰系统级配置）。

 --tray 参数让程序启动后自动登录并隐藏到系统托盘，实现后台监测。
 只写 HKCU\Software\Microsoft\Windows\CurrentVersion\Run，
 不涉及 HKLM / 系统服务 / 引导配置。
"""
import logging
import os
import sys

logger = logging.getLogger(__name__)

_RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
_APP_NAME = 'GZEnvironmentMonitor'


def _command() -> str:
    exe = sys.executable if getattr(sys, 'frozen', False) else os.path.abspath(sys.argv[0])
    return f'"{exe}" --tray'


def enable() -> bool:
    if not getattr(sys, 'frozen', False):
        return False  # 源码调试不做自启
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, _APP_NAME, 0, winreg.REG_SZ, _command())
        logger.info('已开启开机自启: %s', _command())
        return True
    except Exception as e:
        logger.warning('开启开机自启失败: %s', e)
        return False


def disable() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, _APP_NAME)
        logger.info('已关闭开机自启')
        return True
    except FileNotFoundError:
        return True
    except Exception as e:
        logger.warning('关闭开机自启失败: %s', e)
        return False


def is_enabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, _APP_NAME)
            return '--tray' in str(value)
    except Exception:
        return False
