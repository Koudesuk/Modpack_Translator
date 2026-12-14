from __future__ import annotations

import time
from collections import deque
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QSettings, QStandardPaths, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QIcon, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

# src/modpack_translator/gui/ → 上 4 層到專案根目錄
_PROJECT_ROOT = Path(__file__).parents[3]
_APP_ICON_PATH = _PROJECT_ROOT / "assets" / "icon" / "app_icon.png"
_CONFIG_FILES = (
    _PROJECT_ROOT / "configs" / "model.yaml",
    _PROJECT_ROOT / "configs" / "paths.yaml",
    _PROJECT_ROOT / "configs" / "languages" / "zh_tw.yaml",
)

from modpack_translator import run_log
from modpack_translator.config import ModelConfig, load_config
from modpack_translator.gui.failed_items_dialog import FailedItemsDialog
from modpack_translator.gui.glossary_dialog import GlossaryDialog
from modpack_translator.gui.model_dialog import ModelPickerDialog
from modpack_translator.model import catalog
from modpack_translator.model.backend import gpu_layers, is_cpu_backend, load_backend
from modpack_translator.pipeline.glossary import custom_glossary_path
from modpack_translator.pipeline.runner import (
    apply_manual_translations,
    cache_key,
    load_manual_translations,
    manual_translations_path,
    save_manual_translations,
)
from modpack_translator.pipeline.translation_pack import export_pack, merge_pack, read_pack
from modpack_translator.gui.theme import apply_theme, restyle
from modpack_translator.gui.worker import ScanWorker, TranslateWorker
from modpack_translator.version import APP_NAME, APP_VERSION, __version__
from scripts.updater import UpdateInfo, check_for_update, download_update, launch_apply_update


def _make_help_label(tooltip_text: str) -> QPushButton:
    btn = QPushButton("?")
    btn.setObjectName("helpButton")
    btn.setFixedSize(22, 22)
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    btn.setCursor(Qt.CursorShape.WhatsThisCursor)
    btn.setToolTip(tooltip_text)
    return btn


_GPU_LAYERS_HELP = (
    "指定卸載至 GPU 的模型層數。\n"
    "-1 = 全部卸載至 GPU（最快）\n"
    " 0 = 僅使用 CPU（最慢）\n"
    "顯示卡記憶體不夠、模型服務啟動失敗時可以調低，讓部分層改由 CPU 計算。\n"
    "下次開始翻譯時生效，不必重新執行初始化腳本。"
)
_CPU_BACKEND_HELP = (
    "目前安裝的是 CPU 後端，不使用顯示卡，GPU 層數固定為 0。\n"
    "要改用顯示卡，請重新執行初始化腳本（setup_windows.bat 或 setup_unix.sh）。"
)


def _installed_backend() -> dict:
    """這台電腦的 backend.json；壞掉時當成還沒初始化——開始翻譯時翻譯器會講清楚怎麼修。"""
    try:
        return load_backend()
    except RuntimeError:
        return {}


_FMT_NAME_MAP: dict[str, str] = {
    "json_lang":            "JSON 語言檔",
    "legacy_lang":          "舊式 .lang 檔",
    "patchouli_json":       "Patchouli 書頁",
    "ftbq_snbt":            "FTB 任務 SNBT",
    "ftbq_inline_snbt":     "FTB 任務 inline SNBT",
    "heracles_snbt":        "Heracles 任務 SNBT",
    "heracles_inline_snbt": "Heracles inline SNBT",
    "bq_lang":              "Better Questing lang",
    "kubejs_json":          "KubeJS JSON",
    "apoli_power":          "Origins 能力定義",
    "guideme_md":           "GuideME 指南",
    "citadel_txt":          "Citadel 圖鑑書",
}


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME}{APP_VERSION}")
        if _APP_ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(_APP_ICON_PATH)))
        self.setMinimumWidth(760)
        # 最小高度需容納完整版面（含 log 區的最小高度），否則底部輸出會被裁切
        self.setMinimumHeight(860)
        self.resize(900, 920)

        self._scan_targets: list = []
        self._scan_fmt_counts: dict = {}
        self._scan_total_pairs: int = 0
        self._translate_worker: TranslateWorker | None = None
        self._scan_worker: ScanWorker | None = None
        self._update_check_worker: UpdateCheckWorker | None = None
        self._update_download_worker: UpdateDownloadWorker | None = None

        # 上次翻譯的模組包路徑 + 當時的失敗項目。兩者一起決定「失敗項目…」按鈕能不能按：
        # 換了資料夾，這些 target 就指向別的檔案了，套用下去等於寫錯地方。
        self._translated_modpack_path: str = ""
        self._failed_items: list = []
        # 目前這一輪是不是在套用匯入的翻譯包（不啟動模型）。翻譯鈕回到「▶ 開始翻譯」
        # 時一律清掉——那個字樣代表的是用本機模型翻譯。
        self._import_mode: bool = False
        self._translation_start_time: float = 0.0
        self._translation_total: int = 0
        self._current_progress: int = 0
        self._pairs_done: int = 0
        self._translation_cancelled: bool = False
        self._abort_reason: str = ""            # 雲端模型無法繼續而自動停止的原因
        self._limit_resume_at: float | None = None  # 碰到雲端使用上限時：可以再繼續的時間
        # 滑動視窗速度計算：(timestamp, cumulative_pairs) 最近 500 筆
        self._speed_samples: deque = deque(maxlen=500)
        self._last_pair_time: float = 0.0

        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(1000)
        self._stats_timer.timeout.connect(self._update_stats_label)

        # 60 秒逾時強制停止（safety net）
        self._force_stop_timer = QTimer(self)
        self._force_stop_timer.setSingleShot(True)
        self._force_stop_timer.setInterval(60_000)
        self._force_stop_timer.timeout.connect(self._force_stop_worker)

        self._cfg = None
        cfg_error: Exception | None = None
        try:
            self._cfg = load_config(*_CONFIG_FILES)
        except Exception as exc:      # 紀錄檔還沒開，先留著，開檔後補寫
            cfg_error = exc

        # 主題：讀取使用者上次的選擇，否則跟隨系統
        self._settings = QSettings("koudesuk", "ModpackTranslator")
        saved = self._settings.value("ui/theme", "")
        self._theme_mode = saved if saved in ("light", "dark") else self._detect_system_theme()

        # 執行紀錄：開檔即清空，只留這一次執行。裝 excepthook 讓沒攔到的例外也留得住。
        run_log.start(
            self._cfg.paths.output_root if self._cfg else _PROJECT_ROOT / "outputs",
            {"設定檔": "已載入" if self._cfg else "載入失敗（將使用預設值）"},
        )
        run_log.install_excepthook()
        if cfg_error is not None:
            run_log.exception("載入設定檔", cfg_error)

        self._build_ui()
        apply_theme(self._theme_mode)
        self._update_theme_button()
        QTimer.singleShot(1200, self._check_for_updates)

    @staticmethod
    def _detect_system_theme() -> str:
        app = QApplication.instance()
        try:
            if app and app.styleHints().colorScheme() == Qt.ColorScheme.Dark:
                return "dark"
        except Exception:
            pass
        return "light"

    # ------------------------------------------------------------------ UI

    def _build_ui(self):
        central = QWidget()
        central.setObjectName("rootCentral")
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setSpacing(12)
        root_layout.setContentsMargins(18, 16, 18, 16)

        # ── 標題列 ────────────────────────────────────────────────────────
        header_row = QHBoxLayout()
        header_row.setSpacing(10)
        title_lbl = QLabel("Minecraft 模組包翻譯器")
        title_lbl.setObjectName("titleLabel")
        version_chip = QLabel(APP_VERSION)
        version_chip.setObjectName("versionChip")
        version_chip.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.theme_btn = QPushButton()
        self.theme_btn.setObjectName("themeToggle")
        self.theme_btn.setFixedSize(40, 32)
        self.theme_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_btn.setToolTip("切換深色 / 淺色主題")
        self.theme_btn.clicked.connect(self._toggle_theme)

        header_row.addWidget(title_lbl)
        header_row.addWidget(version_chip)
        header_row.addStretch()
        header_row.addWidget(self.theme_btn)
        root_layout.addLayout(header_row)

        # ── 模組包群組 ────────────────────────────────────────────────────
        modpack_group = QGroupBox("模組包")
        mf = QFormLayout(modpack_group)
        mf.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)

        modpack_row = QHBoxLayout()
        self.modpack_edit = QLineEdit()
        self.modpack_edit.setPlaceholderText("模組包實例資料夾路徑…")
        self.modpack_edit.textChanged.connect(self._on_modpack_path_changed)
        _browse_modpack_btn = QPushButton("瀏覽…")
        _browse_modpack_btn.setFixedWidth(80)
        _browse_modpack_btn.clicked.connect(self._browse_modpack)
        modpack_row.addWidget(self.modpack_edit)
        modpack_row.addWidget(_browse_modpack_btn)
        mf.addRow("模組包資料夾：", modpack_row)

        # 一群朋友只要一個人翻：翻好的匯出，其他人匯入就好。
        share_row = QHBoxLayout()
        self.export_btn = QPushButton("匯出翻譯…")
        self.export_btn.clicked.connect(self._on_export_pack)
        self.import_btn = QPushButton("匯入翻譯…")
        self.import_btn.clicked.connect(self._on_import_pack)
        share_help = _make_help_label(
            "一群朋友玩同一個模組包時，只要電腦最好的那位翻譯一次就好。\n"
            "匯出翻譯…：把這台電腦翻好的譯文存成一個 zip 翻譯包，傳給朋友。\n"
            "匯入翻譯…：選好自己的模組包資料夾，再選朋友給的翻譯包，\n"
            "程式會自動掃描並把譯文寫進模組包（原始檔案先備份）。\n"
            "匯入不會啟動翻譯模型，也不需要顯示卡；\n"
            "模組包裡已經是中文的內容不會被覆蓋，翻譯包裡沒有的字串保留英文。"
        )
        share_row.addWidget(self.export_btn)
        share_row.addWidget(self.import_btn)
        share_row.addWidget(share_help)
        share_row.addStretch()
        mf.addRow("翻譯分享：", share_row)

        root_layout.addWidget(modpack_group)

        # ── 模型設定群組 ──────────────────────────────────────────────────
        model_group = QGroupBox("模型設定")
        mgf = QFormLayout(model_group)
        mgf.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)

        # 翻譯模型：基礎模型與 LoRA 適配器依所選模型自動帶入，不讓使用者自己配對——
        # 配錯一組，模型一載入就崩潰。
        model_row = QHBoxLayout()
        self.model_label = QLabel()
        self.model_btn = QPushButton("選擇模型…")
        self.model_btn.clicked.connect(self._open_model_dialog)
        model_help = _make_help_label(
            "選擇翻譯用的本機模型，基礎模型與 LoRA 適配器會依選擇自動帶入。\n"
            "在清單中把滑鼠移到模型上，可查看品質、速度與建議的顯示卡記憶體；\n"
            "未下載的模型點一下即可下載，下載完成後才能切換使用。\n"
            "也可以改用「雲端模型」：自備 API Key 與 Endpoint，費用自付\n"
            "（左鍵啟用、右鍵設定）。"
        )
        model_row.addWidget(self.model_label, stretch=1)
        model_row.addWidget(self.model_btn)
        model_row.addWidget(model_help)
        mgf.addRow("翻譯模型：", model_row)
        self._refresh_model_label()

        # GPU 層數：顯示這次啟動模型服務實際會用的值，一改就存（見 backend.gpu_layers）。
        # 先設好初值才接上存檔，沒動過就不留紀錄，仍跟著初始化腳本的設定走。
        runtime = _installed_backend()
        cpu_only = is_cpu_backend(runtime)
        gpu_row = QHBoxLayout()
        self.gpu_layers_spin = QSpinBox()
        self.gpu_layers_spin.setRange(-1, 200)
        self.gpu_layers_spin.setValue(gpu_layers(runtime, self._cfg.model.n_gpu_layers if self._cfg else -1))
        self.gpu_layers_spin.setFixedWidth(70)
        self.gpu_layers_spin.setEnabled(not cpu_only)
        self.gpu_layers_spin.valueChanged.connect(catalog.save_gpu_layers)
        gpu_help = _make_help_label(_CPU_BACKEND_HELP if cpu_only else _GPU_LAYERS_HELP)
        gpu_row.addWidget(self.gpu_layers_spin)
        gpu_row.addWidget(QLabel("  （−1 = 全 GPU，0 = 僅 CPU）"))
        gpu_row.addWidget(gpu_help)
        gpu_row.addStretch()
        mgf.addRow("GPU 層數：", gpu_row)

        root_layout.addWidget(model_group)

        # ── 選項群組 ──────────────────────────────────────────────────────
        options_group = QGroupBox("選項")
        opt_vbox = QVBoxLayout(options_group)

        checkbox_row = QHBoxLayout()
        self.chk_mods = QCheckBox("翻譯模組 (.jar)")
        self.chk_mods.setChecked(True)
        chk_mods_help = _make_help_label(
            "掃描並翻譯模組 .jar 中的 en_us 語言檔。\n"
            "翻譯結果直接注入回 jar（原始 jar 備份至 mods_bak/）。"
        )
        self.chk_quests = QCheckBox("翻譯任務書")
        self.chk_quests.setChecked(True)
        chk_quests_help = _make_help_label(
            "翻譯 FTB Quests、Heracles、Better Questing 及 KubeJS 的語言字串。\n"
            "原始配置備份至 quests_bak/。"
        )
        checkbox_row.addWidget(self.chk_mods)
        checkbox_row.addWidget(chk_mods_help)
        checkbox_row.addSpacing(16)
        checkbox_row.addWidget(self.chk_quests)
        checkbox_row.addWidget(chk_quests_help)
        checkbox_row.addStretch()

        retry_row = QHBoxLayout()
        self.retry_spin = QSpinBox()
        self.retry_spin.setRange(0, 10)
        self.retry_spin.setValue(3)
        self.retry_spin.setFixedWidth(90)
        retry_help = _make_help_label(
            "當後處理器偵測到佔位符遺失時，自動重試翻譯的次數。\n"
            "適用於含有 {0}、%1$s 等格式代碼的字串。\n"
            "0 = 不重試，直接以原文回退並記錄至 Failed Items/。"
        )
        retry_row.addWidget(QLabel("重試次數："))
        retry_row.addWidget(self.retry_spin)
        retry_row.addWidget(retry_help)
        retry_row.addStretch()

        # 放在既有這一列的尾端，主視窗高度不變。
        self.glossary_btn = QPushButton("自訂用語…")
        self.glossary_btn.clicked.connect(self._open_glossary_dialog)
        glossary_help = _make_help_label(
            "指定英文詞的固定譯法，例如把某個物品名一律翻成你習慣的說法。\n"
            "優先序高於內建的 Minecraft 官方用語，可用來覆蓋官方譯名。\n"
            "設定存在輸出資料夾，程式自動更新時不會被清掉。"
        )
        retry_row.addWidget(self.glossary_btn)
        retry_row.addWidget(glossary_help)

        self.failed_btn = QPushButton("失敗項目…")
        self.failed_btn.setEnabled(False)
        self.failed_btn.clicked.connect(self._reopen_failed_items)
        failed_help = _make_help_label(
            "重新開啟上次翻譯的失敗項目視窗，逐條手動補譯後直接寫回模組包。\n"
            "條目太多時，用視窗右上角的匯出／匯入交給線上大模型批次翻好再讀回來。\n"
            "只在本次執行期間有效；換了模組包資料夾或關掉程式就會失效，\n"
            "此時請重新翻譯一次（已翻好的會走快取，很快）。"
        )
        retry_row.addWidget(self.failed_btn)
        retry_row.addWidget(failed_help)

        opt_vbox.addLayout(checkbox_row)
        opt_vbox.addLayout(retry_row)

        root_layout.addWidget(options_group)

        # ── 操作按鈕 ──────────────────────────────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.scan_btn = QPushButton("🔍  掃描模組包")
        self.scan_btn.setFixedHeight(40)
        self.scan_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scan_btn.clicked.connect(self._on_scan)

        self.translate_btn = QPushButton("▶  開始翻譯")
        self.translate_btn.setObjectName("primaryButton")
        self.translate_btn.setFixedHeight(40)
        self.translate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.translate_btn.setEnabled(False)
        self.translate_btn.clicked.connect(self._on_translate_toggle)

        btn_row.addWidget(self.scan_btn)
        btn_row.addWidget(self.translate_btn)
        root_layout.addLayout(btn_row)

        # ── 進度條（加厚） ────────────────────────────────────────────────
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFixedHeight(24)
        self.progress_bar.setProperty("accent", "blue")
        root_layout.addWidget(self.progress_bar)

        # 速度/時間統計標籤
        self.stats_label = QLabel("")
        self.stats_label.setObjectName("statsLabel")
        self.stats_label.setVisible(False)
        self.stats_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root_layout.addWidget(self.stats_label)

        # ── 掃描結果面板 ──────────────────────────────────────────────────
        result_header = QHBoxLayout()
        result_lbl = QLabel("掃描結果")
        result_lbl.setObjectName("sectionLabel")
        copy_btn = QPushButton("複製")
        copy_btn.setFixedWidth(64)
        copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_btn.clicked.connect(self._copy_log)
        # 回報問題時要附的就是這個檔；按鈕擺在旁邊，使用者才不用自己去翻資料夾。
        open_log_btn = QPushButton("執行紀錄")
        open_log_btn.setFixedWidth(88)
        open_log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_log_btn.setToolTip("開啟本次執行的紀錄檔，回報問題時請附上這個檔案。")
        open_log_btn.clicked.connect(self._open_run_log)
        result_header.addWidget(result_lbl)
        result_header.addStretch()
        result_header.addWidget(open_log_btn)
        result_header.addWidget(copy_btn)
        root_layout.addLayout(result_header)

        self.log_edit = QTextEdit()
        self.log_edit.setReadOnly(True)
        mono = QFont("Consolas", 9)
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.log_edit.setFont(mono)
        self.log_edit.setMinimumHeight(220)
        root_layout.addWidget(self.log_edit, stretch=1)

    # ------------------------------------------------------------------ 瀏覽

    def _browse_modpack(self):
        path = QFileDialog.getExistingDirectory(self, "選擇模組包實例資料夾")
        if path:
            self.modpack_edit.setText(path)

    # ------------------------------------------------------------------ 翻譯模型

    def _local_base_override(self) -> str:
        return self._cfg.model.base_gguf_path if self._cfg else ""

    def _refresh_model_label(self):
        if self._cfg and self._cfg.model.provider != "local":
            remote = self._cfg.model.remote
            self.model_label.setText(f"雲端模型：{remote.model or '（尚未設定）'}")
            self.model_label.setToolTip(
                f"Endpoint：{remote.base_url or '（尚未設定）'}\n"
                "使用你自己的 API Key，翻譯費用由你的 API 帳戶支付。"
            )
            return
        profile = catalog.selected_profile()
        downloaded = catalog.is_downloaded(profile, self._local_base_override())
        self.model_label.setText(profile.name + ("" if downloaded else "（未下載）"))
        self.model_label.setToolTip(catalog.describe(profile))

    def _reload_cfg(self):
        """「選擇模型…」改了選擇或 .env 之後重讀設定：標籤、快取檔路徑都要跟著換。"""
        try:
            self._cfg = load_config(*_CONFIG_FILES)
        except Exception as exc:
            run_log.exception("重新載入設定檔", exc)

    def _open_model_dialog(self):
        model_cfg = self._cfg.model if self._cfg else ModelConfig()
        cache_base = self._cfg.paths.translation_cache_base if self._cfg else None
        dialog = ModelPickerDialog(model_cfg, cache_base, self)
        dialog.exec()
        if dialog.changed or dialog.cloud_saved:
            self._reload_cfg()
        self._refresh_model_label()
        if self._cfg is None:
            return
        remote = self._cfg.model.remote
        if dialog.cloud_saved:
            # Endpoint 與模型名稱可以記；API Key 不行（run_log 也會遮蔽，這裡根本不碰它）。
            self._append_log(
                f"已儲存雲端模型設定：Endpoint {remote.base_url}，模型 {remote.model}，"
                f"最大並行數 {remote.max_concurrency}，最大重試次數 {remote.max_retries}，"
                f"每次請求最多 {remote.batch_size} 條，每分鐘最多請求數 {remote.rpm or '不限'}"
                "（API Key 只存在 .env，不寫入紀錄）"
            )
        if dialog.changed:
            name = (catalog.selected_profile().name if self._cfg.model.provider == "local"
                    else f"雲端模型 {remote.model}（{remote.base_url}）")
            self._append_log(f"已切換翻譯模型：{name}")

    def _model_log_rows(self, cfg) -> list[tuple[str, object]]:
        if cfg.model.provider != "local":
            remote = cfg.model.remote
            return [
                ("翻譯引擎", "雲端模型（OpenAI 相容 API）"),
                ("Endpoint", remote.base_url),
                ("模型名稱", remote.model),
                ("最大並行數", remote.max_concurrency),
                ("最大重試次數", remote.max_retries),
                ("每次請求最多條數", f"{remote.batch_size}（1＝逐條翻譯）"),
                ("每分鐘最多請求數", remote.rpm or "不限"),
                ("連線逾時", f"{remote.timeout:g} 秒"),
            ]
        profile = catalog.selected_profile()
        base = catalog.base_model_file(profile, cfg.model.base_gguf_path)
        return [
            ("翻譯模型", profile.name),
            ("基礎模型", base or "（未下載）"),
            ("LoRA", f"{profile.lora_file}（scale {cfg.model.lora_scale}）"),
            ("服務位址", cfg.model.server_url),
            ("GPU 層數", cfg.model.n_gpu_layers),
        ]

    # ------------------------------------------------------------------ 複製

    def _copy_log(self):
        QApplication.clipboard().setText(self.log_edit.toPlainText())

    # ------------------------------------------------------------------ 紀錄

    def _open_run_log(self):
        log_path = run_log.path()
        if log_path is None or not log_path.exists():
            QMessageBox.information(
                self, "沒有紀錄檔",
                "這次執行還沒有產生紀錄檔。\n輸出資料夾可能無法寫入。",
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_path)))

    def _show_log(self, text: str):
        """寫進畫面的「掃描結果」面板，同時留進執行紀錄檔。"""
        self.log_edit.setPlainText(run_log.redact(text))
        run_log.write(text)

    def _append_log(self, text: str):
        self.log_edit.append(run_log.redact(text))     # 面板內容可以一鍵複製，一樣不能有 API Key
        run_log.write(text)

    # ------------------------------------------------------------------ 主題 / 樣式

    def _toggle_theme(self):
        self._theme_mode = "dark" if self._theme_mode == "light" else "light"
        apply_theme(self._theme_mode)
        self._settings.setValue("ui/theme", self._theme_mode)
        self._update_theme_button()

    def _update_theme_button(self):
        # 顯示「點下去會切換成」的圖示
        self.theme_btn.setText("☀" if self._theme_mode == "dark" else "🌙")

    # ------------------------------------------------------------------ 更新

    def _check_for_updates(self):
        if self._update_check_worker and self._update_check_worker.isRunning():
            return
        self._update_check_worker = UpdateCheckWorker(__version__)
        self._update_check_worker.update_available.connect(self._show_update_dialog)
        self._update_check_worker.start()

    def _show_update_dialog(self, info: UpdateInfo):
        size_mb = info.asset_size / (1024 * 1024) if info.asset_size else 0
        notes = info.notes.strip()
        if len(notes) > 1200:
            notes = notes[:1200].rstrip() + "\n..."
        message = (
            f"目前版本：{APP_VERSION}\n"
            f"最新版本：{info.tag_name}\n"
            f"下載大小：{size_mb:.1f} MB\n\n"
            f"{notes or '此版本沒有 release notes。'}\n\n"
            "是否下載並自動套用更新？程式會關閉，移除舊的虛擬環境與後端設定，"
            "重新執行 setup，完成後再啟動新版。"
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("發現新版本")
        box.setText(message)
        update_btn = box.addButton("自動更新", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("稍後", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is update_btn:
            self._download_and_apply_update(info)

    def _download_and_apply_update(self, info: UpdateInfo):
        if self._translate_worker and self._translate_worker.isRunning():
            QMessageBox.warning(self, "無法更新", "翻譯進行中不能更新。請先停止翻譯。")
            return
        if self._update_download_worker and self._update_download_worker.isRunning():
            return
        self._update_download_worker = UpdateDownloadWorker(info)
        self._update_download_worker.finished_path.connect(self._apply_downloaded_update)
        self._update_download_worker.error.connect(
            lambda msg: QMessageBox.critical(self, "更新失敗", msg)
        )
        self._update_download_worker.start()

    def _apply_downloaded_update(self, zip_path: str):
        try:
            launch_apply_update(Path(zip_path), restart=True)
        except Exception as exc:
            QMessageBox.critical(self, "更新失敗", str(exc))
            return
        QApplication.quit()

    def _set_tone(self, widget, tone: str):
        """設定按鈕語意狀態（""/danger/warning/success），由全域 QSS 上色。"""
        widget.setProperty("tone", tone)
        restyle(widget)

    def _set_accent(self, accent: str):
        """設定進度條顏色（blue/green/orange），由全域 QSS 上色。"""
        self.progress_bar.setProperty("accent", accent)
        restyle(self.progress_bar)

    # ------------------------------------------------------------------ 輔助

    def _validate_inputs(self) -> bool:
        modpack = self.modpack_edit.text().strip()
        if not modpack:
            QMessageBox.warning(self, "缺少輸入", "請選擇模組包資料夾。")
            return False
        if not Path(modpack).exists():
            QMessageBox.warning(self, "路徑無效", f"找不到模組包資料夾：\n{modpack}")
            return False
        if not self.chk_mods.isChecked() and not self.chk_quests.isChecked():
            QMessageBox.warning(self, "選項無效", "請至少勾選「翻譯模組」或「翻譯任務書」其中一項。")
            return False
        return True

    def _build_cfg(self):
        try:
            cfg = load_config(*_CONFIG_FILES)
        except Exception as exc:
            QMessageBox.critical(self, "設定檔錯誤", f"無法載入設定檔：\n{exc}")
            return None

        cfg.model.n_gpu_layers = self.gpu_layers_spin.value()
        cfg.paths.create_output_dirs()
        return cfg

    def _set_busy(self, busy: bool):
        self.scan_btn.setEnabled(not busy)
        # 翻譯途中換模型沒有意義：這一輪的模型服務已經啟動了。
        self.model_btn.setEnabled(not busy)
        # 翻譯途中快取檔隨時在被改寫，匯出／匯入都可能讀到半份。
        self.export_btn.setEnabled(not busy)
        self.import_btn.setEnabled(not busy)
        if busy:
            self.failed_btn.setEnabled(False)
        else:
            self.translate_btn.setEnabled(len(self._scan_targets) > 0)
            self._refresh_failed_button()

    def _refresh_failed_button(self):
        """失敗項目仍對得上目前選的模組包時才讓按。"""
        current = self.modpack_edit.text().strip()
        self.failed_btn.setEnabled(
            bool(self._failed_items)
            and bool(self._translated_modpack_path)
            and current == self._translated_modpack_path
        )

    _SPEED_WINDOW = 30.0   # 秒，滑動視窗寬度
    _STALL_SECS   = 8.0    # 超過此秒數無進度 → 顯示「翻譯中…」

    def _update_stats_label(self):
        now = time.monotonic()
        elapsed = now - self._translation_start_time
        pairs_done = self._pairs_done

        # 已用時間（始終精確）
        elapsed_int = int(elapsed)
        h, rem = divmod(elapsed_int, 3600)
        m, s = divmod(rem, 60)
        elapsed_str = f"{h:02d}:{m:02d}:{s:02d}"

        # 判斷是否正在等待單次長推理
        stalled = (now - self._last_pair_time) > self._STALL_SECS

        if stalled:
            # 模型正在推理一條較長的字串
            speed_str = "翻譯中…"
            eta_str   = "計算中…"
        else:
            # 滑動視窗：取最近 30 秒內的樣本計算速度
            cutoff = now - self._SPEED_WINDOW
            window = [(t, p) for t, p in self._speed_samples if t >= cutoff]
            if len(window) >= 2:
                dt = window[-1][0] - window[0][0]
                dp = window[-1][1] - window[0][1]
                if dt > 0 and dp > 0:
                    speed = dp / dt
                    total_pairs = max(self._scan_total_pairs, pairs_done + 1)
                    remaining  = max(0, total_pairs - pairs_done)
                    eta_int = int(remaining / speed)
                    eh, erem = divmod(eta_int, 3600)
                    em, es = divmod(erem, 60)
                    speed_str = f"{speed:.1f}"
                    eta_str   = f"{eh:02d}:{em:02d}:{es:02d}"
                else:
                    speed_str = "—"
                    eta_str   = "—"
            else:
                speed_str = "—"
                eta_str   = "—"

        self.stats_label.setText(
            f"速度：{speed_str} 句/秒  |  已用時間：{elapsed_str}  |  預計剩餘：{eta_str}"
        )

    # ------------------------------------------------------------------ 掃描

    def _open_glossary_dialog(self):
        output_root = self._cfg.paths.output_root if self._cfg else _PROJECT_ROOT / "outputs"
        GlossaryDialog(custom_glossary_path(output_root), self).exec()

    def _on_scan(self):
        if not self._validate_inputs():
            return
        self._import_mode = False
        self._start_scan()

    def _start_scan(self):
        self._set_busy(True)
        # 重新掃描就是新的一輪；留著上一輪的「✓ 完成」，使用者分不出按下去會做什麼。
        self.translate_btn.setText("▶  開始翻譯")
        self._set_tone(self.translate_btn, "")
        self.translate_btn.setEnabled(False)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setFormat("")
        self._set_accent("blue")
        self.progress_bar.setVisible(True)
        self.stats_label.setVisible(False)
        self.log_edit.setPlainText("")

        run_log.section("掃描模組包")
        run_log.write(
            f"模組包：{self.modpack_edit.text().strip()}\n"
            f"翻譯模組：{self.chk_mods.isChecked()}　翻譯任務書：{self.chk_quests.isChecked()}"
        )

        self._scan_worker = ScanWorker(
            modpack_path=Path(self.modpack_edit.text().strip()),
            skip_mods=not self.chk_mods.isChecked(),
            skip_quests=not self.chk_quests.isChecked(),
            lang_code=(self._cfg.language.code if self._cfg else "zh_tw"),
        )
        self._scan_worker.log.connect(run_log.write)
        self._scan_worker.finished.connect(self._on_scan_finished)
        self._scan_worker.error.connect(self._on_error)
        self._scan_worker.start()

    def _on_scan_finished(self, targets, fmt_counts, total_pairs, samples):
        self._scan_targets     = targets
        self._scan_fmt_counts  = fmt_counts
        self._scan_total_pairs = total_pairs

        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(1)
        self.progress_bar.setVisible(False)
        self._set_busy(False)

        if not targets and self._import_mode:
            self._import_mode = False
            self._show_log("掃描完成 — 模組包裡沒有需要套用翻譯包的檔案。")
            QMessageBox.information(
                self,
                "不需要匯入",
                "掃描完成：這個模組包已經沒有需要翻譯的內容，翻譯包不必套用。",
            )
            return

        if not targets:
            QMessageBox.warning(
                self,
                "未找到翻譯目標",
                "掃描完成，但未找到可翻譯的檔案。\n\n"
                "可能原因：\n"
                "  • 模組包路徑不正確（應選包含 mods/ 資料夾的目錄）\n"
                "  • 該模組包已全部翻譯完成\n"
                "  • 未勾選任何翻譯選項\n"
                "  • 模組語言檔不含英文（en_us）字串",
            )
            self._show_log("掃描完成 — 未找到可翻譯的檔案。")
            return

        modpack_path = self.modpack_edit.text().strip()
        lines = [
            f"遊戲根目錄：{modpack_path}",
            "",
            f"翻譯目標總計：{len(targets)} 個檔案",
        ]
        for fmt, count in sorted(fmt_counts.items()):
            display_fmt = _FMT_NAME_MAP.get(fmt, fmt)
            lines.append(f"  {display_fmt}：{count} 個")

        lines += [
            "",
            f"待翻譯鍵值對總數：{total_pairs:,} 組",
        ]

        if samples:
            lines += ["", "樣本字串（每種格式最多 3 條）："]
            for fmt, fmt_samples in samples.items():
                display_fmt = _FMT_NAME_MAP.get(fmt, fmt)
                lines.append(f"  [{display_fmt}]")
                for mod_id, key, val in fmt_samples:
                    display = val[:80] + "…" if len(val) > 80 else val
                    lines.append(f"    ({mod_id})  {key}")
                    lines.append(f'    → "{display}"')

        self._show_log("\n".join(lines))
        self.translate_btn.setEnabled(True)

        if self._import_mode:
            self._start_translation()

    # ------------------------------------------------------------------ 翻譯分享

    def _on_export_pack(self):
        """「匯出翻譯…」：把本機翻好的譯文打包成一個檔案，交給朋友匯入。"""
        cfg = self._build_cfg()
        if cfg is None:
            return

        modpack = self.modpack_edit.text().strip()
        name = Path(modpack).name if modpack else ""
        desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
        suggested = Path(desktop or Path.home()) / f"翻譯包_{name or '模組包'}_{datetime.now():%Y%m%d}.zip"
        path, _ = QFileDialog.getSaveFileName(self, "匯出翻譯包", str(suggested), "翻譯包 (*.zip)")
        if not path:
            return
        dest = Path(path)
        if dest.suffix.lower() != ".zip":
            dest = dest.with_name(dest.name + ".zip")

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            count = export_pack(
                dest,
                cfg.paths.translation_cache,
                manual_translations_path(cfg.paths.output_root),
                cfg.language.code,
                name,
            )
        except (OSError, ValueError) as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "無法匯出翻譯包", str(exc))
            return
        QApplication.restoreOverrideCursor()

        self._append_log(f"已匯出翻譯包（{count:,} 條譯文）：{dest}")
        QMessageBox.information(
            self,
            "已匯出翻譯包",
            f"已匯出 {count:,} 條譯文：\n{dest}\n\n"
            f"內容是「{catalog.selected_profile().name if cfg.model.provider == 'local' else cfg.model.remote.model}」"
            "翻的譯文與你的手動補譯；"
            "要匯出其他模型翻的譯文，先在「選擇模型…」切換過去再匯出。\n\n"
            "把這個檔案傳給朋友。對方在翻譯器選好自己的模組包資料夾後，"
            "按「匯入翻譯…」選這個檔案即可——不需要解壓縮，也不用重跑翻譯。",
        )

    def _on_import_pack(self):
        """「匯入翻譯…」：把別人的翻譯包併進本機快取，再掃描並直接套用，全程不啟動模型。"""
        if not self._validate_inputs():
            return
        cfg = self._build_cfg()
        if cfg is None:
            return

        downloads = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        path, _ = QFileDialog.getOpenFileName(
            self, "選擇要匯入的翻譯包", downloads or str(Path.home()), "翻譯包 (*.zip)"
        )
        if not path:
            return
        try:
            pack = read_pack(Path(path), cfg.language.code)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "無法匯入翻譯包", str(exc))
            return

        modpack = Path(self.modpack_edit.text().strip())
        answer = QMessageBox.question(
            self,
            "匯入翻譯包",
            f"翻譯包來源：{pack.modpack or '（未註明）'}\n"
            f"匯出時間：{pack.exported_at or '未知'}　翻譯器版本：v{pack.app_version or '?'}\n"
            f"內含譯文：{pack.entries:,} 條\n\n"
            f"接下來會掃描「{modpack.name}」，把對得上的譯文直接寫進模組包，不會啟動翻譯模型。\n"
            "原始檔案會先備份（mods_bak/、quests_bak/ 等），模組包裡已經是中文的內容不會被覆蓋。\n\n"
            "要開始匯入嗎？",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        manual_path = manual_translations_path(cfg.paths.output_root)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            added_cache, added_manual = merge_pack(pack, cfg.paths.translation_cache, manual_path)
        except (OSError, ValueError) as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "無法匯入翻譯包", f"寫入本機快取失敗：\n{exc}")
            return
        QApplication.restoreOverrideCursor()

        run_log.section("匯入翻譯包")
        run_log.table([
            ("翻譯包", path),
            ("來源模組包", pack.modpack or "（未註明）"),
            ("匯出時間", pack.exported_at or "未知"),
            ("匯出版本", f"v{pack.app_version or '?'}"),
            ("內含譯文", f"快取 {len(pack.cache):,}／手動補譯 {len(pack.manual):,}"),
            ("併入本機", f"快取新增 {added_cache:,}／手動補譯新增 {added_manual:,}"),
        ])
        self._import_mode = True
        self._start_scan()

    # ------------------------------------------------------------------ 翻譯

    def _on_translate_toggle(self):
        if self._translate_worker and self._translate_worker.isRunning():
            self._translation_cancelled = True
            self._translate_worker.cancel()
            self.translate_btn.setText("停止中…")
            self.translate_btn.setEnabled(False)
            self._force_stop_timer.start()   # 60 秒後若未停止則強制中止
        else:
            self._start_translation()

    def _start_translation(self):
        if not self._scan_targets:
            QMessageBox.information(self, "請先掃描", "請先執行掃描模組包。")
            return

        cfg = self._build_cfg()
        if cfg is None:
            return

        offline = self._import_mode
        profile = catalog.selected_profile()
        if (
            not offline
            and cfg.model.provider == "local"
            and not catalog.is_downloaded(profile, cfg.model.base_gguf_path)
        ):
            QMessageBox.warning(
                self, "模型尚未下載",
                f"所選的翻譯模型「{profile.name}」還沒下載。\n"
                "請按「選擇模型…」下載完成後再開始翻譯。",
            )
            return

        modpack_path = Path(self.modpack_edit.text().strip()).resolve()

        self.translate_btn.setText("⏹  停止")
        self._set_tone(self.translate_btn, "danger")
        self._set_busy(True)

        n_files = len(self._scan_targets)
        # 用字串對數作為進度條上限，讓進度隨每條字串平滑推進
        # 若掃描未統計出對數（罕見），退回使用檔案數
        n_pairs = self._scan_total_pairs if self._scan_total_pairs > 0 else n_files
        self.progress_bar.setRange(0, n_pairs)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        self._set_accent("blue")
        self.progress_bar.setVisible(True)

        self._translation_start_time = time.monotonic()
        self._translation_total = n_files
        self._current_progress = 0
        self._pairs_done = 0
        self._translation_cancelled = False
        self._abort_reason = ""
        self._limit_resume_at = None
        self._speed_samples.clear()
        self._last_pair_time = time.monotonic()
        self.stats_label.setText("速度：— 句/秒  |  已用時間：00:00:00  |  預計剩餘：—")
        self.stats_label.setVisible(True)
        self._stats_timer.start()

        self._translate_worker = TranslateWorker(
            targets=self._scan_targets,
            cfg=cfg,
            modpack_path=modpack_path,
            retry_count=self.retry_spin.value(),
            offline=offline,
        )
        if offline:
            run_log.section("套用翻譯包（不啟動模型）")
            run_log.table([
                ("待處理檔案", f"{n_files:,}"),
                ("預估字串", f"{self._scan_total_pairs:,}"),
                ("目標語言", cfg.language.code),
                ("快取檔", cfg.paths.translation_cache),
            ])
        else:
            run_log.section("開始翻譯")
            run_log.table([
                ("待處理檔案", f"{n_files:,}"),
                ("預估字串", f"{self._scan_total_pairs:,}"),
                ("重試次數", self.retry_spin.value()),
                ("目標語言", cfg.language.code),
                *self._model_log_rows(cfg),
                ("context / max_tokens", f"{cfg.model.n_ctx} / {cfg.model.max_tokens}"),
                ("temperature / repeat_penalty",
                 f"{cfg.model.temperature} / {cfg.model.repeat_penalty}"),
                ("快取檔", cfg.paths.translation_cache),
            ])

        self._translate_worker.log.connect(run_log.write)
        self._translate_worker.progress.connect(self._on_translate_progress)
        self._translate_worker.pair_progress.connect(self._on_pair_progress)
        self._translate_worker.finished.connect(self._on_translate_finished)
        self._translate_worker.error.connect(self._on_error)
        self._translate_worker.aborted.connect(self._on_translate_aborted)
        self._translate_worker.limit_reached.connect(self._on_limit_reached)
        self._translate_worker.start()

    def _on_translate_progress(self, current: int, total: int, mod_id: str, pairs_done: int):
        # 只追蹤目前第幾個檔案；進度條改由 _on_pair_progress 逐條更新
        self._current_progress = current + 1

    def _on_pair_progress(self, pairs_done: int):
        """每條字串翻譯完成後（節流版）由 worker 呼叫，同步更新進度條與滑動視窗樣本。"""
        now = time.monotonic()
        self._pairs_done = pairs_done
        self._last_pair_time = now
        self._speed_samples.append((now, pairs_done))
        # 進度條以字串對數平滑推進；clamp 防止估算差異造成超出 maximum
        self.progress_bar.setValue(min(pairs_done, self.progress_bar.maximum()))

    def _on_translate_aborted(self, reason: str):
        """雲端模型無法繼續（worker 已停下）。之後的 finished 照「已中止」處理，再說明原因。"""
        self._translation_cancelled = True
        self._abort_reason = reason

    def _on_limit_reached(self, reason: str, resume_at: float):
        """雲端服務的使用上限到了（worker 已停下）。之後的 finished 或 error 改成提醒何時能繼續。"""
        self._translation_cancelled = True
        self._abort_reason = reason
        self._limit_resume_at = resume_at

    def _show_limit_notice(self) -> None:
        """使用上限不是錯誤：講清楚已翻好的都在、幾點可以再繼續。"""
        left = max(0, int(self._limit_resume_at - time.time()))
        hours, minutes = divmod((left + 59) // 60, 60)
        wait = f"{hours} 小時 {minutes} 分鐘" if hours else f"{minutes} 分鐘"
        resume = datetime.fromtimestamp(self._limit_resume_at)
        QApplication.alert(self)        # 使用者多半不在電腦前：視窗不在前景時閃爍工作列
        QMessageBox.information(
            self, "已達雲端模型的使用上限",
            "翻譯已暫停：雲端服務的使用上限到了（例如每日或每分鐘的請求數），這不是錯誤。\n\n"
            f"約在 {resume:%m/%d %H:%M}（{wait}後）可以繼續：到時再按「開始翻譯」，"
            "會從快取接著翻，已翻好的不會重送。\n\n"
            "這次已翻好的部分都存在快取裡，不會遺失。\n\n"
            f"服務的回應：{run_log.redact(self._abort_reason)}",
        )

    def _on_translate_finished(self, translated: int, cached: int, fallback: int,
                               failed_files: int, failed_items=None):
        self._stats_timer.stop()
        self._force_stop_timer.stop()
        self._update_stats_label()
        self._set_busy(False)

        existing = self.log_edit.toPlainText()
        summary_lines = ["", "─" * 40]

        # 中止時同樣記下來：已跑完的那部分失敗項目照樣補得了，只是不主動彈窗打斷。
        self._translated_modpack_path = self.modpack_edit.text().strip()
        self._failed_items = list(failed_items or [])

        action = "匯入" if self._import_mode else "翻譯"
        if self._translation_cancelled:
            self._set_accent("orange")
            self.translate_btn.setText("↩  已停止，繼續？")
            self._set_tone(self.translate_btn, "warning")
            summary_lines.append(f"{action}已中止")
            if self._limit_resume_at is not None:
                summary_lines.append(f"  ⏸ 已達雲端模型的使用上限，已暫停：{self._abort_reason}")
            elif self._abort_reason:
                summary_lines.append(f"  ⚠ 雲端模型無法繼續，已自動停止：{self._abort_reason}")
        else:
            self.progress_bar.setValue(self.progress_bar.maximum())
            self._set_accent("green")
            self.translate_btn.setText("✓  完成")
            self._set_tone(self.translate_btn, "success")
            summary_lines.append(f"{action}完成")

        if self._import_mode:
            summary_lines += [
                f"  套用翻譯包／快取：{cached:,} 組",
                f"  用語庫直接補上：{translated:,} 組",
                f"  翻譯包裡沒有（保留英文）：{fallback:,} 組",
            ]
        else:
            summary_lines += [
                f"  已翻譯：{translated:,} 組",
                f"  快取命中：{cached:,} 組",
                f"  回退（使用原文）：{fallback:,} 組",
            ]

        if failed_files > 0:
            summary_lines.append(
                f"  ⚠ {failed_files} 個模組/任務書含失敗項目 → 詳見 Failed Items/ 資料夾"
            )
        if self._import_mode and fallback > 0:
            summary_lines.append(
                "  可按「失敗項目…」手動補譯，或重新掃描後按「開始翻譯」用本機模型補齊。"
            )
        self.log_edit.setPlainText(existing + "\n" + run_log.redact("\n".join(summary_lines)))
        self.log_edit.moveCursor(QTextCursor.MoveOperation.End)
        run_log.write("\n".join(summary_lines[2:]))     # 略過空行與分隔線

        self._refresh_failed_button()

        if self._limit_resume_at is not None:
            self._show_limit_notice()
        elif self._abort_reason:
            QMessageBox.warning(
                self, "雲端模型無法繼續，已停止翻譯",
                run_log.redact(self._abort_reason) + "\n\n"
                "已翻好的部分都存在快取裡，已經處理完的檔案也已寫回模組包。排除問題後"
                "（例如更新 API Key、儲值、等網路恢復）再按「繼續」，會從快取接著翻。\n"
                "每次錯誤的詳細內容記在執行紀錄（run.log）裡。",
            )

        # 匯入時不主動彈補譯視窗：剩下的多半是匯出者自己也留英文的條目，
        # 朋友只是想套用翻譯，要補的話按鈕還在。
        if failed_items and not self._translation_cancelled and not self._import_mode:
            self._offer_manual_translation(failed_items)

    # ------------------------------------------------------- 失敗項目手動補譯

    def _reopen_failed_items(self):
        """「失敗項目…」按鈕：重開上次翻譯的補譯視窗。"""
        if not self._failed_items:
            return
        self._offer_manual_translation(self._failed_items)

    def _offer_manual_translation(self, failed_items):
        """把失敗項目攤開讓使用者逐條補譯，套用後直接寫回模組包。"""
        rows: list[tuple[str, str, str]] = []
        origins: list[tuple[object, str, str]] = []
        for target, failed in failed_items:
            label = f"{target.mod_id} · {target.format}"
            for key, source in sorted(failed.items()):
                rows.append((label, key, source))
                origins.append((target, key, source))
        if not rows:
            return

        # 重開時把先前補過的填回去，使用者才不用重打，也才改得動打錯的那幾條。
        output_root = self._cfg.paths.output_root if self._cfg else _PROJECT_ROOT / "outputs"
        saved = load_manual_translations(manual_translations_path(output_root))
        initial = {
            index: saved[cache_key(source)]
            for index, (_label, _key, source) in enumerate(rows)
            if cache_key(source) in saved
        }

        dialog = FailedItemsDialog(
            rows, self, initial=initial, export_dir=_PROJECT_ROOT / "Failed Items"
        )
        if dialog.exec() != QDialog.Accepted:
            return
        filled = dialog.translations()
        if not filled:
            return

        lang_code = self._cfg.language.code if self._cfg else "zh_tw"
        grouped: dict[int, tuple[object, dict[str, str]]] = {}
        manual_entries: dict[str, str] = {}
        for row_index, text in filled.items():
            target, key, source = origins[row_index]
            grouped.setdefault(id(target), (target, {}))[1][key] = text
            manual_entries[cache_key(source)] = text

        applied = 0
        problems: list[str] = []
        for target, values in grouped.values():
            try:
                applied += apply_manual_translations(target, values, lang_code)
            except Exception as exc:
                problems.append(f"{target.mod_id}/{target.format}：{exc}")

        save_manual_translations(manual_translations_path(output_root), manual_entries)

        message = f"已將 {applied:,} 條手動譯文寫回模組包，並記住以供下次翻譯沿用。"
        if problems:
            message += "\n\n下列項目寫入失敗：\n" + "\n".join(problems[:8])
            QMessageBox.warning(self, "部分項目未套用", message)
        else:
            QMessageBox.information(self, "已套用", message)
        self._append_log(f"已手動補譯 {applied:,} 條並寫回模組包。")

    # ------------------------------------------------------------------ 錯誤

    def _on_error(self, msg: str):
        self._stats_timer.stop()
        self._force_stop_timer.stop()
        self._import_mode = False
        self.translate_btn.setText("▶  開始翻譯")
        self._set_tone(self.translate_btn, "")
        self.progress_bar.setVisible(False)
        self.stats_label.setVisible(False)
        self._set_busy(False)
        if self._limit_resume_at is not None:
            # 一開始的連線測試就碰到使用上限：不是錯誤，改成提醒何時能繼續。
            self._show_limit_notice()
            return
        run_log.write(f"[錯誤] {msg}")
        QMessageBox.critical(self, "錯誤", run_log.redact(msg))

    # ------------------------------------------------------------------ 強制停止

    def _force_stop_worker(self):
        """
        60 秒逾時安全網：
        1. 向 Python 執行緒注入 SystemExit（比 terminate() 更安全，不在 C 層截斷）
        2. 等待 5 秒讓執行緒清理
        3. 仍未停止才用 QThread.terminate() 作最後手段
        備份已在翻譯開始前完成，即使強制停止也可從 mods_bak/quests_bak/ 還原。
        """
        if not (self._translate_worker and self._translate_worker.isRunning()):
            return

        import ctypes

        thread_id = getattr(self._translate_worker, "_thread_id", None)
        if thread_id is not None:
            ctypes.pythonapi.PyThreadState_SetAsyncExc(
                ctypes.c_ulong(thread_id),
                ctypes.py_object(SystemExit),
            )
            if self._translate_worker.wait(5000):
                return   # 注入成功，執行緒已停止

        # 最後手段
        self._translate_worker.terminate()
        self._translate_worker.wait(2000)

        QMessageBox.warning(
            self,
            "已強制停止",
            "翻譯執行緒因逾時已強制中止。\n\n"
            "如有 JAR 檔案損壞，請從 mods_bak/ 還原。\n"
            "如有任務設定損壞，請從 quests_bak/ 還原。",
        )
        self.translate_btn.setText("↩  已停止，繼續？")
        self._set_tone(self.translate_btn, "warning")
        self._set_busy(False)
        self.translate_btn.setEnabled(True)
        self.stats_label.setVisible(False)

    # ------------------------------------------------------------------ 路徑變更

    def _on_modpack_path_changed(self, new_path: str):
        current_text = self.translate_btn.text()
        if current_text in ("✓  完成", "↩  已停止，繼續？"):
            self._import_mode = False
            self.translate_btn.setText("▶  開始翻譯")
            self._set_tone(self.translate_btn, "")
            self._set_accent("blue")
        self._refresh_failed_button()

    def closeEvent(self, event):
        if self._translate_worker and self._translate_worker.isRunning():
            self._translation_cancelled = True
            run_log.write("使用者關閉視窗，正在中止翻譯…")
            self._translate_worker.cancel()
            if not self._translate_worker.wait(10_000):
                run_log.write("[警告] 執行緒未在 10 秒內結束，改以 terminate() 強制中止")
                self._translate_worker.terminate()
                self._translate_worker.wait(2_000)
        run_log.close()
        event.accept()


class UpdateCheckWorker(QThread):
    update_available = Signal(object)

    def __init__(self, current_version: str):
        super().__init__()
        self._current_version = current_version

    def run(self):
        info = check_for_update(self._current_version)
        if info is not None:
            self.update_available.emit(info)


class UpdateDownloadWorker(QThread):
    finished_path = Signal(str)
    error = Signal(str)

    def __init__(self, info: UpdateInfo):
        super().__init__()
        self._info = info

    def run(self):
        try:
            path = download_update(self._info)
            self.finished_path.emit(str(path))
        except Exception as exc:
            self.error.emit(str(exc))
