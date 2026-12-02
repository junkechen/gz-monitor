# -*- coding: utf-8 -*-
"""
GZ安环监测系统 - 多账户API客户端
支持多账户登录并合并所有企业数据
"""

import sys
import requests
import time
import json
import random
import hashlib
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from config import BASE_URL, AES_KEY, AES_IV
from api_client import bare_date


def _get_log_dir() -> str:
    """获取日志目录：打包后用 EXE 同级 logs/，开发时用 src/../logs/"""
    import os as _os
    if getattr(sys, 'frozen', False):
        # PyInstaller 打包后：日志写到 EXE 文件同级 logs/ 目录
        base = _os.path.dirname(sys.executable)
    else:
        # 开发时：src/../logs/
        base = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), '..')
    log_dir = _os.path.join(base, 'logs')
    _os.makedirs(log_dir, exist_ok=True)
    return log_dir


# ── v5.41: 会话持久化缓存 ────────────────────────────────────────────────────
# 登录成功后把 ASP.NET_SessionId 按账号保存到本地；软件重启时先用旧会话
# 试探有效性，有效则跳过整个 4 步登录（0 次滑块请求），大幅减少登录次数，
# 降低触发服务端风控锁定（haslock）的概率。只存 session id，不存密码。

def _session_cache_path() -> str:
    import os as _os
    return _os.path.join(_get_log_dir(), 'gz_sessions.json')

def _load_session_cache() -> dict:
    try:
        with open(_session_cache_path(), 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def _save_session_cache(cache: dict):
    try:
        with open(_session_cache_path(), 'w', encoding='utf-8') as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ── v5.68: 密码错误黑名单（按「账号 + 密码哈希」持久化）─────────────────────
# 密码错误 / 用户不存在属于**确定性不可恢复失败**：反复重试只会浪费滑块请求、
# 触发服务端风控，并反复骚扰用户。因此首次确认密码错误后，把「账号名 + 当前密码
# 哈希」记下来；之后整次运行（以及下次启动、点击重新登录）都**跳过该账号的完整
# 登录流程**（含会话恢复与滑块校验），只提示用户去核实密码。
# 当用户在登录界面前把密码改对后，传入密码哈希与记录不符 → 黑名单自动失效并放行；
# 登录成功也会清除黑名单，保证状态自洽。只存密码哈希，不存明文。

def _bad_pwd_path() -> str:
    import os as _os
    return _os.path.join(_get_log_dir(), 'gz_bad_pwd.json')


def _load_bad_pwd() -> dict:
    try:
        with open(_bad_pwd_path(), 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_bad_pwd(cache: dict):
    try:
        with open(_bad_pwd_path(), 'w', encoding='utf-8') as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _pwd_hash(password: str) -> str:
    return hashlib.sha256(password.encode('utf-8')).hexdigest()


def mark_bad_password(username: str, password: str):
    """记录某账号的密码错误（按账号 + 密码哈希）。"""
    try:
        cache = _load_bad_pwd()
        cache[username] = {'pwd_hash': _pwd_hash(password), 'saved_at': time.time()}
        _save_bad_pwd(cache)
    except Exception:
        pass


def clear_bad_password(username: str):
    """登录成功或密码已变更时，清除该账号的密码错误记录。"""
    try:
        cache = _load_bad_pwd()
        if username in cache:
            del cache[username]
            _save_bad_pwd(cache)
    except Exception:
        pass


def is_bad_password(username: str, password: str) -> bool:
    """
    判断该账号是否已知密码错误且当前传入密码与记录时一致。

    - 记录不存在 → False（正常尝试）
    - 记录存在但当前密码哈希不同（用户已改密码）→ 自动清除并放行（False）
    - 记录存在且密码一致 → True（跳过登录，提示核实密码）
    """
    try:
        # v5.97: 账号/密码为空一律视为不可信——不放行、也不清除已有黑名单。
        # 旧逻辑中「传入密码哈希与记录不符 → 自动清除并放行」会让清空密码
        # 的账户绕过黑名单继续发起登录，是账户被反复重试锁定的重要诱因。
        if not username or not password:
            return True
        cache = _load_bad_pwd()
        info = cache.get(username)
        if not isinstance(info, dict) or not info.get('pwd_hash'):
            return False
        if _pwd_hash(password) != info.get('pwd_hash'):
            # 密码已变更，黑名单失效，放行重试
            clear_bad_password(username)
            return False
        return True
    except Exception:
        return False


# ── v5.97: 登录连续失败上限（防无效凭据反复自动重试导致账户被服务端锁定）──────
# 按账号持久化「连续登录失败次数」到 logs/gz_login_failures.json，跨重启、
# 跨「重新登录」累计。真实网络故障（连接失败/超时）与滑块偶发失败不计数；
# 任一次登录成功（含会话恢复）即清零；用户修改密码保存、删除账户时也会
# 清除对应记录（见 main_window 保存/删除入口与 remove_account）。
MAX_LOGIN_FAILURES = 5


def _login_failure_path() -> str:
    import os as _os
    return _os.path.join(_get_log_dir(), 'gz_login_failures.json')


def _load_login_failures() -> dict:
    try:
        with open(_login_failure_path(), 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_login_failures(cache: dict):
    try:
        with open(_login_failure_path(), 'w', encoding='utf-8') as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def record_login_failure(username: str, error: str = ''):
    """记录一次真实登录失败（密码错误/账号锁定/未知错误等），用于累计上限。"""
    if not username:
        return
    try:
        cache = _load_login_failures()
        info = cache.get(username) if isinstance(cache.get(username), dict) else {}
        cache[username] = {
            'count': int(info.get('count', 0)) + 1,
            'last_at': time.time(),
            'last_error': (error or '')[:120],
        }
        _save_login_failures(cache)
    except Exception:
        pass


def clear_login_failures(username: str):
    """登录成功/用户修改凭据/删除账户时清除该账号的连续失败计数。"""
    try:
        cache = _load_login_failures()
        if username in cache:
            del cache[username]
            _save_login_failures(cache)
    except Exception:
        pass


def login_failure_count(username: str) -> int:
    try:
        info = _load_login_failures().get(username)
        if isinstance(info, dict):
            return int(info.get('count', 0))
    except Exception:
        pass
    return 0



def aes_encrypt(text: str) -> str:
    """AES-256-CBC 加密，输出 hex 字符串"""
    cipher = AES.new(AES_KEY, AES.MODE_CBC, AES_IV)
    ct = cipher.encrypt(pad(text.encode('utf-8'), AES.block_size))
    return ct.hex()


class GZMultiAccountClient:
    """多账户API客户端 - 支持获取所有企业数据"""

    def __init__(self):
        self.accounts = []  # 账户列表
        self.clients = {}   # {username: GZApiClient}
        self.all_realtime_data = []  # 合并的实时数据
        self.all_subs_data = {}      # 合并的排口数据 {username: subs}

    def add_account(self, username: str, password: str):
        """添加账户"""
        self.accounts.append({"username": username, "password": password})

    def remove_account(self, username: str):
        """v5.97: 删除账户——同步清理账户列表、客户端实例与登录失败/
        密码错误缓存，避免已删公司的残留凭据继续发起登录请求
        （从根源上防止无效凭据反复重试导致账户被锁定）。"""
        self.accounts = [a for a in self.accounts if a.get("username") != username]
        self.clients.pop(username, None)
        clear_login_failures(username)
        clear_bad_password(username)

    def login_all(self, progress_callback=None, trail_provider=None) -> dict:
        """
        登录所有账户
        返回: {"success": bool, "message": str, "success_count": int,
               "fail_count": int, "total": int, "details": dict}
        details: {username: login_result_dict}

        Args:
            progress_callback: 进度回调
            trail_provider: 人工滑块兜底回调（GUI 主线程实现），详见
                GZApiClient.login 的说明
        """
        success_count = 0
        fail_count = 0
        total = len(self.accounts)
        details = {}  # {username: login_result_dict}
        # 用户名->密码映射，供 haslock 账号延迟重试时使用
        account_map = {acc["username"]: acc["password"] for acc in self.accounts}

        for idx, account in enumerate(self.accounts):
            username = account.get("username") or ""
            password = account.get("password") or ""

            # v5.97: 登录前先校验凭据存在性。账户已删除或账号/密码为空时
            # 直接跳过，不发任何网络请求（防无效凭据反复重试导致账户锁定）。
            if not username or not password:
                details[username] = {
                    "success": False,
                    "message": "账号或密码为空，已跳过登录（请在账户管理中删除该账户，"
                               "或在登录表格双击补全账号/密码）",
                    "need_password_check": True,
                    "invalid_credentials": True,
                    "skipped": True,
                }
                if progress_callback:
                    progress_callback(f"⚠ {username or '(空账号)'} 账号/密码为空，已跳过登录")
                time.sleep(0.3)
                continue

            # v5.97: 连续失败达上限的账号停止自动登录（计数跨重启/重新登录
            # 持久累计；修改密码保存或删除账户后自动恢复），防止无限重试。
            _fail_n = login_failure_count(username)
            if _fail_n >= MAX_LOGIN_FAILURES:
                self.clients[username] = GZApiClient()
                details[username] = {
                    "success": False,
                    "message": f"已连续登录失败 {_fail_n} 次，达到上限，已停止自动登录。"
                               "请核实账号/密码：在登录表格双击「密码」列修改并保存，"
                               "或在账户管理中删除该账户后重新添加，即可恢复",
                    "need_password_check": True,
                    "login_disabled": True,
                    "skipped": True,
                }
                fail_count += 1
                if progress_callback:
                    progress_callback(f"⛔ {username} 连续失败已达上限({_fail_n}次)，停止自动登录")
                time.sleep(0.3)
                continue

            if progress_callback:
                progress_callback(f"正在登录 {username} ({idx+1}/{total})...")

            # 创建单独的客户端
            client = GZApiClient()

            # v5.68: 已知密码错误且密码未变更 → 直接跳过（不尝试会话恢复、
            # 不发任何滑块/登录请求），只保留实例并提示用户核实密码。
            # 这样软件重启或点击「重新登录」时，不会反复尝试该账号。
            if is_bad_password(username, password):
                result = {
                    "success": False,
                    "message": "密码错误，请核实后在登录界面前双击「密码」列修改后重试",
                    "need_password_check": True,
                    "skipped": True,
                }
                self.clients[username] = client
                details[username] = result
                fail_count += 1
                if progress_callback:
                    progress_callback(f"⚠ {username} 密码错误，已跳过登录，请核实密码")
                time.sleep(0.3)
                continue

            # v5.41: 先尝试用本地持久化会话恢复登录（0 次滑块请求），
            # 失效才走完整 4 步登录——减少登录次数，降低风控锁定概率
            resumed = client.try_resume_session(username)
            if resumed:
                result = {"success": True, "message": "会话有效，跳过登录"}
                # v5.97: 会话有效说明账号本身正常，连续失败计数清零
                clear_login_failures(username)
                if progress_callback:
                    progress_callback(f"✓ {username} 会话有效，跳过登录")
            else:
                result = client.login(username, password, progress_callback=None,
                                      trail_provider=trail_provider)

            # 无论登录成功还是失败，都保留client实例
            self.clients[username] = client
            details[username] = result

            if result["success"]:
                success_count += 1
                # v5.97: 登录成功 → 连续失败计数清零
                clear_login_failures(username)
                if progress_callback and not resumed:
                    progress_callback(f"✓ {username} 登录成功")
            else:
                fail_count += 1
                # v5.97: 累计连续失败次数（真实网络故障与滑块偶发失败除外，
                # 避免网络抖动把正常账号误禁用）；达到上限后由下一轮跳过。
                if not result.get('network_error') and not result.get('transient'):
                    record_login_failure(username, result.get('message', ''))
                if progress_callback:
                    progress_callback(f"✗ {username} 登录失败: {result['message']}")

            # 账号间随机等待，降低触发风控的概率（会话恢复无需等待）
            if resumed:
                time.sleep(0.3)
            else:
                time.sleep(random.uniform(2.0, 5.0))

        # ── 对 haslock（服务端锁定）账号做延迟重试 ─────────────────────────────
        # 先完成所有账号首次登录，再针对被锁定账号等待锁定期后重试一次；
        # 重试在后台线程内执行，通过 progress_callback 反馈进度，不会阻塞其他
        # 已成功账号（它们的 client 已保存在 self.clients 中，可立即被使用）。
        haslock_names = [
            name for name, res in details.items()
            if res.get('lock_type') == 'haslock'
        ]
        for name in haslock_names:
            # v5.41: 观测数据显示锁定倒计时递减极慢（约每分钟 1-2 秒），
            # 且每次登录尝试可能重置/消耗锁定额度。等待 90 秒重试一次；
            # 重试仍锁则不再继续尝试（避免反复消耗额度延长锁定），
            # 明确提示用户到网页端登录解锁后再在客户端重试。
            wait = 90
            if progress_callback:
                progress_callback(f"⏳ {name} 被服务端锁定，等待 {wait} 秒后自动重试一次...")
            # 以 1 秒粒度等待，期间持续可响应 progress_callback
            waited = 0
            while waited < wait:
                time.sleep(1)
                waited += 1
                if progress_callback and waited % 10 == 0:
                    progress_callback(f"等待 {name} 解锁中 ({waited}/{wait}s)...")

            # 使用全新 client 实例重试，避免沿用被锁定的旧 session
            if progress_callback:
                progress_callback(f"↻ 正在重试 {name}...")
            retry_client = GZApiClient()
            retry_result = retry_client.login(
                name, account_map.get(name, ""), progress_callback=None,
                trail_provider=trail_provider
            )
            details[name] = retry_result
            if retry_result.get('success'):
                # 首次失败后重试成功：调整计数并替换为新成功的 client
                self.clients[name] = retry_client
                success_count += 1
                fail_count -= 1
                if progress_callback:
                    progress_callback(f"✓ {name} 重试登录成功")
            elif retry_result.get('lock_type') == 'haslock':
                # 重试仍被锁定：停止尝试（继续尝试只会延长锁定），提示用户网页端解锁
                if progress_callback:
                    progress_callback(f"🔒 {name} 仍被服务端锁定，已停止自动重试。请到网页端登录一次该账号解锁后，再在软件中点击重新登录")
                retry_result['message'] = "账号被服务端锁定且自动重试未解锁，请到网页端登录一次该账号解锁后重试"
            else:
                if progress_callback:
                    progress_callback(f"✗ {name} 重试失败: {retry_result.get('message')}")

        if success_count == 0:
            return {
                "success": False,
                "message": "所有账户登录失败",
                "success_count": 0,
                "fail_count": fail_count,
                "total": total,
                "details": details,
            }
        elif fail_count == 0:
            return {
                "success": True,
                "message": "所有账户登录成功",
                "success_count": success_count,
                "fail_count": 0,
                "total": total,
                "details": details,
            }
        else:
            return {
                "success": True,
                "message": f"部分账户登录成功 ({success_count}/{total})",
                "success_count": success_count,
                "fail_count": fail_count,
                "total": total,
                "details": details,
            }

    def get_all_enterprise_subs(self) -> dict:
        """
        获取所有企业的排口列表
        返回: {username: [sub_list]}
        """
        result = {}
        for username, client in self.clients.items():
            try:
                subs = client.get_enterprise_subs()
                result[username] = subs
            except Exception:
                result[username] = []
        return result

    def get_all_realtime_data(self) -> dict:
        """
        获取所有企业的实时数据（并发请求，避免主线程阻塞）
        返回: 合并后的实时数据，rows中包含企业名称字段
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        all_rows = []
        all_s_rows = []

        # 并发获取所有企业数据（每个client有独立session，线程安全）
        def _fetch_one(username_client_tuple):
            username, client = username_client_tuple
            try:
                data = client.get_realtime_data()
                rows = data.get('rows', [])
                s_rows = data.get('sRows', [])
                for row in rows:
                    row['ENTERPRISE_NAME'] = username
                for s_row in s_rows:
                    s_row['ENTERPRISE_NAME'] = username
                return (rows, s_rows)
            except Exception as e:
                print(f"获取 {username} 数据失败: {e}")
                return ([], [])

        # 最多8个并发线程
        max_workers = min(8, max(2, len(self.clients)))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(_fetch_one, item): item[0] for item in self.clients.items()}
            for future in as_completed(futures):
                username = futures[future]
                try:
                    rows, s_rows = future.result()
                    all_rows.extend(rows)
                    all_s_rows.extend(s_rows)
                except Exception as e:
                    print(f"获取 {username} 结果失败: {e}")
                    continue

        return {
            "total": len(all_rows),
            "rows": all_rows,
            "sRows": all_s_rows
        }

    def get_client_by_subid(self, subid: str) -> dict:
        """
        根据排口ID获取对应的客户端和企业信息
        返回: {"client": GZApiClient, "username": str} 或 None
        """
        # 将subid转换为整数进行比较（因为API返回的SubId是整数，但实时数据中可能是浮点数）
        try:
            subid_int = int(float(subid))
        except (ValueError, TypeError):
            subid_int = None

        for username, client in self.clients.items():
            try:
                subs = client.get_enterprise_subs()
                for sub in subs:
                    sub_subid = sub.get('SubId')
                    if sub_subid is not None:
                        try:
                            sub_subid_int = int(float(sub_subid))
                            if subid_int is not None and sub_subid_int == subid_int:
                                return {"client": client, "username": username}
                        except (ValueError, TypeError):
                            # 如果转换失败，尝试字符串比较
                            if str(sub_subid) == str(subid):
                                return {"client": client, "username": username}
            except Exception:
                continue
        return None

    def query_history(self, subid: str, subtype: str, codes: str,
                     start: str, end: str, index: int = 1, page: int = 1, rows: int = 1000,
                     use_corrected: bool = False) -> dict:
        """
        查询历史数据（根据排口ID找到对应的企业）

        Args:
            subid: 排口ID
            subtype: 排口类型（51=废水, 64=VOCs）
            codes: 监测项目代码逗号分隔
            start: 开始时间
            end: 结束时间
            index: 时间类型 (-1=分钟, 1=小时, 2=日, 3=月)
            page: 页码
            rows: 每页条数
            use_corrected: True=折算数据(showUpload=1)，用于热电厂；False=实测数据(showUpload=0)

        Returns:
            {"total": 总条数, "rows": 数据列表, "error": 错误信息}
        """
        client_info = self.get_client_by_subid(subid)
        if not client_info:
            return {"total": 0, "rows": [], "error": "未找到对应的企业"}

        client = client_info["client"]
        return client.query_history(subid, subtype, codes, start, end, index, page=page, rows=rows, use_corrected=use_corrected)

    def logout_all(self):
        """登出所有账户"""
        for client in self.clients.values():
            try:
                client.logout()
            except Exception:
                pass
        self.clients.clear()
        self.all_realtime_data.clear()


class GZApiClient:
    """单个账户API客户端"""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'X-Requested-With': 'XMLHttpRequest',
            # 防止服务端/代理缓存返回旧数据
            'Cache-Control': 'no-cache',
            'Pragma': 'no-cache',
        })
        self.logged_in = False
        self.enterprise_name = ""
        self._session_id = ""  # 保存ASP.NET_SessionId用于调试

    def _url(self, path: str) -> str:
        return BASE_URL + path

    def _check_slider(self, trail: int, timeout: int = 8):
        """
        提交滑块偏移量给服务端校验。

        Returns:
            0  —— 校验通过
            非0 —— 服务端返回的 Code（错误值为 500）
            None —— 请求异常
        """
        enc_trail = aes_encrypt(str(int(trail)))
        try:
            resp = self.session.get(
                self._url(f'/ajax/SliderValidImg.ashx?method=CheckSliderImg&p={enc_trail}'),
                timeout=timeout
            )
            return resp.json().get('Code')
        except Exception:
            return None

    def _solve_slider_trail(self, progress_callback=None, _log=None):
        """
        自动求解滑块偏移量（NCC 归一化互相关）。

        先用 Top-1 猜测提交一次（实测命中率极高）；若未命中，则在容差
        附近做少量精调重试。全过程请求数极少，不会触发风控。

        Returns:
            (trail, code) —— trail 为通过校验的偏移量（失败为 None），
            code 为服务端返回码（未通过时用于判断是否值得继续）
        """
        from slider_solver import fetch_slider_images, refine_candidates, solve_trail

        bg_pil, sl_pil = fetch_slider_images(self.session)
        trail, score, margin = solve_trail(bg_pil, sl_pil)
        if trail is None:
            if _log:
                _log(f"自动求解滑块失败 (score={score:.4f})")
            return None, None

        if _log:
            _log(f"自动求解滑块: trail={trail} score={score:.4f} margin={margin:.4f}")

        code = self._check_slider(trail)
        if code == 0:
            return trail, code

        # Top-1 未命中：在 ±6px 内精调（服务端容差实测 ±4px）
        for candidate in refine_candidates(trail, span=6)[1:]:
            candidate_code = self._check_slider(candidate)
            if _log:
                _log(f"  精调 trail={candidate} -> Code={candidate_code}")
            if candidate_code == 0:
                return candidate, candidate_code
            time.sleep(0.05)

        return None, code

    def _manual_slider_trail(self, username, progress_callback=None, _log=None):
        """
        人工拖动兜底：把滑块图片交给用户拖动。

        依赖注入的 ``self._trail_provider``（由 main.py 的 LoginWorker 在
        **GUI 主线程**创建 SliderDialog 并返回结果），因此本方法在后台
        线程中调用是安全的。

        Returns:
            int  —— 用户拖动得到的偏移量
            None —— 取消 / 未注入 provider / 自动求解与人工均失败
        """
        provider = getattr(self, '_trail_provider', None)
        if not provider:
            if _log:
                _log("未注入 trail_provider，无法进行人工滑块验证")
            return None

        if progress_callback:
            progress_callback(f"⚠ 请完成滑块验证：{username}")

        try:
            return provider(username)
        except Exception as e:
            if _log:
                _log(f"人工滑块验证异常: {str(e)[:100]}")
            return None

    def login(self, username: str, password: str, progress_callback=None,
              trail_provider=None) -> dict:
        """
        完整登录流程（带重试机制）

        流程：
          步骤1 建会话 → 步骤2 拉滑块图 → 步骤3 解题 → 步骤4 提交登录

        Args:
            username: 企业账号
            password: 密码
            progress_callback: 进度回调（仅用于提示文案）
            trail_provider: 可选。人工滑块兜底回调
                ``trail_provider(username) -> int | None``。
                **必须**由 GUI 主线程实现（内部弹 SliderDialog），
                在后台线程调用它不会有 Qt 跨线程问题。
                注意：本方法内部通过 ``self._trail_provider`` 传递，
                该参数仅为显式声明与兼容，实际取值见 __init__ 调用方。

        返回: {"success": bool, "message": str}
        """
        if trail_provider is not None:
            self._trail_provider = trail_provider

        # 登录调试日志（提前定义，供后续各处使用）
        MAX_LOGIN_RETRY = 3
        import os as _os
        _log_dir = _get_log_dir()
        _os.makedirs(_log_dir, exist_ok=True)
        _log_file = _os.path.join(_log_dir, 'login_debug.log')
        def _log(msg):
            try:
                with open(_log_file, 'a', encoding='utf-8') as f:
                    import time as _tm
                    f.write(f"[{_tm.strftime('%H:%M:%S')}] [{username}] {msg}\n")
            except Exception:
                pass

        # v5.97: 凭据缺失/为空 → 不发任何网络请求直接返回（防御性兜底，
        # 覆盖 login_all 之外的所有调用点）。
        if not username or not password:
            return {
                "success": False,
                "message": "账号或密码为空，已跳过登录（请在账户管理中删除该账户，或补全账号/密码）",
                "need_password_check": True,
                "invalid_credentials": True,
                "skipped": True,
            }

        # v5.68: 已知密码错误且密码未变更 → 跳过整套登录流程（含滑块校验），
        # 避免每次启动/重新登录都反复尝试并骚扰用户；只提示去核实密码。
        if is_bad_password(username, password):
            _log("已知密码错误（密码未变更），跳过登录流程，提示核实密码")
            return {
                "success": False,
                "message": "密码错误，请核实后在登录界面前双击「密码」列修改后重试",
                "need_password_check": True,
                "skipped": True,
            }

        _log(f"开始登录 (最多{MAX_LOGIN_RETRY}次重试)")
        
        for _retry in range(MAX_LOGIN_RETRY):
            if _retry > 0:
                _log(f"第{_retry+1}次重试...")
                if progress_callback:
                    progress_callback(f"登录重试 ({_retry+1}/{MAX_LOGIN_RETRY})...")
                time.sleep(2)  # 重试前等待2秒
            try:
                # 步骤1: 获取初始Session Cookie
                if progress_callback:
                    progress_callback("步骤1/4: 获取会话...")
                _log("步骤1: 获取会话...")
                resp = self.session.get(self._url('/'), timeout=15)
                resp.raise_for_status()
                if 'ASP.NET_SessionId' not in self.session.cookies:
                    _log("无法获取会话Cookie")
                    if _retry < MAX_LOGIN_RETRY - 1:
                        continue
                    return {"success": False, "message": "无法获取会话Cookie，请检查网络连接"}

                # 步骤2: 拉取滑块验证码图片（同时建立/续用 Session Cookie）
                if progress_callback:
                    progress_callback("步骤2/4: 获取验证码...")
                _log("步骤2: 拉取滑块图片...")
                resp = self.session.get(
                    self._url('/ajax/SliderValidImg.ashx?method=GetSliderImg'),
                    headers={'X-Requested-With': 'XMLHttpRequest'},
                    timeout=15
                )
                resp.raise_for_status()

                # 步骤3: 求解滑块偏移量
                # v5.44: 服务端并未升级为校验鼠标轨迹；旧代码失败的真实原因是
                # AES 密钥过期（已修正）。现改为「NCC 自动求解 + 少量精调」，
                # 命中率高且请求数极少（1~2 次），彻底移除旧的枚举循环。
                if progress_callback:
                    progress_callback("步骤3/4: 滑块验证...")
                _log("步骤3: 滑块验证（自动求解）...")

                trail_found, slider_code = self._solve_slider_trail(
                    progress_callback=progress_callback, _log=_log
                )

                # 自动求解失败 → 人工拖动兜底（最多 3 次机会）
                if trail_found is None:
                    _log(f"自动求解未通过 (Code={slider_code})，尝试人工拖动")
                    for attempt in range(3):
                        manual_trail = self._manual_slider_trail(
                            username, progress_callback=progress_callback, _log=_log
                        )
                        if manual_trail is None:
                            _log("用户取消滑块验证或人工验证不可用")
                            return {"success": False, "message": "已取消滑块验证"}
                        manual_code = self._check_slider(manual_trail)
                        _log(f"人工第{attempt + 1}次: trail={manual_trail} Code={manual_code}")
                        if manual_code == 0:
                            trail_found = manual_trail
                            break
                        if progress_callback:
                            progress_callback(
                                f"✗ 滑块位置不正确，请重试（剩余 {2 - attempt} 次）")

                if trail_found is None:
                    _log("滑块验证失败（自动与人工均未通过）")
                    if _retry < MAX_LOGIN_RETRY - 1:
                        continue
                    return {"success": False, "message": "滑块验证失败，请稍后重试"}

                # 步骤4: 提交用户名和密码
                if progress_callback:
                    progress_callback("步骤4/4: 验证账户...")
                _log("步骤4: 提交登录...")
                enc_user = aes_encrypt(username)
                enc_pass = aes_encrypt(password)
                enc_trail2 = aes_encrypt(str(trail_found))

                login_resp = self.session.post(
                    self._url('/Ajax/Login.ashx?Method=CheckLogin'),
                    data=f'p1={enc_user}&p2={enc_pass}&p3={enc_trail2}',
                    headers={
                        'Content-Type': 'application/x-www-form-urlencoded',
                        'Referer': self._url('/Login/index.aspx'),
                    },
                    timeout=15
                )
                result_text = login_resp.text.strip().strip('"')
                _log(f"登录返回: {result_text}")

                if result_text == 'ok':
                    self.logged_in = True
                    self.enterprise_name = username
                    self._session_id = self.session.cookies.get('ASP.NET_SessionId', '')
                    self._save_session(username)  # v5.41: 持久化会话供下次复用
                    clear_bad_password(username)  # v5.68: 登录成功 → 清除密码错误记录
                    clear_login_failures(username)  # v5.97: 登录成功 → 连续失败计数清零
                    _log("登录成功")
                    return {"success": True, "message": "登录成功"}
                elif result_text == 'errorvalid':
                    _log("验证码错误")
                    # v5.97: 滑块偶发失败属瞬时问题，不计入连续失败上限
                    return {"success": False, "message": "验证码错误，请重试", "transient": True}
                elif result_text == 'errorpassword':
                    _log("密码错误")
                    mark_bad_password(username, password)  # v5.68: 记录密码错误，避免反复重试
                    return {"success": False, "message": "密码错误", "need_password_check": True}
                elif result_text == 'usernotexist':
                    _log("用户不存在")
                    mark_bad_password(username, password)  # v5.68: 同样视为账号问题，跳过重试
                    return {"success": False, "message": "用户不存在", "need_password_check": True}
                elif result_text.startswith('haslock'):
                    # 服务端返回 haslock|N 表示账号被锁定/限流（终端失败，不立即重试）
                    _log(f"账号被锁定: {result_text}")
                    parts = result_text.split('|')
                    if len(parts) >= 2:
                        try:
                            lock_seconds = int(parts[1])
                            return {
                                "success": False,
                                "message": f"账号被锁定，请稍后再试或到网页端登录解锁（锁定时长约{lock_seconds}秒）",
                                "lock_seconds": lock_seconds,
                                "lock_type": "haslock",
                            }
                        except (ValueError, TypeError):
                            pass
                    return {
                        "success": False,
                        "message": "账号被锁定，请稍后再试",
                        "lock_type": "haslock",
                    }
                else:
                    _log(f"登录失败: {result_text}")
                    if _retry < MAX_LOGIN_RETRY - 1:
                        continue
                    return {"success": False, "message": f"登录失败: {result_text}"}

            except requests.exceptions.ConnectionError:
                _log(f"网络连接失败 (重试{_retry+1}/{MAX_LOGIN_RETRY})")
                if _retry >= MAX_LOGIN_RETRY - 1:
                    # v5.97: network_error 标记 → 不计入连续失败上限
                    return {"success": False, "message": "网络连接失败，请检查网络", "network_error": True}
            except requests.exceptions.Timeout:
                _log(f"连接超时 (重试{_retry+1}/{MAX_LOGIN_RETRY})")
                if _retry >= MAX_LOGIN_RETRY - 1:
                    return {"success": False, "message": "连接超时，请检查网络", "network_error": True}
            except Exception as e:
                _log(f"登录异常: {str(e)[:100]} (重试{_retry+1}/{MAX_LOGIN_RETRY})")
                if _retry >= MAX_LOGIN_RETRY - 1:
                    return {"success": False, "message": f"登录异常: {str(e)}"}
        
        return {"success": False, "message": "登录失败（已达最大重试次数）"}

    # ── v5.41: 会话恢复与持久化 ──────────────────────────────────────────────
    _SESSION_MAX_AGE = 6 * 3600  # 本地会话缓存最长 6 小时（服务端 session 通常更短）

    def _save_session(self, username: str):
        """登录成功后按账号持久化 session id，供下次启动复用"""
        try:
            cache = _load_session_cache()
            cache[username] = {
                'session_id': self.session.cookies.get('ASP.NET_SessionId', ''),
                'saved_at': time.time(),
            }
            _save_session_cache(cache)
        except Exception:
            pass

    def try_resume_session(self, username: str) -> bool:
        """
        尝试用本地缓存的 session 恢复登录状态（v5.41）。
        有效则置 logged_in 并返回 True，调用方跳过整个 4 步登录；
        无效/异常返回 False，调用方走正常登录。绝不抛异常。
        """
        try:
            cache = _load_session_cache()
            info = cache.get(username)
            if not isinstance(info, dict) or not info.get('session_id'):
                return False
            if time.time() - info.get('saved_at', 0) > self._SESSION_MAX_AGE:
                return False
            self.session.cookies.set('ASP.NET_SessionId', info['session_id'])
            # 注意：get_enterprise_subs 内部有 logged_in 门禁，先临时置 True
            # 才能发出验证请求；验证失败时复位为 False。
            self.logged_in = True
            subs = self.get_enterprise_subs()
            if isinstance(subs, list) and subs:
                self.enterprise_name = username
                self._session_id = info['session_id']
                return True
            self.logged_in = False
            return False
        except Exception:
            self.logged_in = False
            return False

    def _ensure_session(self):
        """确保Session有效，如果ASP.NET_SessionId丢失则尝试重新获取"""
        current_sid = self.session.cookies.get('ASP.NET_SessionId', '')
        if not current_sid and self._session_id:
            # SessionId丢失，尝试恢复
            self.session.cookies.set('ASP.NET_SessionId', self._session_id)
        if not self.logged_in:
            return False
        return True

    def get_enterprise_subs(self) -> list:
        """获取企业排口列表（先GET页面触发刷新，再POST获取数据）"""
        try:
            if not self._ensure_session():
                return []
            import time as _time
            ts = str(int(_time.time() * 1000))

            # ── 先 GET 监控页面，触发服务端数据刷新 ───────────────────────────
            self.session.get(
                self._url(f'/Web6/MonitorControl/Enterprise/EnterPriseRealTimeData.aspx?_={ts}'),
                headers={
                    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                    'Accept-Language': 'zh-CN,zh;q=0.9',
                    'Referer': self._url('/Web6/Main.aspx'),
                    'Cache-Control': 'no-cache',
                    'Pragma': 'no-cache',
                    'Upgrade-Insecure-Requests': '1',
                },
                timeout=15
            )

            # ── 再 POST 获取排口列表 ─────────────────────────────────────────
            resp = self.session.post(
                self._url(f'/Web6/ajax/MonitorControl/Enterprise/EnterPriseRealTimeData.ashx?Method=GetEnterPriseTotalSubs&_={ts}'),
                headers={
                    'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                    'Referer': self._url('/Web6/MonitorControl/Enterprise/EnterPriseRealTimeData.aspx'),
                    'Cache-Control': 'no-cache',
                    'Pragma': 'no-cache',
                },
                data='',
                timeout=15
            )
            return resp.json()
        except Exception as e:
            print(f"[API] get_enterprise_subs 异常 ({self.enterprise_name}): {e}")
            return []

    def get_realtime_data(self) -> dict:
        """
        获取企业实时监测数据（先GET页面触发刷新，再POST获取数据）
        优化(v5.6)：
          - GET 页面后等待1.5秒，给服务端完成数据刷新的时间
          - 增加重试机制：如果返回数据大部分为"历史参考"，等待后重试（最多3次）
          - 详细日志：将每次请求结果写入 logs/api_debug.log
        """
        import os as _os, json as _json

        MAX_RETRY = 2
        RETRY_WAIT = 1   # 秒（减少等待，避免卡顿）
        GET_WAIT   = 0.3  # GET 后等待秒数（减少，服务端刷新很快）

        # 日志目录
        _log_dir = _get_log_dir()
        _os.makedirs(_log_dir, exist_ok=True)
        _log_file = _os.path.join(_log_dir, 'api_debug.log')

        def _log(msg):
            print(msg)
            try:
                with open(_log_file, 'a', encoding='utf-8') as f:
                    f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
            except Exception:
                pass

        for attempt in range(MAX_RETRY):
            try:
                if not self._ensure_session():
                    return {"total": 0, "rows": [], "sRows": []}
                ts = str(int(time.time() * 1000))

                # ── 1. GET 监控页面，触发服务端 Page_Load 刷新数据 ─────────
                page_resp = self.session.get(
                    self._url(f'/Web6/MonitorControl/Enterprise/EnterPriseRealTimeData.aspx?_={ts}'),
                    headers={
                        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                        'Accept-Language': 'zh-CN,zh;q=0.9',
                        'Referer': self._url('/Web6/Main.aspx'),
                        'Cache-Control': 'no-cache',
                        'Pragma': 'no-cache',
                        'Upgrade-Insecure-Requests': '1',
                    },
                    timeout=15
                )
                if 'Login' in page_resp.text or page_resp.status_code == 302:
                    _log(f"[API] Session已过期 ({self.enterprise_name})，需要重新登录")
                    self.logged_in = False
                    return {"total": 0, "rows": [], "sRows": []}

                # ── 1.5 等待服务端完成数据刷新（监测周期1分钟）───────────
                _log(f"[API] GET页面完成，等待 {GET_WAIT}s 让服务端刷新数据...")
                time.sleep(GET_WAIT)

                # ── 2. POST 获取实时数据 ────────────────────────────────
                resp = self.session.post(
                    self._url(f'/Web6/ajax/MonitorControl/Enterprise/EnterPriseRealTimeData.ashx?Method=GetEnterpriseRealtimeData&_={ts}'),
                    headers={
                        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                        'Referer': self._url('/Web6/MonitorControl/Enterprise/EnterPriseRealTimeData.aspx'),
                        'Cache-Control': 'no-cache',
                        'Pragma': 'no-cache',
                    },
                    data='',
                    timeout=15
                )

                content_type = resp.headers.get('Content-Type', '')
                if 'html' in content_type.lower():
                    _log(f"[API] 返回HTML而非JSON ({self.enterprise_name})，可能Session过期")
                    self.logged_in = False
                    return {"total": 0, "rows": [], "sRows": []}

                result = resp.json()
                rows   = result.get('rows', [])
                s_rows = result.get('sRows', [])
                total_rows = len(rows) + len(s_rows)

                # ── 3. 检查是否包含"历史参考" ──────────────────────────
                history_count = 0
                for row in rows:
                    row_str = _json.dumps(row, ensure_ascii=False) if isinstance(row, dict) else str(row)
                    if '历史参考' in row_str:
                        history_count += 1
                for s_row in s_rows:
                    row_str = _json.dumps(s_row, ensure_ascii=False) if isinstance(s_row, dict) else str(s_row)
                    if '历史参考' in row_str:
                        history_count += 1

                _log(f"[API] 尝试 {attempt+1}/{MAX_RETRY}: {total_rows} 条数据, 历史参考={history_count}")

                # 如果超过一半是"历史参考"，且还有重试次数，则等待后重试
                if history_count > total_rows // 2 and attempt < MAX_RETRY - 1:
                    _log(f"[API] 大部分数据为历史参考，{RETRY_WAIT}s后重试...")
                    time.sleep(RETRY_WAIT)
                    continue

                # 成功或已重试完，记录日志并返回结果
                if total_rows > 0:
                    first_row = (rows[0] if rows else None) or (s_rows[0] if s_rows else None) or {}
                    dt = first_row.get('DATETIME', first_row.get('DateTime', '?'))
                    _log(f"[API] 获取成功 ({self.enterprise_name}): {total_rows}条, 时间={dt}, 历史参考={history_count}")
                else:
                    _log(f"[API] 返回空数据 ({self.enterprise_name})")

                return result

            except Exception as e:
                _log(f"[API] 异常 ({self.enterprise_name}, 尝试 {attempt+1}/{MAX_RETRY}): {e}")
                if attempt < MAX_RETRY - 1:
                    time.sleep(RETRY_WAIT)
                    continue
                return {"total": 0, "rows": [], "sRows": []}

        return {"total": 0, "rows": [], "sRows": []}

    def get_minute_data_current_hour(self, subid: str, subtype_code: str, codes: str,
                                      use_corrected: bool = False) -> dict:
        """获取当前小时内的分钟数据（用于预测）
        
        Args:
            use_corrected: True=折算数据(showUpload=1)，用于热电厂；False=实测数据(showUpload=0)
        """
        from datetime import datetime, timedelta
        now = datetime.now()
        start = now.strftime('%Y-%m-%d %H:00')
        end = now.strftime('%Y-%m-%d %H:%M')
        result = self.query_history(subid, subtype_code, codes, start, end, index=-1,
                                    use_corrected=use_corrected)
        
        # 如果当前小时没有数据，尝试获取前一个小时的数据（用于00:00等边界情况）
        if not result.get('rows') and now.minute < 5:
            prev_hour = now - timedelta(hours=1)
            start = prev_hour.strftime('%Y-%m-%d %H:00')
            end = prev_hour.strftime('%Y-%m-%d %H:59')
            print(f"[API] 当前小时无数据，尝试获取前一小时: {start} ~ {end}")
            result = self.query_history(subid, subtype_code, codes, start, end, index=-1,
                                        use_corrected=use_corrected)
        
        return result

    def get_today_hour_data(self, subid: str, subtype_code: str, codes: str,
                            use_corrected: bool = False) -> dict:
        """获取当日内的小时数据（用于当日均值预测）
        
        Args:
            use_corrected: True=折算数据(showUpload=1)，用于热电厂；False=实测数据(showUpload=0)
        """
        from datetime import datetime, timedelta
        now = datetime.now()
        
        # 如果当前时间早于00:05，获取前一天的数据（跨天边界情况）
        if now.hour == 0 and now.minute < 5:
            prev_day = now - timedelta(days=1)
            start = prev_day.strftime('%Y-%m-%d 00:00')
            end = prev_day.strftime('%Y-%m-%d 23:59')
            print(f"[API] 跨天边界，获取前一天数据: {start} ~ {end}")
        else:
            start = now.strftime('%Y-%m-%d 00:00')
            end = now.strftime('%Y-%m-%d %H:00')
        
        return self.query_history(subid, subtype_code, codes, start, end, index=1,
                                  use_corrected=use_corrected)

    def get_enterprise_list(self, subtype: str = '51') -> list:
        """获取历史查询企业列表"""
        try:
            resp = self.session.get(
                self._url(f'/Web6/ajax/MonitorControl/Enterprise/historydata.ashx?Method=GetEnterprise&subtype={subtype}&selectcity=0&menuid=2'),
                headers={'Referer': self._url('/Web6/MonitorControl/Enterprise/HistoryData.aspx')},
                timeout=15
            )
            return resp.json()
        except Exception:
            return []

    def get_sub_list(self, entid: str, subtype: str = '51') -> list:
        """获取排口列表（含itemCode）"""
        try:
            resp = self.session.get(
                self._url(f'/Web6/ajax/MonitorControl/Enterprise/historydata.ashx?Method=GetSubs&subtype={subtype}&entid={entid}&menuid=2'),
                headers={'Referer': self._url('/Web6/MonitorControl/Enterprise/HistoryData.aspx')},
                timeout=15
            )
            return resp.json()
        except Exception:
            return []

    def query_history(self, subid: str, subtype: str, codes: str,
                      start: str, end: str, index: int = 1, page: int = 1, rows: int = 1000,
                      use_corrected: bool = False) -> dict:
        """
        查询历史数据（支持分页获取全量数据）

        Args:
            subid: 排口ID
            subtype: 排口类型（51=废水, 64=VOCs）
            codes: 监测项目代码逗号分隔（如 "302,311,316"）
            start: 开始时间
            end: 结束时间
            index: 时间类型 (-1=分钟, 1=小时, 2=日, 3=月)
            page: 页码（默认1，获取全量数据时传入1）
            rows: 每页条数（默认1000，尽可能多获取）
            use_corrected: True=折算数据(showUpload=1)，用于热电厂；False=实测数据(showUpload=0)

        Returns:
            {"total": 总条数, "rows": 数据列表, "error": 错误信息}
        """
        import urllib.parse

        # v5.83：日数据(index=2)必须用裸日期 yyyy-MM-dd。
        # 带 ' 00:00'/' 23:59' 时间后缀时服务端返回空——这是 v5.78
        # 误判「日接口恒空」的真正根因（小时接口恰好容忍时间后缀）。
        if index == 2:
            start = bare_date(start)
            end = bare_date(end)

        encoded_codes = urllib.parse.quote(codes)
        show_upload = 1 if use_corrected else 0
        body = (
            f"Method=QueryHistoryReport&subid={subid}&subtype={subtype}&index={index}"
            f"&start={urllib.parse.quote(start)}&end={urllib.parse.quote(end)}"
            f"&codes={encoded_codes}&sort=1&showValidate=1&showUpload={show_upload}&selectcity=0"
            f"&page={page}&rows={rows}"
        )
        
        try:
            # ── v5.17: 日/月查询前 GET HistoryData.aspx 初始化 Session ───
            # 浏览器先加载历史数据页面再 AJAX 查询，软件直接 POST 会返回空数据
            if index >= 2:
                try:
                    self.session.get(
                        self._url('/Web6/MonitorControl/Enterprise/HistoryData.aspx'),
                        headers={
                            'Accept': 'text/html,application/xhtml+xml,*/*;q=0.8',
                            'Referer': self._url('/Web6/Main.aspx'),
                        },
                        timeout=10
                    )
                except Exception:
                    pass

            resp = self.session.post(
                self._url('/ajax/WasteGas/QueryAnalysis/HistoryReportQUIDYN/HistoryReport.ashx'),
                headers={
                    'Content-Type': 'application/x-www-form-urlencoded',
                    'Referer': self._url('/Web6/MonitorControl/Enterprise/HistoryData.aspx'),
                },
                data=body,
                timeout=30
            )
            result = resp.json()
            if not isinstance(result, dict):
                result = {"total": 0, "rows": [], "pf_flow": ""}
            
            # 防御：服务端可能返回 "rows": null
            _rows = result.get('rows') or []
            _row_count = len(_rows)
            _total = result.get('total', 0) or 0
            print(f"[HIST-DEBUG] index={index} subid={subid} start={start} end={end}")
            print(f"[HIST-DEBUG] 响应: rows={_row_count} total={_total}")
            try:
                import os as _os2, time as _t2
                _log_dir2 = _get_log_dir()
                _os2.makedirs(_log_dir2, exist_ok=True)
                with open(_os2.path.join(_log_dir2, 'history_debug.log'), 'a', encoding='utf-8') as _hf:
                    _hf.write(f"[{_t2.strftime('%H:%M:%S')}] [HIST-DEBUG] index={index} subid={subid} start={start} end={end}\n")
                    _hf.write(f"  rows={_row_count} total={_total} http={resp.status_code}\n")
                    if _row_count == 0:
                        _hf.write(f"  返回空! 响应前300字符: {resp.text[:300]}\n")
                        # 日/月返回空时，额外打印完整的 body 参数
                        _hf.write(f"  完整body: {body}\n")
            except Exception:
                pass
            
            return result
            
        except Exception as e:
            print(f"[HIST-DEBUG] 查询异常(index={index}): {e}")
            try:
                import os as _os3, time as _t3
                _log_dir3 = _get_log_dir()
                _os3.makedirs(_log_dir3, exist_ok=True)
                with open(_os3.path.join(_log_dir3, 'history_debug.log'), 'a', encoding='utf-8') as _hf2:
                    _hf2.write(f"[{_t3.strftime('%H:%M:%S')}] [HIST-ERROR] index={index}: {str(e)}\n")
            except Exception:
                pass
            return {"total": 0, "rows": [], "error": str(e)}

    def logout(self):
        """登出"""
        self.logged_in = False
        self.session.cookies.clear()
