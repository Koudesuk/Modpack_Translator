"""「選擇模型…」對話框。

* 清單列出 catalog 裡的每個翻譯模型；沒下載的在名稱後面標「（未下載）」。
* 滑鼠移到項目上顯示該模型的品質、速度、建議顯示卡記憶體與優缺點。
* 點未下載的模型 → 詢問是否下載 → 在對話框裡顯示進度，可取消。
* 下載好的模型才能按「使用此模型」（或雙擊）切換。
* 清單最後一列是「雲端模型」：左鍵啟用、右鍵開設定（Endpoint、API Key、模型名稱）；
  設定還不完整時，左鍵會先開設定、存好才啟用。

下載在子行程跑（modpack_translator.model.download），取消時直接結束子行程；
HuggingFace 會保留未完成的檔案，下次從中斷處續傳。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from modpack_translator.config import ModelConfig, model_cache_path
from modpack_translator.gui.cloud_dialog import CloudSettingsDialog
from modpack_translator.gui.theme import active_palette
from modpack_translator.model import catalog, cloud, orcarouter
from modpack_translator.model.download import STAGE_LORA

_STAGE_TEXT = {STAGE_LORA: "下載 LoRA 適配器", "base": "下載基礎模型"}


class ModelDownloadWorker(QThread):
    # 階段, 已下載 bytes, 總 bytes。用 object：Qt 的 int 只有 32 位元（上限約 2.1 GB），
    # 基礎模型 5～7 GB 會溢位成負數，進度條就只剩忙碌動畫。
    progress = Signal(str, object, object)
    done = Signal(bool, str)              # 成功？, 失敗訊息

    def __init__(self, model_id: str, local_base: str) -> None:
        super().__init__()
        self._model_id = model_id
        self._local_base = local_base
        self._process: subprocess.Popen | None = None
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        if self._process is not None and self._process.poll() is None:
            self._process.kill()

    def run(self) -> None:
        src = str(catalog.PROJECT_ROOT / "src")
        env = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH", "")) if p),
            "PYTHONIOENCODING": "utf-8",
        }
        command = [
            sys.executable, "-m", "modpack_translator.model.download", self._model_id,
            "--local-base", self._local_base, "--progress-lines",
        ]
        messages: list[str] = []
        try:
            self._process = subprocess.Popen(
                command,
                cwd=catalog.PROJECT_ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            assert self._process.stdout is not None
            for line in self._process.stdout:
                parts = line.split()
                if len(parts) == 4 and parts[0] == "PROGRESS":
                    self.progress.emit(parts[1], int(parts[2]), int(parts[3]))
                elif line.strip() and line.strip() != "DONE":
                    messages.append(line.rstrip())
            code = self._process.wait()
        except OSError as exc:
            self.done.emit(False, f"無法啟動下載程序：{exc}")
            return
        if self._cancelled:
            self.done.emit(False, "已取消下載。下次下載會從中斷處繼續。")
        elif code == 0:
            self.done.emit(True, "")
        else:
            detail = "\n".join(messages[-12:]).replace("ERROR ", "", 1)
            self.done.emit(False, detail or f"下載程序結束碼 {code}")


CLOUD_ITEM = "cloud"        # 清單中「雲端模型」那一列的代號


def _is_cloud(item: QListWidgetItem | None) -> bool:
    return item is not None and item.data(Qt.ItemDataRole.UserRole) == CLOUD_ITEM


class ModelPickerDialog(QDialog):
    def __init__(
        self,
        model_cfg: ModelConfig,
        cache_base: Path | None = None,
        parent=None,
    ) -> None:
        """`model_cfg` 是 load_config 合併好的模型設定（含 GUI 的選擇與 .env）。

        `cache_base` 是翻譯快取的原始路徑（paths.translation_cache_base），用來判斷要切過去的
        模型有沒有快取；None＝無從判斷，切換時不提醒。
        """
        super().__init__(parent)
        self._local_base = model_cfg.base_gguf_path
        self._cache_base = cache_base
        self._provider = model_cfg.provider
        self._remote = model_cfg.remote.model_copy()
        self._worker: ModelDownloadWorker | None = None
        self._downloading: catalog.ModelProfile | None = None
        self.changed = False                  # 使用中的模型有沒有換
        self.cloud_saved = False              # 雲端模型設定有沒有存過
        self.setWindowTitle("選擇模型")
        self.setMinimumSize(520, 340)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "滑鼠移到模型上可查看優缺點；點一下未下載的模型即可下載。\n"
            "「雲端模型」：左鍵點一下啟用，右鍵點一下設定 Endpoint、API Key 與模型名稱（費用自付）。\n"
            "每個模型的翻譯快取分開存：換模型後會由新模型重新翻譯，不沿用其他模型的譯文，\n"
            "切回原本的模型時它的快取還在。已經寫進模組包的中文不會被重翻。"
        ))

        self.list = QListWidget(self)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._on_context_menu)
        self.list.itemClicked.connect(self._on_item_clicked)
        self.list.itemDoubleClicked.connect(lambda _item: self._apply())
        self.list.currentItemChanged.connect(lambda *_: self._update_buttons())
        layout.addWidget(self.list)

        progress_row = QHBoxLayout()
        self.progress_label = QLabel("")
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setProperty("accent", "blue")
        self.cancel_download_btn = QPushButton("取消下載")
        self.cancel_download_btn.clicked.connect(self._cancel_download)
        progress_row.addWidget(self.progress_label)
        progress_row.addWidget(self.progress_bar, stretch=1)
        progress_row.addWidget(self.cancel_download_btn)
        self._progress_widgets = (self.progress_label, self.progress_bar, self.cancel_download_btn)
        for widget in self._progress_widgets:
            widget.setVisible(False)
        layout.addLayout(progress_row)

        button_row = QHBoxLayout()
        button_row.addStretch()
        self.use_btn = QPushButton("使用此模型")
        self.use_btn.setObjectName("primaryButton")
        self.use_btn.clicked.connect(self._apply)
        close_btn = QPushButton("關閉")
        close_btn.clicked.connect(self.reject)
        button_row.addWidget(self.use_btn)
        button_row.addWidget(close_btn)
        layout.addLayout(button_row)

        self._refresh()

    # ------------------------------------------------------------ 清單

    def _refresh(self) -> None:
        """重建清單。剛開啟時選取使用中的模型；之後（下載完、改完雲端設定）停在原本選的那列。"""
        previous_row = self.list.currentRow()       # 剛開啟時清單是空的：-1
        selected_id = catalog.selected_model_id()
        local_in_use = self._provider == catalog.LOCAL_PROVIDER
        muted = QColor(active_palette().text_muted)
        self.list.clear()
        in_use_row = 0
        for profile in catalog.MODEL_PROFILES:
            downloaded = catalog.is_downloaded(profile, self._local_base)
            text = profile.name
            if local_in_use and profile.id == selected_id:
                text += "　✓ 使用中"
                in_use_row = self.list.count()
            if not downloaded:
                text += "　（未下載）"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, profile.id)
            item.setToolTip(catalog.describe(profile))
            if not downloaded:
                item.setForeground(muted)
            self.list.addItem(item)
        if self._provider == catalog.CLOUD_PROVIDER:
            in_use_row = self.list.count()
        self.list.addItem(self._cloud_item())
        self.list.setCurrentRow(previous_row if previous_row >= 0 else in_use_row)
        self.list.scrollToItem(self.list.currentItem())
        self._update_buttons()

    def _cloud_item(self) -> QListWidgetItem:
        remote = self._remote
        text = f"雲端模型：{remote.model}" if remote.model else "雲端模型（尚未設定）"
        if self._provider == catalog.CLOUD_PROVIDER:
            text += "　✓ 使用中"
        tip = [
            "雲端模型（OpenAI 相容 API，費用自付）",
            "使用你自己的 API Key 與自訂的 Endpoint，可自行選擇想要的雲端模型進行翻譯，",
            "翻譯費用由你的 API 帳戶支付。",
            f"推薦使用 {orcarouter.NAME}：一把 API Key 可用上百種模型，設定裡可以一鍵登入取得 API Key；",
            "Endpoint 不強制，也可以改成任何 OpenAI 相容的服務。",
            "",
            "左鍵點一下：啟用雲端模型（還沒設定時會先開啟設定）",
            "右鍵點一下：設定 Endpoint、API Key、模型名稱、並行數、重試次數、每次請求條數與每分鐘請求數",
        ]
        if remote.base_url or remote.model:
            tip += [
                "",
                f"Endpoint：{remote.base_url or '（尚未設定）'}",
                f"模型名稱：{remote.model or '（尚未設定）'}",
                f"最大並行數：{remote.max_concurrency}　最大重試次數：{remote.max_retries}",
                f"每次請求最多：{remote.batch_size} 條　每分鐘最多請求數：{remote.rpm or '不限'}",
            ]
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, CLOUD_ITEM)
        item.setToolTip("\n".join(tip))
        return item

    def _profile_of(self, item: QListWidgetItem | None) -> catalog.ModelProfile | None:
        # 不能把雲端那一列交給 get_profile：不認得的代號會被當成預設的本機模型。
        if item is None or _is_cloud(item):
            return None
        return catalog.get_profile(item.data(Qt.ItemDataRole.UserRole))

    def _update_buttons(self) -> None:
        item = self.list.currentItem()
        if _is_cloud(item):
            usable = self._provider != catalog.CLOUD_PROVIDER
        else:
            profile = self._profile_of(item)
            usable = (
                profile is not None
                and catalog.is_downloaded(profile, self._local_base)
                and (profile.id != catalog.selected_model_id()
                     or self._provider != catalog.LOCAL_PROVIDER)
            )
        self.use_btn.setEnabled(self._worker is None and usable)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        """只有左鍵會觸發（Qt 6 的 itemClicked 不含右鍵）。"""
        if self._worker is not None:
            return
        if _is_cloud(item):
            self._use_cloud()
            return
        profile = self._profile_of(item)
        if profile is None:
            return
        if catalog.is_downloaded(profile, self._local_base):
            return
        if self._confirm(
            "下載模型",
            f"「{profile.name}」尚未下載。\n\n"
            f"下載大小：約 {profile.download_gb:g} GB（已下載的部分會略過）\n"
            f"建議顯示卡記憶體：{profile.vram_gb} GB 以上\n\n"
            "優缺點可以把滑鼠移到清單中的模型上查看。",
            "下載",
        ):
            self._start_download(profile)

    def _confirm(self, title: str, text: str, ok_text: str, cancel_text: str = "取消") -> bool:
        """中文按鈕的確認框（QMessageBox.question 的按鈕是英文 Yes／No）。"""
        box = QMessageBox(QMessageBox.Icon.Question, title, text, QMessageBox.StandardButton.NoButton, self)
        ok = box.addButton(ok_text, QMessageBox.ButtonRole.AcceptRole)
        box.addButton(cancel_text, QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(ok)
        box.exec()
        return box.clickedButton() is ok

    # ------------------------------------------------------------ 下載

    def _start_download(self, profile: catalog.ModelProfile) -> None:
        self._downloading = profile
        self._worker = ModelDownloadWorker(profile.id, self._local_base)
        # 一律接到本對話框的方法，不用 lambda：沒有接收物件的 lambda 會在背景執行緒
        # 直接執行，等於從下載執行緒去動 GUI 元件。
        self._worker.progress.connect(self._on_progress)
        self._worker.done.connect(self._on_download_done)
        self.progress_label.setText("準備下載…")
        self.progress_bar.setRange(0, 0)          # 拿到檔案大小前先顯示忙碌動畫
        for widget in self._progress_widgets:
            widget.setVisible(True)
        self.cancel_download_btn.setEnabled(True)
        self.list.setEnabled(False)
        self._update_buttons()
        self._worker.start()

    def _on_progress(self, stage: str, done: int, total: int) -> None:
        label = _STAGE_TEXT.get(stage, "下載中")
        if total > 0:
            self.progress_bar.setRange(0, 1000)
            self.progress_bar.setValue(int(done * 1000 / total))
            self.progress_bar.setFormat(f"{done / 1e9:.2f} / {total / 1e9:.2f} GB（%p%）")
        else:
            self.progress_bar.setRange(0, 0)
        self.progress_label.setText(label)

    def _on_download_done(self, ok: bool, message: str) -> None:
        profile = self._downloading
        if self._worker is not None:
            self._worker.wait()
        self._worker = None
        for widget in self._progress_widgets:
            widget.setVisible(False)
        self.list.setEnabled(True)
        self._refresh()
        if ok:
            QMessageBox.information(
                self, "下載完成",
                f"「{profile.name}」已下載完成。\n選取它後按「使用此模型」即可切換。",
            )
        else:
            QMessageBox.warning(self, "下載未完成", message)

    def _cancel_download(self) -> None:
        if self._worker is not None:
            self.cancel_download_btn.setEnabled(False)
            self.progress_label.setText("正在取消…")
            self._worker.cancel()

    # ------------------------------------------------------------ 套用 / 關閉

    def _apply(self) -> None:
        item = self.list.currentItem()
        if self._worker is not None:
            return
        if _is_cloud(item):
            self._use_cloud()
            return
        profile = self._profile_of(item)
        if profile is None or not catalog.is_downloaded(profile, self._local_base):
            return
        if profile.id != catalog.selected_model_id() or self._provider != catalog.LOCAL_PROVIDER:
            if not self._confirm_without_cache(
                f"「{profile.name}」",
                self._cache_path(catalog.LOCAL_PROVIDER, model_id=profile.id),
                f"整包翻譯可能需要比較長的時間（這個模型的速度：{profile.speed}）。",
            ):
                return
            catalog.save_selected_model(profile.id)
            catalog.save_selected_provider(catalog.LOCAL_PROVIDER)
            self._provider = catalog.LOCAL_PROVIDER
            self.changed = True
        self.accept()

    # ------------------------------------------------------------ 雲端模型

    def _on_context_menu(self, pos) -> None:
        """右鍵點「雲端模型」：開設定。本機模型沒有右鍵功能。"""
        if self._worker is None and _is_cloud(self.list.itemAt(pos)):
            self._edit_cloud()

    def _edit_cloud(self) -> bool:
        """開雲端模型設定；按「儲存」回 True。"""
        dialog = CloudSettingsDialog(self._remote, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        self._remote = dialog.remote
        self.cloud_saved = True
        self._refresh()
        return True

    def _use_cloud(self) -> None:
        """左鍵點「雲端模型」：設定還不完整就先開設定，存好再啟用。"""
        current = cloud.settings(self._remote.base_url, self._remote.model, self._remote.api_key_env)
        if not current.complete and not self._edit_cloud():
            return
        if self._provider == catalog.CLOUD_PROVIDER:
            return
        if not self._confirm_without_cache(
            f"雲端模型「{self._remote.model}」",
            self._cache_path(catalog.CLOUD_PROVIDER, remote_model=self._remote.model),
            "需要翻譯的字串都要送雲端 API 翻譯（預設每次請求 100 條），產生的費用由你的 API 帳戶支付。",
        ):
            return
        catalog.save_selected_provider(catalog.CLOUD_PROVIDER)
        self._provider = catalog.CLOUD_PROVIDER
        self.changed = True
        self.accept()

    # ------------------------------------------------------------ 翻譯快取

    def _cache_path(self, provider: str, remote_model: str = "", model_id: str | None = None) -> Path | None:
        if self._cache_base is None:
            return None
        return model_cache_path(self._cache_base, provider, remote_model, model_id)

    @staticmethod
    def _has_cache(path: Path | None) -> bool:
        if path is None:
            return True                 # 無從判斷就不提醒
        try:
            return path.is_file() and path.stat().st_size > 2     # "{}" 也算沒有
        except OSError:
            return False

    def _confirm_without_cache(self, name: str, cache: Path | None, cost: str) -> bool:
        """快取依模型分開存；新模型沒翻過東西，接下來的翻譯要從頭來，先講清楚再切。"""
        if self._has_cache(cache):
            return True
        return self._confirm(
            "這個模型還沒有翻譯快取",
            f"{name}還沒有翻譯快取（還沒用它翻過任何字串）。\n\n"
            "切換後，需要翻譯的字串都得由這個模型從頭翻譯，不會沿用其他模型的譯文，"
            f"{cost}\n"
            "已經寫進模組包的中文不受影響；之後切回原本的模型，它的快取都還在。",
            "仍要切換",
        )

    def reject(self) -> None:
        """關閉鈕、Esc、視窗右上角的 X 都會走到這裡（QDialog 的 closeEvent 會呼叫 reject）。"""
        if self._worker is not None:
            if not self._confirm(
                "下載中",
                "模型還在下載，要取消下載並關閉視窗嗎？\n（下次下載會從中斷處繼續）",
                "取消下載並關閉", "繼續下載",
            ):
                return
            self._worker.done.disconnect()     # 視窗都要關了，不必再跳「下載未完成」
            self._worker.cancel()
            self._worker.wait()
            self._worker = None
        super().reject()
