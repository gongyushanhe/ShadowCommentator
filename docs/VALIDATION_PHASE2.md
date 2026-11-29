# 第二阶段增量验收报告

日期：2026-11-16，Asia/Shanghai。唯一工程目录：`H:\测试着玩\AI陪玩\ShadowCommentator`。在现有项目上修改，没有另建项目或替换正常业务模块。独立 Reviewer 最终结论：**PASS（当前环境可验证范围）**。

## 环境与依赖

实际Windows10 x64 build19045，项目Python3.11、Qt6.10.3、RTX4060Ti16GB。新增项目依赖windows-capture2.0.1（Rust原生WGC封装，发布wheel实际具有window_hwnd参数）。因其依赖opencv-python，将项目venv中的opencv-python-headless4.14.0.94换为同版本标准包，未并存两套cv2，未安装全局能力。版本锁定见requirements-lock.txt。

新配置默认已安装的qwen3-vl:2b-instruct，保留用户原配置和4B选择；没有下载、升级或替换大模型。

## 实际结果

| 验证 | 结果与边界 |
|---|---|
| 自动化回归 | 原33项保留，新增25项；58 passed，最终约3.19秒 |
| 编译/依赖 | compileall通过；pip check无冲突 |
| 原生GUI | --demo/--smoke-seconds正常启动、显示、截图、退出；Reviewer目视无布局回退 |
| WGC Windows10运行 | 精确HWND目标、原生IsSupported与会话准备成功，收到有效帧后才标runtime_verified |
| WGC遮挡隔离 | 阶段切换0.2秒后的新帧；MSS实际看见蓝色遮挡窗，WGC同时仍返回绿色目标 |
| 窗口状态 | resize准确640×380；最小化稳定期16次检查0条可消费帧；恢复后取得新鲜绿色帧 |
| 停止 | 独立探针约0.063秒停止，running=false/latest=None；有停止、超时和旧排队请求回归测试 |
| 排除API | 原Qt逐像素透明真实error8；颜色键layered兼容路径Set成功且Get读回0x11 |
| 排除像素 | WDA_NONE红标记10000像素；0x11后红0、底层绿色100%；背景透明通过 |
| 50%不透明度 | 实际与预期平均BGR均[20,80,140]，像素对照通过 |
| B/C调度 | B停止捕获并取消旧观察，不运行推理；B→C立即开始可启动；旧启动在停止后不复活 |
| 真实性能工具 | mode/measurement_id分段、实际HTTP请求尝试计数、观察/评论耗时、GPU/显存、后端与捕获状态；游戏FPS无可靠来源时留空 |
| 本地模型 | 合成图真实观察合法UNKNOWN/置信度0；显式模拟事件生成中文评论；无真实记忆写入 |
| 输入穿透 | 自动探针无法取得前台资格，UNVERIFIED、未注入输入；不宣称游戏操作通过 |

探针仅创建自己的合成窗口，截图在内存中统计，不保存用户屏幕画面。保存的PNG为明确请求的本软件面板图。

## 排除失败根因与修复

矩阵诊断对比普通Qt窗口、无边框、常量alpha layered、逐像素透明及真实Overlay。所有HWND有效、本进程、顶层、GUI同线程，DWM=true，隐藏创建/显示/延迟阶段结论一致。普通及常量透明路径成功；当前Qt逐像素透明路径返回真实错误8，WDA_MONITOR也失败。因此不是无效HWND、其它进程、未到创建时机或输入透明标志的问题。

保留原渲染为首选，失败后在隐藏状态受控重建一次HWND，使用颜色键layered透明背景和全局alpha。保留不激活、穿透、置顶、轨道、字体与实时透明度。API失败或读回不匹配不会标成功；兼容路径也失败时恢复原渲染。

完整记录每次调用的HWND/PID/root/线程/Build/DWM/Qt生命周期、即时LastError与独立读回；避免后续API覆盖错误码。WinIdChange清除旧状态后重新检查。`exclude_from_capture`表示本窗口本次API设置及读回成功，不等于自动执行过像素实验；像素通过单独记录在探针的pixel_verified中，不混淆二者。

架构优先按指定窗口WGC隔离弹幕；MSS/显示器捕获未获得本次API确认时直接阻断，不将不安全桌面送回模型。排除标志不保存，从磁盘写true不会生效。

## 模型与性能事实

本轮服务最初未运行，连接失败已安全报告，GUI继续运行；为联调启动了本机现有Ollama服务。使用默认128输出token、4096上下文，640×360内存合成图。

`qwen3-vl:2b-instruct`本次冷启动观察23.625秒，模拟评论1.375秒；不是游戏FPS基准。生产调度仍按12秒默认画面有效期丢弃这类迟到结果，GPU保护可降低后续分辨率/频率，不会排队处理旧画面。测试后卸载测试模型。没有下载4B/8B，没有云端调用。

performance-v2.csv记录实际本机测量值；模型调用率来自实际/api/chat尝试，空生成决策不计数。模式切换新测量段并清调用和耗时，停止行不沿用旧后端/截图耗时。游戏FPS和帧时间没有可靠来源时保持空，不能用GPU利用率换算。

## 修改文件

| 范围 | 修改或新增 |
|---|---|
| 捕获 | shadowcommentator/capture/manager.py、__init__.py；新增wgc.py |
| 覆盖层 | shadowcommentator/overlay/window.py；新增native.py |
| 集成 | shadowcommentator/app/main.py、runtime.py；config.py、包__init__.py |
| 模型 | shadowcommentator/vision/engine.py（实际请求计数回调） |
| 面板 | shadowcommentator/ui/panel.py（后端、B/C选择和说明） |
| 工具 | tools/benchmark.py、native_overlay_probe.py；新增wgc_probe.py、affinity_probe.py |
| 测试 | tests/test_runtime.py；新增test_capture_v2.py、test_overlay_v2.py、test_performance_v2.py |
| 配置依赖 | pyproject.toml、requirements.txt、requirements-lock.txt、config.example.json |
| 文档 | README.md、docs/COMPATIBILITY.md、PERFORMANCE.md、VALIDATION.md、FILES.md；新增本报告和MANUAL_TEST.md |

第一阶段的人格、事件、记忆、知识库和GPU保护规则保留，未做无关重写。

## 可复查证据

- artifacts/affinity-diagnosis.json：原失败矩阵。
- artifacts/affinity-v2.json：API、像素排除、背景与50%alpha。
- artifacts/wgc-probe.json / wgc-review.json：施工与独立真实WGC验证，阶段时间戳和实际遮挡对照。
- artifacts/review-benchmark-switch-fixed.json / review-b-mode-stop.json：模式切换和取消回归。
- artifacts/phase2-review.png：独立GUI面板截图。
- artifacts/phase2-vision.json：本地模型合成图联调。
- artifacts/native-overlay-probe.json：自动输入测试UNVERIFIED。

## 仍需要用户手动测试

真实《影之刃零》的鼠标/键盘穿透、焦点、鼠标移动、实际游戏识别准确率、平均FPS和1% Low、长时间稳定性、混合DPI/多屏切换及游戏自身捕获行为。没有运行真实游戏，没有编造上述测试结果，也未承诺独占全屏支持。

操作步骤见 `MANUAL_TEST.md`；A/B/C采集与CSV比较见 `PERFORMANCE.md`。Windows10其他构建号、显示驱动或远程桌面环境需重新运行WGC和affinity探针，不能直接沿用本机PASS。
