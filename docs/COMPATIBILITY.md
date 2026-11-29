# 兼容性与实现边界

目标：Windows 10 64 位，建议 22H2 build 19045，Python 3.11。开发机实测 Windows 10 build 19045，NVIDIA RTX 4060 Ti 16GB；未据此假定 CPU 性能。

## 依赖用途与来源

- PySide6 / Qt 6.10：原生面板、透明独立窗口、定时绘制。Qt 官方列出 Windows 10 1809+ x64 支持：https://doc.qt.io/qt-6.10/windows.html
- MSS：成熟的 Windows 屏幕截图后备实现。只捕获可见桌面上的目标区域；目标被遮挡时也会捕获遮挡物，最小化时不应进行推理。https://github.com/BoboTiG/python-mss
- NumPy / OpenCV：缩放、JPEG编码、ROI、变化检测。第二阶段因windows-capture依赖opencv-python，在项目venv将headless换为同版本4.14.0.94标准包；没有并存两套cv2，pip check通过。
- windows-capture 2.0.1：成熟Rust原生WGC封装，发布wheel支持精确window_hwnd，不使用标题模糊匹配；Windows x64、Python>=3.9。项目使用3.11和Win10 19045实测；可选Win11会话属性不在Win10请求。官方源码：https://github.com/NiiightmareXD/windows-capture ，发布：https://pypi.org/project/windows-capture/2.0.1/
- HTTPX：异步访问本地 Ollama；禁用代理与重定向，只允许 loopback。
- Pydantic：配置及模型输出校验。Ollama 的 `format` 接受 JSON Schema；REST 图像使用 base64：https://docs.ollama.com/capabilities/structured-outputs 、https://docs.ollama.com/capabilities/vision
- nvidia-ml-py：NVIDIA 官方 NVML Python 绑定，读取利用率及总专用显存；失败时显示不可用，不估算游戏 FPS。
- SQLite：Python 自带本地数据库；不需要服务端或账号。

实际安装版本见 requirements-lock.txt。项目虚拟环境和数据不与其它游戏项目共用。

## Windows API

WGC 窗口互操作接口 `CreateForWindow` 需要 Windows 10 1903/build 18362：https://learn.microsoft.com/en-us/windows/win32/api/windows.graphics.capture.interop/nf-windows-graphics-capture-interop-igraphicscaptureiteminterop-createforwindow

第二阶段已接入完整WGC provider：版本门禁、原生IsSupported、会话准备、首帧分别记录；wgc_runtime_verified只有实际收到有效帧才为true。固定共享内存最新槽、spawn子进程隔离、有限握手/首帧/关闭期限；MSS安全回退继续保留。实际Win10靶窗捕获成功证据见artifacts/wgc-probe.json。

覆盖层结合Qt输入透明标志和Win32扩展窗口样式。WDA_EXCLUDEFROMCAPTURE从Win10 2004/build19041起支持，旧版本不冒充生效。逐像素透明失败时兼容颜色键layered路径，立即记录LastError并独立读回，记录HWND/PID/顶层/线程/DWM/生命周期。当前机API和MSS像素对照通过，但不保证所有截图程序或其它系统环境：https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowdisplayaffinity

优先支持窗口化和无边框窗口化。独占全屏可能绕过桌面合成，无法承诺显示覆盖层。软件不注入、不读内存、不控制游戏。
