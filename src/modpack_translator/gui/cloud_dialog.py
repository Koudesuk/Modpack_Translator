"""雲端模型設定：Endpoint、API Key、模型名稱、最大並行數、最大重試次數。

在「選擇模型…」的「雲端模型」上按滑鼠右鍵開啟；第一次啟用雲端模型、設定還不完整時
也會自動跳出。按「儲存」才寫進 .env（見 modpack_translator.model.cloud）。

優先推薦 OrcaRouter（見 modpack_translator.model.orcarouter）：Endpoint 預先帶入，
「使用 OrcaRouter 登入」可以在瀏覽器授權後自動取得 API Key。Endpoint 不強制，
使用者可以改成任何 OpenAI 相容的服務。模型名稱可從推薦清單挑，也可以自行輸入。
"""

from __future__ import annotations

import re

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStyledItemDelegate,
    QVBoxLayout,
)

from modpack_translator import run_log
from modpack_translator.config import RemoteAPIConfig
from modpack_translator.model import cloud, orcarouter
from modpack_translator.version import APP_NAME

_CONCURRENCY_TIP = (
    "同時送出幾個翻譯請求。越高翻得越快，但也越容易撞到服務商的速率限制（HTTP 429）。\n"
    "撞到時程式會自動依服務的 Retry-After 暫停所有請求再繼續，不會因此失敗；\n"
    "免費或低額度的帳號建議 1–4，付費帳號可以再調高。"
)
_RETRIES_TIP = (
    "網路中斷、逾時、HTTP 429 請求太頻繁、服務端故障（HTTP 5xx）時，同一條最多重試幾次。\n"
    "每次重試前等 2、4、8…秒逐步拉長（最長 60 秒）；服務有給 Retry-After 時照它等。\n"
    "重試用完仍失敗代表網路或服務出了問題，程式會停下整輪翻譯，已完成的部分照常保留。\n"
    "設為 0＝不重試，遇到第一次錯誤就停。"
)
_BATCH_TIP = (
    "一次請求翻幾條（批次翻譯）。整包先分批翻進快取，請求數只剩逐條翻譯的幾十分之一，\n"
    "對每天、每分鐘請求數有限的免費模型特別有效；system prompt 由整批分攤，付費模型也比較省。\n"
    "每條回來都照樣逐條驗證，沒過的集中起來整包翻完後再批次重試，不會把錯的寫進去。\n"
    "一批太大時模型較容易漏翻（會自動重試）、單次請求也等比較久；說明書等長文會自動少放幾條。\n"
    "設為 1＝逐條翻譯（每條一次請求）。"
)
_RPM_TIP = (
    "每分鐘最多送出幾個請求，照服務商的速率上限（RPM）填，程式會在送出前自己排隊，\n"
    "不會撞到 HTTP 429 白白浪費請求（有些服務被拒的請求也算進每日額度）。\n"
    "例如免費模型常見的上限是每分鐘 10～20 次。設為 0＝不限。"
)
_MODEL_TIP = (
    "推薦清單是翻譯品質與穩定度較佳的模型，但費用依模型差很多；滑鼠移到清單中的模型上\n"
    f"可查看優缺點與費用。清單只是推薦、不是限制：也可以直接輸入 {orcarouter.NAME} 或\n"
    "其他服務商提供的任何模型名稱。"
)
# OrcaRouter 提供的「Connect with OrcaRouter」按鈕配色。
_ORCA_BUTTON_STYLE = (
    "QPushButton { background-color: #1f6ae0; color: white; border: none; border-radius: 8px;"
    " padding: 7px 16px; font-weight: 600; }"
    "QPushButton:hover { background-color: #1a5cc4; }"
    "QPushButton:disabled { background-color: #7d9fd6; }"
)


class OrcaLoginWorker(QThread):
    """在背景跑 OrcaRouter 的 PKCE 登入：等瀏覽器回呼最久 10 分鐘，不能卡住介面。"""

    open_url = Signal(str)
    succeeded = Signal(str, str)        # API Key, 寫入 .env 失敗時的錯誤訊息（成功為空字串）
    failed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            key = orcarouter.login(APP_NAME, self.open_url.emit, lambda: self._cancelled)
        except orcarouter.LoginError as exc:
            self.failed.emit(str(exc))
            return
        except Exception as exc:       # 不讓背景執行緒的例外悄悄消失
            self.failed.emit(f"登入失敗：{exc.__class__.__name__}")
            return
        # 拿到就立刻存：設定視窗可能已經被關掉，OrcaRouter 每人每天只能發 10 把 key，不能弄丟。
        try:
            cloud.save_key(orcarouter.KEY_ENV, key)
            error = ""
        except OSError as exc:
            error = str(exc)
        run_log.write(
            f"已透過 {orcarouter.NAME} 登入取得 API Key"
            + (f"，但寫入 .env 失敗：{error}" if error else f"（只存在 .env 的 {orcarouter.KEY_ENV}，不寫入紀錄）")
        )
        self.succeeded.emit(key, error)


class CloudSettingsDialog(QDialog):
    def __init__(self, remote: RemoteAPIConfig, parent=None) -> None:
        super().__init__(parent)
        self.remote = remote.model_copy()       # 按「儲存」後是存好的值，給呼叫端讀
        self._login: OrcaLoginWorker | None = None
        self.setWindowTitle("雲端模型設定")
        self.setMinimumWidth(620)

        layout = QVBoxLayout(self)
        intro = QLabel(
            "使用你自己的 API Key 連線任何 OpenAI 相容的服務，翻譯費用由你的 API 帳戶支付。\n"
            f"推薦使用 {orcarouter.NAME}：一把 API Key 就能使用上百種模型，按下方按鈕登入即可自動取得 API Key。"
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        login_row = QHBoxLayout()
        self.login_btn = QPushButton(f"使用 {orcarouter.NAME} 登入並取得 API Key")
        self.login_btn.setStyleSheet(_ORCA_BUTTON_STYLE)
        self.login_btn.setToolTip(
            f"在瀏覽器開啟 {orcarouter.NAME} 的授權頁面，登入（或註冊）後按 Approve，\n"
            "翻譯器會自動取得 API Key 並存進本機的 .env。授權頁面 10 分鐘內有效。"
        )
        self.login_btn.clicked.connect(self._start_login)
        self.cancel_login_btn = QPushButton("取消登入")
        self.cancel_login_btn.clicked.connect(self._cancel_login)
        self.cancel_login_btn.setVisible(False)
        signup = QLabel(f'<a href="{orcarouter.REFERRAL_URL}">還沒有帳號？註冊 {orcarouter.NAME}</a>')
        signup.setOpenExternalLinks(True)
        signup.setToolTip(f"在瀏覽器開啟 {orcarouter.NAME} 網站，註冊後也可以在網站上手動建立 API Key。")
        login_row.addWidget(self.login_btn)
        login_row.addWidget(self.cancel_login_btn)
        login_row.addWidget(signup)
        login_row.addStretch()
        layout.addLayout(login_row)
        self.login_status = QLabel("")
        self.login_status.setWordWrap(True)
        self.login_status.setVisible(False)
        layout.addWidget(self.login_status)

        form = QFormLayout()
        self.url_edit = QLineEdit(remote.base_url)
        self.url_edit.setPlaceholderText(f"預設為 {orcarouter.NAME}：{orcarouter.BASE_URL}")
        self.url_edit.editingFinished.connect(self._on_endpoint_changed)
        reset_url = QPushButton(f"改回 {orcarouter.NAME}")
        reset_url.setToolTip(f"Endpoint 設回 {orcarouter.BASE_URL}")
        reset_url.clicked.connect(lambda: self._set_endpoint(orcarouter.BASE_URL))
        url_row = QHBoxLayout()
        url_row.addWidget(self.url_edit, stretch=1)
        url_row.addWidget(reset_url)

        self._key_env = cloud.key_env(remote.base_url, remote.api_key_env)
        self._loaded_key = cloud.api_key(self._key_env)
        self.key_edit = QLineEdit(self._loaded_key)
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("例：sk-orca-…")
        show_key = QCheckBox("顯示")
        show_key.toggled.connect(lambda on: self.key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        key_row = QHBoxLayout()
        key_row.addWidget(self.key_edit, stretch=1)
        key_row.addWidget(show_key)

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        # 清單項目才吃得到主題的 ::item 樣式（間距、選取色），跟其他清單一致。
        self.model_combo.setItemDelegate(QStyledItemDelegate(self.model_combo))
        for index, model in enumerate(orcarouter.RECOMMENDED_MODELS):
            self.model_combo.addItem(model.id)
            self.model_combo.setItemData(index, orcarouter.describe(model), Qt.ItemDataRole.ToolTipRole)
        self.model_combo.setCurrentIndex(-1)
        self.model_combo.setEditText(remote.model)
        self.model_combo.lineEdit().setPlaceholderText("從推薦清單挑選，或直接輸入模型名稱")
        self.model_combo.currentTextChanged.connect(self._on_model_changed)
        self.model_info = QLabel("")
        self.model_info.setWordWrap(True)

        self.concurrency_spin = _spin(remote.max_concurrency, cloud.CONCURRENCY_RANGE, _CONCURRENCY_TIP)
        self.retries_spin = _spin(remote.max_retries, cloud.RETRIES_RANGE, _RETRIES_TIP)
        self.batch_spin = _spin(remote.batch_size, cloud.BATCH_SIZE_RANGE, _BATCH_TIP)
        self.rpm_spin = _spin(remote.rpm, cloud.RPM_RANGE, _RPM_TIP)
        self.rpm_spin.setSpecialValueText("不限")
        form.addRow("Endpoint：", url_row)
        form.addRow("API Key：", key_row)
        form.addRow("模型名稱：", self.model_combo)
        form.addRow("", self.model_info)
        form.addRow("最大並行數（Max Concurrency）：", self.concurrency_spin)
        form.addRow("最大重試次數（Max Retries）：", self.retries_spin)
        form.addRow("每次請求最多條數（Batch Size）：", self.batch_spin)
        form.addRow("每分鐘最多請求數（RPM）：", self.rpm_spin)
        layout.addLayout(form)
        self._on_model_changed(remote.model)

        note = QLabel(
            f"API Key 只存在本機的 {cloud.ENV_FILE.name} 檔案，不會寫進執行紀錄；"
            "Endpoint、模型名稱、並行數、重試次數、每次請求條數與每分鐘請求數會記在執行紀錄裡，方便查問題。\n"
            "每個雲端模型的翻譯快取分開存，換模型名稱後會由新模型重新翻譯。"
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        buttons = QHBoxLayout()
        buttons.addStretch()
        save_btn = QPushButton("儲存")
        save_btn.setObjectName("primaryButton")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self.accept)
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(save_btn)
        buttons.addWidget(cancel_btn)
        layout.addLayout(buttons)
        self._saved_state = self._state()

    def _state(self) -> tuple:
        """畫面上目前的設定值；跟開啟時不同＝有還沒儲存的修改。"""
        return (
            self.url_edit.text(), self.key_edit.text(), self.model_combo.currentText(),
            self.concurrency_spin.value(), self.retries_spin.value(),
            self.batch_spin.value(), self.rpm_spin.value(),
        )

    # ------------------------------------------------------------ Endpoint 與 API Key

    def _set_endpoint(self, url: str) -> None:
        self.url_edit.setText(url)
        self._on_endpoint_changed()

    def _on_endpoint_changed(self) -> None:
        """OrcaRouter 與其他 Endpoint 的 API Key 分開存：換 Endpoint 時，若 key 欄位還是剛才
        載入的那把（使用者沒改過），換成新 Endpoint 存過的 key；使用者自己輸入的不動。"""
        new_env = cloud.key_env(self.url_edit.text(), self.remote.api_key_env)
        if new_env == self._key_env:
            return
        if self.key_edit.text() == self._loaded_key:
            self._loaded_key = cloud.api_key(new_env)
            self.key_edit.setText(self._loaded_key)
        self._key_env = new_env

    # ------------------------------------------------------------ 推薦模型

    def _on_model_changed(self, text: str) -> None:
        model = orcarouter.recommended(text)
        if model is not None:
            self.model_info.setText(
                f"{model.name}：每百萬 token 輸入 US${model.price_in:g}／輸出 US${model.price_out:g}，"
                f"每翻譯 1 萬條粗估約 {model.cost_text}（滑鼠移到這裡看優缺點）"
            )
            self.model_info.setToolTip(orcarouter.describe(model))
            self.model_combo.setToolTip(orcarouter.describe(model))
        else:
            self.model_info.setText(
                "自訂模型：費用請參考服務商的價格表。" if text.strip()
                else "請從清單挑一個推薦模型（滑鼠移到清單中的模型上可查看優缺點與費用），或直接輸入。"
            )
            self.model_info.setToolTip("")
            self.model_combo.setToolTip(_MODEL_TIP)

    # ------------------------------------------------------------ OrcaRouter 登入

    def _start_login(self) -> None:
        self._login = OrcaLoginWorker()
        self._login.open_url.connect(self._open_url)
        self._login.succeeded.connect(self._on_login_succeeded)
        self._login.failed.connect(self._on_login_failed)
        self.login_btn.setEnabled(False)
        self.cancel_login_btn.setVisible(True)
        self._show_status(
            f"已在瀏覽器開啟 {orcarouter.NAME} 的授權頁面：請登入（或註冊）後按「Approve」。"
            "授權頁面 10 分鐘內有效。"
        )
        self._login.start()

    def _open_url(self, url: str) -> None:
        if not QDesktopServices.openUrl(QUrl(url)):
            self._show_status("無法自動開啟瀏覽器，請手動複製這個網址到瀏覽器：\n" + url)

    def _on_login_succeeded(self, key: str, save_error: str) -> None:
        self._finish_login()
        if save_error:
            self._show_status(f"已取得 API Key，但寫入 {cloud.ENV_FILE.name} 失敗：{save_error}。按「儲存」會再試一次。")
        else:
            self._show_status(f"✓ 已取得 {orcarouter.NAME} API Key 並存好。選好模型後按「儲存」。")
        self._set_endpoint(orcarouter.BASE_URL)
        self.key_edit.setText(key)
        self._loaded_key = key

    def _on_login_failed(self, message: str) -> None:
        self._finish_login()
        self._show_status(f"⚠ {message}")
        run_log.write(f"{orcarouter.NAME} 登入未完成：{message}")

    def _finish_login(self) -> None:
        if self._login is not None:
            self._login.wait()
            self._login = None
        self.login_btn.setEnabled(True)
        self.cancel_login_btn.setVisible(False)

    def _cancel_login(self) -> None:
        if self._login is not None:
            self._login.cancel()            # 0.5 秒內會回報「已取消登入」

    def _show_status(self, text: str) -> None:
        self.login_status.setText(text)
        self.login_status.setVisible(True)

    # ------------------------------------------------------------ 儲存 / 關閉

    def accept(self) -> None:
        # 從網頁複製的網址與金鑰常夾著空白或換行，直接去掉；模型名稱只去頭尾。
        url = "".join(self.url_edit.text().split())
        key = "".join(self.key_edit.text().split())
        model = self.model_combo.currentText().strip()
        missing = [name for name, value in (("Endpoint", url), ("API Key", key), ("模型名稱", model))
                   if not value]
        if missing:
            QMessageBox.warning(self, "設定不完整", "請填寫：" + "、".join(missing))
            return
        if not re.match(r"https?://", url, re.IGNORECASE):
            QMessageBox.warning(self, "Endpoint 格式不對", "Endpoint 必須以 http:// 或 https:// 開頭。")
            return
        concurrency, retries = self.concurrency_spin.value(), self.retries_spin.value()
        batch_size, rpm = self.batch_spin.value(), self.rpm_spin.value()
        try:
            cloud.save_settings(url, model, key, concurrency, retries, self.remote.api_key_env,
                                batch_size=batch_size, rpm=rpm)
        except OSError as exc:
            QMessageBox.warning(self, "無法儲存", f"無法寫入 {cloud.ENV_FILE}：\n{exc}")
            return
        self._stop_login()
        self.remote.base_url = cloud.normalize_base_url(url)
        self.remote.model = model
        self.remote.max_concurrency = concurrency
        self.remote.max_retries = retries
        self.remote.batch_size = batch_size
        self.remote.rpm = rpm
        super().accept()

    def reject(self) -> None:
        """「取消」、Esc、視窗右上角的 X 都會走到這裡：有改過就先問要儲存還是放棄。"""
        if self._state() != self._saved_state:
            box = QMessageBox(
                QMessageBox.Icon.Question, "設定尚未儲存",
                "雲端模型設定已經修改，但還沒有儲存。\n要儲存這些修改嗎？",
                QMessageBox.StandardButton.NoButton, self,
            )
            save = box.addButton("儲存", QMessageBox.ButtonRole.AcceptRole)
            discard = box.addButton("放棄修改", QMessageBox.ButtonRole.DestructiveRole)
            stay = box.addButton("繼續編輯", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(save)
            box.setEscapeButton(stay)
            box.exec()
            if box.clickedButton() is save:
                self.accept()           # 設定不完整時 accept 會提示並留在視窗裡
                return
            if box.clickedButton() is not discard:
                return
        self._stop_login()
        super().reject()

    def _stop_login(self) -> None:
        if self._login is not None:
            self._login.succeeded.disconnect()
            self._login.failed.disconnect()
            self._login.cancel()
            self._login.wait()
            self._login = None


def _spin(value: int, limits: tuple[int, int], tip: str) -> QSpinBox:
    spin = QSpinBox()
    spin.setRange(*limits)
    spin.setValue(min(max(value, limits[0]), limits[1]))
    spin.setToolTip(tip)
    return spin
