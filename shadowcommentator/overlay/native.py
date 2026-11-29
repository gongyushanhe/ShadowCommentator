"""Small, pointer-safe Win32 boundary. No capture, injection or process memory access."""
import ctypes
from ctypes import wintypes
import os
import sys

OVERLAY_STYLES = 0x08000000 | 0x20 | 0x80000 | 0x80
COLOR_KEY = 0x030201  # COLORREF for RGB(1, 2, 3)


def user_api():
    user = ctypes.WinDLL('user32', use_last_error=True)
    signatures = {
        'IsWindow': ([wintypes.HWND], wintypes.BOOL),
        'GetAncestor': ([wintypes.HWND, wintypes.UINT], wintypes.HWND),
        'GetWindowThreadProcessId': ([wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
        'GetWindowLongPtrW': ([wintypes.HWND, ctypes.c_int], ctypes.c_ssize_t),
        'SetWindowLongPtrW': ([wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t),
        'SetWindowPos': ([wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, ctypes.c_int, wintypes.UINT], wintypes.BOOL),
        'SetWindowDisplayAffinity': ([wintypes.HWND, wintypes.DWORD], wintypes.BOOL),
        'GetWindowDisplayAffinity': ([wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
        'SetLayeredWindowAttributes': ([wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD], wintypes.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(user, name)
        function.argtypes, function.restype = arguments, result
    return user


def context(hwnd: int, user=None) -> dict:
    user = user or user_api()
    pid = wintypes.DWORD()
    thread = user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentThreadId.restype = wintypes.DWORD
    dwm = ctypes.WinDLL('dwmapi', use_last_error=True)
    dwm.DwmIsCompositionEnabled.argtypes = [ctypes.POINTER(wintypes.BOOL)]
    dwm.DwmIsCompositionEnabled.restype = wintypes.LONG
    composing = wintypes.BOOL()
    hr = dwm.DwmIsCompositionEnabled(ctypes.byref(composing))
    root = int(user.GetAncestor(hwnd, 2) or 0)
    return {'hwnd': hwnd, 'valid': bool(user.IsWindow(hwnd)), 'window_pid': pid.value,
            'current_pid': os.getpid(), 'owned_by_process': pid.value == os.getpid(),
            'root_hwnd': root, 'top_level': root == hwnd, 'window_thread': int(thread),
            'calling_thread': int(kernel.GetCurrentThreadId()),
            'windows_build': sys.getwindowsversion().build,
            'styles': hex(user.GetWindowLongPtrW(hwnd, -20)),
            'dwm_hresult': int(hr), 'dwm_composing': bool(composing.value) if hr == 0 else None}


def affinity(hwnd: int, mode=0x11, user=None) -> dict:
    """Read last-error immediately, before *any* additional native call."""
    user = user or user_api()
    ctypes.set_last_error(0)
    success = bool(user.SetWindowDisplayAffinity(hwnd, mode))
    error = ctypes.get_last_error()
    value = wintypes.DWORD()
    ctypes.set_last_error(0)
    read = bool(user.GetWindowDisplayAffinity(hwnd, ctypes.byref(value)))
    read_error = ctypes.get_last_error()
    return {'requested_affinity': mode, 'set_ok': success, 'set_error': error,
            'get_ok': read, 'get_error': read_error, 'read_affinity': value.value if read else None,
            'api_confirmed': bool(success and read and value.value == mode)}


def configure(hwnd: int, *, colorkey=False, opacity=100, exclude_from_capture=True) -> dict:
    user = user_api()
    before = user.GetWindowLongPtrW(hwnd, -20)
    ctypes.set_last_error(0)
    result = user.SetWindowLongPtrW(hwnd, -20, before | OVERLAY_STYLES)
    style_error = ctypes.get_last_error()
    if not result and style_error:
        raise ctypes.WinError(style_error)
    positioned = bool(user.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0,
                                        0x1 | 0x2 | 0x10 | 0x20))
    layer = None
    if colorkey:
        ctypes.set_last_error(0)
        layer_ok = bool(user.SetLayeredWindowAttributes(hwnd, COLOR_KEY,
                                    round(max(10, min(100, opacity)) * 255 / 100), 3))
        layer_error = ctypes.get_last_error()
        layer = {'ok': layer_ok, 'error': layer_error}
    details = context(hwnd, user)
    if not exclude_from_capture:
        capture = affinity(hwnd, mode=0, user=user)
    elif details['windows_build'] < 19041:
        capture = {'api_confirmed': False, 'set_ok': False, 'set_error': None,
                   'read_affinity': None, 'reason': 'WDA_EXCLUDEFROMCAPTURE requires Windows 10 build 19041+'}
    elif not (details['valid'] and details['owned_by_process'] and details['top_level']
              and details['dwm_composing'] and details['window_thread'] == details['calling_thread']):
        capture = {'api_confirmed': False, 'set_ok': False, 'set_error': None,
                   'read_affinity': None, 'reason': 'Window/DWM/thread prerequisites not satisfied'}
    else:
        capture = affinity(hwnd, user=user)
    details.update({'topmost': positioned,
                    'click_through_style': (user.GetWindowLongPtrW(hwnd, -20) & OVERLAY_STYLES) == OVERLAY_STYLES,
                    'layered_attributes': layer, 'affinity': capture,
                    'exclusion_requested': bool(exclude_from_capture),
                    'streaming_visible': bool(not exclude_from_capture and capture['api_confirmed'] and (not colorkey or layer['ok'])),
                    'exclude_from_capture': bool(exclude_from_capture and capture['api_confirmed'] and (not colorkey or layer['ok'])),
                    'exclude_error': capture.get('set_error'), 'pixel_verified': False})
    return details
