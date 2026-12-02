#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v5.97 回归测试：无效凭据不再自动重试，防止账户被服务端锁定。

背景缺陷：删除某公司的用户名/密码后，软件仍用无效凭据尝试自动登录，
登录失败后不停止、反复重试，最终账户被服务端锁定（haslock）。

覆盖：
  1. is_bad_password 对空密码不放行、不清除已有黑名单
  2. login() 对空凭据直接返回（invalid_credentials），不发网络请求
  3. login_all() 对空凭据账户跳过（不创建客户端、不登录）
  4. 连续失败达上限(5)后跳过自动登录（login_disabled），计数持久化
  5. 登录成功清零失败计数
  6. 真实网络故障（network_error）与滑块偶发失败（transient）不计数
  7. remove_account 清理账户/客户端/失败计数/密码错误黑名单
  8. account_manager.load_accounts 配置损坏时备份并返回空列表（不回退内置）
  9. LoginDialog._save_account_edits：名称+密码清空 → 删除账户并清理缓存
"""
import os
import sys
import json
import shutil
import tempfile
import unittest
from unittest import mock

_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src')
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import multi_account_api as m
import account_manager

# v5.97 保险：历史测试（如 v554 旧版）曾在模块级永久替换 account_manager 的
# 函数且不恢复，导致 discover 顺序靠后的测试读到假实现。此处 reload 取回
# 真实函数（模块导入发生在任何测试运行前，reload 是安全的）。
import importlib
importlib.reload(account_manager)


class _TmpPathsMixin:
    """把 bad_pwd / login_failures 缓存与 time.sleep 指向临时目录。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._patchers = [
            mock.patch.object(m, '_bad_pwd_path',
                              return_value=os.path.join(self.tmp, 'bad_pwd.json')),
            mock.patch.object(m, '_login_failure_path',
                              return_value=os.path.join(self.tmp, 'failures.json')),
            mock.patch('multi_account_api.time.sleep'),
        ]
        for p in self._patchers:
            p.start()

    def tearDown(self):
        for p in self._patchers:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestEmptyCredentialGuard(_TmpPathsMixin, unittest.TestCase):
    def test_is_bad_password_empty_never_passes(self):
        m.mark_bad_password('a', 'pw1')
        # 空密码：不放行（旧逻辑会因哈希不符清除黑名单并放行 → 缺陷点）
        self.assertTrue(m.is_bad_password('a', ''))
        # 且不清除已有记录
        self.assertTrue(m.is_bad_password('a', 'pw1'))
        # 无记录账号空密码同样不放行
        self.assertTrue(m.is_bad_password('b', ''))

    def test_login_rejects_empty_credentials_without_network(self):
        c = m.GZApiClient()
        res = c.login('a', '')
        self.assertFalse(res['success'])
        self.assertTrue(res['invalid_credentials'])
        self.assertTrue(res['skipped'])
        res2 = c.login('', 'pw')
        self.assertTrue(res2['invalid_credentials'])

    def test_login_all_skips_empty_credential_account(self):
        mc = m.GZMultiAccountClient()
        mc.add_account('ghost', '')          # 已删公司的「旧名+空密码」僵尸账户
        mc.add_account('good', 'right')
        with mock.patch.object(m, 'GZApiClient') as _cls:
            fake = _cls.return_value
            fake.try_resume_session.return_value = False
            fake.login.return_value = {"success": True, "message": "登录成功"}
            result = mc.login_all()
        # 空凭据账户不创建客户端、不登录；仅 good 正常登录
        self.assertEqual(_cls.call_count, 1)
        self.assertTrue(result['details']['ghost']['invalid_credentials'])
        self.assertTrue(result['details']['good']['success'])
        self.assertNotIn('ghost', mc.clients)


class TestLoginFailureCap(_TmpPathsMixin, unittest.TestCase):
    def _make_mc(self, login_result):
        mc = m.GZMultiAccountClient()
        mc.add_account('a', 'p')
        fake_client = mock.MagicMock()
        fake_client.try_resume_session.return_value = False
        fake_client.login.return_value = dict(login_result)
        return mc, fake_client

    def test_failure_cap_disables_account(self):
        res_fail = {"success": False, "message": "登录失败: weird"}
        with mock.patch.object(m, 'GZApiClient', return_value=self._make_mc(res_fail)[1]):
            mc, _ = self._make_mc(res_fail)
            for _ in range(m.MAX_LOGIN_FAILURES):
                mc.login_all()
            self.assertEqual(m.login_failure_count('a'), m.MAX_LOGIN_FAILURES)
            # 下一轮：达上限 → 跳过，不再调用真实登录
            with mock.patch.object(m.GZApiClient, 'login') as _lg:
                result = mc.login_all()
                _lg.assert_not_called()
        self.assertTrue(result['details']['a']['login_disabled'])
        self.assertTrue(result['details']['a']['skipped'])

    def test_success_clears_failure_count(self):
        m.record_login_failure('a', 'x')
        m.record_login_failure('a', 'x')
        res_ok = {"success": True, "message": "登录成功"}
        with mock.patch.object(m, 'GZApiClient', return_value=self._make_mc(res_ok)[1]):
            mc, _ = self._make_mc(res_ok)
            mc.login_all()
        self.assertEqual(m.login_failure_count('a'), 0)

    def test_network_and_transient_failures_not_counted(self):
        for res in ({"success": False, "message": "网络连接失败，请检查网络", "network_error": True},
                    {"success": False, "message": "验证码错误，请重试", "transient": True}):
            with mock.patch.object(m, 'GZApiClient', return_value=self._make_mc(res)[1]):
                mc, _ = self._make_mc(res)
                for _ in range(m.MAX_LOGIN_FAILURES + 2):
                    mc.login_all()
            self.assertEqual(m.login_failure_count('a'), 0, res)


class TestRemoveAccount(_TmpPathsMixin, unittest.TestCase):
    def test_remove_account_cleans_everything(self):
        mc = m.GZMultiAccountClient()
        mc.add_account('gone', 'pw')
        mc.clients['gone'] = m.GZApiClient()
        m.record_login_failure('gone', 'x')
        m.mark_bad_password('gone', 'pw')

        mc.remove_account('gone')

        self.assertEqual([a['username'] for a in mc.accounts], [])
        self.assertNotIn('gone', mc.clients)
        self.assertEqual(m.login_failure_count('gone'), 0)
        self.assertFalse(m.is_bad_password('gone', 'pw'))


class TestAccountManagerCorrupt(unittest.TestCase):
    def test_corrupt_config_backed_up_and_empty(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, 'gz_accounts.json')
            with open(path, 'w', encoding='utf-8') as f:
                f.write('{broken json!!')
            with mock.patch.object(account_manager, 'get_config_path', return_value=path):
                accounts = account_manager.load_accounts()
            self.assertEqual(accounts, [])
            backups = [n for n in os.listdir(tmp) if '.corrupt-' in n]
            self.assertEqual(len(backups), 1, '应生成 .corrupt- 备份')
            # 原文件保留在原位（下次启动同样返回空，不复活内置账户）
            self.assertTrue(os.path.exists(path))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_valid_config_still_loaded(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, 'gz_accounts.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'accounts': [{'name': '甲', 'password': 'p'}]}, f)
            with mock.patch.object(account_manager, 'get_config_path', return_value=path):
                accounts = account_manager.load_accounts()
            self.assertEqual(accounts, [{'name': '甲', 'password': 'p'}])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestSaveAccountEdits(unittest.TestCase):
    """LoginDialog._save_account_edits：清空名称+密码 = 删除账户。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._patchers = [
            mock.patch.object(m, '_bad_pwd_path',
                              return_value=os.path.join(self.tmp, 'bad_pwd.json')),
            mock.patch.object(m, '_login_failure_path',
                              return_value=os.path.join(self.tmp, 'failures.json')),
        ]
        for p in self._patchers:
            p.start()
        self.captured = {}
        self._p_load = mock.patch.object(account_manager, 'load_accounts',
                                         return_value=[{"name": "甲公司", "password": "p1"},
                                                       {"name": "乙公司", "password": "p2"}])
        self._p_save = mock.patch.object(
            account_manager, 'save_accounts',
            side_effect=lambda accs: (self.captured.__setitem__('accounts', [dict(a) for a in accs]) or True))
        self._p_load.start()
        self._p_save.start()
        import main_window as _mw
        # main_window 在模块级 from-import 绑定了同名函数，一并替换（双保险，
        # 防其他测试模块级污染残留）：
        self._p_mw_load = mock.patch.object(
            _mw, 'load_accounts',
            return_value=[{"name": "甲公司", "password": "p1"},
                          {"name": "乙公司", "password": "p2"}])
        self._p_mw_save = mock.patch.object(
            _mw, 'save_accounts',
            side_effect=lambda accs: (self.captured.__setitem__('accounts', [dict(a) for a in accs]) or True))
        self._p_mw_load.start()
        self._p_mw_save.start()
        _mw.QMessageBox.information = staticmethod(lambda *a, **k: None)
        _mw.QMessageBox.warning = staticmethod(lambda *a, **k: None)
        self._mw = _mw
        self.dlg = _mw.LoginDialog(version=1)

    def tearDown(self):
        self.dlg.close()
        for p in self._patchers + [self._p_load, self._p_save,
                                   self._p_mw_load, self._p_mw_save]:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cleared_name_and_pwd_deletes_account(self):
        table = self.dlg.account_list_widget
        m.record_login_failure('乙公司', 'x')
        m.mark_bad_password('乙公司', 'p2')
        # 把乙公司行的名称与密码都清空
        table.item(1, 0).setText("")
        table.item(1, 1).setText("")
        self.dlg._save_account_edits()
        saved = self.captured['accounts']
        self.assertEqual([a['name'] for a in saved], ['甲公司'])
        self.assertEqual(m.login_failure_count('乙公司'), 0, '删除后应清理失败计数')
        self.assertFalse(m.is_bad_password('乙公司', 'p2'), '删除后应清理密码错误黑名单')

    def test_password_change_clears_caches(self):
        table = self.dlg.account_list_widget
        m.record_login_failure('甲公司', 'x')
        m.mark_bad_password('甲公司', 'p1')
        table.item(0, 1).setText('newpwd')
        self.dlg._save_account_edits()
        self.assertEqual(self.captured['accounts'][0]['password'], 'newpwd')
        self.assertEqual(m.login_failure_count('甲公司'), 0)
        self.assertFalse(m.is_bad_password('甲公司', 'p1'))


if __name__ == '__main__':
    unittest.main()
