import ctypes
import platform
import sys
from ..capture import capture_capabilities


def system_report() -> dict:
    report = capture_capabilities()
    report.update({'os':platform.platform(),'python':platform.python_version(),'architecture':platform.machine(),'cpu_model':platform.processor() or '未知，不假设性能'})
    if sys.platform=='win32':
        user = ctypes.WinDLL('user32',use_last_error=True)
        report['apis'] = {name:hasattr(user,name) for name in ('SetWindowDisplayAffinity','GetWindowDisplayAffinity','GetWindowLongPtrW','SetWindowLongPtrW','SetProcessDpiAwarenessContext')}
    return report
