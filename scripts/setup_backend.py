#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import platform
import shutil
import socket
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = PROJECT_ROOT / ".runtime"
SRC_DIR = PROJECT_ROOT / "src"
sys.path.insert(0, str(SRC_DIR))

# 這兩個模組只用標準函式庫，套件壞掉時也 import 得到。
from modpack_translator.model import catalog  # noqa: E402
from modpack_translator.model.backend import (  # noqa: E402
    BACKEND_JSON,
    ENGINE_BINARY,
    ENGINE_PYTHON,
    host_port,
    write_backend,
)

LLAMA_CPP_PYTHON_VERSION = "0.3.23"
LLAMA_CPP_SERVER_DEPS = [
    "fastapi>=0.100.0",
    "uvicorn>=0.22.0",
    "pydantic-settings>=2.0.1",
    "sse-starlette>=1.6.1",
    "starlette-context>=0.3.6,<0.4",
    "PyYAML>=5.1",
]
CUDA_WIN_WHEEL = (
    "https://github.com/abetlen/llama-cpp-python/releases/download/"
    "v0.3.23-cu124/llama_cpp_python-0.3.23-py3-none-win_amd64.whl"
)
CUDA_LINUX_WHEEL = (
    "https://github.com/abetlen/llama-cpp-python/releases/download/"
    "v0.3.23-cu124/llama_cpp_python-0.3.23-py3-none-linux_x86_64.whl"
)
CPU_WHEEL_INDEX = "https://abetlen.github.io/llama-cpp-python/whl/cpu"

# CPU 後端改用 llama.cpp 官方預編譯 binary，不用 llama-cpp-python 的 CPU wheel。
#
# 原因：那個 wheel 是「單一 ggml-cpu.dll、編譯期決定指令集」的建置，裡面含有 AVX-512
# 指令。Intel 從 Alder Lake 起的消費級 CPU（i5-14400F、i7-13700K…）全都沒有 AVX-512，
# 一載入模型就被系統以非法指令砍掉，錯誤碼 0xc000001d。
#
# 官方 binary 則附 14 個 ggml-cpu-*.dll 變體（sandybridge / haswell / alderlake /
# skylakex / zen4 …），啟動時依實際 CPU 挑一個載入，所以哪顆 CPU 都跑得起來。
LLAMA_CPP_BUILD = "b10142"
CPU_WIN_ZIP = (
    f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_CPP_BUILD}/"
    f"llama-{LLAMA_CPP_BUILD}-bin-win-cpu-x64.zip"
)
CPU_LINUX_ZIP = (
    f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_CPP_BUILD}/"
    f"llama-{LLAMA_CPP_BUILD}-bin-ubuntu-x64.zip"
)
CUDA_RUNTIME_LIBS = {
    "windows": ("cudart64_12.dll", "cublas64_12.dll"),
    "linux": ("libcudart.so.12", "libcublas.so.12"),
}
CUDA_DRIVER_LIBS = {
    "windows": ("nvcuda.dll",),
    "linux": ("libcuda.so.1",),
}

AMD_WIN_ZIP = (
    "https://repo.radeon.com/rocm/llama.cpp/windows/rocm-rel-7.2.1/"
    "llama-b8407-windows-rocm-7.2.1-gfx110X-gfx115X-gfx120X-x64.zip"
)
AMD_LINUX_ZIP = (
    "https://repo.radeon.com/rocm/llama.cpp/linux/rocm-rel-7.2.1/"
    "llama-b8407-ubuntu-24.04-rocm-7.2.1-gfx110X-gfx115X-gfx120X-x64.zip"
)


class CudaDependencyError(RuntimeError):
    pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="初始化本機 llama.cpp 模型後端。")
    parser.add_argument(
        "--backend",
        choices=("auto", "cuda", "amd", "cpu"),
        default="auto",
        help="要安裝的後端。預設為自動偵測。",
    )
    parser.add_argument(
        "--model",
        choices=[profile.id for profile in catalog.MODEL_PROFILES],
        default=None,
        help="要使用的翻譯模型。預設會列出選單讓你選；非互動式安裝時沿用上次的選擇。",
    )
    parser.add_argument(
        "--skip-model-download",
        action="store_true",
        help="初始化時不要下載模型檔（之後可在程式的「選擇模型…」下載）。",
    )
    return parser.parse_args()


def run(cmd: list[str]) -> None:
    print("+ " + " ".join(cmd))
    subprocess.run(cmd, cwd=PROJECT_ROOT, check=True)


def run_allow_fail(cmd: list[str]) -> None:
    print("+ " + " ".join(cmd))
    subprocess.run(cmd, cwd=PROJECT_ROOT, check=False)


def run_capture(cmd: list[str]) -> str:
    print("+ " + " ".join(cmd))
    completed = subprocess.run(
        cmd,
        cwd=PROJECT_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    if completed.stderr:
        print(completed.stderr, end="")
    return completed.stdout.strip()


def command_exists(name: str) -> bool:
    return shutil.which(name) is not None


def command_succeeds(cmd: list[str]) -> bool:
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def command_output(cmd: list[str]) -> str:
    try:
        completed = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        return completed.stdout
    except OSError:
        return ""


def stdin_is_interactive() -> bool:
    """有沒有真人可以回答問題。

    Windows 的 NUL 裝置是「字元裝置」，isatty() 對它也回 True——自動更新正是用 NUL
    當 stdin 在背景重跑 setup。只有真的主控台輸入才拿得到 console mode。
    """
    if sys.stdin is None or not sys.stdin.isatty():
        return False
    if platform.system().lower() != "windows":
        return True
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        mode = wintypes.DWORD()
        return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
    except (OSError, ValueError, AttributeError):
        return False


def ask(prompt: str) -> str | None:
    """讀一行輸入；沒有人能回答（stdin 已關閉）時回 None。"""
    try:
        return input(prompt)
    except EOFError:
        print()
        return None


def setup_script() -> str:
    return "setup_windows.bat" if platform.system().lower() == "windows" else "./setup_unix.sh"


def setup_command(backend: str) -> str:
    return f"{setup_script()} --backend {backend}"


def load_model_config() -> dict:
    """讀 configs/model.yaml 的 model: 區塊第一層鍵值。

    刻意不用 PyYAML：這支腳本要在套件可能壞掉的狀態下修復環境。巢狀區塊
    （例如 remote:）不是初始化需要的設定，直接略過。
    """
    text = (PROJECT_ROOT / "configs" / "model.yaml").read_text(encoding="utf-8")
    in_model = False
    key_indent: int | None = None
    config: dict[str, object] = {}
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not raw_line.startswith(" ") and line.rstrip(":") == "model":
            in_model = True
            continue
        if not in_model:
            continue
        if raw_line and not raw_line.startswith(" "):
            break
        indent = len(line) - len(line.lstrip(" "))
        if key_indent is None:
            key_indent = indent
        if indent != key_indent or ":" not in line:
            continue
        key, value = line.strip().split(":", 1)
        value = value.strip()
        if value.startswith('"') and value.endswith('"'):
            config[key] = value[1:-1]
        elif value.lower() in ("true", "false"):
            config[key] = value.lower() == "true"
        else:
            try:
                config[key] = int(value)
            except ValueError:
                try:
                    config[key] = float(value)
                except ValueError:
                    config[key] = value
    return config


def detect_nvidia() -> bool:
    return command_exists("nvidia-smi") and command_succeeds(["nvidia-smi"])


def detect_amd() -> bool:
    system = platform.system().lower()
    if system == "windows":
        output = command_output(["wmic", "path", "win32_VideoController", "get", "name"])
    elif system == "linux":
        output = command_output(["lspci"])
        if not output:
            output = command_output(["rocminfo"])
    else:
        return False
    output = output.lower()
    return any(token in output for token in ("amd", "radeon", "advanced micro devices"))


def select_backend(requested: str) -> str:
    if requested != "auto":
        return requested
    if detect_nvidia():
        return "cuda"
    if detect_amd():
        return "amd"
    return "cpu"


def library_search_dirs() -> list[Path]:
    """系統載入器可能放置 CUDA/NVIDIA DLL 的目錄。

    Python 3.8 起 ctypes 用裸檔名載入 DLL 時改用
    LOAD_LIBRARY_SEARCH_DEFAULT_DIRS，不再搜尋 PATH。CUDA Toolkit 把
    cudart/cuBLAS 安裝在加進 PATH 的 bin 目錄，因此必須明確列出這些目錄，
    否則就算 CUDA 正確安裝也會誤判為缺少函式庫。
    """
    dirs: list[Path] = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if entry:
            dirs.append(Path(entry))
    for key, value in os.environ.items():
        if key.upper().startswith("CUDA_PATH") and value:
            dirs.append(Path(value) / "bin")
    if platform.system().lower() == "windows":
        toolkit = Path(
            os.environ.get("ProgramFiles", r"C:\Program Files")
        ) / "NVIDIA GPU Computing Toolkit" / "CUDA"
        if toolkit.is_dir():
            for child in toolkit.iterdir():
                dirs.append(child / "bin")
    return dirs


def find_library_path(name: str) -> Path | None:
    for directory in library_search_dirs():
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


def can_load_library(name: str) -> bool:
    import ctypes

    loader = ctypes.WinDLL if platform.system().lower() == "windows" else ctypes.CDLL
    # 先用完整路徑載入：找得到檔案就用它（完整路徑會以該 DLL 所在目錄解析其
    # 相依函式庫）；找不到才退回裸檔名，沿用系統預設搜尋（System32、ld.so）。
    full_path = find_library_path(name)
    target = str(full_path) if full_path else name
    try:
        loader(target)
        return True
    except OSError:
        return False


def explain_missing_cuda_toolkit(missing_driver: list[str], missing_runtime: list[str]) -> str:
    missing_lines = "\n".join(f"  - {name}" for name in [*missing_driver, *missing_runtime])
    cuda_setup_cmd = setup_command("cuda")
    cpu_setup_cmd = setup_command("cpu")
    driver_note = ""
    if missing_driver:
        driver_note = (
            "\nNVIDIA driver library is missing. Install or repair the NVIDIA Game Ready/"
            "Studio driver first.\n"
        )
    return f"""

CUDA 後端缺少必要的 NVIDIA/CUDA 動態函式庫。

缺少：
{missing_lines}
{driver_note}
NVIDIA CUDA 後端需要：
  1. 支援 CUDA 12.x 的 NVIDIA 顯示卡驅動。
  2. CUDA Toolkit 12.4 或更新版本提供的 CUDA runtime/cuBLAS DLL/so。

請安裝 CUDA Toolkit 12.4 或更新版本後重新執行：
  {cuda_setup_cmd}

Linux 使用者請安裝發行版對應的 CUDA Toolkit 12.4+ 套件，或確保
libcudart.so.12 與 libcublas.so.12 在系統動態連結器搜尋路徑中。

cuDNN 不需要安裝。llama.cpp CUDA 後端不使用 cuDNN。

若你接受較慢速度，請改用 CPU 後端：
  {cpu_setup_cmd}
"""


def validate_cuda_runtime_libraries() -> None:
    system = platform.system().lower()
    driver_libs = CUDA_DRIVER_LIBS.get(system, ())
    runtime_libs = CUDA_RUNTIME_LIBS.get(system, ())
    if not runtime_libs:
        return

    missing_driver = [name for name in driver_libs if not can_load_library(name)]
    missing_runtime = [name for name in runtime_libs if not can_load_library(name)]
    if missing_driver or missing_runtime:
        raise CudaDependencyError(explain_missing_cuda_toolkit(missing_driver, missing_runtime))
    print("CUDA runtime dependency check OK.")


def install_cuda_backend() -> None:
    system = platform.system().lower()
    if system == "windows":
        wheel = CUDA_WIN_WHEEL
    elif system == "linux":
        wheel = CUDA_LINUX_WHEEL
    else:
        raise RuntimeError("CUDA wheel is only configured for Windows and Linux.")
    validate_cuda_runtime_libraries()
    uninstall_llama_cpp_python()
    run(["uv", "pip", "install", *LLAMA_CPP_SERVER_DEPS])
    run([
        "uv",
        "pip",
        "install",
        "--reinstall",
        "--no-cache",
        f"llama-cpp-python @ {wheel}",
    ])


def install_cpu_backend() -> Path:
    """下載 llama.cpp 官方 CPU binary，回傳 llama-server 的路徑。

    不再安裝 llama-cpp-python 的 CPU wheel——那個建置在沒有 AVX-512 的 CPU 上
    必定崩潰（見檔頭 CPU_WIN_ZIP 的說明）。
    """
    system = platform.system().lower()
    if system == "windows":
        url = CPU_WIN_ZIP
    elif system == "linux":
        url = CPU_LINUX_ZIP
    else:
        raise RuntimeError("CPU 預編譯 llama.cpp binary 目前只支援 Windows/Linux。")

    archive = RUNTIME_DIR / "downloads" / Path(urlparse(url).path).name
    extract_dir = RUNTIME_DIR / "llama_cpp_cpu"
    download(url, archive)

    if not extract_dir.exists() or not list(extract_dir.rglob("llama-server*")):
        print(f"正在解壓縮：{archive}")
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(extract_dir)
    return find_llama_server(extract_dir)


def uninstall_llama_cpp_python() -> None:
    run_allow_fail(["uv", "pip", "uninstall", "llama-cpp-python"])


def validate_python_backend() -> None:
    code = (
        "import importlib.util; "
        "import llama_cpp; "
        "import llama_cpp.server; "
        "spec = importlib.util.find_spec('llama_cpp.lib'); "
        "print('llama-cpp-python import OK')"
    )
    run([sys.executable, "-c", code])


def explain_cuda_failure(exc: BaseException) -> str:
    return f"""

CUDA 後端安裝後驗證失敗。

程式不會把這種狀態當成 GPU 安裝成功。
若改用 CPU 後端，翻譯仍可執行，但速度會慢非常多。

偵測到的錯誤：
  {exc}

Windows 常見修復方式：
  1. 安裝或修復 Microsoft Visual C++ Redistributable 2015-2022 x64：
     https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist
  2. 安裝或更新支援 CUDA 12.x 的 NVIDIA 驅動。
  3. 若缺少 CUDA runtime/cuBLAS DLL，請安裝 CUDA Toolkit 12.4 或更新版本。
  4. 清除損壞的環境後重新安裝 CUDA 後端：
       rmdir /s /q .venv
       rmdir /s /q .runtime
       setup_windows.bat --backend cuda
  5. 若這台機器沒有 NVIDIA GPU，或你接受較慢速度，請明確使用 CPU：
       setup_windows.bat --backend cpu

說明：llama-cpp-python 的 CUDA wheel 需要相容的 CUDA/Python/系統 DLL 環境。
cuDNN 不需要安裝。
"""


def confirm_cpu_fallback() -> bool:
    answer = ask("是否改安裝 CPU 後端？速度會慢非常多。 [y/N]: ") if stdin_is_interactive() else None
    if answer is None:
        print("偵測到非互動式安裝；拒絕靜默改用 CPU 後端。")
        return False
    return answer.strip().lower() in ("y", "yes")


def download(url: str, dest: Path) -> None:
    if dest.exists():
        print(f"使用已下載的快取檔案：{dest}")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"正在下載：{url}")
    urllib.request.urlretrieve(url, dest)


def find_llama_server(root: Path) -> Path:
    exe_name = "llama-server.exe" if platform.system().lower() == "windows" else "llama-server"
    matches = sorted(root.rglob(exe_name))
    if not matches:
        raise FileNotFoundError(f"在 {root} 找不到 {exe_name}")
    server = matches[0]
    if platform.system().lower() != "windows":
        server.chmod(server.stat().st_mode | 0o111)
    return server


def install_amd_backend() -> Path:
    system = platform.system().lower()
    if system == "windows":
        url = AMD_WIN_ZIP
    elif system == "linux":
        url = AMD_LINUX_ZIP
    else:
        raise RuntimeError("AMD 預編譯 llama.cpp binary 目前只支援 Windows/Linux。")

    archive = RUNTIME_DIR / "downloads" / Path(urlparse(url).path).name
    extract_dir = RUNTIME_DIR / "llama_cpp_amd"
    download(url, archive)

    if not extract_dir.exists() or not list(extract_dir.rglob("llama-server*")):
        print(f"正在解壓縮：{archive}")
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(extract_dir)
    return find_llama_server(extract_dir)


def detect_vram_gb() -> float | None:
    """NVIDIA 顯示卡記憶體（GB）；偵測不到回 None。只用來給選單建議，不影響安裝。"""
    output = command_output(
        ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"]
    )
    values = [int(part) for part in output.split() if part.strip().isdigit()]
    return max(values) / 1024 if values else None


def recommended_profile(vram_gb: float | None) -> catalog.ModelProfile:
    """顯示卡記憶體放得下的模型裡挑最後一個（清單越後面品質越好）。"""
    best = catalog.MODEL_PROFILES[0]
    if vram_gb is None:
        return best
    for profile in catalog.MODEL_PROFILES:
        if profile.vram_gb <= vram_gb + 0.5:      # 12 GB 卡實際回報約 11.99 GB
            best = profile
    return best


def prompt_model(current: catalog.ModelProfile) -> catalog.ModelProfile:
    profiles = catalog.MODEL_PROFILES
    vram = detect_vram_gb()
    suggestion = recommended_profile(vram)
    print("\n請選擇要使用的翻譯模型（之後也可以在程式的「選擇模型…」切換或下載其他模型）：\n")
    for index, profile in enumerate(profiles, start=1):
        tags = []
        if profile.id == current.id:
            tags.append("目前使用")
        if catalog.is_downloaded(profile):
            tags.append("已下載")
        suffix = f"（{'、'.join(tags)}）" if tags else ""
        lines = catalog.describe(profile).splitlines()
        print(f"  [{index}] {lines[0]}{suffix}")
        for line in lines[1:]:
            print(f"      {line}")
        print()
    if vram is not None:
        print(f"偵測到顯示卡記憶體約 {vram:.0f} GB，建議選擇：{suggestion.name}")
    else:
        print("沒有偵測到 NVIDIA 顯示卡；AMD 顯示卡請參考上方的建議顯示卡記憶體，沒有獨立顯示卡請選 [1]。")

    # 直接按 Enter：第一次安裝選建議的模型；選過模型、或從舊版升上來本機已經有模型的人
    # 沿用目前的——按一下 Enter 就多下載好幾 GB、舊的翻譯快取也用不到，不是他們要的。
    keep_current = catalog.has_saved_selection() or catalog.is_downloaded(current)
    default = current if keep_current else suggestion
    default_index = profiles.index(default) + 1
    while True:
        answer = ask(f"請輸入編號後按 Enter [直接按 Enter = {default_index}]：")
        if answer is None:                      # 沒有人能回答：沿用目前的選擇
            return current
        answer = answer.strip()
        if not answer:
            return default
        if answer.isdigit() and 1 <= int(answer) <= len(profiles):
            return profiles[int(answer) - 1]
        print(f"請輸入 1 到 {len(profiles)} 之間的數字。")


def choose_model(requested: str | None) -> catalog.ModelProfile:
    """--model 指定 > 互動選單 > 上次的選擇 > 預設模型。

    自動更新會在看不到的視窗裡重跑本腳本，那時沒有人能回答選單，所以非互動式
    一律沿用上次的選擇（從舊版升上來、沒有紀錄的人＝原本就在用的預設模型）。
    """
    if requested:
        return catalog.get_profile(requested)
    current = catalog.selected_profile()
    if not stdin_is_interactive():
        print(f"非互動式安裝，沿用翻譯模型：{current.name}")
        return current
    return prompt_model(current)


# 與 setup_windows.bat／setup_unix.sh 裝套件的參數相同：版本照 uv.lock，不動已裝好的
# llama-cpp-python（CUDA 版是另外裝的）。
_SYNC_COMMAND = ["uv", "sync", "--managed-python", "--python", "3.12", "--inexact",
                 "--no-install-package", "llama-cpp-python"]


def _download_packages_ok() -> bool:
    """下載要用的 HuggingFace／PyYAML 套件載入得了嗎（少數電腦上這兩個套件會壞掉）。"""
    check = [sys.executable, "-c", "import yaml, huggingface_hub"]
    return subprocess.run(check, cwd=PROJECT_ROOT, capture_output=True).returncode == 0


def download_model(profile: catalog.ModelProfile, cfg: dict) -> None:
    """在子行程下載所選模型。

    只有套件真的載入不了才重裝，而且照 uv.lock 的版本。以前是下載一失敗就不分原因
    重裝、也不鎖版本：網路斷線或 LoRA 還沒上傳都會把 huggingface-hub 升到新的大版本，
    重試照樣失敗，最後丟兩層 traceback 給使用者。下載本身失敗就講清楚怎麼辦後結束。
    """
    if catalog.is_downloaded(profile, str(cfg.get("base_gguf_path") or "")):
        print(f"翻譯模型「{profile.name}」已在本機，不需下載。")
        return
    if not _download_packages_ok():
        print("HuggingFace／PyYAML 套件載入失敗，正在依 uv.lock 的版本重新安裝...")
        run([*_SYNC_COMMAND, "--reinstall-package", "pyyaml", "--reinstall-package", "huggingface-hub"])
    print(f"正在下載翻譯模型「{profile.name}」（約 {profile.download_gb:g} GB，下載過的檔案會略過）...")
    command = [
        sys.executable, "-m", "modpack_translator.model.download", profile.id,
        "--local-base", str(cfg.get("base_gguf_path") or ""),
    ]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        part for part in (str(SRC_DIR), os.environ.get("PYTHONPATH", "")) if part
    )}
    if subprocess.run(command, cwd=PROJECT_ROOT, env=env).returncode != 0:
        raise SystemExit(
            f"\n翻譯模型「{profile.name}」下載失敗（原因見上方）。\n"
            "請確認網路連線後重新執行初始化：下載完成的檔案會略過，基礎模型也會從中斷處繼續下載。\n"
            f"若想先完成其他安裝，可以執行 {setup_script()} --skip-model-download，"
            "之後再到程式的「選擇模型…」下載。"
        )


def ensure_server_port_free(cfg: dict) -> None:
    host, port = host_port(cfg["server_url"])
    try:
        with socket.create_connection((host, port), timeout=1):
            raise RuntimeError(
                f"{host}:{port} 已經有程式在使用。請先關閉翻譯器或殘留的 llama-server，"
                "再重新執行初始化腳本。"
            )
    except OSError:
        return


def install_backend(backend: str, requested_backend: str, cfg: dict) -> tuple[str, str, Path, int]:
    """安裝並驗證推理後端，回傳 (後端, 引擎, 執行檔, GPU 層數)。"""
    gpu_layers = int(cfg["n_gpu_layers"])
    if backend == "amd":
        return backend, ENGINE_BINARY, install_amd_backend(), gpu_layers
    if backend == "cpu":
        return backend, ENGINE_BINARY, install_cpu_backend(), 0

    try:
        install_cuda_backend()
        validate_python_backend()
        return backend, ENGINE_PYTHON, Path(sys.executable), gpu_layers
    except CudaDependencyError as exc:
        print(exc)
        failure = exc
    except (subprocess.CalledProcessError, RuntimeError) as exc:
        print(explain_cuda_failure(exc))
        failure = exc
    if requested_backend == "cuda" or not confirm_cpu_fallback():
        raise SystemExit(
            "GPU 後端安裝失敗。請先修復上方 CUDA 安裝問題；"
            f"若接受較慢的 CPU 翻譯，請重新執行 {setup_command('cpu')}。"
        ) from failure
    print("使用者已同意改用 CPU 後端。正在安裝 CPU backend...")
    return "cpu", ENGINE_BINARY, install_cpu_backend(), 0


def main() -> None:
    # 輸出導到檔案或管線（自動更新在背景重跑）時也逐行送出，訊息才不會跟子行程的錯誤排錯順序。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    args = parse_args()
    cfg = load_model_config()
    ensure_server_port_free(cfg)

    # 1. 選模型 → 2. 下載所選模型 → 3. 偵測硬體、安裝並驗證後端
    profile = choose_model(args.model)
    print(f"選擇的翻譯模型：{profile.name}")
    if args.skip_model_download:
        print("已略過模型下載；之後可在程式的「選擇模型…」下載。")
    else:
        download_model(profile, cfg)
    catalog.save_selected_model(profile.id)

    backend = select_backend(args.backend)
    print(f"選擇的後端：{backend}")
    backend, engine, executable, gpu_layers = install_backend(backend, args.backend, cfg)

    write_backend(
        backend, engine, executable, gpu_layers,
        server_url=str(cfg["server_url"]),
        server_api_key=str(cfg["server_api_key"]),
    )
    print(f"已寫入後端設定：{BACKEND_JSON}")
    print("後端初始化完成。正常啟動程式即可，程式會自動啟動本機模型服務。")


if __name__ == "__main__":
    main()
