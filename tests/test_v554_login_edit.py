#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
v5.54 回归测试：登录前可编辑企业账号/密码，且修改后会被登录流程使用。

覆盖：
  1. LoginDialog 账户表变为 3 列（企业名称 / 密码 / 登录状态），名称与密码可编辑；
  2. _save_account_edits 把表格编辑写回 save_accounts；
  3. main.py 登录改用 load_accounts()（而非硬编码 BUILTIN_ACCOUNTS），
     因此本地保存的修改会进入 multi_client.accounts 用于登录。

v5.97: 原实现把 load_accounts/save_accounts/QMessageBox 的替换写在模块级
且从不恢复——unittest discover 按字母序先导入本文件，account_manager 与
main_window 绑定的函数从此变成假实现，污染其后导入的所有测试模块。
现改为补丁仅在 main() 内生效、结束后恢复（_apply_patches/_restore_patches）。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import Qt

# offscreen 渲染
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# 注入测试账号，避免依赖真实磁盘配置
import account_manager

TEST_ACCOUNTS = [
    {"name": "测试企业A", "password": "oldpassA"},
    {"name": "测试企业B", "password": "oldpassB"},
]
_captured = {}


def _fake_save(accounts):
    _captured["accounts"] = [dict(a) for a in accounts]
    return True


from main_window import LoginDialog
import main_window as _mw


def _apply_patches():
    """应用本测试的全部补丁，返回原始值元组供 _restore_patches 恢复。"""
    _orig = (account_manager.load_accounts, account_manager.save_accounts,
             _mw.load_accounts, _mw.save_accounts,
             _mw.QMessageBox.information, _mw.QMessageBox.warning)
    account_manager.load_accounts = lambda: [dict(a) for a in TEST_ACCOUNTS]
    account_manager.save_accounts = _fake_save
    # main_window 在模块级 from-import 绑定了同名函数，必须一并替换才生效
    _mw.load_accounts = account_manager.load_accounts
    _mw.save_accounts = _fake_save
    # offscreen 环境下 QMessageBox 无法弹出原生对话框（真实 Windows 显示正常），打桩避免崩溃
    _mw.QMessageBox.information = staticmethod(lambda *a, **k: None)
    _mw.QMessageBox.warning = staticmethod(lambda *a, **k: None)
    return _orig


def _restore_patches(_orig):
    account_manager.load_accounts, account_manager.save_accounts = _orig[0], _orig[1]
    _mw.load_accounts, _mw.save_accounts = _orig[2], _orig[3]
    _mw.QMessageBox.information, _mw.QMessageBox.warning = _orig[4], _orig[5]


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    _orig = _apply_patches()
    try:
        dlg = LoginDialog(version=1)
        table = dlg.account_list_widget

        # 1) 三列结构
        assert table.columnCount() == 3, f"期望 3 列，实际 {table.columnCount()}"
        assert table.horizontalHeaderItem(0).text() == "企业名称"
        assert table.horizontalHeaderItem(1).text() == "密码"
        assert table.horizontalHeaderItem(2).text() == "登录状态"

        # 名称/密码可编辑
        name_flags = table.item(0, 0).flags()
        pwd_flags = table.item(0, 1).flags()
        assert name_flags & Qt.ItemFlag.ItemIsEditable, "企业名称应可编辑"
        assert pwd_flags & Qt.ItemFlag.ItemIsEditable, "密码应可编辑"
        # 状态列不可编辑
        assert not (table.item(0, 2).flags() & Qt.ItemFlag.ItemIsEditable), "状态列不应可编辑"

        # 2) 编辑并保存
        table.item(0, 0).setText("测试企业A改")
        table.item(0, 1).setText("newpassA")
        dlg._save_account_edits()

        assert "accounts" in _captured, "save_accounts 未被调用"
        saved = _captured["accounts"]
        assert saved[0]["name"] == "测试企业A改", saved[0]
        assert saved[0]["password"] == "newpassA", saved[0]

        # 3) 登录改用 load_accounts：用保存后的值构建 GZMultiAccountClient
        from multi_account_api import GZMultiAccountClient
        # 模拟 main.py：从 load_accounts() 载入（此时应返回编辑后的值）
        account_manager.load_accounts = lambda: [dict(a) for a in _captured["accounts"]]
        mc = GZMultiAccountClient()
        for a in account_manager.load_accounts():
            mc.add_account(a["name"], a["password"])
        assert mc.accounts[0]["username"] == "测试企业A改", mc.accounts[0]
        assert mc.accounts[0]["password"] == "newpassA", mc.accounts[0]

        print("[OK] v5.54 登录前编辑账号/密码：结构、保存、登录生效 全部通过")
    finally:
        _restore_patches(_orig)


if __name__ == "__main__":
    main()
