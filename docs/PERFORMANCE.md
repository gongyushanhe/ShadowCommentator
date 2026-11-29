# 性能验证方法

目标为游戏平均 FPS 降幅尽量 ≤5%、1% Low 降幅尽量 ≤10%，尚未在真实游戏验证，不能据单元测试宣称达标。

固定分辨率、画质、驱动、场景与移动路线，关闭无关后台负载。每种条件分别录制至少三轮2～5分钟，可轮换A/B/C顺序减少温度漂移。

| 条件 | 操作 |
|---|---|
| A：只运行游戏 | 完全退出ShadowCommentator，确认上轮Ollama模型已卸载，不运行弹幕与捕获 |
| B：游戏+弹幕 | 面板“画面与模型”选“B · 仅弹幕”，此模式强制停止捕获与推理；手动或连续模拟显示测试弹幕 |
| C：游戏+弹幕+AI | 选择C模式、相同目标游戏窗口、WGC后端和qwen3-vl:2b-instruct，手动开始观察；记录GPU保护实际降频 |

B之前可手动运行 `ollama stop qwen3-vl:2b-instruct`，或等待模型keep_alive释放，确认显存稳定；不能把C残留模型显存当作B的新占用。不自动下载4B；今后测试4B应作为独立D组。首次模型加载与热态分开记录，不隐藏冷启动延迟。本轮合成图冷启动观察23.625秒，不是游戏性能结果；运行时会丢弃超过12秒的旧画面。

使用用户已有的PresentMon、CapFrameX或游戏自身可靠帧时间记录，不从NVML推算FPS。PresentMon可导出目标进程的逐帧CSV，官方来源：https://github.com/GameTechDev/PresentMon 。本软件未安装或后台运行外部FPS采集器，不注入游戏；请在相同外部采集配置下完成A/B/C。没有可靠游戏帧时间时，软件遥测CSV中的game_fps/game_frame_time_ms留空。

导出每帧毫秒 CSV，默认列 `MsBetweenPresents`：

```powershell
.\.venv\Scripts\python.exe tools\benchmark.py baseline.csv enabled.csv
# 三组比较：A/B/C
.\.venv\Scripts\python.exe tools\benchmark.py A.csv B.csv --ai C.csv --process game.exe --output artifacts\abc-result.json
# 自定义列
.\.venv\Scripts\python.exe tools\benchmark.py baseline.csv enabled.csv --column FrameTime
# CSV含多个进程/交换链时必须指定，避免把DWM或其他窗口混算
.\.venv\Scripts\python.exe tools\benchmark.py A.csv B.csv --ai C.csv --pid 1234 --swapchain 0x123 --column MsBetweenPresents
```

脚本以有效帧总数/帧时间总和计算平均FPS，最慢ceil(帧数×1%)帧的平均帧时间倒数计算1% Low，另给p99毫秒；各次定义保持一致。过滤NaN/Infinity/非正数并报告丢弃行。多进程、多PID、多交换链必须显式筛选，否则报错。`--skip-frames`可一致排除启动阶段，但不能只对C隐藏不利样本。不同运行PID/交换链变化时先分别导出已筛选文件，再作对比。

与 `data/performance-v2.csv` 的UTC对齐：记录mode、measurement_id、backend、target_hwnd、capture_running、GPU利用率/显存、观察/评论最近耗时、实际`/api/chat`请求尝试次数/分钟、截图处理耗时、活动截图年龄及丢弃数。FPS两列默认空。模式切换新建测量段并清调用/推理统计；停止行backend=stopped、capture_ms空。推理耗时是最近完成值，不代表每秒都发起新请求；调用率是本测量段最近60秒实际HTTP尝试数，包含失败尝试、不含服务检查。WGC capture_ms测量回调中的缩放/拷贝处理，不声称包含整个D3D GPU采集时长。

手动验证高显存保护时，不刻意分配超量显存使游戏崩溃；阈值与滞回逻辑用模拟 NVML 测试覆盖。真实游戏先用低负载模式和 2B，记录恢复节奏。连续 1～2 小时观察进程内存、NVML 显存、弹幕对象数量；停止捕获后确认无新模型请求与截图，已有本地请求的取消不等于已经证明 Ollama 服务端 GPU 计算立即停止。

弹幕单独测试：在所有轨道连续发送长短中文测试弹幕，调整速度/字体/透明度，检查碰撞、暂停后继续、清空、切屏、显示器拔插和窗口焦点。记录显示分辨率、缩放、屏幕编号与 Windows build。当前软件不提供未经测量的“60 FPS”标签。
