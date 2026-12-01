from __future__ import annotations

import json
import shutil
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from modpack_translator.pipeline.jars import read_member, rewrite_jar, write_members
from modpack_translator.pipeline.preprocessor import (
    decode_text,
    format_snbt_lang,
    parse_json_lang,
    parse_legacy_lang,
    parse_snbt_lang,
    read_text_file,
    replace_inline_snbt_text,
)


# ------------------------------------------------------------------ in-place JSON

def write_inplace_json(
    source_file: Path,
    lang_code: str,
    translations: dict[str, str],
    target_file: Path | None = None,
) -> None:
    target = target_file or source_file.parent / f"{lang_code}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, str] = {}
    if target.exists():
        existing = json.loads(read_text_file(target))
    existing.update(translations)
    target.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")


# ------------------------------------------------------------------ jar injection

_MODONOMICON_UNIFONT_PATH = "assets/modonomicon/font/include/unifont.json"
_MODONOMICON_UNIFONT_FALLBACK = {
    "providers": [
        {
            "type": "reference",
            "id": "minecraft:include/unifont",
        },
    ],
}


def backup_mods(game_root: Path) -> int:
    """Back up every mod jar once before modifying jars in place."""
    mods_dir = game_root / "mods"
    if not mods_dir.is_dir():
        return 0

    backup_dir = game_root / "mods_bak"
    backup_dir.mkdir(parents=True, exist_ok=True)

    count = 0
    for jar in sorted(mods_dir.glob("*.jar")):
        backup = backup_dir / jar.name
        if backup.exists():
            continue
        shutil.copy2(jar, backup)
        count += 1
    return count


def touches_asset_packs(source_files: Iterable[Path], game_root: Path) -> bool:
    """這批目標會不會寫進資源包／光影包——決定要不要先備份。"""
    roots = (game_root / "resourcepacks", game_root / "shaderpacks")
    return any(
        any(Path(source).is_relative_to(root) for root in roots)
        for source in source_files
    )


def backup_asset_packs(game_root: Path) -> int:
    """Back up resource/shader packs once before writing translations into them."""
    count = 0
    for folder in ("resourcepacks", "shaderpacks"):
        source_dir = game_root / folder
        if not source_dir.is_dir():
            continue
        backup_dir = game_root / f"{folder}_bak"
        for entry in sorted(source_dir.iterdir()):
            backup = backup_dir / entry.name
            if backup.exists():
                continue
            backup_dir.mkdir(parents=True, exist_ok=True)
            if entry.is_dir():
                shutil.copytree(entry, backup)
            else:
                shutil.copy2(entry, backup)
            count += 1
    return count


def backup_quest_configs(game_root: Path) -> int:
    """Back up mutable quest config folders once before direct inline edits."""
    candidates = [
        game_root / "config" / "ftbquests" / "quests",
        game_root / "config" / "heracles" / "quests",
        game_root / "config" / "betterquesting",
        game_root / "kubejs" / "assets",
    ]
    count = 0
    backup_root = game_root / "quests_bak"
    for source in candidates:
        if not source.exists():
            continue
        destination = backup_root / source.relative_to(game_root)
        if destination.exists():
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)
        count += 1
    return count


def backup_data_files(game_root: Path, files: Iterable[Path]) -> int:
    """就地改寫資料檔（Origins 能力定義之類）前，逐檔備份到 `data_bak/<相對路徑>`。

    刻意逐檔而非整棵複製：這些檔案散在 datapacks／config／kubejs 底下，那幾個資料夾
    可能夾著整包世界資料或結構檔，整棵複製會讓備份本身變成災難。已存在的備份不覆蓋
    ——第一次備份的才是使用者的原始檔。
    """
    backup_root = game_root / "data_bak"
    count = 0
    for source in files:
        source = Path(source)
        if not source.is_file() or not source.is_relative_to(game_root):
            continue
        destination = backup_root / source.relative_to(game_root)
        if destination.exists():
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        count += 1
    return count


def patch_modonomicon_unicode_fonts(game_root: Path) -> int:
    """Wire Modonomicon's empty unifont include to Minecraft's CJK-capable unifont."""
    mods_dir = game_root / "mods"
    if not mods_dir.is_dir():
        return 0

    patched = 0
    for jar_path in sorted(mods_dir.glob("*.jar")):
        if _patch_modonomicon_unicode_font(jar_path):
            patched += 1
    return patched


def _patch_modonomicon_unicode_font(jar_path: Path) -> bool:
    raw = read_jar_text_or_none(jar_path, _MODONOMICON_UNIFONT_PATH)
    if raw is None:
        return False
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return False

    if not _needs_modonomicon_unicode_font_patch(data):
        return False

    payload = json.dumps(_MODONOMICON_UNIFONT_FALLBACK, ensure_ascii=False, indent=2).encode("utf-8")
    try:
        rewrite_jar(jar_path, {_MODONOMICON_UNIFONT_PATH: payload})   # 翻譯前的前置步驟，立刻寫
    except OSError:
        return False
    return True


def _needs_modonomicon_unicode_font_patch(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    providers = data.get("providers")
    return isinstance(providers, list) and not providers


# jar 內檔案一律經 jars.py 讀寫：翻譯迴圈在 jar_session() 裡跑時，寫入會先累積、
# 同一個 jar 只重寫一次，而且之後的讀取看得到累積中的新內容。

def read_jar_json_lang(jar_path: Path, path_in_jar: str | None) -> dict[str, str]:
    raw = read_jar_text_or_none(jar_path, path_in_jar)
    if raw is None:
        return {}
    try:
        return parse_json_lang(raw)
    except json.JSONDecodeError:
        return {}


def read_jar_legacy_lang(jar_path: Path, path_in_jar: str | None) -> dict[str, str]:
    raw = read_jar_text_or_none(jar_path, path_in_jar)
    return {} if raw is None else parse_legacy_lang(raw)


def read_jar_json_file(jar_path: Path, path_in_jar: str | None) -> dict[str, Any]:
    raw = read_jar_text_or_none(jar_path, path_in_jar)
    if raw is None:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def write_jar_json_lang(jar_path: Path, path_in_jar: str, translations: dict[str, str]) -> None:
    existing = read_jar_json_lang(jar_path, path_in_jar)
    existing.update(translations)
    payload = json.dumps(existing, ensure_ascii=False, indent=2).encode("utf-8")
    write_members(jar_path, {path_in_jar: payload})


def write_jar_legacy_lang(jar_path: Path, path_in_jar: str, translations: dict[str, str]) -> None:
    existing = read_jar_legacy_lang(jar_path, path_in_jar)
    existing.update(translations)
    payload = ("\n".join(f"{k}={v}" for k, v in existing.items()) + "\n").encode("utf-8")
    write_members(jar_path, {path_in_jar: payload})


def write_jar_json_file(jar_path: Path, path_in_jar: str, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    write_members(jar_path, {path_in_jar: raw})


def read_jar_text_or_none(jar_path: Path, path_in_jar: str | None) -> str | None:
    """讀 jar 內的純文字檔；缺檔回 None。壞位元組比照遊戲換成 �（見 decode_text）。

    （preprocessor 另有一個同用途但缺檔會拋例外的 read_jar_text，別搞混。）"""
    if not path_in_jar:
        return None
    try:
        raw = read_member(jar_path, path_in_jar)
        return None if raw is None else decode_text(raw)
    except (zipfile.BadZipFile, OSError):
        return None


def write_jar_text(jar_path: Path, path_in_jar: str, text: str) -> None:
    write_members(jar_path, {path_in_jar: text.encode("utf-8")})


# ------------------------------------------------------------------ in-place SNBT

def read_existing_snbt(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return parse_snbt_lang(read_text_file(path))


def write_inplace_snbt(
    source_file: Path,
    lang_code: str,
    translations: dict[str, str],
    target_file: Path | None = None,
) -> None:
    target = target_file or source_file.parent / f"{lang_code}.snbt"
    target.parent.mkdir(parents=True, exist_ok=True)
    source_values = _read_snbt_source(source_file)
    existing = read_existing_snbt(target)
    if source_values:
        existing = {key: value for key, value in existing.items() if key in source_values}
        translations = {key: value for key, value in translations.items() if key in source_values}
    merged = dict(source_values)
    merged.update(existing)
    merged.update(translations)
    ordered = _ordered_snbt_lang(source_file, merged)
    target.write_text(format_snbt_lang(ordered), encoding="utf-8")


def _read_snbt_source(source_file: Path) -> dict[str, str]:
    try:
        return parse_snbt_lang(read_text_file(source_file))
    except OSError:
        return {}


def _ordered_snbt_lang(source_file: Path, values: dict[str, str]) -> dict[str, str]:
    ordered: dict[str, str] = {}
    source = _read_snbt_source(source_file)

    for key in source:
        if key in values:
            ordered[key] = values[key]
    for key, value in values.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


# ------------------------------------------------------------------ in-place legacy .lang

def read_existing_bq_lang(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return parse_legacy_lang(read_text_file(path))


def write_inplace_bq_lang(
    source_file: Path,
    lang_code: str,
    translations: dict[str, str],
    target_file: Path | None = None,
) -> None:
    target = target_file or source_file.parent / f"{lang_code}.lang"
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = read_existing_bq_lang(target)
    existing.update(translations)
    lines = [f"{k}={v}" for k, v in existing.items()]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_inline_snbt(source_file: Path, translations: dict[str, str]) -> None:
    raw = read_text_file(source_file)
    updated = replace_inline_snbt_text(raw, translations)
    if updated != raw:
        source_file.write_text(updated, encoding="utf-8")
