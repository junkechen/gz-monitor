# -*- coding: utf-8 -*-
"""
GZ安环监测系统 - 主程序入口
"""

import sys
import os
import traceback
import threading
import time
from datetime import datetime  # 用于 _write_crash_log 等模块级函数

# ── 全局异常兜底：防止未捕获异常导致程序静默退出 ─────────────────────────────
_LOG_DIR_CACHE = None
_LOG_DIR_LOCK = threading.Lock()


def _log_dir_for_exe() -> str:
    """获取日志目录（%APPDATA% 优先，EXE 同级目录次之）。

    v5.46 性能修复：结果缓存。原实现每次调用都执行 makedirs + 写权限测试
    （建临时文件→写入→删除），而绘图热路径每帧要调用 15 次以上，
    累计产生上千次文件系统调用，是界面卡顿的主要来源之一。
    目录一旦确定便不再变化，故只探测一次。
    """
    global _LOG_DIR_CACHE
    if _LOG_DIR_CACHE is not None:
        return _LOG_DIR_CACHE

    with _LOG_DIR_LOCK:
        if _LOG_DIR_CACHE is not None:      # 双检：避免并发重复探测
            return _LOG_DIR_CACHE

        if getattr(sys, 'frozen', False):
            base = os.path.dirname(sys.executable)
        else:
            base = os.path.dirname(os.path.abspath(__file__))
        # 1) 优先写到 %APPDATA%\GZ_Monitor\logs （权限稳定）
        appdata = os.environ.get('APPDATA') or os.path.expanduser('~')
        preferred = os.path.join(appdata, 'GZ_Monitor', 'logs')
        resolved = None
        try:
            os.makedirs(preferred, exist_ok=True)
            # 写权限测试
            test = os.path.join(preferred, '.write_test')
            with open(test, 'w', encoding='utf-8') as f:
                f.write('1')
            os.remove(test)
            resolved = preferred
        except Exception:
            pass
        # 2) 回退到 EXE 同级 logs/
        if resolved is None:
            fallback = os.path.join(base, 'logs')
            try:
                os.makedirs(fallback, exist_ok=True)
                resolved = fallback
            except Exception:
                resolved = None

        _LOG_DIR_CACHE = resolved
        return resolved


# ── v5.46 性能修复：崩溃日志缓冲写入 ──────────────────────────────────────────
# 诊断埋点（PRED_STEP / UNRAISABLE 等）在渲染热路径上高频触发，
# 原实现每次都 open/write/close，同步阻塞 UI 线程。
# 现在统一先入内存环形缓冲，再由后台守护线程按节流间隔批量落盘。
_LOG_BUFFER_MAX = 512          # 缓冲上限，防止日志风暴吃内存
_LOG_FLUSH_INTERVAL = 2.0      # 最长 2 秒落盘一次
_LOG_CRITICAL_PREFIXES = frozenset(('UNCAUGHT', 'UNRAISABLE', 'CLEAN_EXIT'))

_log_buffer = []
_log_buffer_lock = threading.Lock()
_log_flush_thread = None
_log_flush_stop = threading.Event()


def _format_log_entry(prefix: str, text: str) -> str:
    return f"\n===== {prefix} {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} =====\n{text}\n"


def _log_flush_once() -> None:
    """把缓冲区内容批量落盘（由后台线程或关键事件同步调用）。"""
    try:
        with _log_buffer_lock:
            if not _log_buffer:
                return
            payload = ''.join(_log_buffer)
            _log_buffer.clear()

        log_dir = _log_dir_for_exe()
        if not log_dir:
            return
        path = os.path.join(log_dir, 'crash.log')
        with open(path, 'a', encoding='utf-8') as f:
            f.write(payload)
    except Exception:
        # 落盘失败时 silent fallback：至少把内容打到 stderr
        try:
            sys.stderr.write("[CRASH-LOG-FLUSH-FAILED]\n")
        except Exception:
            pass


def _log_flush_loop():
    """后台守护线程：按节流间隔批量落盘，避免阻塞 UI 线程。"""
    while not _log_flush_stop.wait(_LOG_FLUSH_INTERVAL):
        _log_flush_once()


def _ensure_flush_thread():
    global _log_flush_thread
    if _log_flush_thread is not None and _log_flush_thread.is_alive():
        return
    _log_flush_stop.clear()
    _log_flush_thread = threading.Thread(
        target=_log_flush_loop, name='CrashLogFlusher', daemon=True)
    _log_flush_thread.start()


def _write_crash_log(prefix: str, text: str) -> None:
    """把崩溃信息写入日志（永不抛异常）。

    v5.46 性能修复：关键事件（未捕获异常/不可捕获异常/正常退出）同步落盘，
    保证进程被杀时日志不丢；诊断埋点则入内存缓冲 + 后台节流落盘，
    消除渲染热路径上的同步文件 I/O。
    """
    try:
        entry = _format_log_entry(prefix, text)

        if prefix in _LOG_CRITICAL_PREFIXES:
            with _log_buffer_lock:
                _log_buffer.append(entry)
            _log_flush_once()
            return

        with _log_buffer_lock:
            _log_buffer.append(entry)
            # 缓冲满则丢弃最旧条目，避免日志风暴无限增长
            if len(_log_buffer) > _LOG_BUFFER_MAX:
                del _log_buffer[:len(_log_buffer) - _LOG_BUFFER_MAX]
                # 已超出上限：立刻落盘一次，防止持续高频时缓冲失效
                over = True
            else:
                over = False
        if over:
            _log_flush_once()
        else:
            _ensure_flush_thread()
    except Exception:
        # 写日志失败时 silent fallback：至少把内容打到 stderr
        try:
            print(f"[CRASH-LOG-WRITE-FAILED] {prefix}: {text}", file=sys.stderr)
        except Exception:
            pass


def _global_exception_hook(exc_type, exc_value, exc_tb):
    """全局异常钩子：捕获所有未处理异常，写盘到 crash.log（不再静默崩溃）。"""
    try:
        err_msg = ''.join(traceback.format_exception(exc_type, exc_value, exc_tb))
        sys.stderr.write(f"[FATAL] 未捕获异常:\n{err_msg}\n")
        sys.stderr.flush()
        _write_crash_log('UNCAUGHT', err_msg)
    except Exception as inner_exc:
        try:
            sys.stderr.write(f"[FATAL] exception hook itself failed: {inner_exc}\n")
        except Exception:
            pass


def _unraisable_hook(unraisable):
    """捕获 sys.unraisable（典型场景：C 回调里的 Python 异常被吞）。"""
    try:
        msg = (f"{unraisable.exc_type.__name__}: {unraisable.exc_value}\n"
               f"  origin: {getattr(unraisable, 'object', '?')}\n"
               f"  source: {getattr(unraisable, 'source', '?')}\n"
               f"  tb: {''.join(traceback.format_exception(unraisable.exc_type, unraisable.exc_value, unraisable.exc_traceback)) if unraisable.exc_traceback else '(none)'}")
        _write_crash_log('UNRAISABLE', msg)
    except Exception:
        pass


sys.excepthook = _global_exception_hook
try:
    sys.unraisablehook = _unraisable_hook  # Python 3.8+
except AttributeError:
    pass

# 进程退出前的「干净退出」标记（区分闪退 vs 正常退出）
import atexit
def _atexit_clean_exit():
    try:
        _write_crash_log('CLEAN_EXIT', f'process exiting cleanly; pid={os.getpid()}\n')
        # v5.46：停掉后台刷盘线程前，把尚未落盘的诊断条目补写一次
        _log_flush_stop.set()
        _log_flush_once()
    except Exception:
        pass
atexit.register(_atexit_clean_exit)


# ── v5.96：窗口化 exe 的 stdout/stderr 安全兜底 ─────────────────────────────
# console=False 打包时，stdout/stderr 可能连接已失效的句柄/管道，退出期
# StreamHandler 清理曾触发 UNRAISABLE（OSError Errno 22 on <stdout>）。
# 换成永不抛错的哑流，杜绝这类 shutdown 期噪声与潜在连锁异常。
class _SilentStream:
    encoding = 'utf-8'

    def write(self, *_args, **_kwargs):
        return 0

    def flush(self):
        return None

    def isatty(self):
        return False


if getattr(sys, 'frozen', False):
    if not isinstance(sys.stdout, _SilentStream):
        sys.stdout = _SilentStream()
    if not isinstance(sys.stderr, _SilentStream):
        sys.stderr = _SilentStream()


# ── Windows 原生崩溃兜底：通过 ctypes 接管 SEH，落盘 .dmp ─────────────────────
# 关键能力：当 matplotlib/PyQt5 的 C 层段错误（如 Win7 QImage blit 越界）直接
# 把进程杀掉时，Python 的 sys.excepthook 根本来不及触发；只有 SEH + MiniDump
# 才能拿到堆栈。下面这段代码必须在 QApplication 之前导入，否则就晚了。
try:
    import ctypes
    from ctypes import wintypes

    if sys.platform == 'win32':
        _MINIDUMP_WRITE_DUMP = None
        try:
            _dbghelp = ctypes.windll.dbghelp
            _MINIDUMP_WRITE_DUMP = _dbghelp.MiniDumpWriteDump
            _MINIDUMP_WRITE_DUMP.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.HANDLE,
                ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ]
            _MINIDUMP_WRITE_DUMP.restype = ctypes.c_uint32

            _kernel32 = ctypes.windll.kernel32

            # ── 增强诊断：把异常地址解析为「模块+偏移」并抓取调用栈 ───────────────
            # 思路（v5.34 新增）：原生崩溃只拿到异常码没用，必须知道是哪个 DLL 的哪
            # 一行出错。GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS)
            # 可由任意地址反查其所属模块 HMODULE，再 GetModuleFileNameW 取路径 →
            # basename 即模块名，偏移 = 地址 - 模块基址。CaptureStackBackTrace 抓
            # 当前线程调用栈，逐帧同样解析为「模块+偏移」。这样用户下次崩溃时 crash.log
            # 直接告诉我们是 Qt5Gui / Qt5Core / _image / ft2font / matplotlib /
            # python38 等哪个模块出错，无需再传 .dmp。
            _GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS = 0x4
            try:
                _kernel32.GetModuleHandleExW.argtypes = [
                    ctypes.c_ulong, ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p)]
                _kernel32.GetModuleHandleExW.restype = ctypes.c_bool
            except Exception:
                pass
            try:
                _kernel32.GetModuleFileNameW.argtypes = [
                    ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong]
                _kernel32.GetModuleFileNameW.restype = ctypes.c_ulong
            except Exception:
                pass
            try:
                _kernel32.CaptureStackBackTrace.argtypes = [
                    ctypes.c_ulong, ctypes.c_ulong,
                    ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_ulong)]
                _kernel32.CaptureStackBackTrace.restype = ctypes.c_ushort
            except Exception:
                pass
            try:
                _kernel32.CreateFileW.argtypes = [
                    ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong,
                    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
                _kernel32.CreateFileW.restype = ctypes.c_void_p
            except Exception:
                pass

            # 常见原生异常码 → 可读名（便于 crash.log 直接看出异常类型）
            _EXCEPTION_CODE_NAMES = {
                0xC0000005: 'EXCEPTION_ACCESS_VIOLATION',
                0xC0000006: 'EXCEPTION_IN_PAGE_ERROR',
                0xC000001D: 'EXCEPTION_ILLEGAL_INSTRUCTION',
                0xC0000025: 'EXCEPTION_NONCONTINUABLE_EXCEPTION',
                0xC0000026: 'EXCEPTION_INVALID_DISPOSITION',
                0xC000008C: 'EXCEPTION_ARRAY_BOUNDS_EXCEEDED',
                0xC000008D: 'EXCEPTION_FLT_DENORMAL_OPERAND',
                0xC000008E: 'EXCEPTION_FLT_DIVIDE_BY_ZERO',
                0xC000008F: 'EXCEPTION_FLT_INEXACT_RESULT',
                0xC0000090: 'EXCEPTION_FLT_INVALID_OPERATION',
                0xC0000091: 'EXCEPTION_FLT_OVERFLOW',
                0xC0000092: 'EXCEPTION_FLT_STACK_CHECK',
                0xC0000093: 'EXCEPTION_FLT_UNDERFLOW',
                0xC0000094: 'EXCEPTION_INT_DIVIDE_BY_ZERO',
                0xC00000FD: 'EXCEPTION_STACK_OVERFLOW',
                0xC0000374: 'STATUS_HEAP_CORRUPTION',
                0xC0000409: 'STATUS_STACK_BUFFER_OVERRUN',
                0x80000003: 'EXCEPTION_BREAKPOINT',
                0x80000004: 'EXCEPTION_SINGLE_STEP',
            }

            def _exception_code_name(code):
                return _EXCEPTION_CODE_NAMES.get(int(code) & 0xFFFFFFFF)

            def _resolve_module(addr):
                """由地址反查所属模块，返回 (模块基名, 模块基址, 偏移)。无法解析返回 (None, addr, 0)。"""
                if not addr:
                    return (None, addr, 0)
                try:
                    hmod = ctypes.c_void_p()
                    if _kernel32.GetModuleHandleExW(
                            _GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS,
                            ctypes.c_void_p(int(addr)),
                            ctypes.byref(hmod)) and hmod.value:
                        buf = ctypes.create_unicode_buffer(1024)
                        _kernel32.GetModuleFileNameW(hmod, buf, 1024)
                        base = int(hmod.value)
                        offset = int(addr) - base
                        name = buf.value or ''
                        short = os.path.basename(name) if name else '0x%X' % base
                        return (short, base, offset)
                except Exception:
                    pass
                return (None, addr, 0)

            def _capture_stack_trace(max_frames=48):
                """用 CaptureStackBackTrace 抓取当前线程调用栈（返回地址列表）。"""
                frames = []
                try:
                    ary = (ctypes.c_void_p * max_frames)()
                    n = _kernel32.CaptureStackBackTrace(0, max_frames, ary, None)
                    n = int(n)
                    frames = [int(ary[i]) for i in range(n)]
                except Exception:
                    pass
                return frames

            EXCEPTION_MAXIMUM_PARAMS = 15  # 定义在 winnt.h

            class _EXCEPTION_RECORD(ctypes.Structure):
                _fields_ = [
                    ('ExceptionCode', wintypes.DWORD),
                    ('ExceptionFlags', wintypes.DWORD),
                    ('ExceptionRecord', ctypes.c_void_p),
                    ('ExceptionAddress', ctypes.c_void_p),
                    ('NumberParameters', wintypes.DWORD),
                    ('ExceptionInformation', ctypes.c_uint32 * EXCEPTION_MAXIMUM_PARAMS),
                ]

            class _MINIDUMP_EXCEPTION_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ('ThreadId', wintypes.DWORD),
                    ('ExceptionPointers', ctypes.c_void_p),
                    ('ClientPointers', wintypes.BOOL),
                ]

            class _MINIDUMP_TYPE:
                MiniDumpWithFullMemory = 0x00000002
                MiniDumpWithDataSegs = 0x00000004
                MiniDumpWithHandleData = 0x00000008
                MiniDumpWithUnloadedModules = 0x00000020
                MiniDumpWithFullMemoryInfo = 0x00000040
                MiniDumpWithThreadInfo = 0x00000100

            LONG = ctypes.c_long
            _EXCEPTION_POINTERS = ctypes.c_void_p

            # 异常码
            EXCEPTION_ACCESS_VIOLATION = 0xC0000005
            EXCEPTION_STACK_OVERFLOW = 0xC00000FD
            EXCEPTION_ILLEGAL_INSTRUCTION = 0xC000001D
            EXCEPTION_INT_DIVIDE_BY_ZERO = 0xC0000094

            # 进程路径
            _proc_handle = _kernel32.GetCurrentProcess()
            _proc_id = _kernel32.GetCurrentProcessId()

            def _seh_handler(exception_code, exception_address=0, exc_ptrs=None):
                """SEH 入口：写增强版 crash.log（含出错模块+偏移与调用栈）+ 落盘 .dmp。

                Args:
                    exception_code: 异常码（如 0xC0000005）。
                    exception_address: 出错指令地址（EXCEPTION_RECORD.ExceptionAddress）。
                    exc_ptrs: EXCEPTION_POINTERS 原始指针，用于把真实异常上下文写进 .dmp。
                """
                try:
                    log_dir = _log_dir_for_exe()
                    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
                    dmp_path = os.path.join(log_dir, f'crash_{_proc_id}_{ts}.dmp')
                    log_path = os.path.join(log_dir, 'crash.log')
                    code_name = _exception_code_name(exception_code)
                    lines = []
                    lines.append(
                        f"NATIVE SEH EXCEPTION 0x{int(exception_code) & 0xFFFFFFFF:08X}"
                        f"{(' (' + code_name + ')') if code_name else ''}")
                    lines.append(f"  timestamp: {ts}")
                    lines.append(f"  pid={_proc_id}")

                    # ── 出错模块 + 偏移（由 ExceptionAddress 反查） ──
                    if exception_address:
                        mod, base, off = _resolve_module(int(exception_address))
                        if mod:
                            lines.append(f"  faulting_address = 0x{int(exception_address):X}")
                            lines.append(
                                f"  faulting_module   = {mod}  (base=0x{base:X}, offset=0x{off:X})")
                        else:
                            lines.append(
                                f"  faulting_address = 0x{int(exception_address):X}  (module not resolved)")
                    else:
                        lines.append("  faulting_address = unknown")

                    # ── 调用栈（每帧解析为 模块+偏移） ──
                    try:
                        frames = _capture_stack_trace()
                        if frames:
                            lines.append(f"  call_stack ({len(frames)} frames):")
                            for i, f in enumerate(frames):
                                m, b, o = _resolve_module(int(f))
                                if m:
                                    lines.append(f"    #{i:02d}  {m}+0x{o:X}   (0x{int(f):X})")
                                else:
                                    lines.append(f"    #{i:02d}  0x{int(f):X}   (module not resolved)")
                        else:
                            lines.append("  call_stack: (empty)")
                    except Exception as st_exc:
                        lines.append(f"  call_stack_error: {st_exc!r}")

                    lines.append(f"  dump: {dmp_path}")
                    msg = "\n".join(lines) + "\n"
                    with open(log_path, 'a', encoding='utf-8') as f:
                        f.write(f"\n===== NATIVE_CRASH {ts} =====\n{msg}\n")

                    # ── 落盘 MiniDump（携带真实异常上下文，便于事后符号化） ──
                    try:
                        out_file = _kernel32.CreateFileW(
                            ctypes.c_wchar_p(dmp_path),
                            0x80000000 | 0x40000000,  # GENERIC_READ | GENERIC_WRITE
                            0,  # no share
                            None,
                            2,  # CREATE_ALWAYS
                            0x80,  # FILE_ATTRIBUTE_NORMAL
                            None,
                        )
                        if out_file and out_file != -1:  # -1 == INVALID_HANDLE_VALUE
                            # 用 MiniDumpWithFullMemory + 其它 flag
                            flags = (_MINIDUMP_TYPE.MiniDumpWithFullMemory
                                     | _MINIDUMP_TYPE.MiniDumpWithDataSegs
                                     | _MINIDUMP_TYPE.MiniDumpWithHandleData
                                     | _MINIDUMP_TYPE.MiniDumpWithThreadInfo
                                     | _MINIDUMP_TYPE.MiniDumpWithUnloadedModules)
                            exception_info = _MINIDUMP_EXCEPTION_INFORMATION()
                            exception_info.ThreadId = _kernel32.GetCurrentThreadId()
                            if exc_ptrs:
                                # 把真实异常指针写进 dump，符号化时能直接定位 faulting IP
                                exception_info.ExceptionPointers = ctypes.c_void_p(int(exc_ptrs))
                                exception_info.ClientPointers = False
                                ex_arg = ctypes.byref(exception_info)
                            else:
                                exception_info.ExceptionPointers = 0
                                exception_info.ClientPointers = False
                                ex_arg = None
                            _MINIDUMP_WRITE_DUMP(_proc_handle, _proc_id, out_file,
                                                 flags, ex_arg, None, None)
                            _kernel32.CloseHandle(out_file)
                    except Exception as dump_exc:
                        try:
                            with open(log_path, 'a', encoding='utf-8') as f:
                                f.write(f"  dump write failed: {dump_exc!r}\n")
                        except Exception:
                            pass
                    # 必须返回 1 让异常被当作已处理，但进程通常会退出
                    return 1  # EXCEPTION_EXECUTE_HANDLER
                except Exception:
                    return 1

            # 注册 SEH：用 SetUnhandledExceptionFilter（WinXP+/全通用）
            try:
                SetUnhandledExceptionFilter = _kernel32.SetUnhandledExceptionFilter
                SetUnhandledExceptionFilter.argtypes = [ctypes.c_void_p]
                SetUnhandledExceptionFilter.restype = ctypes.c_void_p

                SEH_HANDLER_TYPE = ctypes.WINFUNCTYPE(LONG, _EXCEPTION_POINTERS)

                def _seh_trampoline(exc_ptrs):
                    """SEH 分派入口：从 EXCEPTION_POINTERS 解析异常码与出错地址。"""
                    code = 0
                    addr = 0
                    if exc_ptrs:
                        try:
                            # EXCEPTION_POINTERS = { PEXCEPTION_RECORD; PCONTEXT; }
                            record_ptr = ctypes.c_void_p.from_address(int(exc_ptrs)).value
                            if record_ptr:
                                # EXCEPTION_RECORD 布局（winnt.h）：
                                #   +0  DWORD  ExceptionCode
                                #   +4  DWORD  ExceptionFlags
                                #   +8  PVOID  ExceptionRecord
                                #   +12 PVOID  ExceptionAddress  ← 出错指令地址
                                code = ctypes.c_uint32.from_address(record_ptr).value
                                addr = ctypes.c_void_p.from_address(record_ptr + 12).value
                        except Exception:
                            code = 0
                            addr = 0
                    return _seh_handler(code, addr, exc_ptrs)

                _seh_c = SEH_HANDLER_TYPE(_seh_trampoline)
                _seh_c_addr = ctypes.cast(_seh_c, ctypes.c_void_p).value
                prev = SetUnhandledExceptionFilter(_seh_c_addr)
                _write_crash_log('SEH_INSTALLED',
                                 f'SetUnhandledExceptionFilter registered, '
                                 f'addr=0x{_seh_c_addr:X}, prev=0x{prev or 0:X}\n')

                # 注意：这里【刻意不】使用 AddVectoredExceptionHandler(CALL_FIRST)。
                # 该 API 会在「每一次 first-chance 异常」(含 Python/Qt 内部可自行恢复的
                # 良性异常) 时被首个调用，若处理函数对其一律返回 EXCEPTION_EXECUTE_HANDLER(1)
                # 会打断正常的异常恢复流程，导致进程在启动/首绘时无故退出 (v5.31 的回归)。
                # SetUnhandledExceptionFilter 是 last-chance 兜底，只在真正无人处理的
                # 原生崩溃时触发，既能拿到 MiniDump 又不会干扰正常异常流，已足够。
            except Exception as seh_set_exc:
                _write_crash_log('SEH_FAILED', f'SetUnhandledExceptionFilter failed: {seh_set_exc}\n')
        except Exception as load_exc:
            _write_crash_log('DBGHELP_LOAD_FAILED', f'failed to load dbghelp: {load_exc}\n')
except Exception:
    # ctypes 不可用就静默忽略（理论上在 Windows 打包环境必成功）
    pass


# ── Qt 消息钩子：捕获 qFatal/qCritical/qWarning（静默崩溃的决定性取证手段） ──
# 关键：v5.34 发现 Win7 上「开始预测」后进程静默消失、却无任何 NATIVE_CRASH/UNCAUGHT
# 记录 —— 说明崩溃绕过了 SetUnhandledExceptionFilter。头号嫌疑是 Qt 的 qFatal：
# Qt 的 qFatal 默认行为是 abort()（或 _exit 1），根本不走 SEH；常见诱因如
# 「Cannot create children for a parent that is in a different thread」「QWidget:
# Must construct a QApplication before a QWidget」「QPainter::begin: Paint device
# returned engine == 0」。下面把 Qt 所有消息（尤其 FATAL/CRITICAL）写进 crash.log，
# 这样下次静默崩溃时日志里会留下 qFatal 的罪证文字，一锤定音。
def _qt_message_handler(msg_type, context, msg: str) -> None:
    try:
        _names = {
            QtMsgType.QtDebugMsg: 'DEBUG',
            QtMsgType.QtInfoMsg: 'INFO',
            QtMsgType.QtWarningMsg: 'WARNING',
            QtMsgType.QtCriticalMsg: 'CRITICAL',
            QtMsgType.QtFatalMsg: 'FATAL',
            QtMsgType.QtSystemMsg: 'SYSTEM',
        }
        level = _names.get(msg_type, 'UNKNOWN')
        ctx = ''
        try:
            if context and context.file:
                ctx = f'  [Qt file={context.file} line={context.line} func={context.function}]'
        except Exception:
            pass
        _write_crash_log('QT_MSG', f'[{level}] {msg}{ctx}\n')
        if msg_type == QtMsgType.QtFatalMsg:
            # qFatal 在返回后会由 Qt 默认行为 abort()，我们已在上面同步落盘；
            # 这里再补一段 Python 栈（若此刻仍在 Python 调用帧里），便于定位触发点。
            try:
                import traceback as _tb
                _write_crash_log('QT_FATAL', 'qFatal triggered; process will now abort.\n'
                                 + ''.join(_tb.format_stack()))
            except Exception:
                pass
    except Exception:
        pass
    # 注意：不要拦截 Qt 的后续默认行为（qFatal 仍会 abort 退出），这样进程确实退出。


# ── Win7 环境诊断日志（启动时记录） ────────────────────────────────────────
def _log_win7_diagnostics() -> None:
    """记录 OS/Python/Qt/matplotlib 版本以及设备像素比，便于 Win7 排查。"""
    try:
        from datetime import datetime as _dt
        info = []
        info.append(f"timestamp: {_dt.now().isoformat()}")
        try:
            info.append(f"sys.platform: {sys.platform}")
        except Exception: pass
        try:
            import platform as _plat
            info.append(f"platform.release: {_plat.release()}; platform.version: {_plat.version()}")
        except Exception: pass
        info.append(f"Python: {sys.version.split()[0]}")
        try:
            import PyQt5
            from PyQt5.QtCore import QT_VERSION_STR, PYQT_VERSION_STR
            info.append(f"Qt: {QT_VERSION_STR}; PyQt5: {PYQT_VERSION_STR}")
        except Exception as exc:
            info.append(f"PyQt5 import failed: {exc}")
        try:
            import matplotlib
            info.append(f"matplotlib: {matplotlib.__version__}")
        except Exception:
            pass
        try:
            from PyQt5.QtWidgets import QApplication
            app = QApplication.instance()
            if app:
                # devicePixelRatio 与 devicePixelRatioF
                for screen in app.screens():
                    info.append(f"screen name={screen.name()} dpr={screen.devicePixelRatio()} dprF={screen.devicePixelRatioF()} geom={screen.geometry()}")
                    break
        except Exception:
            pass
        try:
            info.append(f"sys.executable: {sys.executable}")
            info.append(f"sys.frozen: {getattr(sys, 'frozen', False)}")
        except Exception:
            pass
        info.append(f"sys.argv: {sys.argv}")
        _write_crash_log('STARTUP_DIAG', '\n'.join(info))
    except Exception:
        pass

# 添加src目录到路径（打包后和开发时均适用）
if getattr(sys, 'frozen', False):
    # 打包后的情况
    base_path = sys._MEIPASS if hasattr(sys, '_MEIPASS') else os.path.dirname(sys.executable)
    src_path = os.path.join(base_path, 'src')
else:
    # 开发时的情况
    src_path = os.path.dirname(os.path.abspath(__file__))

if src_path not in sys.path:
    sys.path.insert(0, src_path)

# 确保当前目录也在路径中（用于相对导入）
current_dir = os.path.dirname(os.path.abspath(__file__))
if current_dir not in sys.path:
    sys.path.insert(0, current_dir)

from PyQt5.QtWidgets import QApplication, QDialog
from PyQt5.QtGui import QFont, QColor, QPalette
from PyQt5.QtCore import QTimer, Qt, QtMsgType, qInstallMessageHandler, QThread, pyqtSignal

from main_window import LoginDialog, MainWindow
from multi_account_api import GZMultiAccountClient
from config import BUILTIN_ACCOUNTS


# 全局窗口引用（防止GC）
_main_window = None
_login_dialog = None
_login_worker = None  # v5.38: 后台登录线程引用（防止 QThread 运行时被析构而 qFatal）


class LoginWorker(QThread):
    """后台登录线程（v5.38 性能优化）。

    原实现把 multi_client.login_all()（5 个账户逐个登录 + time.sleep(0.5) 的
    串行网络请求）直接跑在主线程，登录期间 UI 完全卡死。现在移入后台线程，
    进度与结果通过 pyqtSignal 桥接回主线程更新登录对话框，绝不跨线程直接
    调用 Qt 控件。

    v5.44：新增人工滑块兜底的跨线程桥接。
    滑块自动求解失败时，login() 会调用本类提供的 ``trail_provider``，
    它必须**在 GUI 主线程**创建 SliderDialog。实现方式：
      后台线程 emit ``slider_requested`` → 主线程槽函数弹出模态对话框 →
      结果写入共享变量并置位 Event → 后线���的局部 QEventLoop 退出并读取。
    局部事件循环只阻塞本后台线程，主线程始终在处理事件，因此不会死锁；
    对话框关闭（取消/确认）都会走到 finally 分支唤醒等待方。
    """

    progress = pyqtSignal(str)          # 登录进度消息
    login_finished = pyqtSignal(dict)   # 登录结果 dict
    slider_requested = pyqtSignal(str)  # 请求主线程弹出滑块对话框（参数=企业名）

    # 人工滑块单次等待上限（秒）。超时后放弃，避免用户离开导致线程永久阻塞
    SLIDER_DIALOG_TIMEOUT = 300

    def __init__(self, multi_client, parent=None):
        super().__init__(parent)
        self._multi_client = multi_client
        # 跨线程共享的结果槽（后台线程写、主线程读，通过 Event 保证可见性）
        self._slider_result = None
        self._slider_done = threading.Event()

    # ── 人工滑块跨线程桥接 ────────────────────────────────────────────────
    def _on_slider_requested(self, account_name):
        """
        主线程槽函数：弹出 SliderDialog 并回传结果。

        该函数运行在 GUI 主线程（由 Qt 队列连接保证），
        因此可以安全地创建并显示 Qt 控件。
        """
        try:
            from slider_dialog import SliderDialog
            from slider_solver import fetch_slider_images

            # 复用后台线程已建好的会话拉图，保证 Session Cookie 一致
            client = self._multi_client.clients.get(account_name)
            if client is not None:
                bg_pil, sl_pil = fetch_slider_images(client.session)
            else:
                bg_pil = sl_pil = None

            if bg_pil is None or sl_pil is None:
                print(">>> 无法获取滑块图片（缺少会话）")
                self._slider_result = None
                return

            dialog = SliderDialog(background_pil=bg_pil, slider_pil=sl_pil,
                                  account_name=account_name, parent=_login_dialog)
            if dialog.exec_() == QDialog.Accepted:
                self._slider_result = dialog.get_trail()
                print(f">>> 用户拖动滑块得到偏移量: {self._slider_result}")
            else:
                self._slider_result = None
                print(">>> 用户取消滑块验证")
        except Exception as e:
            print(f">>> 滑块对话框异常: {e}")
            self._slider_result = None
        finally:
            # 无论成功/取消/异常都必须唤醒等待方，否则后台线程会一直阻塞
            self._slider_done.set()

    def request_trail(self, account_name):
        """
        供 login() 在后台线程调用：请求主线程弹窗并等待用户拖动结果。

        Returns:
            int  —— 用户拖动得到的偏移量
            None —— 用户取消 / 超时 / 弹窗异常
        """
        self._slider_result = None
        self._slider_done.clear()
        # 队列连接到主线程（自动跨线程投递）
        self.slider_requested.emit(account_name)

        from PyQt5.QtCore import QEventLoop
        loop = QEventLoop()
        # 事件循环退出条件由 _slider_done 驱动；超时兜底防止永久阻塞
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(self.SLIDER_DIALOG_TIMEOUT * 1000)
        self._slider_done.connect(loop.quit)  # type: ignore[arg-type]

        loop.exec_()
        try:
            timer.stop()
            self._slider_done.disconnect(loop.quit)  # type: ignore[arg-type]
        except Exception:
            pass
        return self._slider_result

    def run(self):
        """后台执行 login_all，进度/结果通过信号回主线程"""
        try:
            result = self._multi_client.login_all(
                progress_callback=self.progress.emit,
                trail_provider=self.request_trail
            )
            self.login_finished.emit(result)
        except Exception as e:
            print(f">>> 登录线程异常: {e}")
            import traceback
            traceback.print_exc()
            self.login_finished.emit({
                "success": False,
                "message": f"登录失败: {str(e)}",
                "success_count": 0,
                "fail_count": 0,
                "total": 0,
            })


def main():
    global _main_window, _login_dialog

    # 必须在创建QApplication之前设置WebEngine的属性
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)

    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    app.setFont(QFont("Microsoft YaHei", 9))
    app.setPalette(_dark_palette())

    # v5.96 关键修复：托盘后台应用的静默退出缺陷。
    # Qt 默认 quitOnLastWindowClosed=True——主窗口藏进托盘后处于「不可见」，
    # 此时最后一个可见窗口（任意对话框/引导窗）被关闭，整个进程就静默退出，
    # 后台监测无声消失（用户感知为「闪退」）。后台软件只允许经托盘菜单退出。
    app.setQuitOnLastWindowClosed(False)

    def _on_last_window_closed():
        _write_crash_log(
            'EXIT_WATCH',
            'last visible window closed — v5.96 guard keeps app alive in tray\n')

    try:
        app.lastWindowClosed.connect(_on_last_window_closed)
    except Exception:
        pass

    # 启动后立即记录 Win7 环境诊断（必须在 QApplication 创建后调用）
    _log_win7_diagnostics()

    # 安装 Qt 消息钩子：把 qFatal/qCritical 等写进 crash.log（静默崩溃取证）
    try:
        qInstallMessageHandler(_qt_message_handler)
        _write_crash_log('QT_MSG_HANDLER_INSTALLED', 'qInstallMessageHandler set\n')
    except Exception:
        pass

    # 判断版本
    version = _get_version()

    # 显示登录对话框
    _login_dialog = LoginDialog(version=version)

    # 显示登录对话框后执行多账户登录（v5.38: 登录移入后台线程，UI 不再卡死）
    def do_multi_account_login():
        global _main_window, _login_dialog, _login_worker

        try:
            print(">>> 开始登录流程...")

            # 防止重复点击：上一次登录线程仍在运行则忽略
            if _login_worker is not None:
                try:
                    if _login_worker.isRunning():
                        print(">>> 登录线程已在运行，忽略重复点击")
                        return
                except RuntimeError:
                    _login_worker = None

            # 创建多账户客户端并添加账户
            # v5.54：从本地配置 load_accounts() 载入（已被登录对话框的
            # 「保存账号修改」更新），而非硬编码 BUILTIN_ACCOUNTS，
            # 这样登录前修改的企业名称/密码才会真正生效。
            multi_client = GZMultiAccountClient()
            from account_manager import load_accounts as _load_accounts
            _cfg_accounts = _load_accounts()
            # v5.97: 账号/密码为空的无效账户直接跳过，不进入登录列表（记日志提示）
            for account in _cfg_accounts:
                if not account.get('name') or not account.get('password'):
                    print(f">>> [v5.97] 跳过无效账户（账号/密码为空）: {account.get('name', '(未命名)')}")
                    continue
                multi_client.add_account(account['name'], account['password'])
            print(f">>> 已添加 {len(multi_client.accounts)} 个账户（来自本地配置）")

            # 登录所有账户（v5.38: 后台线程执行，不阻塞主线程）
            _login_dialog.login_btn.setEnabled(False)
            print(">>> 开始登录所有账户（后台线程）...")

            def _on_login_progress(msg):
                # 主线程更新登录进度（信号已桥接回主线程）
                _login_dialog.set_login_progress(msg)

            def _on_login_finished(result):
                print(f">>> 登录结果: {result}")
                # 注意：这里不能把 _login_worker 置 None（线程可能尚未结束，
                # 提前丢引用会让 QThread 运行时被析构而 qFatal），统一交给
                # _on_login_worker_finished 在 finished 信号里清理。

                # 打印每个失败账号的失败原因（保留调试信息）
                if result.get('fail_count', 0) > 0:
                    for _uname, _res in result.get('details', {}).items():
                        if not _res.get('success'):
                            print(f">>> 账号登录失败 [{_uname}]: {_res.get('message')}")

                # 若存在被服务端锁定（haslock）的失败账号，在结果消息中追加提示
                _has_locked = any(
                    (not _res.get('success')) and _res.get('lock_type') == 'haslock'
                    for _res in result.get('details', {}).values()
                )
                _result_msg = result.get('message', '')
                if _has_locked:
                    # v5.97: 修正误导文案——haslock 已在等待90秒后重试一次且仍锁即停止，
                    # 不存在"稍后自动重试"；继续自动重试只会延长服务端锁定。
                    _result_msg = _result_msg + "部分账号因服务端锁定未登录，已停止自动重试。请到网页端登录一次该账号解锁后，再点击「重新登录」"

                # v5.68: 汇总「密码错误需核实」的账号，单独提示用户去修改，
                # 避免散落在进度里被忽略（这些账号本次已跳过登录，不再反复尝试）。
                _bad_pwd_names = [
                    _bpu for _bpu, _bres in result.get('details', {}).items()
                    if _bres.get('need_password_check')
                ]
                if _bad_pwd_names:
                    _result_msg = (
                        _result_msg
                        + " 以下账号密码错误，请核实后在登录界面前双击「密码」列修改后重试："
                        + "、".join(_bad_pwd_names)
                    )

                # v5.97: 汇总「凭据为空已跳过」与「连续失败达上限已停登」的账号，
                # 明确告知用户原因与恢复方法，替代无声的反复重试。
                _invalid_names = [
                    _iu for _iu, _ires in result.get('details', {}).items()
                    if _ires.get('invalid_credentials')
                ]
                if _invalid_names:
                    _result_msg = (
                        _result_msg
                        + " 以下账户账号/密码为空，已跳过登录（请在登录表格双击补全，或在账户管理中删除）："
                        + "、".join(_invalid_names)
                    )
                _disabled_names = [
                    _du for _du, _dres in result.get('details', {}).items()
                    if _dres.get('login_disabled')
                ]
                if _disabled_names:
                    from multi_account_api import MAX_LOGIN_FAILURES as _MAX_FAILS
                    _result_msg = (
                        _result_msg
                        + f" 以下账户连续登录失败达上限({_MAX_FAILS}次)，已停止自动登录"
                          "（修改密码保存后自动恢复）："
                        + "、".join(_disabled_names)
                    )

                if result.get('success'):
                    _login_dialog.set_login_result(True, _result_msg)
                    print(">>> 登录成功，准备显示主窗口...")

                    # 延迟1秒后显示主窗口
                    def show_main_window():
                        global _main_window
                        try:
                            print(">>> 隐藏登录对话框...")
                            _login_dialog.hide()
                            print(">>> 创建主窗口...")
                            _main_window = MainWindow(multi_client)
                            if '--tray' in sys.argv:
                                # 开机自启：登录后直接后台运行，不弹窗
                                _main_window.hide()
                            else:
                                print(">>> 显示主窗口...")
                                _main_window.show()
                                print(">>> 主窗口已显示")

                            # v5.54：版本变化自动弹出「更新变化介绍」（一次性）
                            # v5.91：--tray 后台静默启动不弹
                            try:
                                if '--tray' not in sys.argv:
                                    _main_window._maybe_show_changelog_on_startup()
                            except Exception as e:
                                print(f"[WARN] 启动更新介绍检查失败: {e}")

                            # 首次启动教学引导：延迟触发，等主窗口布局稳定后展示遮罩
                            try:
                                from user_data_manager import is_first_run
                                if '--tray' not in sys.argv and is_first_run():
                                    QTimer.singleShot(800, _main_window.start_onboarding)
                            except Exception:
                                pass
                        except Exception as e:
                            print(f">>> 创建主窗口失败: {e}")
                            import traceback
                            traceback.print_exc()
                            _login_dialog.show()
                            _login_dialog.set_login_result(False, f"创建窗口失败: {str(e)}")
                            _login_dialog.login_btn.setEnabled(True)

                    QTimer.singleShot(1000, show_main_window)
                else:
                    _login_dialog.set_login_result(False, _result_msg)
                    _login_dialog.login_btn.setEnabled(True)
                    print(">>> 登录失败")

            def _on_login_worker_finished():
                # 线程已结束：安全释放全局引用 + deleteLater（析构安全）
                global _login_worker
                w = _login_worker
                _login_worker = None
                if w is not None:
                    try:
                        w.deleteLater()
                    except Exception:
                        pass

            _login_worker = LoginWorker(multi_client)
            _login_worker.progress.connect(_on_login_progress)
            _login_worker.login_finished.connect(_on_login_finished)
            _login_worker.finished.connect(_on_login_worker_finished)
            _login_worker.start()
            print(">>> 登录线程已启动")

        except Exception as e:
            print(f">>> 登录过程发生错误: {e}")
            import traceback
            traceback.print_exc()
            _login_dialog.set_login_result(False, f"登录失败: {str(e)}")
            _login_dialog.login_btn.setEnabled(True)

    # 连接登录按钮到多账户登录
    # 先断开之前的连接（如果有的话），避免重复连接
    try:
        _login_dialog.login_btn.clicked.disconnect()
    except Exception:
        pass  # 没有连接可以忽略
    
    _login_dialog.login_btn.clicked.connect(do_multi_account_login)
    if '--tray' in sys.argv:
        # 开机自启：无需人工点登录，自动登录并隐藏到托盘
        QTimer.singleShot(500, do_multi_account_login)
    else:
        _login_dialog.show()
    print(">>> 登录对话框已显示")

    sys.exit(app.exec())


def _get_version() -> int:
    """根据程序名判断版本 (v1/v2/v3)"""
    name = os.path.basename(
        sys.executable if getattr(sys, 'frozen', False) else sys.argv[0]
    ).lower()
    if 'v2' in name or 'version2' in name:
        return 2
    if 'v3' in name or 'version3' in name:
        return 3
    return 1   # 默认版本一


def _dark_palette() -> QPalette:
    """暗色主题调色板"""
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window,          QColor(13, 17, 23))
    p.setColor(QPalette.ColorRole.WindowText,       QColor(230, 237, 243))
    p.setColor(QPalette.ColorRole.Base,             QColor(22, 27, 34))
    p.setColor(QPalette.ColorRole.AlternateBase,    QColor(33, 38, 45))
    p.setColor(QPalette.ColorRole.ToolTipBase,      QColor(230, 237, 243))
    p.setColor(QPalette.ColorRole.ToolTipText,      QColor(230, 237, 243))
    p.setColor(QPalette.ColorRole.Text,             QColor(230, 237, 243))
    p.setColor(QPalette.ColorRole.Button,           QColor(33, 38, 45))
    p.setColor(QPalette.ColorRole.ButtonText,       QColor(230, 237, 243))
    p.setColor(QPalette.ColorRole.BrightText,       QColor(248, 81,  73))
    p.setColor(QPalette.ColorRole.Link,             QColor(88, 166, 255))
    p.setColor(QPalette.ColorRole.Highlight,        QColor(88, 166, 255))
    p.setColor(QPalette.ColorRole.HighlightedText,  QColor(13, 17, 23))
    return p


if __name__ == '__main__':
    main()
