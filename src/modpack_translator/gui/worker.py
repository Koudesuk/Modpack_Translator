from __future__ import annotations

import random
import threading
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from modpack_translator.config import AppConfig
from modpack_translator.pipeline.patcher import (
    backup_asset_packs,
    backup_data_files,
    backup_mods,
    backup_quest_configs,
    touches_asset_packs,
    patch_modonomicon_unicode_fonts,
)
from modpack_translator.pipeline.batch import BatchSummary, translate_in_batches
from modpack_translator.pipeline.glossary import default_glossary
from modpack_translator.pipeline.jars import JarWriteError, flush_writes, jar_session
from modpack_translator.pipeline.runner import (
    collect_pending,
    load_cache,
    load_manual_translations,
    manual_translations_path,
    _write_failed_items,
    failed_target_name,
    process_target,
    save_cache,
    write_back_warning,
)
from modpack_translator.pipeline.scanner import ModpackScanner, TranslationTarget, resolve_game_root
from modpack_translator.pipeline.translator import (
    ChatTranslator,
    CloudFatalError,
    CloudLimitReached,
    OfflineTranslator,
    create_translator,
)
from modpack_translator import run_log

# src/modpack_translator/gui/ → 上 4 層到專案根目錄
_PROJECT_ROOT = Path(__file__).parents[3]


class ScanWorker(QThread):
    log      = Signal(str)
    finished = Signal(list, dict, int, dict)  # targets, format_counts, total_pairs, samples
    error    = Signal(str)

    def __init__(self, modpack_path: Path, skip_mods: bool, skip_quests: bool, lang_code: str = "zh_tw"):
        super().__init__()
        self._modpack_path = modpack_path
        self._skip_mods    = skip_mods
        self._skip_quests  = skip_quests
        self._lang_code    = lang_code

    def run(self):
        try:
            scanner = ModpackScanner()

            root = scanner._resolve_game_root(self._modpack_path)
            self.log.emit(f"偵測到遊戲根目錄：{root}")

            # 先剔除沒勾的類別再讀內容：讀檔才是掃描的大頭，沒勾的不必白讀。
            targets = scanner.scan(self._modpack_path, self._lang_code)
            if self._skip_mods:
                targets = [t for t in targets if t.output_mode != "jar_inject"]
            if self._skip_quests:
                targets = [t for t in targets if t.output_mode != "in_place"]

            pending = collect_pending(targets, self._lang_code)
            targets = [target for target, _strings in pending]

            fmt_counts: dict[str, int] = {}
            for t in targets:
                fmt_counts[t.format] = fmt_counts.get(t.format, 0) + 1

            SAMPLES_PER_FMT = 3
            samples: dict[str, list[tuple[str, str, str]]] = {}
            total_pairs = 0

            for target, strings in pending:
                fmt = target.format
                total_pairs += len(strings)

                if fmt not in samples:
                    samples[fmt] = []
                if len(samples[fmt]) < SAMPLES_PER_FMT and strings:
                    key, val = random.choice(list(strings.items()))
                    if val.strip():
                        samples[fmt].append((target.mod_id, key, val))

            self.finished.emit(targets, fmt_counts, total_pairs, samples)

        except Exception as exc:
            self.log.emit(f"[致命錯誤] {exc!r}\n{traceback.format_exc().rstrip()}")
            self.error.emit(str(exc))


class TranslateWorker(QThread):
    log          = Signal(str)
    progress     = Signal(int, int, str, int) # current_idx, total, mod_id, pairs_done_so_far
    pair_progress = Signal(int)               # 每條字串完成後：累計已處理對數
    finished     = Signal(int, int, int, int, object)
    # translated, cached, fallback, failed_files, failed_items
    # failed_items: list[(TranslationTarget, {鍵: 原文})]，供主視窗開手動補譯視窗
    error    = Signal(str)
    # 雲端模型無法繼續（API Key 失效、額度用完、斷線太久…）而自動停止；一定在 finished 之前送出。
    aborted  = Signal(str)
    # 雲端服務的使用上限到了（例如每日請求數）：原因、可以再繼續的時間（time.time() 秒數）。
    # 一定在 finished 或 error 之前送出。
    limit_reached = Signal(str, float)

    def __init__(
        self,
        targets: list[TranslationTarget],
        cfg: AppConfig,
        modpack_path: Path,
        retry_count: int = 0,
        offline: bool = False,
    ):
        super().__init__()
        self._targets      = targets
        self._cfg          = cfg
        self._modpack_path = modpack_path
        self._retry_count  = retry_count
        self._offline      = offline      # 套用匯入的翻譯包：不啟動模型
        self._cancel       = False
        self._translator: ChatTranslator | OfflineTranslator | None = None
        self._progress_floor = 0          # 批次翻譯推到的進度（字串對數）

    def cancel(self):
        self._cancel = True
        if self._translator is not None:
            self._translator.close()

    @staticmethod
    def _target_location(target: TranslationTarget) -> str:
        return target.path_in_jar or str(target.target_file or target.source_file)

    @classmethod
    def _log_target_start(cls, target: TranslationTarget, index: int, total: int) -> None:
        """檔案標題必須印在該檔的逐條明細之前，否則讀日誌的人分不清哪條屬於哪個檔。"""
        run_log.detail(
            f"▼ [{index}/{total}] {target.mod_id} · {target.format}\n"
            f"    來源：{target.source_file}\n"
            f"    位置：{cls._target_location(target)}"
        )

    @staticmethod
    def _log_target_done(stats, seconds: float) -> None:
        run_log.detail(
            f"▲ 來源 {stats.source_total:,} 條 → 模型 {stats.translated:,}"
            f"／快取 {stats.cached:,}"
            f"／回退 {stats.fallback:,}"
            f"／不需翻譯 {stats.skipped:,}"
            f"／既有譯文已可用 {stats.already_ok:,}"
            f"　（{seconds:.1f} 秒）"
        )

    def _write_back(self, keep: Path | None = None) -> int:
        """把累積的 jar 寫入寫回；回傳因此沒寫進去的檔案數（算進「因錯誤略過」）。"""
        try:
            flush_writes(keep)
        except JarWriteError as exc:
            self.log.emit(write_back_warning(exc))
            return exc.files
        return 0

    def _open_translator(self) -> ChatTranslator | OfflineTranslator | None:
        """開好翻譯器；模型服務起不來時已回報錯誤，回 None。"""
        glossary_root = self._cfg.paths.output_root
        if self._offline:
            self.log.emit("匯入模式：不啟動模型，只套用翻譯包、快取與手動補譯；都沒有的字串保留英文。")
            return OfflineTranslator(default_glossary(glossary_root))

        local = self._cfg.model.provider == "local"
        self.log.emit("正在連線或啟動本機模型服務，請稍候…" if local else "正在連線雲端模型，請稍候…")
        try:
            translator = create_translator(self._cfg.model, self._cfg.language.system_prompt)
            translator.glossary = default_glossary(glossary_root)
            return translator
        except CloudLimitReached as exc:
            self.log.emit(f"[已達使用上限] 雲端模型暫時不能用：{exc}")
            self.limit_reached.emit(str(exc), exc.resume_at)
            self.error.emit(str(exc))
            return None
        except Exception as exc:
            what = "模型服務啟動失敗" if local else "雲端模型無法使用"
            self.log.emit(
                f"[致命錯誤] {what}：{exc!r}\n"
                f"{traceback.format_exc().rstrip()}"
                + ("\nllama-server 的詳細輸出見 .runtime/llama-server.log" if local else "")
            )
            self.error.emit(f"{what}：{exc}")
            return None

    def _report_cloud_stop(self, exc: CloudFatalError, progress: str) -> None:
        """雲端模型停下整輪：記進紀錄，通知主視窗（使用上限另外提醒何時能繼續）。"""
        limit = isinstance(exc, CloudLimitReached)
        self.log.emit(f"[{'已達使用上限' if limit else '致命錯誤'}] 雲端模型無法繼續：{exc}\n{progress}")
        if limit:
            self.limit_reached.emit(str(exc), exc.resume_at)
        else:
            self.aborted.emit(str(exc))

    def _translate_in_batches(self, translator, cache, manual, summary: BatchSummary) -> bool:
        """雲端模型先把整包分批翻進快取（見 pipeline/batch.py）。回傳是否要停下整輪。

        之後的逐檔流程照舊跑，翻好的直接命中快取；本機模型（batch_size 1）不經過這裡。
        """
        if getattr(translator, "batch_size", 1) <= 1:
            return False
        self.log.emit("批次翻譯：讀取整包要翻的字串…")
        sources = [src for _target, strings in collect_pending(self._targets, self._cfg.language.code)
                   for src in strings.values()]

        def on_progress(done: int, total: int) -> None:
            self._progress_floor = len(sources) * done // max(total, 1)
            self.pair_progress.emit(self._progress_floor)

        try:
            translate_in_batches(
                translator, sources, cache, manual, self._retry_count,
                cancel_check=lambda: self._cancel, report=self.log.emit,
                on_progress=on_progress, summary=summary,
            )
        except CloudFatalError as exc:
            self._report_cloud_stop(
                exc, f"批次翻譯途中停下：已翻好的 {summary.translated:,} 條都存在快取裡（這次還沒寫進模組包），"
                     "重新開始翻譯會從快取接著翻，只送還沒翻的部分。")
            return True
        except Exception as exc:
            if not self._cancel:
                # 批次翻譯本身出了意料外的錯：已翻好的照樣在快取裡，其餘交給逐條翻譯，不讓整輪失敗。
                self.log.emit(f"[警告] 批次翻譯出錯，其餘改用逐條翻譯：{exc!r}\n"
                              + traceback.format_exc().rstrip())
                return False
        if self._cancel:
            self.log.emit(f"已由使用者取消翻譯。批次翻譯已翻好的 {summary.translated:,} 條都存在快取裡。")
        return self._cancel

    def run(self):
        self._thread_id = threading.current_thread().ident
        try:
            cache_path = self._cfg.paths.translation_cache
            cache = load_cache(cache_path)
            run_started = time.monotonic()
            total_translated = total_cached = total_fallback = total_skipped = 0
            total_already = total_source = 0
            skipped_targets = 0
            files_done = 0
            total = len(self._targets)
            cache_dirty = 0
            failed_by_target: dict[str, dict[str, str]] = {}
            failed_items: list[tuple[TranslationTarget, dict[str, str]]] = []
            manual = load_manual_translations(
                manual_translations_path(self._cfg.paths.output_root))
            if manual:
                self.log.emit(f"已載入 {len(manual):,} 條手動補譯，將優先套用")
            total_pairs_done = 0

            game_root = resolve_game_root(self._modpack_path)
            if any(t.output_mode == "jar_inject" for t in self._targets):
                backed_up = backup_mods(game_root)
                self.log.emit(f"已備份 {backed_up} 個原始模組 jar 至 mods_bak/")
                patched_fonts = patch_modonomicon_unicode_fonts(game_root)
                if patched_fonts:
                    self.log.emit(f"已修補 {patched_fonts} 個 Modonomicon Unicode 字型 fallback")
            if any(t.output_mode == "in_place" for t in self._targets):
                backed_up = backup_quest_configs(game_root)
                self.log.emit(f"已備份 {backed_up} 個任務/設定資料夾至 quests_bak/")
            if touches_asset_packs((t.source_file for t in self._targets), game_root):
                backed_up = backup_asset_packs(game_root)
                self.log.emit(f"已備份 {backed_up} 個資源包／光影包至 *_bak/")
            data_files = [
                t.source_file for t in self._targets
                if t.output_mode == "in_place" and t.format == "apoli_power"
            ]
            if data_files:
                backed_up = backup_data_files(game_root, data_files)
                self.log.emit(f"已備份 {backed_up} 個資料包檔案至 data_bak/")

            translator = self._open_translator()
            if translator is None:
                return
            self._translator = translator
            if translator.glossary:
                self.log.emit(f"已載入用語庫 {len(translator.glossary):,} 條詞彙")
            try:
                self.log.emit("開始套用翻譯包…" if self._offline else "模型服務已就緒，開始翻譯…")
                batch = BatchSummary()
                halted = self._translate_in_batches(translator, cache, manual, batch)
                # 批次翻譯已經把進度條推到某處；逐檔流程從那裡往上走，不倒退。
                progress_floor = 0 if not batch.total else self._progress_floor

                # 每條字串完成後觸發：更新累計數並節流發送信號（每 0.5 秒最多 1 次）
                _last_emit_t = [0.0]

                def _on_pair_done(n: int = 1) -> None:
                    nonlocal total_pairs_done
                    total_pairs_done += n
                    now = time.monotonic()
                    if now - _last_emit_t[0] >= 0.5:
                        self.pair_progress.emit(max(total_pairs_done, progress_floor))
                        _last_emit_t[0] = now

                # 同一個 jar 的目標排在一起；寫入先累積，換 jar 時才整個重寫一次。
                # 批次翻譯途中停下（使用上限、致命錯誤、取消）就不跑逐檔流程。
                with jar_session():
                    for i, target in enumerate(() if halted else self._targets):
                        skipped_targets += self._write_back(keep=target.source_file)
                        if self._cancel:
                            self.log.emit("已由使用者取消翻譯。")
                            break

                        self.progress.emit(i, total, target.mod_id, total_pairs_done)

                        started = time.monotonic()
                        self._log_target_start(target, i + 1, total)
                        try:
                            stats = process_target(
                                target, translator, cache,
                                self._cfg.language.code,
                                self._retry_count,
                                cancel_check=lambda: self._cancel,
                                on_pair_done=_on_pair_done,
                                manual=manual,
                            )
                            total_translated += stats.translated
                            total_cached     += stats.cached
                            total_fallback   += stats.fallback
                            total_skipped    += stats.skipped
                            total_already   += stats.already_ok
                            total_source    += stats.source_total
                            # total_pairs_done 已由 _on_pair_done 累加，不再重複計算
                            if stats.failed:
                                failed_by_target[failed_target_name(target)] = stats.failed
                                failed_items.append((target, stats.failed))
                            files_done += 1
                            self._log_target_done(stats, time.monotonic() - started)
                        except CloudFatalError as exc:
                            # 只有雲端模型會丟。之後每個檔案都會因同一個原因失敗，逐檔略過
                            # 只會讓整輪白跑、Failed Items 也不完整——直接停下，跟取消一樣
                            # 把已完成的部分寫回、存進快取。
                            self._report_cloud_stop(
                                exc,
                                f"已停止翻譯：{target.mod_id}/{target.format}（{target.source_file}）"
                                f"與之後的 {total - i - 1:,} 個檔案還沒翻。已完成的部分照常寫回並存進快取，"
                                "重新開始翻譯會從快取接著翻。")
                            break
                        except Exception as exc:
                            if self._cancel:
                                # 取消時 close() 會殺掉模型服務，飛行中的請求必然被切斷
                                # （WinError 10054）。那是取消的結果，不是故障，不該報成
                                # 「略過」也不該計入錯誤數——否則使用者回報時會被誤導。
                                run_log.detail(f"▲ 取消時中斷：{exc.__class__.__name__}")
                                break
                            # 帶上 traceback：只寫 str(exc) 的話，使用者回報過來也查不出是哪一行。
                            skipped_targets += 1
                            files_done += 1
                            self.log.emit(
                                f"[警告] 略過 {target.mod_id}/{target.format}"
                                f"（{target.source_file}）：{exc!r}\n"
                                + traceback.format_exc().rstrip()
                            )
                            continue

                        cache_dirty += 1
                        if cache_dirty >= 100:
                            save_cache(cache_path, cache)
                            cache_dirty = 0
                            self.log.emit(f"進度已儲存（{i + 1}/{total} 個檔案）…")

                    # 取消也走到這裡：已經翻好的那部分照樣寫回。
                    skipped_targets += self._write_back()

                save_cache(cache_path, cache)

                # 寫出失敗項目
                failed_dir = _PROJECT_ROOT / "Failed Items"
                # 批次翻譯途中就停下時一個檔案都沒處理：寫的話會先清空資料夾，上一次的
                # 失敗清單就被一份空的蓋掉了。照舊保留，等逐檔流程真的跑過再更新。
                failed_files_written = 0 if halted else _write_failed_items(failed_by_target, failed_dir)

                run_log.section("結果統計")
                elapsed = time.monotonic() - run_started
                handled = total_translated + total_cached + total_fallback
                # 只算真的跑到的檔案：中途停下（取消、雲端模型停下）時後面的檔案沒處理。
                run_log.table([
                    ("處理檔案", f"{files_done - skipped_targets:,} / {total:,}"
                                 f"（{skipped_targets} 個因錯誤略過）"),
                    *([("批次翻譯", f"{batch.translated:,} 條通過並存進快取，"
                                   f"{batch.exhausted + batch.left:,} 條交給逐條流程"
                                   f"（{batch.batches:,} 次請求）")] if batch.total else []),
                    ("來源字串總計", f"{total_source:,}"),
                    ("　模型翻譯", f"{total_translated:,}"),
                    ("　快取／手動命中", f"{total_cached:,}"),
                    ("　回退原文（失敗）", f"{total_fallback:,}"),
                    ("　判定不需翻譯", f"{total_skipped:,}"),
                    ("　既有譯文已可用", f"{total_already:,}"),
                    ("失敗率", f"{total_fallback / max(total_translated + total_fallback, 1) * 100:.1f}%"
                              f"（以送進模型的條數為分母）"),
                    ("本次實際處理", f"{handled:,}"),
                    ("耗時", f"{elapsed / 60:.1f} 分鐘"
                            f"（{handled / max(elapsed, 1):.1f} 條/秒）"),
                    ("快取條目", f"{len(cache):,}"),
                ])

                if failed_by_target:
                    total_failed = sum(len(v) for v in failed_by_target.values())
                    by_format: dict[str, int] = {}
                    for target, failed in failed_items:
                        by_format[target.format] = by_format.get(target.format, 0) + len(failed)
                    run_log.write(f"失敗項目 {total_failed:,} 條，依格式分佈：")
                    run_log.table(sorted(by_format.items(), key=lambda kv: -kv[1]))
                    run_log.write(f"失敗最多的檔案（前 20 名，完整清單見 {failed_dir}）：")
                    run_log.table([
                        (name, f"{len(items):,} 條")
                        for name, items in sorted(
                            failed_by_target.items(), key=lambda kv: -len(kv[1]))[:20]
                    ])
                    self.log.emit(
                        f"⚠ {failed_files_written} 個模組/任務書含 {total_failed:,} 條翻譯失敗項目，"
                        f"詳見 {failed_dir}"
                    )

                self.finished.emit(total_translated, total_cached, total_fallback,
                                   failed_files_written, failed_items)
            finally:
                translator.close()
                self._translator = None

        except Exception as exc:
            self.log.emit(f"[致命錯誤] {exc!r}\n{traceback.format_exc().rstrip()}")
            self.error.emit(str(exc))
