# 第四阶段修改文件清单

原项目内增量修改；没有另建工程、没有更换模型/端口、没有写入或重置原玩家数据。

| 范围 | 修改/新增文件 |
|---|---|
| 类型与配置 | shadowcommentator/contracts.py、config.py、config.example.json |
| 生产集成 | shadowcommentator/app/runtime.py、main.py；新增diagnostics.py、realtime.py |
| 模型 | shadowcommentator/vision/engine.py |
| 事件 | shadowcommentator/events/detector.py；新增lightweight.py |
| 发言与GPU | shadowcommentator/comments/director.py、performance/governor.py |
| 双屏与绘制 | shadowcommentator/overlay/window.py、lanes.py；新增monitors.py |
| 中文面板 | shadowcommentator/ui/panel.py |
| 新工具 | tools/monitor_probe.py、vision_resolution_probe.py、realtime_benchmark.py、latency_report.py |
| 新测试 | tests/test_realtime_core.py、test_monitors.py、test_overlay_ack.py、test_realtime_runtime.py、test_latency_report.py |
| 文档 | README.md、docs/VALIDATION.md、MANUAL_TEST.md、FILES.md；新增VALIDATION_PHASE4.md、PERFORMANCE_PHASE4.md、CHANGES_PHASE4.md、MANUAL_TEST_PHASE4.md |

原78项测试文件保留，未删除或改成跳过。新增75项，完整153项通过。原data/settings.json、memory.sqlite3及原备份SHA256与开发前完全一致；验收数据目录使用已有记忆/知识快照，避免向原玩家历史写入测试记录。
