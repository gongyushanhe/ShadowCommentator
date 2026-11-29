# 实际验证报告

本文件保留第一阶段历史。第二阶段验收见 `VALIDATION_PHASE2.md`；2026-11-20的Ollama端口修复验收见 `VALIDATION_OLLAMA_URL.md`。本文件列出的WGC未实现、排除失败等状态已在第二阶段更新。

第四阶段代码与真实游戏延迟结果见 `VALIDATION_PHASE4.md`、`PERFORMANCE_PHASE4.md`；代码验收与性能目标结论分开。

日期：2026-11-16（Asia/Shanghai）。范围：可运行 MVP；独立 Reviewer 最终结论 **PASS**。这不是所有最终产品目标已验证的声明。

## 环境

Windows 10 64 位 build 19045；项目 Python 3.11；PySide6/Qt 6.10.3；NVIDIA RTX 4060 Ti 16GB；Ollama 0.33.0。未假定 CPU 型号。依赖精确版本见 requirements-lock.txt。

## 执行结果

| 检查 | 实际结果 |
|---|---|
| `python -m pytest -q` | 33 passed，最终运行约 1.11 秒 |
| `python -m compileall -q shadowcommentator tools` | 通过 |
| `python -m pip check` | No broken requirements found |
| 原生 GUI `--demo --smoke-seconds 4` | Windows 10 成功启动、模拟弹幕、保存面板图、正常退出，exit 0 |
| Qt 控件集成 | 字体48、透明度10%、密度0、速度500、数量40即时生效；暂停/恢复/清空、三页切换通过 |
| 配置 | 中文路径、原子保存、损坏配置降级、退出重启恢复通过 |
| 模拟隔离 | 模拟死亡后真实 SQLite events=0，comments=0 |
| MSS 真实捕获 | 内存图像 960×540、BGR uint8；单次约69.67ms，不保存画面，不代表持续性能基准 |
| 窗口/显示器 | 实际枚举11个窗口、Qt检测2显示器；混合DPI和拔插未验证 |
| NVML | 成功读取利用率与总专用显存；没有将其推算为游戏FPS |
| Windows PowerShell 5.1 | start.ps1 转 UTF-8 BOM 后 Parser 解析错误数0；不修改系统策略 |
| 本地2B instruct模型 | 合成图观察+模拟动态中文评论成功，详见下文 |

单元测试包括：严格 loopback、配置校验、跨帧重要事件、重复事件锁存、否定/疑似证据、快速动作降UNKNOWN、Boss身份、模拟/低置信记忆门禁、本地检索剧透过滤、原子导入、评论冷却/去重/过期、有界捕获和停止、GPU滞回、非法模型JSON安全降级、低负载真实输入缩放、旧结果隔离、排队启动取消、GUI排队评论再次核验。

## 真实模型联调

没有截取或上传应用画面。输入仅为内存中绘制 `LOCAL TEST - NO GAME` 的640×360合成图；评论使用明确 `simulated=True` 的人工测试事件，不作为真实识别成绩。

- `qwen3-vl:2b-instruct`，4096上下文、温度0.7、默认128输出token：观察3.688秒，返回通过Schema的UNKNOWN/置信度0，符合无真实游戏画面的事实；动态中文评论0.640秒。测试后卸载本次模型。证据 `artifacts/vision-default128.json`。
- 另一次256输出token验证：观察3.469秒、评论0.640秒。证据 `artifacts/vision-validation.json`。
- 本机普通 `qwen3-vl:2b` 的响应正文为空，兼容性错误已明确提示；不采用 thinking 作为最终输出。
- 默认 `qwen3-vl:4b` 未安装，未下载、未验证。8B未进行真实推理测试。

## 验收发现与修复

1. 旧排队启动请求在停止后重新采集：捕获 epoch、同步停止和生命周期锁修复，复测停止后0新截图且不创建旧捕获器。
2. 关闭剧透后旧生成结果仍可能显示：设置变更同步使推理generation失效、取消任务，并在GUI显示前再次核验，复测0条旧政策评论。
3. 侧栏模型错误信息裁切：单行短摘要+完整tooltip，按实际行数分配真实行高，最新截图无裁切。
4. Windows PowerShell 5.1 将UTF-8无BOM中文脚本按ANSI读取：加入BOM后真实解析通过。

最终独立证据：`artifacts/review-races-fixed.json`、`review-interactions.json`、`status-fixed-full-app.png`。此前FAIL证据保留作回归对照，不代表最终状态。

## 未完成或未验证

- **真实鼠标/键盘穿透未验证。** Qt和Win32穿透、不激活、置顶样式设置成功；桌面探针无法将测试窗口设为前台，因此返回UNVERIFIED，不向其它窗口注入输入。不能把样式检查当作真实点击通过。
- **排除自身截图未成功。** SetWindowDisplayAffinity返回false/error8，面板明确提醒；MSS可能截入弹幕。尚未接入完整WGC provider，仅做系统版本资格检查。
- 没有运行真实目标游戏，死亡/胜利准确率、游戏专属HUD校准、游戏FPS影响、动画实际帧率、显存泄漏长测均未验证；独占全屏不承诺支持。
- 完整真实游戏知识库尚为空；无来源的Markdown/TXT先隔离，不提供编造攻略。
- 混合DPI、负坐标跨屏、热插拔和连续长时间运行需后续人工验证。
- 没有打包独立EXE；更丰富行为趋势和自动长期记忆提炼尚未实现。

CUA/node_repl桌面工具在本会话因Windows sandbox目录锁权限错误无法启动；改用程序自测、Qt集成和限定本项目的命令执行取得上述证据，没有声称完成不可用工具的桌面操作。
