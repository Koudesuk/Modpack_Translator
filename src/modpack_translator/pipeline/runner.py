from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import traceback
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from typing import Any, NamedTuple

from modpack_translator.pipeline.patcher import (
    read_jar_json_file,
    read_jar_json_lang,
    read_jar_legacy_lang,
    read_jar_text_or_none,
    read_existing_bq_lang,
    read_existing_snbt,
    write_inplace_bq_lang,
    write_inplace_json,
    write_inplace_snbt,
    write_inline_snbt,
    write_jar_json_file,
    write_jar_json_lang,
    write_jar_legacy_lang,
    write_jar_text,
)
from modpack_translator.pipeline.apoli_power import read_power_text, write_power_text
from modpack_translator.pipeline.citadel_book import extract_citadel_text, rebuild_citadel_text
from modpack_translator.pipeline.guide_md import extract_guide_text, rebuild_guide_text
from modpack_translator.pipeline.jars import JarWriteError, jar_session
from modpack_translator.pipeline.postprocessor import inspect_output, normalize_line_shape
from modpack_translator.pipeline.preprocessor import (
    classify_translation_entry,
    decode,
    diff_keys,
    encode,
    read_inline_snbt_text,
    is_unchanged,
    is_usable_translation,
    loads_relaxed,
    read_legacy_lang,
    read_bq_lang,
    read_json_lang,
    read_patchouli_page,
    read_patchouli_text,
    read_snbt_lang,
    read_text_file,
    rejection_reason,
    tier_abbreviation,
    write_patchouli_text,
)
from modpack_translator.pipeline.scanner import TranslationTarget
from modpack_translator.pipeline.translator import CloudRequestRejected, ContextOverflowError
from modpack_translator import run_log


class TargetStats(NamedTuple):
    """單一翻譯目標的處理結果。

    以前只回傳前三個數字，於是「來源有 295 條、摘要只交代 172 條」，剩下的憑空消失，
    看日誌的人只會覺得程式漏做事。加上 skipped 與 already_ok 之後，
    `source_total == translated + cached + fallback + skipped + already_ok` 恆成立，
    每一條字串的去向都交代得出來。
    """
    translated: int          # 這次真的送進模型並成功
    cached: int              # 命中快取或手動補譯表
    fallback: int            # 試過但沒通過驗證，保留英文
    failed: dict[str, str]   # fallback 的明細，供失敗清單與手動補譯視窗
    skipped: int             # 判定不需翻譯（資源路徑、純標記、技術縮寫…）
    already_ok: int          # 既有譯文已可用，這次不必動

    @property
    def source_total(self) -> int:
        return (self.translated + self.cached + self.fallback
                + self.skipped + self.already_ok)


def cache_key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:24]


class TranslationCache(dict):
    """翻譯快取：來源字串雜湊 -> 譯文。

    完整快取檔有好幾 MB，不可能每翻一條就重寫一次，所以每一筆變動（`cache[k] = v`、
    `cache.pop(k)`）都立刻追加一行到旁邊的紀錄檔（<快取檔>.journal）並寫進磁碟；
    `save_cache()` 寫好完整快取後才清掉紀錄檔。程式在任何時刻被強制結束（工作管理員、
    停電、當機），模型翻好的每一條都還在紀錄檔裡，下次 `load_cache()` 會重放回來：
    重跑直接套用，不必再叫一次模型——用雲端 API 時就是不必再付一次錢。

    其他改法（update、setdefault…）不會記進紀錄檔，用了就得緊接著 save_cache()。
    """

    def __init__(self, data: dict[str, str], journal: Path) -> None:
        super().__init__(data)
        self.journal = journal

    def __setitem__(self, key: str, value: str) -> None:
        if self.get(key) != value:
            self._record(key, value)
        super().__setitem__(key, value)

    def pop(self, key: str, *default: Any) -> Any:
        if key in self:
            self._record(key, None)
        return super().pop(key, *default)

    def _record(self, key: str, value: str | None) -> None:
        # 每筆都開檔、寫入、fsync、關檔：檔案不常駐開啟，save_cache() 才刪得掉它
        # （Windows 上開著的檔案不能刪）。比起模型翻一條的時間，這點成本看不見。
        with open(self.journal, "a", encoding="utf-8") as f:
            f.write(json.dumps([key, value], ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())


def _journal_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.journal")


def load_cache(path: Path) -> TranslationCache:
    """讀快取檔，再重放上次沒來得及存進去的紀錄檔。"""
    path = Path(path)
    data: dict[str, str] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    journal = _journal_path(path)
    if journal.exists():
        # errors="replace"：寫到一半被中斷的最後一行可能斷在中文字中間。
        for line in journal.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                key, value = json.loads(line)
            except (ValueError, TypeError):
                continue                      # 寫到一半被中斷的那一行
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
    return TranslationCache(data, journal)


def save_cache(path: Path, cache: dict[str, str]) -> None:
    """寫完整快取，然後清掉紀錄檔。

    先寫暫存檔再換名：直接覆寫的話，寫到一半被中斷，整份快取就壞了。
    紀錄檔若沒刪成也無妨，重放的內容快取檔裡都已經有，結果一樣。
    """
    path = Path(path)
    tmp = path.with_name(f"{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(cache, ensure_ascii=False, indent=2))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        _journal_path(path).unlink(missing_ok=True)
    except OSError:
        pass


MANUAL_TRANSLATIONS_NAME = "manual_translations.json"


def manual_translations_path(output_root: Path | None) -> Path | None:
    """使用者手動補譯的存放位置（放輸出目錄，自動更新不會清掉）。"""
    return Path(output_root) / MANUAL_TRANSLATIONS_NAME if output_root else None


def load_manual_translations(path: Path | None) -> dict[str, str]:
    """讀手動譯文表：來源字串雜湊 -> 使用者指定的譯文。"""
    if not path or not Path(path).is_file():
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def save_manual_translations(path: Path | None, entries: dict[str, str]) -> None:
    """合併寫回手動譯文表。使用者說了算，不做驗證。"""
    if not path or not entries:
        return
    merged = load_manual_translations(path)
    merged.update(entries)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(merged, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )


# 用來偵測「有無可翻譯的真實字母內容」
_HAS_LETTER_RE = re.compile(r"[A-Za-z]")
_PATCHOULI_SEGMENT_SPLIT_RE = re.compile(r"(\$\((?:p|br2?|li\d*)\)|\\?@[A-Z][A-Z0-9_]*@)")
_GENERIC_SEGMENT_SPLIT_RE = re.compile(r"(\r?\n+|\\?@(?:L|PAGE)@)")
_SENTENCE_SEGMENT_SPLIT_RE = re.compile(r"(?<=[.!?])(\s+)")
_STATIC_TRANSLATIONS = {
    "Bosses": "首領",
    "Cat": "貓",
    "Chicken": "雞",
    "Cow": "牛",
    "Pig": "豬",
    "Sheep": "綿羊",
    "Villager": "村民",
}
_STATIC_PATTERNS: tuple[tuple[re.Pattern[str], dict[str, str], str], ...] = (
    (
        re.compile(r"^(%s) Pacifies (Endermen|Phantoms|Piglins) when worn$"),
        {"Endermen": "終界使者", "Phantoms": "夜魅", "Piglins": "豬布林"},
        "{0} 穿戴時會安撫{1}",
    ),
)


# 第 n 次重試用的 temperature；重試次數超過表長時沿用最後一個。
#
# 設定檔的 0.05 幾乎是貪婪解碼：同一組條件重送，拿回來的幾乎是同一個答案，重試形同
# 虛設。重跑實驗裡，原設定連錯的 33 條有 22 條換個條件（例如 temperature 0.7）就翻得
# 出來，所以每次重試都把 temperature 往上調，讓模型有機會換一種寫法。
_RETRY_TEMPERATURES = (0.2, 0.5, 0.7)


def _attempt_temperature(attempt: int) -> float | None:
    """第 attempt 次嘗試（0 起算）的 temperature；None＝照設定檔。"""
    if attempt <= 0:
        return None
    return _RETRY_TEMPERATURES[min(attempt, len(_RETRY_TEMPERATURES)) - 1]


def _translate_single(
    translator: Any,
    source: str,
    encoded: str,
    tokens: list[str],
    retry_count: int,
    cancel_check=None,
) -> tuple[str, bool]:
    """送模型翻譯並驗證，沒過就調高 temperature 重試，最多 retry_count 次。

    回傳 (譯文, 是否成功)；失敗時譯文就是原文。cancel_check() 為 True 時立即中止。

    結構壞掉（後處理）與內容不合格（rejection_reason）一樣會重試——以前後者一次
    機會都沒有。每次失敗都把模型實際的輸出記進紀錄檔：以前結構壞掉的那種只記了
    「未通過後處理」，看不出模型到底寫了什麼，也就無從判斷是誰的問題。

    唯一不重試的是「模型照抄原文」：那是模型判斷這條該留英文（型號、玩家名、
    指令…），上次 191 條照抄有 190 條留英文才對。調高 temperature 重試只會把對的
    英文逼成硬翻，再被快取永久沿用。
    """
    if not has_words(encoded):
        # 拿掉 {N} 之後沒有任何英文字母（如 "[{2}]"）：沒東西可翻，不必問模型。
        candidate = decode(encoded, tokens)
        reason = rejection_reason(source, candidate)
        if reason is None:
            return candidate, True
        run_log.reject(source, candidate, reason)
        return source, False

    if getattr(translator, "offline", False):
        run_log.reject(source, None, "匯入模式不啟動模型，翻譯包與快取裡都沒有這條")
        return source, False

    attempts = 1 + max(0, retry_count)
    for attempt in range(attempts):
        if cancel_check is not None and cancel_check():
            return source, False
        temperature = _attempt_temperature(attempt)
        try:
            raw = translator.translate(encoded, cancel_check=cancel_check, temperature=temperature)
        except ContextOverflowError:
            # 原文長到塞不進模型的 context（n_ctx），換 temperature 也沒用。讓例外往上丟的
            # 話，process_target 會把整個檔案（上千條字串）都略過；當成這一條失敗，呼叫端
            # 就會依換行／標記／句子切段重送，每段都短得多。
            run_log.reject(source, None, "原文超出模型的 context 長度（n_ctx）")
            return source, False
        except CloudRequestRejected as exc:
            # 只有雲端模型會丟：服務拒收這段內容（內容審查、HTTP 400、輸出被截斷）。
            # 同一段原文再送一次結果不會變，換 temperature 重試只是多付錢；當成這一條
            # 失敗，呼叫端一樣會切段重送。
            run_log.reject(source, None, f"{exc}（第 {attempt + 1}/{attempts} 次）")
            return source, False
        if cancel_check is not None and cancel_check():
            return source, False             # 被中止的那次輸出是半截的，不算、也不記
        candidate, reason = check_candidate(raw, source, encoded, tokens)
        if reason is None:
            return candidate, True
        kept = is_unchanged(source, candidate)
        shown = "設定值" if temperature is None else f"{temperature:g}"
        run_log.reject(
            source, candidate,
            f"{reason}（第 {attempt + 1}/{attempts} 次，temperature {shown}"
            f"{'；模型照抄原文，保留英文、不再重試' if kept else ''}）",
        )
        if kept:
            break
    return source, False


def check_candidate(raw: str, source: str, encoded: str, tokens: list[str]) -> tuple[str, str | None]:
    """模型輸出 → (還原過 token 的譯文, 不合格的原因；合格為 None)。逐條與批次翻譯共用。"""
    candidate, reason = inspect_output(raw, encoded, tokens)
    if reason is None:
        reason = rejection_reason(source, candidate)
    return candidate, reason


def free_translation(translator: Any, source: str) -> str | None:
    """不必問模型就有的譯文：固定譯名、Tier N，或整串就是用語庫詞條。沒有回 None。"""
    static = _static_translation(source)
    if static is not None and is_usable_translation(source, static):
        return static

    glossary = getattr(translator, "glossary", None)
    if glossary is not None:
        # 整串就是用語庫詞條時直接取官方譯名——零推理成本，且原版名稱必定正確。
        exact = glossary.lookup(source)
        if exact is not None:
            candidate = source.replace(source.strip(), exact)
            if is_usable_translation(source, candidate):
                return candidate
    return None


def has_words(encoded: str) -> bool:
    """拿掉 {N} 之後還有英文字母（有東西要翻）。"""
    return bool(_HAS_LETTER_RE.search(re.sub(r"\{[0-9]+\}", "", encoded)))


def _translate_validated(
    translator: Any,
    source: str,
    retry_count: int,
    cancel_check=None,
) -> tuple[str, bool]:
    free = free_translation(translator, source)
    if free is not None:
        return free, True
    if source in getattr(translator, "batch_exhausted", ()):
        # 批次翻譯的每一輪都沒通過（每次的模型輸出與原因都記在批次那段紀錄裡）。
        # 整條再單獨重送多半一樣，不再花請求；呼叫端照常切段再翻。
        run_log.reject(source, None, "批次翻譯的每一輪都沒通過，不再整條重送")
        return source, False

    glossary = getattr(translator, "glossary", None)
    encoded, tokens = encode(source)
    final, ok = _translate_single(translator, source, encoded, tokens, retry_count, cancel_check)
    if ok and glossary is not None:
        final = glossary.enforce(source, final)
    return final, ok


def _normalize_cached(cache: dict[str, str], ck: str, source: str, glossary: Any) -> None:
    """就地修好舊快取條目：零推理成本，而且每個雜湊只算一次。

    快取跨版本存活，裡面躺著的是「當時的規則」翻出來的東西——沒有用語庫的譯名、
    模型自己多加的換行。命中就沿用等於把舊缺陷一路帶到新的模組包裡。
    """
    fixed = normalize_line_shape(cache[ck], source)
    if glossary is not None:
        fixed = glossary.enforce(source, fixed)
    if fixed != cache[ck]:
        run_log.detail(f"  ↳ 就地校正快取條目：{ck}")
        cache[ck] = fixed


def _static_translation(source: str) -> str | None:
    text = source.strip()
    if text in _STATIC_TRANSLATIONS:
        return source.replace(text, _STATIC_TRANSLATIONS[text])
    tier = tier_abbreviation(source)
    if tier is not None:
        return tier
    for pattern, mapping, template in _STATIC_PATTERNS:
        match = pattern.fullmatch(text)
        if not match:
            continue
        translated = template.format(match.group(1), mapping[match.group(2)])
        return source.replace(text, translated)
    return None


def _translate_segmented_text(
    translator: Any,
    source: str,
    retry_count: int,
    cancel_check=None,
) -> tuple[str, bool]:
    final, ok = _translate_validated(translator, source, retry_count, cancel_check)
    if ok:
        return final, True

    parts = _GENERIC_SEGMENT_SPLIT_RE.split(source)
    if len(parts) <= 1:
        return _translate_sentence_segmented_text(translator, source, retry_count, cancel_check)

    translated_parts: list[str] = []
    changed = False
    for part in parts:
        if not part:
            continue
        if _GENERIC_SEGMENT_SPLIT_RE.fullmatch(part):
            translated_parts.append(part)
            continue
        if not part.strip():
            translated_parts.append(part)
            continue
        part_final, part_ok = _translate_validated(translator, part, retry_count, cancel_check)
        if not part_ok:
            return source, False
        translated_parts.append(part_final)
        changed = changed or part_final != part

    combined = "".join(translated_parts)
    if changed and is_usable_translation(source, combined):
        return combined, True
    final, ok = _translate_sentence_segmented_text(translator, source, retry_count, cancel_check)
    if ok:
        return final, True
    return source, False


def _translate_sentence_segmented_text(
    translator: Any,
    source: str,
    retry_count: int,
    cancel_check=None,
) -> tuple[str, bool]:
    if len(source) < 120:
        return source, False
    parts = _SENTENCE_SEGMENT_SPLIT_RE.split(source)
    if len(parts) <= 1:
        return source, False

    translated_parts: list[str] = []
    changed = False
    for part in parts:
        if not part:
            continue
        if _SENTENCE_SEGMENT_SPLIT_RE.fullmatch(part) or not part.strip():
            translated_parts.append(part)
            continue
        part_final, part_ok = _translate_validated(translator, part, retry_count, cancel_check)
        if not part_ok:
            return source, False
        translated_parts.append(part_final)
        changed = changed or part_final != part

    combined = "".join(translated_parts)
    if changed and is_usable_translation(source, combined):
        return combined, True
    return source, False


def _translate_patchouli_text(
    translator: Any,
    source: str,
    retry_count: int,
    cancel_check=None,
) -> tuple[str, bool]:
    final, ok = _translate_segmented_text(translator, source, retry_count, cancel_check)
    if ok:
        return final, True

    parts = _PATCHOULI_SEGMENT_SPLIT_RE.split(source)
    if len(parts) <= 1:
        return source, False

    translated_parts: list[str] = []
    changed = False
    for part in parts:
        if not part:
            continue
        if _PATCHOULI_SEGMENT_SPLIT_RE.fullmatch(part):
            translated_parts.append(part)
            continue
        part_final, part_ok = _translate_segmented_text(translator, part, retry_count, cancel_check)
        if not part_ok:
            return source, False
        translated_parts.append(part_final)
        changed = changed or part_final != part

    combined = "".join(translated_parts)
    if changed and is_usable_translation(source, combined):
        return combined, True
    return source, False


def _fresh_from_batch(translator: Any, ck: str) -> bool:
    """這條是這一輪批次翻譯剛翻好的：記成模型翻譯、不算快取命中。同一句只算第一次。"""
    done = getattr(translator, "batch_done", None)
    if done is None or ck not in done:
        return False
    done.discard(ck)
    return True


def _needs_model(source: str, cache: dict[str, str], manual: dict[str, str] | None) -> bool:
    """這條要問模型嗎（手動補譯與可用的快取都沒有）。與迴圈裡的判斷相同，只是不改快取。"""
    ck = cache_key(source)
    if manual and ck in manual:
        return False
    return not (ck in cache and is_usable_translation(source, cache[ck]))


class _ModelQueue:
    """依原本的順序取得每條字串的模型譯文。

    本機模型（translator.concurrency 為 1）：不開執行緒，`get()` 當場翻譯，與以前逐條翻
    完全相同。

    雲端模型（concurrency > 1）：一進來就把這個檔案要問模型的字串全部排進執行緒池，最多
    同時送出 concurrency 個請求；`get()` 照原順序取結果，所以快取、逐條紀錄與進度都還是
    在主執行緒依序寫入。離開 with 時（正常結束、取消或 CloudFatalError）叫還在跑的請求
    停下並等它們收尾，不會有請求在檔案處理完之後還在背景花錢。
    """

    def __init__(self, translator: Any, translate_fn, sources: list[str], retry_count: int,
                 cancel_check=None) -> None:
        self._translator = translator
        self._translate_fn = translate_fn
        self._retry_count = retry_count
        self._cancel_check = cancel_check
        self._stop = threading.Event()
        self._error: BaseException | None = None
        self._futures: dict[str, Future] = {}
        self._pool: ThreadPoolExecutor | None = None
        unique = list(dict.fromkeys(sources))       # 同一句只問一次
        workers = min(getattr(translator, "concurrency", 1), len(unique))
        if workers > 1:
            self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="cloud-api")
            self._futures = {src: self._pool.submit(self._job, src) for src in unique}

    def _stopped(self) -> bool:
        return self._stop.is_set() or (self._cancel_check is not None and self._cancel_check())

    def _run(self, source: str, cancel_check) -> tuple[str, bool]:
        return self._translate_fn(self._translator, source, self._retry_count, cancel_check)

    def _job(self, source: str) -> tuple[str, bool]:
        try:
            return self._run(source, self._stopped)
        except BaseException as exc:
            # 例如 CloudFatalError（API Key 失效、額度用完）：其他請求立刻停下，不再白送。
            if self._error is None:
                self._error = exc
            self._stop.set()
            raise

    def get(self, source: str) -> tuple[str, bool]:
        future = self._futures.get(source)
        if future is None:
            return self._run(source, self._cancel_check)
        if self._error is None:
            result = future.result()
            if self._error is None:
                return result
        # 有一條出了錯，其他請求是被它叫停的：結果不能當成「翻譯失敗」記下來。
        raise self._error

    def __enter__(self) -> _ModelQueue:
        return self

    def __exit__(self, *exc_info) -> None:
        if self._pool is not None:
            self._stop.set()
            self._pool.shutdown(wait=True, cancel_futures=True)


def translate_dict(
    en_dict: dict[str, str],
    zh_existing: dict[str, str],
    translator: Any,
    cache: dict[str, str],
    retry_count: int = 0,
    cancel_check=None,
    on_pair_done=None,
    manual: dict[str, str] | None = None,
) -> tuple[dict[str, str], int, int, int, dict[str, str]]:
    """翻譯缺少/未翻譯的鍵值。回傳 (result, translated, cached, fallback, failed)。

    `manual` 是使用者手動補的譯文（來源雜湊 -> 譯文），優先於快取與模型且不經驗證
    ——使用者刻意保留英文專有名詞之類的決定，不該被自動流程推翻。
    """
    to_translate = diff_keys(en_dict, zh_existing)
    # diff_keys 內部就用 classify 濾過一輪了，所以迴圈裡再判一次永遠不會命中。
    # 這裡另外走一趟，一是讓「來源有幾條、各自去了哪裡」在日誌裡加得起來，二是把
    # 每條被跳過的都記下來——「這句為什麼還是英文」是最常見的疑問，沒有紀錄就沒得查。
    n_skipped = 0
    for key, value in en_dict.items():
        verdict = classify_translation_entry(key, value)
        if verdict != "translate":
            n_skipped += 1
            run_log.outcome("skip", key, value, note=f"分類：{verdict}")
    n_already_ok = len(en_dict) - n_skipped - len(to_translate)
    result: dict[str, str] = {}
    failed: dict[str, str] = {}
    n_translated = n_cached = n_fallback = 0
    glossary = getattr(translator, "glossary", None)

    # 雲端模型會同時送出多個請求（本機模型照舊逐條翻，見 _ModelQueue）。
    pending = [en_dict[key] for key in to_translate if _needs_model(en_dict[key], cache, manual)]
    with _ModelQueue(translator, _translate_segmented_text, pending, retry_count, cancel_check) as model:
        for key in to_translate:
            if cancel_check is not None and cancel_check():
                break
            src = en_dict[key]
            ck = cache_key(src)
            if manual and ck in manual:
                result[key] = manual[ck]
                n_cached += 1
                run_log.outcome("manual", key, src, manual[ck])
                if on_pair_done is not None:
                    on_pair_done(1)
                continue
            if ck in cache and is_usable_translation(src, cache[ck]):
                _normalize_cached(cache, ck, src, glossary)
                result[key] = cache[ck]
                if _fresh_from_batch(translator, ck):
                    n_translated += 1
                    run_log.outcome("model", key, src, cache[ck])
                else:
                    n_cached += 1
                    run_log.outcome("cache", key, src, cache[ck])
                if on_pair_done is not None:
                    on_pair_done(1)
                continue
            if ck in cache:
                run_log.detail(
                    f"  ↳ 快取條目不可用已汰除：{rejection_reason(src, cache[ck])}")
                cache.pop(ck, None)
            final, ok = model.get(src)
            if ok:
                result[key] = final
                cache[ck] = final
                n_translated += 1
                run_log.outcome("model", key, src, final)
            else:
                result[key] = src
                failed[key] = src
                n_fallback += 1
                run_log.outcome("fallback", key, src, note="所有嘗試皆未通過驗證，保留英文")
            if on_pair_done is not None:
                on_pair_done(1)

    return result, n_translated, n_cached, n_fallback, failed, n_skipped, n_already_ok


def read_target_strings(target: TranslationTarget) -> dict[str, str]:
    if target.format == "json_lang":
        return read_json_lang(target.source_file, target.path_in_jar)
    elif target.format == "legacy_lang":
        return read_legacy_lang(target.source_file, target.path_in_jar)
    elif target.format == "patchouli_json":
        page = read_patchouli_page(target.source_file, target.path_in_jar)
        return read_patchouli_text(page)
    elif target.format in ("ftbq_snbt", "heracles_snbt"):
        return read_snbt_lang(target.source_file)
    elif target.format in ("ftbq_inline_snbt", "heracles_inline_snbt"):
        return read_inline_snbt_text(target.source_file)
    elif target.format == "bq_lang":
        return read_bq_lang(target.source_file)
    elif target.format == "kubejs_json":
        return read_json_lang(target.source_file, None)
    elif target.format == "apoli_power":
        return read_power_text(read_power_document(target))
    elif target.format in _TEXT_PAGE_CODECS:
        raw = _read_text_page(target, output=False)
        if not raw:
            return {}
        extract = _TEXT_PAGE_CODECS[target.format][0]
        return extract(raw)
    return {}


# ----------------------------------------------------- Origins／Apoli 能力定義

def read_power_document(target: TranslationTarget) -> Any:
    """能力定義檔的完整 JSON。讀不到或壞掉時回 `{}`——掃描階段已經記過一行了。"""
    if target.path_in_jar:
        raw = read_jar_text_or_none(target.source_file, target.path_in_jar)
    else:
        try:
            raw = read_text_file(target.source_file)
        except OSError:
            return {}
    if not raw:
        return {}
    try:
        return loads_relaxed(raw)
    except json.JSONDecodeError:
        return {}


def write_power_document(target: TranslationTarget, document: Any) -> None:
    """原地寫回：能力名稱就住在定義檔裡，`data/` 沒有語言檔那一層。"""
    if target.path_in_jar:
        write_jar_json_file(target.source_file, target.target_path_in_jar or target.path_in_jar, document)
        return
    path = target.target_file or target.source_file
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _process_power_json(
    target: TranslationTarget,
    translator: Any,
    cache: dict[str, str],
    retry_count: int = 0,
    cancel_check=None,
    on_pair_done=None,
    manual: dict[str, str] | None = None,
) -> TargetStats:
    document = read_power_document(target)
    en_dict = read_power_text(document)
    if not en_dict:
        return TargetStats(0, 0, 0, {}, 0, 0)

    # 既有譯文一律傳空表：譯文就寫在同一個欄位裡，已經是中文的那些會在分類階段
    # 被判為不需翻譯，所以重跑仍然是冪等的。
    result, n_translated, n_cached, n_fallback, failed, n_skipped, n_already_ok = translate_dict(
        en_dict, {}, translator, cache, retry_count, cancel_check, on_pair_done, manual
    )

    if _apply_power_text(document, en_dict, result):
        write_power_document(target, document)
    return TargetStats(n_translated, n_cached, n_fallback, failed, n_skipped, n_already_ok)


def _apply_power_text(document: Any, en_dict: dict[str, str], result: dict[str, str]) -> bool:
    changed = False
    for path_key, value in result.items():
        if value == en_dict.get(path_key):
            continue                       # 回退原文，不必動檔案
        try:
            write_power_text(document, path_key, value)
        except (KeyError, IndexError, TypeError):
            continue                       # 結構對不上就跳這一條，不連累整份檔案
        changed = True
    return changed


_LOCALE_IN_PATH_RE = re.compile(r"(?<![A-Za-z0-9])([a-z]{2})_([a-z]{2,3})(?![A-Za-z0-9])")


def _locale_path_variants(path_in_jar: str | None) -> list[str]:
    """語言碼路徑的大小寫變體。

    寫入一律用小寫（遊戲只認小寫），但少數模組出貨大寫的 zh_TW 譯文——那些內容
    仍然可用，讀取時一併撈進來重用，免得整包重翻一次。
    """
    if not path_in_jar:
        return []
    match = _LOCALE_IN_PATH_RE.search(path_in_jar)
    if not match:
        return [path_in_jar]
    upper = path_in_jar[:match.start(2)] + match.group(2).upper() + path_in_jar[match.end(2):]
    return list(dict.fromkeys([path_in_jar, upper]))


def read_existing_target(target: TranslationTarget, lang_code: str) -> dict[str, str]:
    if target.format == "apoli_power":
        # 譯文與原文共用同一個欄位，沒有「既有譯文檔」這種東西。已經翻好的條目由
        # 分類階段判為不需翻譯，不是靠這裡比對出來的。
        return {}
    if target.format in _TEXT_PAGE_CODECS:
        # 文字型頁面（GuideME／Citadel）走自己的 codec。少了這一段，掃描階段會以為
        # 整本指南都沒翻過，估出來的待翻譯量遠大於實際要做的事——進度條因此永遠到
        # 不了底，摘要的數字也對不上。
        extract, _rebuild, reuse_existing = _TEXT_PAGE_CODECS[target.format]
        if not reuse_existing:
            return {}
        raw = _read_text_page(target, output=True)
        return extract(raw) if raw else {}

    if target.output_mode == "jar_inject":
        merged: dict[str, str] = {}
        for path in _locale_path_variants(target.target_path_in_jar):
            if target.format == "json_lang":
                merged.update(read_jar_json_lang(target.source_file, path))
            elif target.format == "legacy_lang":
                merged.update(read_jar_legacy_lang(target.source_file, path))
            elif target.format == "patchouli_json":
                merged.update(read_patchouli_text(read_jar_json_file(target.source_file, path)))
        return merged

    if target.format in ("ftbq_snbt", "heracles_snbt"):
        path = target.target_file or target.source_file.parent / f"{lang_code}.snbt"
        return read_existing_snbt(path)
    elif target.format in ("ftbq_inline_snbt", "heracles_inline_snbt"):
        return {}
    elif target.format == "bq_lang":
        path = target.target_file or target.source_file.parent / f"{lang_code}.lang"
        return read_existing_bq_lang(path)
    else:
        path = target.target_file or target.source_file.parent / f"{lang_code}.json"
        if path.exists():
            return json.loads(read_text_file(path))
    return {}


def collect_pending(
    targets: list[TranslationTarget], lang_code: str
) -> list[tuple[TranslationTarget, dict[str, str]]]:
    """還有字串要翻的目標，連同那些字串（鍵 → 原文）；順序照 targets。

    讀不了的目標照樣留著、字串給空表：錯誤交給翻譯階段記進紀錄檔，不在掃描時
    默默吞掉。同一個 jar 的連續讀取共用已開啟的檔案（見 jars.py）。
    """
    pending: list[tuple[TranslationTarget, dict[str, str]]] = []
    with jar_session():
        for target in targets:
            try:
                strings = read_target_strings(target)
                existing = read_existing_target(target, lang_code)
            except Exception:
                pending.append((target, {}))
                continue
            keys = diff_keys(strings, existing)
            if keys:
                pending.append((target, {key: strings[key] for key in keys}))
    return pending


def process_target(
    target: TranslationTarget,
    translator: Any,
    cache: dict[str, str],
    lang_code: str,
    retry_count: int = 0,
    cancel_check=None,
    on_pair_done=None,
    manual: dict[str, str] | None = None,
) -> TargetStats:
    """處理單一翻譯目標。回傳 (translated, cached, fallback, failed)。"""
    if target.format == "patchouli_json":
        return _process_patchouli(target, translator, cache, retry_count, cancel_check, on_pair_done, manual)

    if target.format in _TEXT_PAGE_CODECS:
        return _process_text_page(target, translator, cache, retry_count, cancel_check, on_pair_done, manual)

    if target.format == "apoli_power":
        return _process_power_json(target, translator, cache, retry_count, cancel_check, on_pair_done, manual)

    if target.format == "json_lang":
        en_dict = read_json_lang(target.source_file, target.path_in_jar)
    elif target.format == "legacy_lang":
        en_dict = read_legacy_lang(target.source_file, target.path_in_jar)
    elif target.format in ("ftbq_snbt", "heracles_snbt"):
        en_dict = read_snbt_lang(target.source_file)
    elif target.format in ("ftbq_inline_snbt", "heracles_inline_snbt"):
        en_dict = read_inline_snbt_text(target.source_file)
    elif target.format == "bq_lang":
        en_dict = read_bq_lang(target.source_file)
    elif target.format == "kubejs_json":
        en_dict = read_json_lang(target.source_file, None)
    else:
        return TargetStats(0, 0, 0, {}, 0, 0)

    if not en_dict:
        return TargetStats(0, 0, 0, {}, 0, 0)

    zh_existing = read_existing_target(target, lang_code)
    result, n_translated, n_cached, n_fallback, failed, n_skipped, n_already_ok = translate_dict(
        en_dict, zh_existing, translator, cache, retry_count, cancel_check, on_pair_done, manual
    )

    if result:
        write_target_result(target, result, lang_code)

    return TargetStats(n_translated, n_cached, n_fallback, failed, n_skipped, n_already_ok)


def write_target_result(
    target: TranslationTarget,
    result: dict[str, str],
    lang_code: str,
) -> None:
    """把一份 鍵→譯文 寫進目標的輸出位置。

    傳入部分結果是安全的：底層寫入函式一律先讀既有內容再合併，只有提供的鍵會被
    覆蓋。手動補譯就是靠這個性質，不必重跑整個檔案。
    """
    if target.output_mode == "jar_inject":
        if not target.target_path_in_jar:
            raise ValueError(f"Missing jar target path for {target.source_file}")
        if target.format == "json_lang":
            write_jar_json_lang(target.source_file, target.target_path_in_jar, result)
        elif target.format == "legacy_lang":
            write_jar_legacy_lang(target.source_file, target.target_path_in_jar, result)
        else:
            raise ValueError(f"Unsupported jar injection format: {target.format}")
    elif target.format in ("ftbq_snbt", "heracles_snbt"):
        write_inplace_snbt(target.source_file, lang_code, result, target.target_file)
    elif target.format in ("ftbq_inline_snbt", "heracles_inline_snbt"):
        write_inline_snbt(target.source_file, result)
    elif target.format == "bq_lang":
        write_inplace_bq_lang(target.source_file, lang_code, result, target.target_file)
    else:
        write_inplace_json(target.source_file, lang_code, result, target.target_file)


def apply_manual_translations(
    target: TranslationTarget,
    translations: dict[str, str],
    lang_code: str,
) -> int:
    """把使用者手動補的譯文寫進模組包，回傳實際寫入的條數。

    只動提供的鍵，其餘內容原封不動；使用者不必自己去 jar 裡翻找檔案。
    """
    values = {key: text for key, text in translations.items() if text.strip()}
    if not values:
        return 0

    if target.format == "patchouli_json":
        _apply_manual_patchouli(target, values)
    elif target.format == "apoli_power":
        document = read_power_document(target)
        if _apply_power_text(document, {}, values):
            write_power_document(target, document)
    elif target.format in _TEXT_PAGE_CODECS:
        _apply_manual_text_page(target, values)
    else:
        write_target_result(target, values, lang_code)
    return len(values)


def _apply_manual_patchouli(target: TranslationTarget, values: dict[str, str]) -> None:
    target_path = target.target_path_in_jar or target.path_in_jar
    if not target_path:
        raise ValueError(f"Missing Patchouli target path for {target.source_file}")
    page = read_jar_json_file(target.source_file, target_path)
    if not page:
        page = deepcopy(read_patchouli_page(target.source_file, target.path_in_jar))
    for path_key, text in values.items():
        try:
            write_patchouli_text(page, path_key, text)
        except (KeyError, IndexError, TypeError):
            continue          # 頁面結構已變，跳過這一條而不是整批失敗
    write_jar_json_file(target.source_file, target_path, page)


def _apply_manual_text_page(target: TranslationTarget, values: dict[str, str]) -> None:
    raw = _read_text_page(target, output=False)
    if not raw or not _has_page_output(target):
        return
    extract, rebuild, reuse_existing = _TEXT_PAGE_CODECS[target.format]
    existing_raw = _read_text_page(target, output=True) if reuse_existing else None
    existing = extract(existing_raw) if existing_raw else {}
    _write_text_page(target, rebuild(raw, {**existing, **values}))


# (抽取, 重建, 是否重用目標檔既有片段)
# Citadel 不重用：中文重新折行後行數與原文不同，行號當鍵會位移，改由掃描端
# 做檔級「已含中文就跳過」判定。
_TEXT_PAGE_CODECS = {
    "guideme_md": (extract_guide_text, rebuild_guide_text, True),
    "citadel_txt": (extract_citadel_text, rebuild_citadel_text, False),
}


# 文字型頁面可能在 jar／zip 裡（jar_inject），也可能是資料夾裡的散檔（in_place：
# KubeJS 的 assets、資料夾資源包）。兩者只差在「怎麼讀寫」，其餘流程完全相同，
# 所以差異收在這三個函式裡，呼叫端不必知道頁面住在哪。

def _has_page_output(target: TranslationTarget) -> bool:
    if target.output_mode == "jar_inject":
        return bool(target.target_path_in_jar)
    return target.target_file is not None


def _read_text_page(target: TranslationTarget, output: bool) -> str | None:
    """原文頁（output=False）或既有譯文頁（output=True）；沒有這個檔案就回 None。"""
    if target.output_mode == "jar_inject":
        path_in_jar = target.target_path_in_jar if output else target.path_in_jar
        return read_jar_text_or_none(target.source_file, path_in_jar)
    path = target.target_file if output else target.source_file
    if path is None or not path.is_file():
        return None
    try:
        return read_text_file(path)
    except OSError:
        return None


def _write_text_page(target: TranslationTarget, text: str) -> None:
    if target.output_mode == "jar_inject":
        write_jar_text(target.source_file, target.target_path_in_jar, text)
        return
    target.target_file.parent.mkdir(parents=True, exist_ok=True)
    target.target_file.write_text(text, encoding="utf-8")


def _process_text_page(
    target: TranslationTarget,
    translator: Any,
    cache: dict[str, str],
    retry_count: int = 0,
    cancel_check=None,
    on_pair_done=None,
    manual: dict[str, str] | None = None,
) -> TargetStats:
    """文字型頁面（GuideME 指南、Citadel 圖鑑書）。

    抽出可翻片段 → 走共用翻譯管線（快取／用語庫／驗證都沿用）→ 重建 → 寫到目標
    路徑。兩種格式只差在 codec，流程完全相同。
    """
    raw = _read_text_page(target, output=False)
    if not raw or not _has_page_output(target):
        return TargetStats(0, 0, 0, {}, 0, 0)

    extract, rebuild, reuse_existing = _TEXT_PAGE_CODECS[target.format]
    en_dict = extract(raw)
    if not en_dict:
        return TargetStats(0, 0, 0, {}, 0, 0)

    existing_raw = _read_text_page(target, output=True) if reuse_existing else None
    zh_existing = extract(existing_raw) if existing_raw else {}

    result, n_translated, n_cached, n_fallback, failed, n_skipped, n_already_ok = translate_dict(
        en_dict, zh_existing, translator, cache, retry_count, cancel_check, on_pair_done, manual
    )

    merged = {**zh_existing, **result}
    if merged:
        _write_text_page(target, rebuild(raw, merged))
    return TargetStats(n_translated, n_cached, n_fallback, failed, n_skipped, n_already_ok)


def _process_patchouli(
    target: TranslationTarget,
    translator: Any,
    cache: dict[str, str],
    retry_count: int = 0,
    cancel_check=None,
    on_pair_done=None,
    manual: dict[str, str] | None = None,
) -> TargetStats:
    if not target.path_in_jar:
        raise ValueError(f"Missing Patchouli source path for {target.source_file}")

    source_page = read_patchouli_page(target.source_file, target.path_in_jar)
    target_path = target.target_path_in_jar or target.path_in_jar
    if not target_path:
        raise ValueError(f"Missing Patchouli target path for {target.source_file}")
    existing_page = read_jar_json_file(target.source_file, target_path) if target.output_mode == "jar_inject" else {}
    page = deepcopy(source_page)
    source_strings = read_patchouli_text(source_page)
    existing_strings = read_patchouli_text(existing_page) if existing_page else {}
    for path_key, existing_value in existing_strings.items():
        source_value = source_strings.get(path_key)
        if source_value is not None and is_usable_translation(source_value, existing_value):
            write_patchouli_text(page, path_key, existing_value)

    existing_strings = read_patchouli_text(page)
    to_translate = diff_keys(source_strings, existing_strings)

    changed = page != existing_page
    failed: dict[str, str] = {}
    n_translated = n_cached = n_fallback = 0
    n_skipped = 0
    for path_key, value in source_strings.items():
        verdict = classify_translation_entry(path_key, value)
        if verdict != "translate":
            n_skipped += 1
            run_log.outcome("skip", path_key, value, note=f"分類：{verdict}")
    n_already_ok = len(source_strings) - n_skipped - len(to_translate)
    glossary = getattr(translator, "glossary", None)

    # 雲端模型會同時送出多個請求（本機模型照舊逐條翻，見 _ModelQueue）。
    pending = [source_strings[k] for k in to_translate if _needs_model(source_strings[k], cache, manual)]
    with _ModelQueue(translator, _translate_patchouli_text, pending, retry_count, cancel_check) as model:
        for path_key in to_translate:
            if cancel_check is not None and cancel_check():
                break
            src = source_strings[path_key]
            ck = cache_key(src)
            if manual and ck in manual:
                write_patchouli_text(page, path_key, manual[ck])
                changed = True
                n_cached += 1
                run_log.outcome("manual", path_key, src, manual[ck])
                if on_pair_done is not None:
                    on_pair_done(1)
                continue
            if ck in cache and is_usable_translation(src, cache[ck]):
                _normalize_cached(cache, ck, src, glossary)
                write_patchouli_text(page, path_key, cache[ck])
                changed = True
                if _fresh_from_batch(translator, ck):
                    n_translated += 1
                    run_log.outcome("model", path_key, src, cache[ck])
                else:
                    n_cached += 1
                    run_log.outcome("cache", path_key, src, cache[ck])
                if on_pair_done is not None:
                    on_pair_done(1)
                continue
            if ck in cache:
                run_log.detail(
                    f"  ↳ 快取條目不可用已汰除：{rejection_reason(src, cache[ck])}")
                cache.pop(ck, None)
            final, ok = model.get(src)
            if ok:
                write_patchouli_text(page, path_key, final)
                cache[ck] = final
                changed = True
                n_translated += 1
                run_log.outcome("model", path_key, src, final)
            else:
                failed[path_key] = src
                n_fallback += 1
                run_log.outcome("fallback", path_key, src, note="所有嘗試皆未通過驗證，保留英文")
            if on_pair_done is not None:
                on_pair_done(1)

    if changed:
        if target.output_mode != "jar_inject":
            raise ValueError("Patchouli resource pack output is no longer supported")
        write_jar_json_file(target.source_file, target_path, page)

    return TargetStats(n_translated, n_cached, n_fallback, failed, n_skipped, n_already_ok)


def write_back_warning(exc: JarWriteError) -> str:
    """寫回 jar 失敗的警告（GUI 與 CLI 共用），附上原始錯誤的 traceback。"""
    cause = exc.__cause__ or exc
    return (
        f"[警告] 寫回 {exc.jar.name} 失敗，其中 {exc.files} 個檔案的譯文沒有寫進去：{cause!r}\n"
        "譯文已存進快取。關掉佔用這個檔案的程式（例如正在執行的 Minecraft）後重新翻譯，"
        "會直接從快取套用、不必重翻。\n"
        + "".join(traceback.format_exception(cause)).rstrip()
    )


def failed_target_name(target: TranslationTarget) -> str:
    location = target.path_in_jar
    if not location and target.target_file:
        location = str(target.target_file)
    if not location:
        location = str(target.source_file)
    return f"{target.mod_id}__{target.format}__{location}"


_FAILED_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_FAILED_FILENAME_PREFIX_MAX = 48


def _failed_item_filename(target_name: str) -> str:
    """Return a short, deterministic Windows-safe failed-items filename."""
    target_parts = target_name.split("__", 2)
    label = "__".join(target_parts[:2])
    prefix = _FAILED_FILENAME_RE.sub("_", label).strip("._-")
    prefix = prefix[:_FAILED_FILENAME_PREFIX_MAX].rstrip("._-") or "failed_items"
    digest = hashlib.sha1(target_name.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}_{digest}.txt"


def _clear_failed_items(output_dir: Path) -> None:
    if not output_dir.is_dir():
        return
    for file_path in output_dir.rglob("*.txt"):
        try:
            file_path.unlink()
        except OSError:
            pass


def _write_failed_items(
    failed_by_target: dict[str, dict[str, str]],
    output_dir: Path,
) -> int:
    """將失敗項目分檔寫入 output_dir。無失敗項目時不建立資料夾，回傳 0。"""
    _clear_failed_items(output_dir)
    total_failed = sum(len(v) for v in failed_by_target.values())
    if total_failed == 0:
        return 0

    output_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for target_name, items in sorted(failed_by_target.items()):
        if not items:
            continue
        category = _failed_item_category(target_name, items)
        category_dir = output_dir / category
        category_dir.mkdir(parents=True, exist_ok=True)
        file_path = category_dir / _failed_item_filename(target_name)
        lines = [
            f"失敗項目清單：{target_name}",
            f"分類：{category}",
            f"失敗數量：{len(items)} 個",
            "",
        ]
        for key, src in sorted(items.items()):
            display_src = src[:200] + "…" if len(src) > 200 else src
            lines.append(f"  {key}")
            lines.append(f'    原文："{display_src}"')
            lines.append("")
        file_path.write_text("\n".join(lines), encoding="utf-8")
        written += 1
    return written


def _failed_item_category(target_name: str, items: dict[str, str]) -> str:
    if "__patchouli_json__" in target_name:
        return "markup_or_book_text"
    classifications = {classify_translation_entry(key, src) for key, src in items.items()}
    if classifications <= {"copy", "skip"}:
        return "copy_or_skip_noise"
    values = list(items.values())
    if all(_looks_failed_fragment(value) for value in values):
        return "short_fragments"
    if any(_looks_markup_heavy(value) for value in values):
        return "markup_or_book_text"
    return "natural_text"


def _looks_failed_fragment(value: str) -> bool:
    text = value.strip()
    if len(text) <= 24:
        return True
    return bool(re.search(r"%\d*\$?[sdifcbxo]|%[sdifcbxo]", text)) and len(text) <= 80


def _looks_markup_heavy(value: str) -> bool:
    return value.count("$(") + value.count("[#](") + value.count("://") >= 2
