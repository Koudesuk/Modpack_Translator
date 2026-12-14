"""本機推理後端：`.runtime/backend.json` 的讀寫，以及組出 llama.cpp 服務的啟動指令。

backend.json 只記「這台電腦用哪種引擎、執行檔在哪、GPU 預設放幾層」——這些是初始化
腳本偵測硬體後才知道的事。要載入哪個模型、GPU 實際放幾層（GUI 的設定）則在啟動當下
組出指令，所以在 GUI 換模型、改 GPU 層數都不必重跑初始化腳本。

只用標準函式庫（scripts/setup_backend.py 也會 import）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import urlparse

from modpack_translator.model.catalog import RUNTIME_DIR, selected_gpu_layers

BACKEND_JSON = RUNTIME_DIR / "backend.json"

ENGINE_PYTHON = "python"    # llama-cpp-python 的 `python -m llama_cpp.server`（CUDA）
ENGINE_BINARY = "binary"    # llama.cpp 官方 llama-server 執行檔（AMD／CPU）


def load_backend() -> dict:
    if not BACKEND_JSON.exists():
        return {}
    try:
        return json.loads(BACKEND_JSON.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid backend config: {BACKEND_JSON}: {exc}") from exc


def write_backend(
    backend: str,
    engine: str,
    executable: str | Path,
    gpu_layers: int,
    server_url: str,
    server_api_key: str,
) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "backend": backend,
        "engine": engine,
        "server_executable": str(executable),
        "gpu_layers": int(gpu_layers),
        "server_url": server_url,
        "server_api_key": server_api_key,
        "created_at": int(time.time()),
    }
    BACKEND_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _flag_value(command: list[str], *flags: str) -> str | None:
    for index, part in enumerate(command[:-1]):
        if part in flags:
            return command[index + 1]
    return None


def engine_info(backend: dict) -> tuple[str, str, int] | None:
    """(引擎, 執行檔, GPU 層數)；認不出來回 None。

    v1.5.x 以前的 backend.json 只存一整串寫死模型的 server_command。直接從那串
    指令讀回引擎資訊，舊設定也能換模型，不必逼使用者重跑初始化。
    """
    if backend.get("engine") in (ENGINE_PYTHON, ENGINE_BINARY) and backend.get("server_executable"):
        return backend["engine"], backend["server_executable"], int(backend.get("gpu_layers", -1))

    command = [str(part) for part in backend.get("server_command") or []]
    if not command:
        return None
    if command[1:3] == ["-m", "llama_cpp.server"]:
        return ENGINE_PYTHON, command[0], int(_flag_value(command, "--n_gpu_layers") or -1)
    if Path(command[0]).stem.lower() == "llama-server":
        layers = int(_flag_value(command, "-ngl", "--n-gpu-layers") or 0)
        return ENGINE_BINARY, command[0], -1 if layers >= 99 else layers
    return None


def is_cpu_backend(backend: dict) -> bool:
    """裝的是純 CPU 版 llama-server：沒有 GPU 可放，GPU 層數設多少都沒有意義。"""
    return backend.get("backend") == "cpu"


def gpu_layers(backend: dict, default: int = -1) -> int:
    """這次啟動模型服務要放上 GPU 的層數。

    GUI「GPU 層數」的設定優先；沒設定過就用初始化腳本寫進 backend.json 的值（還沒初始化
    就用 default）。CPU 後端固定 0。
    """
    if is_cpu_backend(backend):
        return 0
    engine = engine_info(backend)
    return selected_gpu_layers(engine[2] if engine else default)


def host_port(server_url: str) -> tuple[str, int]:
    parsed = urlparse(server_url)
    return parsed.hostname or "127.0.0.1", parsed.port or 8080


def server_command(
    engine: str,
    executable: str | Path,
    gpu_layers: int,
    base_model: Path,
    lora: Path,
    *,
    n_ctx: int,
    lora_scale: float,
    server_url: str,
) -> list[str]:
    """組出啟動本機模型服務的指令。

    CPU（gpu_layers == 0）時 flash attention 交給 auto——在 CPU 上強制開啟只會多一個
    失敗點。Python 引擎一律關閉 memory locking：部分 Windows 機器會在 VirtualLock
    失敗，可靠啟動比把整個模型釘在 RAM 裡重要。
    """
    host, port = host_port(server_url)
    if engine == ENGINE_PYTHON:
        return [
            str(executable), "-m", "llama_cpp.server",
            "--model", str(base_model),
            "--lora_path", str(lora),
            "--n_gpu_layers", str(gpu_layers),
            "--n_ctx", str(n_ctx),
            "--use_mlock", "false",
            "--host", host,
            "--port", str(port),
        ]
    layers = "99" if gpu_layers < 0 else str(gpu_layers)
    command = [
        str(executable),
        "-m", str(base_model),
        "-c", str(n_ctx),
        "-ngl", layers,
        "-fa", "auto" if layers == "0" else "on",
        "--host", host,
        "--port", str(port),
    ]
    if float(lora_scale) == 1.0:
        command.extend(["--lora", str(lora)])
    else:
        command.extend(["--lora-scaled", str(lora), str(lora_scale)])
    return command
