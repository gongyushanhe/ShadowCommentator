"""Chinese desktop control surface; communication is a single action callback."""

from __future__ import annotations

from datetime import datetime
from typing import Callable

from shadowcommentator.overlay import monitors
from shadowcommentator.config import DEFAULT_OLLAMA_URL, normalize_ollama_url

from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtGui import QCloseEvent, QFont, QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QMessageBox, QPushButton, QScrollArea,
    QSizePolicy, QSlider, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)


STYLE = """
QMainWindow, QWidget { background: #171a1d; color: #ece8df;
    font-family: 'Microsoft YaHei UI', 'Segoe UI'; font-size: 13px; }
QLabel { background: transparent; }
QLabel#brand { font-size: 27px; font-weight: 700; letter-spacing: 2px; }
QLabel#eyebrow { color: #d9b77d; font-size: 11px; letter-spacing: 2px; }
QLabel#muted { color: #a3aaa9; }
QLabel#section { color: #f1dfbb; font-size: 16px; font-weight: 600; }
QLabel#notice { background: #29251e; color: #dec59a; border-left: 3px solid #c8a56a;
    padding: 10px 12px; }
QFrame#side { background: #1d2226; border-left: 1px solid #343a3e; }
QFrame#line { background: #343a3e; max-height: 1px; }
QPushButton { background: #282f34; border: 1px solid #485158; border-radius: 4px;
    color: #eee9df; padding: 8px 14px; min-height: 20px; }
QPushButton:hover { background: #343e44; border-color: #d5b377; }
QPushButton:pressed { background: #1b2328; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QSpinBox:focus,
QDoubleSpinBox:focus, QListWidget:focus, QSlider:focus { border: 1px solid #e0bd80; }
QPushButton:disabled { background: #23282c; color: #6f787d; border-color: #333c41; }
QPushButton#primary { background: #d1af74; color: #1b1c1b; font-weight: 700;
    border: 1px solid #e3c994; }
QPushButton#primary:hover { background: #e4c590; }
QPushButton#primary:disabled { background: #6f6654; color: #b5ac9d; border-color: #6f6654; }
QPushButton#danger { color: #e4a299; border-color: #79524d; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: #171a1d; color: #a1aaaa; padding: 12px 16px;
    border-bottom: 2px solid #343a3e; }
QTabBar::tab:selected { color: #ead1a4; border-bottom: 2px solid #d2ae74; }
QTabBar::tab:hover { color: #fff0d6; }
QScrollArea { border: none; }
QScrollBar:vertical { background: #1c2024; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #505b60; border-radius: 4px; min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox { background: #20262a;
    color: #e8e6df; border: 1px solid #465057; border-radius: 3px; padding: 6px 8px;
    min-height: 21px; selection-background-color: #806941; }
QComboBox QAbstractItemView { background: #20262a; color: #e8e6df;
    selection-background-color: #5b4c33; }
QComboBox::drop-down { border: none; width: 22px; }
QSlider::groove:horizontal { background: #3c464b; height: 4px; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #c4a06b; border-radius: 2px; }
QSlider::handle:horizontal { background: #ead0a0; border: 1px solid #f2dcb5;
    width: 14px; margin: -6px 0; border-radius: 7px; }
QSlider { min-height: 26px; }
QCheckBox { spacing: 9px; padding: 5px 0; }
QCheckBox::indicator { width: 17px; height: 17px; border: 1px solid #69747b;
    border-radius: 3px; background: #20262a; }
QCheckBox::indicator:checked { background: #c9a66f; border-color: #ecd1a4; }
QListWidget { background: #1a1e22; border: 1px solid #394248; border-radius: 3px;
    padding: 4px; outline: none; }
QListWidget::item { padding: 8px 5px; border-bottom: 1px solid #2b3338; }
QListWidget::item:selected { background: #3b3c33; }
QToolTip { background: #30383c; color: #f4e5cc; border: 1px solid #bc9b67; padding: 5px; }
"""


class StatusLabel(QLabel):
    """A bounded three-line summary; hovering always reveals the full value."""

    def __init__(self, text: str = "", max_lines: int = 3):
        super().__init__()
        self._full_text = str(text)
        self._summary_text: str | None = None
        self.max_lines = max_lines
        self.setObjectName("muted")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._refresh_text()

    def setText(self, text: str, summary: str | None = None) -> None:
        self._full_text = str(text)
        self._summary_text = summary
        self.setToolTip(self._full_text)
        self._refresh_text()

    def _refresh_text(self) -> None:
        full = " ".join((self._summary_text or self._full_text).split())
        # A short first clause carries the current condition; full instructions
        # and command lines belong in the tooltip rather than the status grid.
        short = full.split("；", 1)[0]
        shortened = short != full
        if len(short) > 40:
            short = short[:40]
            shortened = True
        width = max(40, self.contentsRect().width())
        metrics = self.fontMetrics()
        lines: list[str] = []
        current = ""
        for char in short:
            if current and metrics.horizontalAdvance(current + char) > width:
                lines.append(current)
                current = ""
            current += char
        if current:
            lines.append(current)
        clipped = len(lines) > self.max_lines
        lines = lines[:self.max_lines]
        if lines and (clipped or shortened):
            tail = lines[-1]
            while tail and metrics.horizontalAdvance(tail + "…") > width:
                tail = tail[:-1]
            lines[-1] = tail + "…"
        super().setText("\n".join(lines))
        self.setToolTip(self._full_text)
        # QFormLayout may keep a field's former one-line allocation after a
        # resize-time wrap. Give it an exact, updated height for visible lines.
        required_height = metrics.lineSpacing() * max(1, len(lines)) + 4
        if self.minimumHeight() != required_height or self.maximumHeight() != required_height:
            self.setFixedHeight(required_height)
        self.updateGeometry()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh_text()


class ControlPanel(QMainWindow):
    """All settings emit a flat patch. It does not capture or call models."""

    def __init__(self, callback: Callable[[str, dict], None], settings: dict):
        super().__init__()
        self.callback = callback
        self.settings = dict(settings)
        self._status: dict = {}
        self.controls: dict[str, QWidget] = {}
        self.status_labels: dict[str, QLabel] = {}
        self.diagnostic_labels: dict[str, QLabel] = {}
        self._closing = False
        self.setWindowTitle("ShadowCommentator · 影之刃零 AI 弹幕陪玩")
        self.resize(1120, 790)
        self.setMinimumSize(820, 590)
        self.setStyleSheet(STYLE)
        self._build()
        app = QGuiApplication.instance()
        app.screenAdded.connect(self._refresh_screens)
        app.screenRemoved.connect(self._refresh_screens)

    def _emit(self, action: str, payload: dict | None = None) -> None:
        self.callback(action, payload or {})

    def _patch(self, key: str, value) -> None:
        self.settings[key] = value
        self._emit("settings_changed", {key: value})

    @staticmethod
    def _label(text: str, name: str = "", wrap: bool = False) -> QLabel:
        label = QLabel(text)
        label.setObjectName(name)
        label.setWordWrap(wrap)
        return label

    @staticmethod
    def _line() -> QFrame:
        line = QFrame()
        line.setObjectName("line")
        line.setFixedHeight(1)
        return line

    def _button(self, text: str, action: str, payload: dict | None = None,
                name: str = "") -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _checked=False: self._emit(action, payload))
        return button

    def _build(self) -> None:
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 22, 24, 16)
        layout.setSpacing(15)
        self.setCentralWidget(central)

        heading = QHBoxLayout()
        brand = QVBoxLayout()
        brand.setSpacing(4)
        brand.addWidget(self._label("SHADOW / COMMENTATOR", "eyebrow"))
        brand.addWidget(self._label("影随你行，弹幕作陪", "brand"))
        brand.addWidget(self._label("影之刃零 AI 陪玩  ·  本地 / 云端可选  /  仅观察，不操作", "muted"))
        heading.addLayout(brand, 1)
        badge = self._label("WINDOWS 10\n视觉陪玩 · 独立覆盖层", "muted")
        badge.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        heading.addWidget(badge)
        layout.addLayout(heading)
        layout.addWidget(self._line())

        toolbar = QHBoxLayout()
        self.start_button = self._button("开始观察", "start_capture", name="primary")
        self.stop_button = self._button("停止捕获", "stop_capture")
        self.stop_button.setEnabled(False)
        toolbar.addWidget(self.start_button)
        toolbar.addWidget(self.stop_button)
        toolbar.addSpacing(12)
        self.overlay_check = QCheckBox("显示弹幕")
        self.overlay_check.setChecked(bool(self.settings.get("enabled", True)))
        self.overlay_check.toggled.connect(self._toggle_overlay)
        toolbar.addWidget(self.overlay_check)
        self.pause_button = QPushButton("暂停滚动")
        self.pause_button.setCheckable(True)
        self.pause_button.toggled.connect(self._pause_overlay)
        toolbar.addWidget(self.pause_button)
        toolbar.addWidget(self._button("清空画面", "clear_overlay"))
        toolbar.addStretch()
        layout.addLayout(toolbar)

        body = QHBoxLayout()
        body.setSpacing(22)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._comment_tab(), "弹幕与人格")
        self.tabs.addTab(self._capture_tab(), "画面与模型")
        self.tabs.addTab(self._memory_tab(), "模拟与记忆")
        self.tabs.addTab(self._diagnostic_tab(), "实时诊断")
        body.addWidget(self.tabs, 1)
        body.addWidget(self._status_sidebar())
        layout.addLayout(body, 1)
        layout.addWidget(self._label(
            "请使用窗口化或无边框窗口化游戏。独占全屏可能无法显示弹幕；首次使用可先发送测试弹幕。",
            "notice", True))

    def _toggle_overlay(self, enabled: bool) -> None:
        self.settings["enabled"] = enabled
        self._emit("toggle_overlay", {"enabled": enabled})

    def _pause_overlay(self, paused: bool) -> None:
        self.pause_button.setText("继续滚动" if paused else "暂停滚动")
        self._emit("pause_overlay", {"paused": paused})

    def _scroll_page(self) -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        widget = QWidget()
        page = QVBoxLayout(widget)
        page.setContentsMargins(2, 18, 14, 12)
        page.setSpacing(12)
        scroll.setWidget(widget)
        return scroll, page

    def _section(self, layout: QVBoxLayout, title: str, note: str | None = None) -> None:
        layout.addWidget(self._label(title, "section"))
        if note:
            layout.addWidget(self._label(note, "muted", True))

    def _slider(self, layout: QVBoxLayout, title: str, key: str,
                minimum: int, maximum: int, default: int, suffix: str = "") -> QSlider:
        row = QHBoxLayout()
        label = QLabel(title)
        value = self._label(f"{self.settings.get(key, default)}{suffix}", "muted")
        value.setMinimumWidth(60)
        value.setAlignment(Qt.AlignmentFlag.AlignRight)
        row.addWidget(label, 1)
        row.addWidget(value)
        layout.addLayout(row)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setObjectName(key)
        slider.setAccessibleName(title)
        slider.setRange(minimum, maximum)
        slider.setValue(int(self.settings.get(key, default)))
        slider.valueChanged.connect(lambda v: value.setText(f"{v}{suffix}"))
        slider.valueChanged.connect(lambda v: self._patch(key, v))
        layout.addWidget(slider)
        label.setBuddy(slider)
        self.controls[key] = slider
        return slider

    def _combo(self, title: str, key: str, values: list[str], default: str) -> QComboBox:
        combo = QComboBox()
        combo.setObjectName(key)
        combo.setAccessibleName(title)
        combo.addItems(values)
        combo.setCurrentText(str(self.settings.get(key, default)))
        combo.currentTextChanged.connect(lambda value: self._patch(key, value))
        self.controls[key] = combo
        return combo

    def _check(self, title: str, key: str, default: bool) -> QCheckBox:
        check = QCheckBox(title)
        check.setObjectName(key)
        check.setChecked(bool(self.settings.get(key, default)))
        check.toggled.connect(lambda checked: self._patch(key, checked))
        self.controls[key] = check
        return check

    def _comment_tab(self) -> QScrollArea:
        scroll, page = self._scroll_page()
        self._section(page, "让评论恰到好处", "密度控制评论概率、冷却与每分钟上限；不会按滑块值逐帧调用模型。")
        self._slider(page, "弹幕密度 · 0 为关闭自动发言", "density", 0, 100, 45)
        page.addWidget(self._check("持续陪聊保底（避免空屏）", "companion_enabled", True))
        page.addWidget(self._label("【陪聊】是本地非战况短梗，不计视觉识别。可见目标 0 仅保留原 AI 节奏，不关闭陪聊；密度 0、停止观察或暂停会关闭保底。", "muted", True))
        self._slider(page, "字体大小", "font_size", 12, 48, 26, " px")
        self._slider(page, "不透明度", "opacity", 10, 100, 90, "%")
        self._slider(page, "移动速度", "speed", 30, 500, 140, " px/s")
        presets = QHBoxLayout()
        presets.addWidget(self._label("速度预设", "muted"))
        for title, speed in [("慢", 80), ("中", 140), ("快", 230)]:
            button = QPushButton(title)
            button.clicked.connect(lambda _=False, v=speed: self.controls["speed"].setValue(v))
            presets.addWidget(button)
        presets.addStretch()
        page.addLayout(presets)
        form = QFormLayout()
        form.setSpacing(12)
        limit = QSpinBox()
        limit.setRange(1, 40)
        limit.setValue(int(self.settings.get("max_comments", 12)))
        limit.setAccessibleName("最大同时显示数量")
        limit.valueChanged.connect(lambda v: self._patch("max_comments", v))
        self.controls["max_comments"] = limit
        form.addRow("最大同时显示", limit)
        target = QSpinBox()
        target.setRange(0, 12)
        target.setSpecialValueText("原节奏")
        target.setSuffix(" 条")
        target.setValue(int(self.settings.get("target_visible", 0)))
        target.setAccessibleName("同时可见目标")
        target.valueChanged.connect(lambda value: self._patch("target_visible", value))
        self.controls["target_visible"] = target
        form.addRow("同时可见目标", target)
        page.addLayout(form)
        page.addWidget(self._label("0 为原节奏。目标模式按有效新内容补充，暂停、性能保护或无有效内容时允许不足；密度 0 关闭。实际目标不超过最大同时显示数量。", "muted", True))
        page.addWidget(self._line())
        self._section(page, "同一个陪玩，不止一种情绪")
        personalities = QFormLayout()
        personalities.addRow("AI 人格", self._combo("AI 人格", "personality", ["损友", "温柔", "教练"], "损友"))
        page.addLayout(personalities)
        self._slider(page, "嘲讽强度 · 温和 → 毒舌", "roast", 0, 100, 45)
        page.addWidget(self._check("允许游戏提示", "hints", True))
        page.addWidget(self._check("允许剧透（默认关闭）", "spoilers", False))
        page.addStretch()
        return scroll

    def _capture_tab(self) -> QScrollArea:
        scroll, page = self._scroll_page()
        self._section(page, "观察哪一片江湖", "按选定窗口观察画面；不注入进程、不读取游戏内存。捕获屏幕与弹幕目标独立设置。")
        form = QFormLayout()
        form.setSpacing(12)
        self.window_combo = QComboBox()
        self.window_combo.setAccessibleName("目标游戏窗口")
        self.window_combo.addItem("显示器模式（捕获所选屏幕）", 0)
        self.window_combo.currentIndexChanged.connect(self._window_changed)
        self.controls["target_hwnd"] = self.window_combo
        form.addRow("目标游戏窗口", self.window_combo)
        self.screen_combo = QComboBox()
        self.screen_combo.setAccessibleName("捕获显示器")
        self.controls["monitor_index"] = self.screen_combo
        self._refresh_screens()
        self.screen_combo.currentIndexChanged.connect(lambda i: self._patch("monitor_index", max(0, i)))
        form.addRow("捕获显示器", self.screen_combo)
        self.overlay_target_combo = QComboBox()
        self.overlay_target_combo.setAccessibleName("弹幕目标显示器")
        self.controls["overlay_target"] = self.overlay_target_combo
        self._refresh_overlay_targets()
        self.overlay_target_combo.currentIndexChanged.connect(self._overlay_target_changed)
        form.addRow("弹幕目标", self.overlay_target_combo)
        backend = QComboBox()
        backend.setAccessibleName("截图后端")
        for label, value in [("自动 · 优先 WGC 窗口", "auto"), ("仅 WGC", "wgc"), ("MSS 安全回退", "mss")]:
            backend.addItem(label, value)
        backend.setCurrentIndex(max(0, backend.findData(self.settings.get("capture_backend", "auto"))))
        backend.currentIndexChanged.connect(lambda _: self._patch("capture_backend", backend.currentData()))
        self.controls["capture_backend"] = backend
        form.addRow("截图后端", backend)
        benchmark = QComboBox()
        benchmark.setAccessibleName("性能对比模式")
        for label, value in [("正常陪玩", "normal"), ("B · 仅弹幕（停止捕获和推理）", "overlay"), ("C · 弹幕 + AI（手动开始观察）", "ai")]:
            benchmark.addItem(label, value)
        benchmark.setCurrentIndex(max(0, benchmark.findData(self.settings.get("benchmark_mode", "normal"))))
        benchmark.currentIndexChanged.connect(lambda _: self._patch("benchmark_mode", benchmark.currentData()))
        self.controls["benchmark_mode"] = benchmark
        form.addRow("性能对比模式", benchmark)
        page.addLayout(form)
        page.addWidget(self._button("刷新窗口列表", "refresh_targets"))
        page.addWidget(self._button("定位提示（居中5秒）", "test_overlay_position"))
        page.addWidget(self._label("优先按 HWND 使用 WGC 捕获指定窗口。MSS/显示器捕获仅在本次覆盖层排除检查通过时开放；目标最小化时暂停。A 基线请退出本软件，只运行游戏。", "muted", True))
        page.addWidget(self._line())
        self._cloud_settings(page)
        self._section(page, "本地视觉模型", "Ollama 默认仅连接本机；没有模型也可测试覆盖层。")
        model_form = QFormLayout()
        self.ollama_url_input = QLineEdit(str(self.settings.get("ollama_url", DEFAULT_OLLAMA_URL)))
        self.ollama_url_input.setObjectName("ollama_url")
        self.ollama_url_input.setAccessibleName("Ollama API 服务地址")
        self.ollama_url_input.setPlaceholderText(DEFAULT_OLLAMA_URL)
        self.ollama_url_input.setMaxLength(2048)
        self.ollama_url_input.setToolTip("输入本机 HTTP 服务地址，可修改端口；可带 /api，程序会统一处理路径。")
        self.ollama_url_input.editingFinished.connect(self._commit_ollama_url)
        self.controls["ollama_url"] = self.ollama_url_input
        model_form.addRow("Ollama API 地址", self.ollama_url_input)
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setAccessibleName("本地视觉模型")
        self.model_combo.addItems(["qwen3-vl:4b", "qwen3-vl:2b", "qwen3-vl:8b"])
        self.model_combo.setCurrentText(str(self.settings.get("model", "qwen3-vl:4b")))
        self.model_combo.currentTextChanged.connect(lambda v: self._patch("model", v))
        self.controls["model"] = self.model_combo
        model_form.addRow("模型名称", self.model_combo)
        interval = QDoubleSpinBox()
        interval.setRange(1, 120)
        interval.setSingleStep(.5)
        interval.setSuffix(" 秒")
        interval.setValue(float(self.settings.get("analysis_interval", 8)))
        interval.setAccessibleName("定期分析保底间隔")
        interval.valueChanged.connect(lambda v: self._patch("analysis_interval", v))
        self.controls["analysis_interval"] = interval
        model_form.addRow("定期保底间隔", interval)
        resolution = QComboBox()
        resolution.setAccessibleName("视觉输入最长边")
        for edge in (768,896,1024):
            resolution.addItem(f'{edge} 像素',edge)
        resolution.setCurrentIndex(max(0,resolution.findData(int(self.settings.get('vision_long_edge',896)))))
        resolution.setToolTip('最长边限制，保持宽高比且不放大原图；修改后重新开始观察。')
        resolution.currentIndexChanged.connect(lambda _: self._patch('vision_long_edge',resolution.currentData()))
        self.controls['vision_long_edge']=resolution
        model_form.addRow('视觉输入最长边',resolution)
        focus = QComboBox()
        focus.setAccessibleName("画面输入")
        for title, mode in [("完整画面（全景）", "full"), ("主体增强（中心假设）", "action")]:
            focus.addItem(title, mode)
        focus.setCurrentIndex(max(0, focus.findData(self.settings.get("vision_focus", "full"))))
        focus.currentIndexChanged.connect(lambda _: self._patch("vision_focus", focus.currentData()))
        self.controls["vision_focus"] = focus
        model_form.addRow("画面输入", focus)
        model_form.addRow("性能策略", self._combo("性能策略", "performance_mode",
                                              ["高性能", "平衡", "低负载"], "平衡"))
        page.addLayout(model_form)
        page.addWidget(self._label("主体增强以画面中心为主体假设，并保留中／小全景上下文；判断不贴合时可切回完整画面。", "muted", True))
        check_model_button = QPushButton("检查服务与已安装模型")
        check_model_button.clicked.connect(self._check_ollama_service)
        page.addWidget(check_model_button)
        page.addWidget(self._label("持续轻量采集与模型调用分离；明显画面变化可提前触发分析。一次只运行一个主要推理任务，忙碌时只保留最新有效画面。", "muted", True))
        page.addStretch()
        return scroll

    def _cloud_settings(self, page: QVBoxLayout) -> None:
        self._section(page, "AI 服务", "选择服务不会自动启用云端上传；每次运行需要你主动开启。")
        form = QFormLayout()
        mode = QComboBox()
        mode.setAccessibleName("AI 服务模式")
        mode.addItem("本地 Ollama", "local")
        mode.addItem("在线 DeepSeek Flash", "deepseek")
        mode.setCurrentIndex(max(0, mode.findData(self.settings.get("ai_mode", "local"))))
        mode.currentIndexChanged.connect(lambda _: self._patch("ai_mode", mode.currentData()))
        self.controls["ai_mode"] = mode
        form.addRow("AI 服务", mode)
        page.addLayout(form)
        self._section(page, "DeepSeek Flash 云端", "开启后会将选定游戏窗口截图上传到 DeepSeek 官方云端 API，调用可能产生费用。请选择正确的游戏窗口。")
        form = QFormLayout()
        form.setSpacing(12)
        self.cloud_key_input = QLineEdit()
        self.cloud_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.cloud_key_input.setAccessibleName("DeepSeek API Key")
        self.cloud_key_input.setPlaceholderText("仅本次会话使用，不保存到配置")
        form.addRow("API Key", self.cloud_key_input)
        form.addRow("模型", self._label("deepseek-flash · 思考模式已关闭", "muted", True))
        stream = QComboBox()
        stream.setAccessibleName("云端响应模式")
        stream.addItem("流式", True)
        stream.addItem("非流式", False)
        stream.setCurrentIndex(max(0, stream.findData(bool(self.settings.get("cloud_streaming", True)))))
        stream.currentIndexChanged.connect(lambda _: self._patch("cloud_streaming", stream.currentData()))
        self.controls["cloud_streaming"] = stream
        form.addRow("响应模式", stream)
        edge = QComboBox()
        edge.setAccessibleName("云端图片最长边")
        for size in (800, 960, 1080, 1280):
            edge.addItem(f"{size} 像素", size)
        edge.setCurrentIndex(max(0, edge.findData(int(self.settings.get("cloud_image_long_edge", 960)))))
        edge.currentIndexChanged.connect(lambda _: self._patch("cloud_image_long_edge", edge.currentData()))
        self.controls["cloud_image_long_edge"] = edge
        form.addRow("上传图片最长边", edge)
        interval = QDoubleSpinBox()
        interval.setAccessibleName("云端请求最短间隔")
        interval.setRange(2, 3600)
        interval.setSuffix(" 秒")
        interval.setValue(float(self.settings.get("cloud_interval_seconds", 15)))
        interval.valueChanged.connect(lambda v: self._patch("cloud_interval_seconds", v))
        self.controls["cloud_interval_seconds"] = interval
        form.addRow("请求最短间隔", interval)
        for key, title, default, maximum in [("cloud_limit_per_minute", "每分钟请求上限", 4, 60), ("cloud_limit_per_hour", "每小时请求上限", 60, 3600), ("cloud_limit_per_day", "每日请求上限", 200, 10000)]:
            field = QSpinBox()
            field.setAccessibleName(title)
            field.setRange(1, maximum)
            field.setValue(int(self.settings.get(key, default)))
            field.valueChanged.connect(lambda value, name=key: self._patch(name, value))
            self.controls[key] = field
            form.addRow(title, field)
        budget = QDoubleSpinBox()
        budget.setAccessibleName("每日预算警戒值")
        budget.setDecimals(2)
        budget.setRange(0.01, 100000)
        budget.setSuffix(" 元")
        budget.setValue(float(self.settings.get("cloud_daily_budget_cny", 10)))
        budget.valueChanged.connect(lambda v: self._patch("cloud_daily_budget_cny", v))
        self.controls["cloud_daily_budget_cny"] = budget
        form.addRow("每日预算警戒值", budget)
        form.addRow("", self._check("达到预算警戒值时停止新请求", "cloud_stop_on_budget", False))
        page.addLayout(form)
        actions = QHBoxLayout()
        start = QPushButton("本次开启云端上传")
        start.setObjectName("primary")
        start.clicked.connect(self._enable_cloud)
        actions.addWidget(start)
        stop = QPushButton("停止云端上传")
        stop.clicked.connect(self._disable_cloud)
        actions.addWidget(stop)
        page.addLayout(actions)
        check = QPushButton("本地准备检查（不验证云端连接）")
        check.clicked.connect(self._check_cloud_preparation)
        page.addWidget(check)
        page.addWidget(self._label("此检查不发送请求，也无法验证密钥或余额；首次实际请求才验证云端连接。", "muted", True))
        self.cloud_status_label = self._label("云端未开启；连接尚未测试。", "notice", True)
        self.cloud_status_label.setTextFormat(Qt.TextFormat.PlainText)
        page.addWidget(self.cloud_status_label)
        self.cloud_usage_label = self._label("Token 与费用：暂无数据；估算费用以 DeepSeek 实际账单为准。", "muted", True)
        self.cloud_usage_label.setTextFormat(Qt.TextFormat.PlainText)
        page.addWidget(self.cloud_usage_label)
        page.addWidget(self._line())

    def _enable_cloud(self) -> None:
        if self.settings.get("ai_mode", "local") != "deepseek":
            self.cloud_status_label.setText("请先选择在线 DeepSeek Flash 模式，再开启云端上传。")
            return
        key = self.cloud_key_input.text().strip()
        if not key:
            self.cloud_status_label.setText("请先输入 DeepSeek API Key；密钥仅在本次会话内使用。")
            return
        self.cloud_key_input.clear()
        self.cloud_status_label.setText("正在准备云端服务；实际连接状态等待后台反馈。")
        self._emit("cloud_enable", {"api_key": key})

    def _disable_cloud(self) -> None:
        self.cloud_key_input.clear()
        self._emit("cloud_disable")
        self.cloud_status_label.setText("正在停止云端上传。")

    def _check_cloud_preparation(self) -> None:
        if self.settings.get("ai_mode", "local") != "deepseek":
            self.cloud_status_label.setText("请先选择在线 DeepSeek Flash 模式。")
            return
        self.cloud_status_label.setText("正在检查客户端准备状态；不发送请求。")
        self._emit("check_model")

    def _commit_ollama_url(self) -> bool:
        try:
            value = normalize_ollama_url(self.ollama_url_input.text())
        except ValueError as exc:
            self.update_status({"error": str(exc), "model": "服务地址无效，请修正后检查"})
            return False
        self.ollama_url_input.setText(value)
        if value != self.settings.get("ollama_url"):
            self._patch("ollama_url", value)
        return True

    def _check_ollama_service(self) -> None:
        if self._commit_ollama_url():
            self._emit("check_model")

    def _memory_tab(self) -> QScrollArea:
        scroll, page = self._scroll_page()
        self._section(page, "先试试弹幕", "无需游戏、无需 Ollama。模拟内容会显示【模拟】，不计入真实玩家成绩。")
        self.remote_streaming_check = self._check("远程／串流可见（UU）", "remote_streaming", False)
        page.addWidget(self.remote_streaming_check)
        page.addWidget(self._label("通过 UU 等远程画面观看时开启，让弹幕进入串流画面。本机模式默认将弹幕排除在截图之外。", "muted", True))
        self.simulation_check = QCheckBox("开启连续模拟测试（自动停止真实捕获）")
        self.simulation_check.setAccessibleName("连续模拟测试模式")
        self.simulation_check.toggled.connect(lambda enabled: self._emit("toggle_simulation", {"enabled": enabled}))
        page.addWidget(self.simulation_check)
        self.manual_input = QLineEdit()
        self.manual_input.setAccessibleName("手动测试弹幕")
        self.manual_input.setPlaceholderText("输入一条弹幕，看看它如何掠过屏幕…")
        self.manual_input.setMaxLength(100)
        manual = QHBoxLayout()
        manual.addWidget(self.manual_input, 1)
        manual_button = QPushButton("发送滚动测试")
        manual_button.clicked.connect(self._manual_comment)
        self.manual_input.returnPressed.connect(self._manual_comment)
        manual.addWidget(manual_button)
        page.addLayout(manual)
        self.test_overlay_feedback = self._label(
            "滚动测试从右进入、向左完整离屏；定位提示只在中央显示5秒。", "notice", True)
        self.test_overlay_feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.test_overlay_feedback.setAccessibleName("测试弹幕绘制反馈")
        self.test_overlay_feedback.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        page.addWidget(self.test_overlay_feedback)
        page.addWidget(self._button("定位提示（居中5秒）", "test_overlay_position"))
        simulation = QGridLayout()
        for index, (title, event) in enumerate([
            ("模拟跑图", "EXPLORING"), ("模拟战斗", "COMBAT"),
            ("模拟 Boss 战", "BOSS_FIGHT"), ("模拟受伤", "PLAYER_HIT"),
            ("模拟死亡", "PLAYER_DEATH"), ("模拟胜利", "BOSS_DEFEATED"),
            ("模拟换场景", "SCENE_CHANGED"),
        ]):
            simulation.addWidget(self._button(title, "simulate", {"event_type": event}), index // 2, index % 2)
        page.addLayout(simulation)
        page.addWidget(self._line())
        self._section(page, "你的经历，留在本机", "只保存可靠事件与弹幕；不默认保存游戏截图或完整视频。")
        import_button = QPushButton("导入本地知识 · Markdown / JSON / TXT")
        import_button.clicked.connect(self._choose_import)
        page.addWidget(import_button)
        page.addWidget(self._label("知识库初始为空。导入的无来源文本按低置信度资料处理；关闭剧透时只检索允许公开的资料。", "muted", True))
        reset = QPushButton("重置 AI 记忆与历史记录…")
        reset.setObjectName("danger")
        reset.clicked.connect(self._reset_memory)
        page.addWidget(reset)
        page.addStretch()
        return scroll

    def _status_sidebar(self) -> QFrame:
        side = QFrame()
        side.setObjectName("side")
        side.setMinimumWidth(260)
        side.setMaximumWidth(320)
        box = QVBoxLayout(side)
        box.setContentsMargins(18, 15, 12, 12)
        box.setSpacing(11)
        box.addWidget(self._label("此刻 · 运行状态", "section"))
        self.status_grid = QFormLayout()
        self.status_grid.setSpacing(9)
        for key, label, initial in [
            ("capture", "屏幕捕获", "已停止"), ("model", "当前模型", "等待检查"),
            ("ai_state", "自动评论", "未开始观察"),
            ("event", "游戏识别", "等待画面"), ("gpu", "GPU 负载", "读取中"),
            ("memory", "专用显存", "读取中"), ("inference", "推理耗时", "—"),
            ("calls", "模型调用 / 分钟", "0"), ("dropped", "丢弃旧画面", "0"),
            ("governor", "性能保护", "平衡"), ("overlay", "覆盖层", "等待初始化"),
        ]:
            value = StatusLabel(initial)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.status_labels[key] = value
            self.status_grid.addRow(label, value)
        box.addLayout(self.status_grid)
        box.addWidget(self._line())
        box.addWidget(self._label("最近的弹幕", "section"))
        self.comment_list = QListWidget()
        self.comment_list.setAccessibleName("最近生成的弹幕")
        self.comment_list.setWordWrap(True)
        self.comment_list.setMinimumHeight(110)
        self.comment_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        box.addWidget(self.comment_list, 1)
        self.platform_label = StatusLabel("正在检测 Windows 版本与捕获能力…", max_lines=2)
        box.addWidget(self.platform_label)
        return side

    def _diagnostic_tab(self) -> QScrollArea:
        scroll, page = self._scroll_page()
        self._section(page, "每一条评论，都有来路", "延迟统计以覆盖层实际可见回执为准。模型生成或提交成功不等于弹幕已经显示。")
        sample = QCheckBox("当前窗口为真实游戏（验收采样）")
        sample.setChecked(self.settings.get("latency_sample_kind", "unverified") == "real_game")
        sample.setAccessibleName("真实游戏验收采样标签")
        sample.toggled.connect(lambda checked: self._patch("latency_sample_kind", "real_game" if checked else "unverified"))
        self.controls["latency_sample_kind"] = sample
        page.addWidget(sample)
        page.addWidget(self._label("仅修改统计标签，不放宽识别、冷却或过期规则。模拟与合成画面不能作为真实游戏达标证据。", "muted", True))
        form = QFormLayout()
        form.setSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        fields = [
            ("current_window", "当前游戏窗口"), ("game_monitor", "游戏所在显示器"),
            ("target_monitor", "弹幕目标显示器"), ("backend", "当前捕获后端"),
            ("event", "游戏识别结果"), ("last_inference", "最近视觉推理耗时"),
            ("average_inference", "平均视觉推理耗时"), ("e2e", "最近端到端延迟"),
            ("p50", "端到端 P50"), ("p95", "端到端 P95"),
            ("max_latency", "最大端到端延迟"), ("timeout_count", "请求超时次数"),
            ("expired_count", "过期丢弃次数"),
            ("calls_per_minute", "模型调用 / 分钟"), ("comments_per_minute", "实际显示 / 分钟"),
            ("generated", "已生成弹幕"), ("shown", "实际显示弹幕"),
            ("filtered", "被过滤弹幕"), ("cooldown", "当前冷却"),
            ("target_visible", "同时可见目标"), ("visible_now", "当前真正可见"),
            ("queued_comments", "等待入场数量"), ("shortfall_reason", "数量不足原因"),
            ("companion_shown", "陪聊实际显示"), ("companion_status", "陪聊保底状态"),
            ("gpu", "GPU 状态"), ("memory", "专用显存"),
            ("why_silent", "为什么没有发送弹幕"),
        ]
        for key, title in fields:
            label = StatusLabel("等待数据", max_lines=4)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.diagnostic_labels[key] = label
            form.addRow(title, label)
        page.addLayout(form)
        page.addStretch()
        return scroll

    def _refresh_screens(self, *_args) -> None:
        if not hasattr(self, "screen_combo"):
            return
        blocker = QSignalBlocker(self.screen_combo)
        previous = int(self.settings.get("monitor_index", 0))
        self.screen_combo.clear()
        for index, screen in enumerate(QGuiApplication.screens()):
            geometry = screen.geometry()
            self.screen_combo.addItem(f"{index + 1} · {screen.name()} · {geometry.width()}×{geometry.height()}")
        self.screen_combo.setCurrentIndex(min(previous, self.screen_combo.count() - 1))
        del blocker
        self._refresh_overlay_targets()

    def _refresh_overlay_targets(self) -> None:
        if not hasattr(self, "overlay_target_combo"):
            return
        blocker = QSignalBlocker(self.overlay_target_combo)
        self.overlay_target_combo.clear()
        self.overlay_target_combo.addItem("自动跟随游戏窗口", "auto")
        try:
            connected = monitors.enumerate_monitors()
        except (OSError, AttributeError):
            connected = []
        for index, screen in enumerate(QGuiApplication.screens()):
            info = monitors.monitor_for_screen(screen, connected)
            description = monitors.screen_description(index, screen, info)
            if not info and screen is QGuiApplication.primaryScreen():
                description += " · 主屏"
            self.overlay_target_combo.addItem(description, info.device if info else screen.name())
        selected = "auto" if self.settings.get("overlay_follow_game", True) else self.settings.get("overlay_monitor_device", "")
        found = self.overlay_target_combo.findData(selected)
        if found < 0 and selected:
            self.overlay_target_combo.addItem(f"已断开 · {selected}", selected)
            found = self.overlay_target_combo.count() - 1
        self.overlay_target_combo.setCurrentIndex(max(0, found))
        del blocker

    def _overlay_target_changed(self, _index: int) -> None:
        device = self.overlay_target_combo.currentData()
        patch = {"overlay_follow_game": device == "auto"}
        if device is not None and device != "auto":
            patch["overlay_monitor_device"] = str(device)
        self.settings.update(patch)
        self._emit("settings_changed", patch)

    def _window_changed(self, _index: int) -> None:
        self._patch("target_hwnd", int(self.window_combo.currentData() or 0))

    def set_windows(self, windows: list) -> None:
        blocker = QSignalBlocker(self.window_combo)
        hwnd = int(self.settings.get("target_hwnd", 0))
        self.window_combo.clear()
        self.window_combo.addItem("显示器模式（捕获所选屏幕）", 0)
        for info in windows:
            title = info.get("title", "") if isinstance(info, dict) else info.title
            handle = info.get("hwnd", 0) if isinstance(info, dict) else info.hwnd
            self.window_combo.addItem(title, int(handle))
        found = self.window_combo.findData(hwnd)
        self.window_combo.setCurrentIndex(max(0, found))
        del blocker

    def update_status(self, status: dict) -> None:
        self._status.update(status)
        if "cloud_status" in status:
            self.cloud_status_label.setText(str(status["cloud_status"]))
        if "cloud_usage" in status:
            self.cloud_usage_label.setText(str(status["cloud_usage"]))
        if "test_overlay" in status:
            self.test_overlay_feedback.setText(str(status["test_overlay"]))
        for key, label in self.diagnostic_labels.items():
            if key in status:
                label.setText(str(status[key]))
        for key, label in self.status_labels.items():
            if key in status:
                text = str(status[key])
                if key == "model" and text.startswith("已连接"):
                    label.setText(text, summary="已连接 · 模型未安装" if "未安装" in text else "已连接 · 模型就绪")
                elif key == "model" and text.startswith("无法连接"):
                    label.setText(text, summary="连接失败 · 请检查地址")
                elif key == "model" and "未安装" in text:
                    summary = "4B 未安装，请切换" if "qwen3-vl:4b" in text else "模型未安装，请切换"
                    label.setText(text, summary=summary)
                else:
                    label.setText(text)
        if "platform" in status:
            self.platform_label.setText(str(status["platform"]))
        if "capturing" in status:
            active = bool(status["capturing"])
            self.start_button.setEnabled(not active)
            self.stop_button.setEnabled(active)
            if active:
                blocker = QSignalBlocker(self.simulation_check)
                self.simulation_check.setChecked(False)
                del blocker
        if "installed_models" in status:
            blocker = QSignalBlocker(self.model_combo)
            current = self.model_combo.currentText()
            for model in status["installed_models"]:
                name = model.get("name", "") if isinstance(model, dict) else str(model)
                if name and self.model_combo.findText(name) < 0:
                    self.model_combo.addItem(name)
            self.model_combo.setCurrentText(current)
            del blocker
        if "error" in status and status["error"]:
            self.statusBar().showMessage(str(status["error"]), 18000)

    def append_comment(self, text: str, style: str = "normal", simulated: bool = False) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        prefix = "【模拟】" if simulated and "【模拟】" not in text else ""
        item = QListWidgetItem(f"{timestamp}  {prefix}{text}")
        item.setToolTip(f"风格：{style}")
        self.comment_list.insertItem(0, item)
        while self.comment_list.count() > 100:
            self.comment_list.takeItem(self.comment_list.count() - 1)

    def _manual_comment(self) -> None:
        text = self.manual_input.text().strip()
        if text:
            self._emit("manual_comment", {"text": text})
            self.manual_input.clear()

    def _choose_import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入本地游戏知识", "",
                                             "知识资料 (*.md *.markdown *.json *.txt)")
        if path:
            self._emit("import_knowledge", {"path": path})

    def _reset_memory(self) -> None:
        # The controller owns the final confirmation and the actual deletion.
        self._emit("reset_memory")

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._closing:
            self._closing = True
            self._commit_ollama_url()
        event.accept()
        QApplication.instance().quit()
