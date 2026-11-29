# Ollama 服务地址增量修复验收

日期：2026-11-20，Asia/Shanghai。项目仍为 `H:\测试着玩\AI陪玩\ShadowCommentator`。本次仅修改地址配置、Ollama客户端、对应面板、调度接线与测试文档；独立Reviewer结论：**PASS**。

## 原因与修复

原配置模块虽已有ollama_url字段，但默认及用户保存值均为http://127.0.0.1:11434，面板没有修改入口。用户实际服务运行于http://127.0.0.1:15000，导致ConnectError。

- 默认地址改为 `http://127.0.0.1:15000`，仍只允许本机HTTP服务，端口1～65535。
- “画面与模型”新增Ollama API地址输入框。完成编辑、点击检查或关闭窗口前提交合法地址；点击检查强制先提交当前文本，错误地址不发请求、不覆盖有效设置。
- 可输入服务根地址或`/api/`，统一保存为根地址；`localhost`规范为127.0.0.1，IPv6 loopback继续支持。拒绝重复`/api/api`、具体API端点、非法端口、账号密码、查询参数等。
- 服务检测和模型列表用`/api/tags`，观察与评论用`/api/chat`，卸载用`/api/generate`，都使用同一个配置地址；没有请求分支硬编码11434。
- 地址切换取消旧推理、使旧结果失效，并重新检测。旧端口的迟到连接结果不能覆盖新端口状态；改字体等无关设置不会误废弃有效连接结果。
- 旧配置中未带地址版本标记的默认11434迁移为15000。新版本保存的显式自定义端口（包括11434）会原样恢复。
- 当前用户配置先完整备份为`data/settings.before-ollama-url-20261120.json`，再原子更新服务地址与迁移标记；其余配置逐项一致。数据库未删除、未重置、未被本次测试写入。

## 实际验证结果

| 验证 | 实际结果 |
|---|---|
| 原有测试基线 | 修改前58 passed |
| 全量回归 | 原58项+新增20项，共78 passed，最终约3.20秒 |
| 编译与依赖 | compileall通过；pip check无冲突 |
| 实际服务连接 | 15000/api/tags HTTP 200，已连接 |
| 模型列表 | 成功读取5个已有模型，包含qwen3-vl:2b-instruct；未下载或切换新模型 |
| 合成图片视觉识别 | 已安装qwen3-vl:2b-instruct返回合法Schema；UNKNOWN、置信度0，正确指出合成图没有真实游戏 |
| 动态中文评论 | 显式模拟事件成功生成中文humor评论，未写入真实历史 |
| 真实Qt界面 | 测试实例中点击检查后显示“已连接 · 模型就绪”，下拉框补充实际模型，地址和runtime均为15000；退出重启恢复 |
| 未失焦点击检查 | 独立QTest事件验证settings_changed新地址先于check_model |
| 退出时持久化 | 独立Qt事件验证未失焦合法地址关闭后可恢复，无效端口保留原有效设置 |
| 全请求一致性 | MockTransport记录tags/chat观察/chat评论/generate全部为同一15000 origin和单个/api路径 |
| 数据/保护范围 | 配置差异严格只有ollama_url与ollama_url_version；capture/overlay源码哈希未变，现有SQLite文件保留 |

模型联调默认128输出token、4096上下文，输入仅内存640×360合成图`LOCAL TEST - NO GAME`，没有截取游戏或其它应用。观察14.094秒，评论1.141秒；这些是本次调用耗时，不是游戏性能或实时性达标声明。原有过期结果丢弃和GPU保护逻辑保留。

独立审查没有再次调用模型，以原始联调JSON为依据，并独立执行15000服务检测、全部测试、Qt控件事件和配置差异核对。未安装依赖、未启动替代Ollama服务、未修改WGC或弹幕系统。

## 修改文件

- `shadowcommentator/config.py`：默认值、URL规范化、地址迁移与现有持久化接入。
- `shadowcommentator/vision/engine.py`：统一规范化地址，连接状态包含实际地址和模型列表。
- `shadowcommentator/ui/panel.py`：地址输入、提交/检查顺序、退出提交及简短连接摘要，完整地址保留在tooltip。
- `shadowcommentator/app/runtime.py`：端口变更时的客户端重建、检测、取消及过期健康结果隔离。
- `tools/verify_ollama.py`：增加`--url`，默认使用项目现有2B instruct模型。
- `tests/test_ollama_url.py`：新增20项端口/路径/持久化/迁移/请求/GUI/取消回归。
- `config.example.json`、`README.md`、`docs/VALIDATION.md`及本报告。
- `data/settings.json`仅更新上述两字段，原配置已有独立备份。

## 可复查证据

- `artifacts/ollama-url-live-20261120.json`：真实15000连接、模型列表、合成图识别和中文评论。
- `artifacts/ollama-url-gui-20261120/result.json`、`panel.png`：真实原生Qt连接和界面。
- `artifacts/ollama-url-review-20261120.json`：独立验收。
- `artifacts/ollama-url-config-change-20261120.json`：配置修改范围及受保护源码哈希。

## 使用

退出修复前的旧程序，重新双击start.bat。在“画面与模型”确认地址为`http://127.0.0.1:15000`，模型仍为`qwen3-vl:2b-instruct`，点击“检查服务与已安装模型”。之后可自行修改端口，下一次启动自动恢复。

复现实例：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe tools\verify_ollama.py --url http://127.0.0.1:15000/api/ --model qwen3-vl:2b-instruct --infer --output artifacts\ollama-test.json
```

本次没有重测真实游戏识别、输入穿透或FPS，不扩大已验证范围；此前人工测试边界继续有效。
