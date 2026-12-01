"""下載某個翻譯模型需要的檔案：LoRA 適配器（GitHub Release 附件）＋基礎模型（HuggingFace）。

初始化腳本與 GUI 都在子行程裡跑它——子行程可以隨時砍掉，執行緒不行：

    python -m modpack_translator.model.download <model_id> [--local-base PATH] [--progress-lines]

`--progress-lines` 給 GUI 解析用：每 0.5 秒輸出一行 `PROGRESS <階段> <已下載> <總量>`，
成功時最後一行是 `DONE`。不加則輸出給人看的進度（初始化腳本用）。
已經在本機的檔案直接略過，所以重跑不會重新下載。
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from modpack_translator.model import catalog

# report(階段, 已下載 bytes, 總 bytes)；總量未知時為 0。
Reporter = Callable[[str, int, int], None]

STAGE_LORA = "lora"
STAGE_BASE = "base"
_CHUNK = 1 << 20


def _fetch(url: str, dest: Path, report: Reporter) -> str:
    """把 url 存到 dest，回傳內容的 sha256。"""
    request = Request(url, headers={"User-Agent": "Modpack-Translator-ModelDownloader"})
    digest = hashlib.sha256()
    with urlopen(request, timeout=60) as response, open(dest, "wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while chunk := response.read(_CHUNK):
            out.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            report(STAGE_LORA, done, total)
    return digest.hexdigest()


def download_lora(profile: catalog.ModelProfile, report: Reporter) -> Path:
    if catalog.lora_ready(profile):
        return profile.lora_path
    dest = profile.lora_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    errors: list[str] = []
    for url in catalog.lora_urls(profile):
        try:
            sha = _fetch(url, partial, report)
        except HTTPError as exc:
            errors.append(f"{url} → HTTP {exc.code}")
            continue
        except (URLError, OSError) as exc:
            errors.append(f"{url} → {exc}")
            continue
        if sha != profile.lora_sha256:
            errors.append(f"{url} → 檔案內容驗證失敗（sha256 不符）")
            continue
        partial.replace(dest)
        return dest
    partial.unlink(missing_ok=True)
    raise RuntimeError("LoRA 適配器下載失敗：\n  " + "\n  ".join(errors))


def download_base(profile: catalog.ModelProfile, report: Reporter, local_base: str = "") -> Path:
    existing = catalog.base_model_file(profile, local_base)
    if existing is not None:
        return existing

    from huggingface_hub import hf_hub_download
    from huggingface_hub.utils import tqdm as hf_tqdm

    class _Progress(hf_tqdm):
        """把 huggingface_hub 的進度轉給 report，本身不畫進度條。"""

        def __init__(self, *args, **kwargs):
            kwargs["disable"] = True
            super().__init__(*args, **kwargs)
            self._done = 0

        def update(self, n=1):
            self._done += n or 0
            report(STAGE_BASE, self._done, int(self.total or 0))

    return Path(hf_hub_download(profile.hf_repo, profile.hf_filename, tqdm_class=_Progress))


def download_profile(profile: catalog.ModelProfile, report: Reporter, local_base: str = "") -> Path:
    """先抓小的 LoRA（失敗得快），再抓大的基礎模型。回傳基礎模型路徑。"""
    download_lora(profile, report)
    return download_base(profile, report, local_base)


def _throttled(emit: Reporter, interval: float = 0.5) -> Reporter:
    last = {"t": 0.0, "stage": ""}

    def report(stage: str, done: int, total: int) -> None:
        now = time.monotonic()
        finished = total and done >= total
        if stage != last["stage"] or finished or now - last["t"] >= interval:
            last["t"], last["stage"] = now, stage
            emit(stage, done, total)

    return report


def _machine_line(stage: str, done: int, total: int) -> None:
    print(f"PROGRESS {stage} {done} {total}", flush=True)


_STAGE_LABEL = {STAGE_LORA: "LoRA 適配器", STAGE_BASE: "基礎模型"}


def _human_line(stage: str, done: int, total: int) -> None:
    label = _STAGE_LABEL.get(stage, stage)
    if total:
        text = f"  {label}：{done / 1e9:.2f} / {total / 1e9:.2f} GB（{done * 100 // total}%）"
    else:
        text = f"  {label}：{done / 1e9:.2f} GB"
    end = "\n" if total and done >= total else ""
    print("\r" + text.ljust(60), end=end, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="下載翻譯模型檔案")
    parser.add_argument("model_id")
    parser.add_argument("--local-base", default="", help="configs/model.yaml 的 base_gguf_path")
    parser.add_argument("--progress-lines", action="store_true")
    args = parser.parse_args(argv)

    profile = catalog.get_profile(args.model_id)
    report = _throttled(_machine_line if args.progress_lines else _human_line)
    try:
        base = download_profile(profile, report, args.local_base)
    except Exception as exc:
        print(f"\nERROR {exc}", file=sys.stderr if not args.progress_lines else sys.stdout, flush=True)
        return 1
    print("DONE" if args.progress_lines else f"\n基礎模型：{base}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
