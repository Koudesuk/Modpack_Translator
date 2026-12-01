"""雲端模型的批次翻譯：整包先分批翻進快取，之後原本的逐檔流程直接命中快取。

只有 translator.batch_size > 1（雲端模型）才會用；本機模型照舊逐條翻。

1. 收集整包還沒有譯文的原文，去掉重複。不必問模型的（固定譯名、用語庫詞條、只有
   佔位符）跳過，逐檔流程自己會處理。
2. 照原本的順序（同一個模組的字串排在一起，模型看得到上下文）每 batch_size 條、
   最多 _CHAR_LIMIT 字元切成一批，最多同時送 concurrency 批。
3. 每條回來都過逐條翻譯同一套驗證（check_candidate）。通過的存進快取；模型照抄原文的
   照逐條翻譯的規則保留英文、不重試；其他沒過的（包括模型漏掉的）先記著，整包翻完後
   集中起來再批次重試，temperature 依 0.2 → 0.5 → 0.7 調高，最多 retry_count 輪。
4. 整批不能用（服務拒收、被截斷、回的不是 JSON）就對半切開再送，把出問題的那條孤立
   出來；切到只剩一條還不行，就留給逐檔流程用逐條的方式翻。
5. 每一輪都沒過的記在 translator.batch_exhausted：逐檔流程不再整條重送，照常切段再翻，
   還是不行就列進 Failed Items。

快取每寫一條就記進日誌檔：額度用完、取消或當機，已翻好的都不會遺失，下次只送還沒翻的。
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator

from modpack_translator import run_log
from modpack_translator.pipeline.preprocessor import encode, is_unchanged
from modpack_translator.pipeline.runner import (
    _attempt_temperature,
    _needs_model,
    cache_key,
    check_candidate,
    free_translation,
    has_words,
)
from modpack_translator.pipeline.translator import CloudFatalError, CloudRequestRejected, ContextOverflowError

# 一批最多幾個原文字元。條數上限是使用者的設定，這個是保險：說明書頁一條就上千字元，
# 一百條塞在一起，輸出會長到超過模型的上限、也等太久。
_CHAR_LIMIT = 8000


@dataclass(frozen=True)
class _Item:
    source: str
    encoded: str
    tokens: list[str]


@dataclass
class BatchSummary:
    total: int = 0          # 要問模型的不重複原文
    translated: int = 0     # 驗證通過、存進快取
    exhausted: int = 0      # 每一輪都沒過（含模型照抄原文）：交給逐檔流程切段或列入 Failed Items
    left: int = 0           # 批次處理不了（只剩一條也被拒）：交給逐檔流程逐條翻
    batches: int = 0        # 送出並拿到回應的批次數

    @property
    def done(self) -> int:
        return self.translated + self.exhausted + self.left


def translate_in_batches(
    translator: Any,
    sources: Iterable[str],
    cache: dict[str, str],
    manual: dict[str, str] | None,
    retry_count: int,
    cancel_check: Callable[[], bool] | None = None,
    report: Callable[[str], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    summary: BatchSummary | None = None,
) -> BatchSummary:
    """把 sources 裡要問模型的原文批次翻進 cache。

    CloudFatalError（含 CloudLimitReached）照樣往上丟：已翻好的都已經在快取裡，翻到哪裡
    看呼叫端傳進來的 summary。
    """
    report = report or run_log.write
    translator.batch_done = set()           # 這一輪翻好的快取鍵（逐檔流程記成「模型翻譯」）
    translator.batch_exhausted = set()      # 每一輪都沒過的原文（逐檔流程不再整條重送）
    items = _model_items(translator, sources, cache, manual)
    summary = summary if summary is not None else BatchSummary()
    summary.total = len(items)
    if not items:
        return summary

    report(f"批次翻譯：{len(items):,} 條要問模型，每次請求最多 {translator.batch_size} 條，"
           f"最多同時送 {translator.concurrency} 批")
    stop = threading.Event()
    batch = _Round(translator, cache, summary, stop, cancel_check, report, on_progress)
    pool = ThreadPoolExecutor(max_workers=max(1, translator.concurrency), thread_name_prefix="cloud-batch")
    todo = items
    try:
        for round_no in range(1 + max(0, retry_count)):
            if not todo or batch.stopped():
                break
            if round_no:
                report(f"批次翻譯第 {round_no + 1} 輪：{len(todo):,} 條沒過，集中重試"
                       f"（temperature {_attempt_temperature(round_no):g}）")
            todo = batch.run(pool, todo, round_no)
    finally:
        stop.set()      # 出錯或取消：還沒送的不送（送出中的只有使用者取消才中斷）
        pool.shutdown(wait=True, cancel_futures=True)

    if todo and not (cancel_check is not None and cancel_check()):
        for item in todo:
            translator.batch_exhausted.add(item.source)
        summary.exhausted += len(todo)
        report(f"批次翻譯：{len(todo):,} 條試了 {1 + max(0, retry_count)} 輪都沒過，"
               "交給逐檔流程（長文會切段再翻，其餘列入 Failed Items）")
    report(f"批次翻譯結束：{summary.translated:,} 條通過並存進快取、"
           f"{summary.exhausted:,} 條沒過、{summary.left:,} 條改用逐條翻譯（共 {summary.batches:,} 次請求）")
    return summary


def _model_items(translator: Any, sources: Iterable[str], cache: dict[str, str],
                 manual: dict[str, str] | None) -> list[_Item]:
    """要問模型的原文：不重複、照出現順序；快取或手動補譯已有的、不必問模型的都跳過。"""
    items: list[_Item] = []
    seen: set[str] = set()
    for source in sources:
        if source in seen:
            continue
        seen.add(source)
        if not _needs_model(source, cache, manual) or free_translation(translator, source) is not None:
            continue
        encoded, tokens = encode(source)
        if has_words(encoded):
            items.append(_Item(source, encoded, tokens))
    return items


def _chunks(items: list[_Item], size: int) -> Iterator[list[_Item]]:
    chunk: list[_Item] = []
    chars = 0
    for item in items:
        if chunk and (len(chunk) >= size or chars + len(item.encoded) > _CHAR_LIMIT):
            yield chunk
            chunk, chars = [], 0
        chunk.append(item)
        chars += len(item.encoded)
    if chunk:
        yield chunk


def _ask(translator: Any, chunk: list[_Item], temperature: float | None,
         halted: threading.Event, cancel_check: Callable[[], bool] | None) -> tuple[list[str | None] | None, float]:
    """在執行緒裡送一批；回傳 (模型輸出, 花了幾秒)。輸出為 None＝沒送或被取消。

    別批碰到致命錯誤（halted）時，還沒送的不送；已經送出的照樣等它回來——那次請求
    已經算進額度，譯文丟掉就白花了。只有使用者取消才中斷送出中的請求。
    """
    if halted.is_set():
        return None, 0.0
    started = time.monotonic()
    try:
        outputs = translator.translate_batch([item.encoded for item in chunk], cancel_check, temperature)
    except CloudFatalError:
        halted.set()        # 當場舉旗：這條執行緒接著去拿下一批時就不會再送
        raise
    return outputs, time.monotonic() - started


class _Round:
    """送完一輪：每批回來在主執行緒逐條驗證、寫快取、寫紀錄。"""

    def __init__(self, translator, cache, summary, stop: threading.Event, cancel_check,
                 report, on_progress) -> None:
        self._translator = translator
        self._cache = cache
        self._summary = summary
        self._stop = stop
        self._cancel_check = cancel_check
        self._report = report
        self._on_progress = on_progress
        self._glossary = getattr(translator, "glossary", None)

    def stopped(self) -> bool:
        return self._stop.is_set() or (self._cancel_check is not None and self._cancel_check())

    def run(self, pool: ThreadPoolExecutor, todo: list[_Item], round_no: int) -> list[_Item]:
        """回傳這一輪沒過、下一輪要再試的。"""
        temperature = _attempt_temperature(round_no)
        pending: dict[Future, list[_Item]] = {}
        retry: list[_Item] = []
        fatal: BaseException | None = None

        def submit(chunk: list[_Item]) -> None:
            pending[pool.submit(_ask, self._translator, chunk, temperature, self._stop, self._cancel_check)] = chunk

        for chunk in _chunks(todo, self._translator.batch_size):
            submit(chunk)
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                chunk = pending.pop(future)
                try:
                    outputs, seconds = future.result()
                except (CloudRequestRejected, ContextOverflowError) as exc:
                    if not self.stopped():
                        self._split(chunk, exc, submit)
                    continue
                except BaseException as exc:
                    # 例如 CloudLimitReached：不再送新的請求，但已經送出的那幾批照樣等它
                    # 回來、驗證、存進快取，等全部收尾再往上丟。
                    fatal = fatal or exc
                    self._stop.set()
                    continue
                if outputs is None:
                    continue        # 取消或被叫停
                self._summary.batches += 1
                retry += self._settle(chunk, outputs, round_no, temperature, seconds)
        if fatal is not None:
            raise fatal
        return retry

    def _split(self, chunk: list[_Item], exc: Exception, submit) -> None:
        """整批不能用：對半切開再送；只剩一條就交給逐檔流程逐條翻。"""
        if len(chunk) > 1:
            half = len(chunk) // 2
            run_log.write(f"  ↳ 這批 {len(chunk)} 條無法使用：{exc}；切成 {half}＋{len(chunk) - half} 條重送")
            submit(chunk[:half])
            submit(chunk[half:])
            return
        run_log.reject(chunk[0].source, None, f"{exc}（批次）；改由逐檔流程逐條翻譯")
        self._summary.left += 1
        self._progress()

    def _settle(self, chunk: list[_Item], outputs: list[str | None], round_no: int,
                temperature: float | None, seconds: float) -> list[_Item]:
        retry: list[_Item] = []
        passed = kept = 0
        shown = "設定值" if temperature is None else f"{temperature:g}"
        for item, raw in zip(chunk, outputs):
            if raw is None:
                run_log.reject(item.source, None, f"批次回應漏了這條（第 {round_no + 1} 輪）")
                retry.append(item)
                continue
            candidate, reason = check_candidate(raw, item.source, item.encoded, item.tokens)
            if reason is None:
                final = self._glossary.enforce(item.source, candidate) if self._glossary else candidate
                key = cache_key(item.source)
                self._cache[key] = final
                self._translator.batch_done.add(key)
                passed += 1
                continue
            copied = is_unchanged(item.source, candidate)
            run_log.reject(
                item.source, candidate,
                f"{reason}（批次第 {round_no + 1} 輪，temperature {shown}"
                f"{'；模型照抄原文，保留英文、不再重試' if copied else ''}）")
            if copied:
                self._translator.batch_exhausted.add(item.source)
                kept += 1
            else:
                retry.append(item)
        self._summary.translated += passed
        self._summary.exhausted += kept
        self._report(
            f"批次 #{self._summary.batches:,}（第 {round_no + 1} 輪）：{len(chunk)} 條 → 通過 {passed}"
            + (f"、保留英文 {kept}" if kept else "")
            + (f"、待重試 {len(retry)}" if retry else "")
            + f"　（{seconds:.0f} 秒；累計 {self._summary.translated:,}/{self._summary.total:,}）")
        self._progress()
        return retry

    def _progress(self) -> None:
        if self._on_progress is not None:
            self._on_progress(self._summary.done, self._summary.total)
