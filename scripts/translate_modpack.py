#!/usr/bin/env python3
from __future__ import annotations

import argparse
import random
import sys
import traceback
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from modpack_translator import run_log
from modpack_translator.config import load_config
from modpack_translator.pipeline.patcher import (
    backup_asset_packs,
    backup_data_files,
    backup_mods,
    backup_quest_configs,
    touches_asset_packs,
    patch_modonomicon_unicode_fonts,
)
from modpack_translator.pipeline.glossary import default_glossary
from modpack_translator.pipeline.jars import JarWriteError, flush_writes, jar_session
from modpack_translator.pipeline.runner import (
    _write_failed_items,
    collect_pending,
    failed_target_name,
    load_cache,
    process_target,
    save_cache,
    write_back_warning,
)
from modpack_translator.pipeline.scanner import ModpackScanner, TranslationTarget, resolve_game_root
from modpack_translator.pipeline.batch import BatchSummary, translate_in_batches
from modpack_translator.pipeline.translator import CloudFatalError, CloudLimitReached, create_translator
from tqdm import tqdm

_PROJECT_ROOT = Path(__file__).parent.parent


def _say(message: str) -> None:
    """印到畫面，同時留進執行紀錄檔——回報問題時附的就是那份檔案。"""
    print(message)
    run_log.write(message)


def _cloud_stop(exc: CloudFatalError, progress: str) -> None:
    """雲端模型停下整輪：使用上限另外講清楚何時能繼續（這不是錯誤）。"""
    if isinstance(exc, CloudLimitReached):
        resume = datetime.fromtimestamp(exc.resume_at)
        tqdm.write(f"[已達使用上限] 約在 {resume:%m/%d %H:%M} 後可以繼續：{run_log.redact(str(exc))}")
        run_log.write(f"[已達使用上限] 雲端模型暫停：{exc}\n{progress}\n"
                      f"約在 {resume:%m/%d %H:%M} 後可以再執行，會從快取接著翻。")
        return
    tqdm.write(f"[錯誤] 雲端模型無法繼續：{run_log.redact(str(exc))}")
    run_log.write(f"[致命錯誤] 雲端模型無法繼續：{exc}\n{progress}")


def parse_args():
    p = argparse.ArgumentParser(description="翻譯 Minecraft 模組包 en_us → zh_tw")
    p.add_argument("--modpack",      required=True,  help="模組包資料夾路徑")
    p.add_argument("--mc-version",   default=None,   help="已棄用；jar 注入不需要 pack_format")
    p.add_argument("--language",     default="configs/languages/zh_tw.yaml")
    p.add_argument("--model-config", default="configs/model.yaml")
    p.add_argument("--paths-config", default="configs/paths.yaml")
    p.add_argument("--output",       default=None,   help="已棄用；翻譯結果直接寫回 jar")
    p.add_argument("--dry-run",      action="store_true", help="僅掃描，不執行翻譯")
    p.add_argument("--skip-mods",    action="store_true", help="略過 jar 掃描")
    p.add_argument("--skip-quests",  action="store_true", help="略過任務模組掃描")
    p.add_argument("--max-steps",    type=int, default=-1, help="限制翻譯前 N 個檔案（煙霧測試）")
    p.add_argument(
        "--retry",
        type=int,
        default=0,
        metavar="N",
        help="後處理驗證失敗時每個字串的重試次數（預設：0）",
    )
    return p.parse_args()


def _write_back(keep: Path | None = None) -> None:
    """把累積的 jar 寫入寫回；失敗只記警告，不中斷後面的目標。"""
    try:
        flush_writes(keep)
    except JarWriteError as exc:
        message = write_back_warning(exc)
        tqdm.write(message.split("\n", 1)[0])
        run_log.write(message)


def _dry_run_report(pending: list[tuple[TranslationTarget, dict[str, str]]]) -> None:
    SAMPLES_PER_FMT = 3
    counts: dict[str, int] = {}
    samples: dict[str, list[tuple[str, str, str]]] = {}

    for target, strings in pending:
        fmt = target.format
        counts[fmt] = counts.get(fmt, 0) + len(strings)

        if fmt not in samples:
            samples[fmt] = []
        if len(samples[fmt]) < SAMPLES_PER_FMT and strings:
            key, val = random.choice(list(strings.items()))
            if val.strip():
                samples[fmt].append((target.mod_id, key, val))

    total = sum(counts.values())
    print(f"\n待翻譯鍵值對：{total:,} 組")
    for fmt, count in sorted(counts.items()):
        print(f"  {fmt:22s}: {count:,}")

    print(f"\n樣本字串（每種格式 {SAMPLES_PER_FMT} 條）：")
    for fmt, fmt_samples in samples.items():
        print(f"  [{fmt}]")
        for mod_id, key, val in fmt_samples:
            display_val = val[:90] + "..." if len(val) > 90 else val
            print(f"    ({mod_id}) {key}")
            print(f'      "{display_val}"')

    print("\n[dry-run] 未執行翻譯。")


def main():
    args = parse_args()

    modpack_path = Path(args.modpack).resolve()

    cfg = load_config(args.model_config, args.paths_config, args.language)
    cfg.paths.create_output_dirs()

    run_log.start(cfg.paths.output_root, {
        "介面": "命令列 (scripts/translate_modpack.py)",
        "模組包": str(modpack_path),
        "參數": " ".join(sys.argv[1:]),
    })
    run_log.install_excepthook()

    cache_path = cfg.paths.translation_cache

    _say(f"掃描模組包：{modpack_path}")
    scanner = ModpackScanner()
    all_targets = scanner.scan(modpack_path, cfg.language.code)
    if args.skip_mods:
        all_targets = [t for t in all_targets if t.output_mode != "jar_inject"]
    if args.skip_quests:
        all_targets = [t for t in all_targets if t.output_mode != "in_place"]

    pending = collect_pending(all_targets, cfg.language.code)
    if args.max_steps > 0:
        pending = pending[:args.max_steps]
    all_targets = [target for target, _strings in pending]

    # 直接數實際掃到的格式，不另外維護一份清單——寫死的那份已經漏過兩次
    # （guideme_md、citadel_txt 加進來時都沒同步），漏列的格式會安靜地不出現在摘要裡。
    _say(f"找到 {len(all_targets)} 個翻譯目標")
    counts: dict[str, int] = {}
    for target in all_targets:
        counts[target.format] = counts.get(target.format, 0) + 1
    for fmt, count in sorted(counts.items(), key=lambda kv: -kv[1]):
        _say(f"  {fmt}: {count}")

    if args.dry_run:
        _dry_run_report(pending)
        return

    game_root = resolve_game_root(modpack_path)
    if any(t.output_mode == "jar_inject" for t in all_targets) or not args.skip_mods:
        backed_up = backup_mods(game_root)
        _say(f"已備份 {backed_up} 個原始模組 jar 至 mods_bak/")
    if not args.skip_mods:
        patched_fonts = patch_modonomicon_unicode_fonts(game_root)
        if patched_fonts:
            _say(f"已修補 {patched_fonts} 個 Modonomicon Unicode 字型 fallback")
    if any(t.output_mode == "in_place" for t in all_targets):
        backed_up = backup_quest_configs(game_root)
        _say(f"已備份 {backed_up} 個任務/設定資料夾至 quests_bak/")
    if touches_asset_packs((t.source_file for t in all_targets), game_root):
        backed_up = backup_asset_packs(game_root)
        _say(f"已備份 {backed_up} 個資源包／光影包至 *_bak/")
    data_files = [
        t.source_file for t in all_targets
        if t.output_mode == "in_place" and t.format == "apoli_power"
    ]
    if data_files:
        backed_up = backup_data_files(game_root, data_files)
        _say(f"已備份 {backed_up} 個資料包檔案至 data_bak/")

    if cfg.model.provider == "local":
        _say("正在連線或啟動本機模型服務…")
    else:
        _say(f"正在連線雲端模型 {cfg.model.remote.model}（{cfg.model.remote.base_url}）…")
    translator = create_translator(cfg.model, cfg.language.system_prompt)
    translator.glossary = default_glossary(cfg.paths.output_root)
    if translator.glossary:
        _say(f"已載入用語庫 {len(translator.glossary):,} 條詞彙")

    try:
        cache = load_cache(cache_path)
        total_translated = total_cached = total_fallback = total_skipped = 0
        total_already = 0
        cache_dirty = 0
        failed_by_target: dict[str, dict[str, str]] = {}
        aborted = False

        # 雲端模型先把整包分批翻進快取（見 pipeline/batch.py）；逐檔流程翻好的直接命中快取。
        batch = BatchSummary()
        batch_halted = False
        if getattr(translator, "batch_size", 1) > 1:
            sources = [src for _target, strings in pending for src in strings.values()]
            try:
                translate_in_batches(translator, sources, cache, None, args.retry, report=_say, summary=batch)
            except CloudFatalError as exc:
                _cloud_stop(exc, f"批次翻譯途中停下：已翻好的 {batch.translated:,} 條都存在快取裡"
                                 "（這次還沒寫進模組包），重跑會從快取接著翻。")
                aborted = batch_halted = True

        # 同一個 jar 的目標排在一起；寫入先累積，換 jar 時才整個重寫一次。
        with jar_session():
            for index, target in enumerate(tqdm([] if aborted else all_targets, desc="翻譯中", unit="file")):
                _write_back(keep=target.source_file)
                try:
                    stats = process_target(
                        target, translator, cache, cfg.language.code, args.retry,
                    )
                    total_translated += stats.translated
                    total_cached += stats.cached
                    total_fallback += stats.fallback
                    total_skipped += stats.skipped
                    total_already += stats.already_ok
                    if stats.failed:
                        failed_by_target[failed_target_name(target)] = stats.failed
                except CloudFatalError as exc:
                    # 只有雲端模型會丟：之後每個檔案都會一樣失敗，停下整輪而不是逐檔略過。
                    _cloud_stop(exc, f"已停止翻譯：{target.mod_id}/{target.format}（{target.source_file}）"
                                     f"與之後的 {len(all_targets) - index - 1:,} 個檔案還沒翻。"
                                     "已完成的部分照常寫回並存進快取，重跑會從快取接著翻。")
                    aborted = True
                    break
                except Exception as exc:
                    tqdm.write(f"[警告] 略過 {target.mod_id}/{target.format}：{exc}")
                    run_log.write(
                        f"[警告] 略過 {target.mod_id}/{target.format}（{target.source_file}）：{exc!r}\n"
                        + traceback.format_exc().rstrip()
                    )
                    continue

                cache_dirty += 1
                if cache_dirty >= 100:
                    save_cache(cache_path, cache)
                    cache_dirty = 0

            _write_back()

        save_cache(cache_path, cache)

        # 寫出失敗項目
        failed_dir = _PROJECT_ROOT / "Failed Items"
        # 批次翻譯途中就停下時一個檔案都沒處理：不要用空的清單蓋掉上一次的 Failed Items。
        failed_files = 0 if batch_halted else _write_failed_items(failed_by_target, failed_dir)
        if failed_files > 0:
            _say(f"⚠ {failed_files} 個模組/任務書含翻譯失敗項目，詳見 {failed_dir}")

        if batch.total:
            _say(f"批次翻譯：{batch.translated:,} 條通過並存進快取，{batch.exhausted + batch.left:,} 條交給逐條流程"
                 f"（{batch.batches:,} 次請求）")
        _say(f"{'已中止' if aborted else '完成'} — 已翻譯={total_translated:,}  快取={total_cached:,}  "
             f"回退={total_fallback:,}  不需翻譯={total_skipped:,}  既有可用={total_already:,}")
        if aborted:
            raise SystemExit(1)
    finally:
        translator.close()
        run_log.close()


if __name__ == "__main__":
    main()
