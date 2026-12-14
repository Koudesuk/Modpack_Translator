"""翻譯器。

runner 只認一個介面：`translate(text, cancel_check)`、`close()`、`glossary`、`offline`。

* `ChatTranslator`——任何 OpenAI 相容 `/v1/chat/completions` 服務的翻譯器。
  本機 llama.cpp 與雲端 API 走的是同一條路。
* `GGUFTranslator`——本機模型：先用 `LocalModelServer` 把 llama.cpp 服務拉起來，
  再交給 `ChatTranslator`。
* `OpenAICompatibleTranslator`——雲端模型（使用者自備 API Key 與 Endpoint）。
* `create_translator()`——依 provider（GUI 的選擇或 `configs/model.yaml`）挑一個。
"""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import threading
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, NamedTuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from modpack_translator import run_log
from modpack_translator.config import ModelConfig
from modpack_translator.model import catalog
from modpack_translator.model.backend import engine_info, gpu_layers, load_backend, server_command

_PROJECT_ROOT = Path(__file__).parents[3]
_SERVER_LOG = _PROJECT_ROOT / ".runtime" / "llama-server.log"
_READY_POLL_SECONDS = 1.0
_READY_REQUEST_TIMEOUT = 2.0


class _WindowsJob:
    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        self._ctypes = ctypes
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        self._kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        self._kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        self._kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        self._kernel32.SetInformationJobObject.restype = wintypes.BOOL
        self._kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self._kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL

        self._handle = self._kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = self._kernel32.SetInformationJobObject(
            self._handle,
            9,  # JobObjectExtendedLimitInformation
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())

    def assign(self, process: subprocess.Popen) -> None:
        ok = self._kernel32.AssignProcessToJobObject(self._handle, int(process._handle))
        if not ok:
            raise self._ctypes.WinError(self._ctypes.get_last_error())

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


def local_server_command(
    cfg: ModelConfig,
    runtime: dict,
    server_url: str,
    profile: catalog.ModelProfile | None = None,
    n_ctx: int | None = None,
) -> list[str]:
    """依所選模型組出本機服務的啟動指令；這台電腦沒有初始化過時回空串列。

    `profile`／`n_ctx` 留空＝使用者目前的選擇與 configs/model.yaml；效能測試工具會
    傳入其他值來比較不同組合。
    """
    engine = engine_info(runtime)
    if engine is None:
        return _as_command(cfg.server_start_command)
    profile = profile or catalog.selected_profile()
    base = catalog.base_model_file(profile, cfg.base_gguf_path)
    if base is None or not catalog.lora_ready(profile):
        missing = "基礎模型" if base is None else f"LoRA 適配器（{profile.lora_path}）"
        raise RuntimeError(
            f"所選的翻譯模型「{profile.name}」缺少{missing}。\n"
            "請在主視窗按「選擇模型…」下載，或重新執行 setup_windows.bat / setup_unix.sh。"
        )
    kind, executable, _ = engine
    return _as_command(server_command(
        kind, executable, gpu_layers(runtime), base, profile.lora_path,
        n_ctx=n_ctx or cfg.n_ctx,
        lora_scale=cfg.lora_scale,
        server_url=server_url,
    ))


def _normalize_base_url(url: str) -> str:
    url = url.rstrip("/")
    return url[:-3] if url.endswith("/v1") else url


def _as_command(value: str | list[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        command = [str(part) for part in value]
    else:
        command = shlex.split(value, posix=os.name != "nt")

    # Older setup output passed --lora_scale to llama_cpp.server. The Python
    # server does not accept that flag in current releases, so sanitize stale
    # .runtime/backend.json files instead of making users rerun setup.
    #
    # Also normalize memory locking off. llama-cpp-python enables use_mlock by
    # default on platforms that support it, which makes some Windows machines
    # fail VirtualLock during model load. This app favors reliable startup over
    # pinning the whole model in RAM.
    cleaned: list[str] = []
    index = 0
    while index < len(command):
        part = command[index]
        if part == "--lora_scale":
            if index + 1 < len(command) and not command[index + 1].startswith("-"):
                index += 1
            index += 1
            continue
        if part == "--mlock":
            index += 1
            continue
        if part == "--use_mlock":
            cleaned.extend(["--use_mlock", "false"])
            if index + 1 < len(command) and not command[index + 1].startswith("-"):
                index += 1
            index += 1
            continue
        if part.startswith("--use_mlock="):
            cleaned.append("--use_mlock=false")
            index += 1
            continue
        cleaned.append(part)
        index += 1
    return cleaned


def _server_status(base_url: str, timeout: float = _READY_REQUEST_TIMEOUT) -> str:
    for path in ("/health", "/v1/health"):
        request = Request(f"{base_url}{path}")
        try:
            with urlopen(request, timeout=timeout) as response:
                if response.status == 200:
                    return "ready"
                if response.status == 503:
                    return "loading"
        except HTTPError as exc:
            if exc.code == 503:
                return "loading"
        except (OSError, URLError):
            pass

    request = Request(f"{base_url}/v1/models")
    try:
        with urlopen(request, timeout=timeout) as response:
            return "ready" if 200 <= response.status < 500 else "unreachable"
    except HTTPError as exc:
        if exc.code == 503:
            return "loading"
        if exc.code in (401, 403):
            return "ready"
        return "unreachable"
    except (OSError, URLError):
        return "unreachable"


def _server_ready(base_url: str, timeout: float = 3.0) -> bool:
    return _server_status(base_url, timeout=timeout) == "ready"


def _server_log_tail(max_chars: int = 4000) -> str:
    if not _SERVER_LOG.exists():
        return ""
    try:
        return _SERVER_LOG.read_text(encoding="utf-8", errors="replace")[-max_chars:].strip()
    except OSError:
        return ""


def _backend_help_from_log(detail: str) -> str:
    lowered = detail.lower()
    if "0xc000001d" in lowered or "-1073741795" in lowered:
        return (
            "\n\nLikely cause: the llama-cpp-python CPU wheel is compiled with CPU "
            "instructions your processor does not have (AVX-512). Consumer Intel CPUs "
            "since Alder Lake — i5-14400F, i7-13700K and so on — have no AVX-512, so "
            "the model load is killed with 0xc000001d.\n"
            "Fix: re-run setup so the CPU backend is reinstalled. Current versions "
            "install llama.cpp's official prebuilt server instead, which picks a CPU "
            "kernel matching your processor at runtime.\n"
            "  Windows: setup_windows.bat --backend cpu\n"
            "  Linux/macOS: ./setup_unix.sh --backend cpu"
        )
    if "failed to virtuallock" in lowered or "failed to mlock" in lowered:
        return (
            "\n\nLikely cause: the backend tried to lock the model into RAM. "
            "That is fragile on Windows and on low-memory machines. "
            "Re-run setup so .runtime/backend.json is regenerated with memory "
            "locking disabled."
        )
    if "llama.dll" in lowered or "could not find module" in lowered:
        return (
            "\n\nLikely cause: the installed llama-cpp-python backend is broken "
            "or one of llama.dll's dependencies is missing.\n"
            "Fix on Windows:\n"
            "1. Install Microsoft Visual C++ Redistributable 2015-2022 x64.\n"
            "2. Install/update the NVIDIA driver and CUDA 12.x runtime if using CUDA.\n"
            "3. Re-run setup_windows.bat --backend cuda.\n"
            "4. If GPU setup still fails and slow translation is acceptable, run "
            "setup_windows.bat --backend cpu."
        )
    return ""


class OfflineTranslator:
    """匯入翻譯包時用的翻譯器：不啟動模型。

    快取、手動補譯、靜態對照、用語庫整串命中照常生效；全都沒命中的字串由 runner
    直接判為失敗（保留英文、列入失敗項目），不會去叫模型。匯入的那台電腦因此不必
    下載 5 GB 的基礎模型，也不必有顯示卡。
    """

    offline = True

    def __init__(self, glossary=None) -> None:
        self.glossary = glossary

    def translate(
        self,
        text: str,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
    ) -> str:
        return ""

    def close(self) -> None:
        pass


class ContextOverflowError(RuntimeError):
    """這次請求（system prompt＋原文＋輸出上限）超過模型的 context 長度（n_ctx）。

    與其他錯誤分開：runner 會把它當成「這一條翻譯失敗」交給切段流程，而不是讓例外
    一路往上丟、把整個檔案略過。
    """


class Reply(NamedTuple):
    """一次請求的結果。模型的思考內容從來不放進 text。"""

    text: str
    finish_reason: str | None
    reasoning: bool     # 模型這次有沒有思考（服務回傳了思考內容，或回報了推理 token）


# 服務放思考內容的欄位，各家名稱不同：reasoning_content（DeepSeek、vLLM、OrcaRouter、
# llama.cpp）、reasoning（OpenRouter 類）。只拿來判斷有沒有思考，內容一律不用。
_REASONING_FIELDS = ("reasoning_content", "reasoning")


def _has_reasoning(chunk) -> bool:
    """這個串流片段裡有沒有思考：思考內容，或用量裡的推理 token（有回報用量的服務）。"""
    usage = getattr(chunk, "usage", None)
    details = getattr(usage, "completion_tokens_details", None)
    if getattr(details, "reasoning_tokens", None):
        return True
    delta = chunk.choices[0].delta if chunk.choices else None
    return any(getattr(delta, name, None) for name in _REASONING_FIELDS)


class ChatTranslator:
    """經 OpenAI 相容的 `/v1/chat/completions` 翻譯單條字串。

    本機 llama.cpp 與雲端 API 都走這裡，差別只在連線參數與 `extra_body`：
    本機送 repeat_penalty，雲端服務多半不認得這個參數，送了會整個請求失敗。
    """

    offline = False
    # 同時送出的請求數。本機 llama.cpp 只有一個推理槽，固定 1（runner 不開執行緒）；
    # 雲端模型由使用者設定。
    concurrency = 1
    # 每次請求最多翻幾條。1＝逐條（本機模型固定如此）；雲端模型由使用者設定，大於 1 時
    # 先整包批次翻進快取（見 pipeline/batch.py），請求數少很多。
    batch_size = 1

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        system_prompt: str,
        max_tokens: int,
        temperature: float | None,
        extra_body: dict[str, Any] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> None:
        """`temperature` 為 None＝這個模型不接受 temperature，請求裡完全不送（只有部分雲端模型）。"""
        from openai import OpenAI

        client_kwargs: dict[str, Any] = {"base_url": base_url, "api_key": api_key}
        if timeout is not None:
            client_kwargs["timeout"] = timeout
        if max_retries is not None:
            client_kwargs["max_retries"] = max_retries
        self._client = OpenAI(**client_kwargs)
        self._model = model
        self._system_prompt = system_prompt
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._extra_body = dict(extra_body or {})
        # 用語庫（可選）。由呼叫端在建構後指定，translate() 會把命中的詞條附在
        # system prompt 最後——靜態前綴不變，prompt 快取才留得住。
        self.glossary = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def messages(self, text: str) -> list[dict[str, str]]:
        """送給模型的完整對話：system prompt（含命中的用語）＋原文。"""
        glossary_block = self.glossary.prompt_block(text) if self.glossary is not None else ""
        return [
            {"role": "system", "content": self._system_prompt + glossary_block},
            {"role": "user",   "content": text},
        ]

    def translate(
        self,
        text: str,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
    ) -> str:
        """
        翻譯單條字串，使用串流模式逐 token 生成。
        cancel_check 若回傳 True，立即中止並回傳空字串（使後處理驗證失敗，安全回退至原文）。
        temperature 只影響這一次請求（重試時用）；None＝設定檔的值。
        """
        return self._complete(text, cancel_check, temperature).text

    def _complete(
        self,
        text: str,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Reply:
        """翻譯單條：system prompt（含命中的用語）＋原文。"""
        return self._stream(self.messages(text), cancel_check, temperature, max_tokens)

    def _stream(
        self,
        messages: list[dict[str, str]],
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Reply:
        """送一次串流請求。結果跟著回傳值走、不存在物件上：雲端模型會多執行緒同時呼叫，
        存成屬性會被別條請求蓋掉。max_tokens 為 None＝設定的值。

        思考內容（_REASONING_FIELDS）只用來判斷模型有沒有思考，不會混進譯文。
        """
        from openai import NOT_GIVEN, BadRequestError

        chunks: list[str] = []
        finish_reason: str | None = None
        reasoning = False
        if self._temperature is None:
            temperature = NOT_GIVEN         # 模型不接受 temperature，重試時的調整也不送
        elif temperature is None:
            temperature = self._temperature
        try:
            stream = self._client.chat.completions.create(
                model=self._model,
                messages=messages,
                max_tokens=max_tokens or self._max_tokens,
                temperature=temperature,
                stream=True,
                extra_body=self._extra_body or None,
            )
        except BadRequestError as exc:
            # llama-cpp-python、llama-server 與 OpenAI 的訊息都含 "context"
            # （maximum context length／exceeds the available context size）。
            if "context" in str(exc).lower():
                raise ContextOverflowError(str(exc)) from exc
            raise
        for chunk in stream:
            if cancel_check is not None and cancel_check():
                return Reply("", None, reasoning)   # 強制後處理失敗 → 安全回退至原文
            reasoning = reasoning or _has_reasoning(chunk)
            if not chunk.choices:
                continue    # 部分服務最後會送一個只有 usage 的 chunk
            choice = chunk.choices[0]
            if choice.delta is not None and choice.delta.content:
                chunks.append(choice.delta.content)
            if choice.finish_reason:
                finish_reason = choice.finish_reason
        return Reply("".join(chunks).strip(), finish_reason, reasoning)


class LocalModelServer:
    """啟動、等待、關閉本機 llama.cpp 服務行程。"""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self._process: subprocess.Popen | None = None
        self._job: _WindowsJob | None = None

    def start(self, command: list[str], ready_timeout: int) -> int | None:
        """啟動模型服務並等它就緒。回傳行程退出碼；仍在執行（或已就緒）則回 None。"""
        # 重試前先收掉上一輪的 job 物件，否則 handle 會漏。
        if self._job is not None:
            self._job.close()
            self._job = None

        _SERVER_LOG.parent.mkdir(parents=True, exist_ok=True)
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with _SERVER_LOG.open("ab") as log:
            self._process = subprocess.Popen(
                command,
                cwd=_PROJECT_ROOT,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
                start_new_session=(os.name != "nt"),
            )
        if os.name == "nt":
            try:
                self._job = _WindowsJob()
                self._job.assign(self._process)
            except Exception:
                if self._job is not None:
                    self._job.close()
                    self._job = None

        deadline = time.monotonic() + max(1, ready_timeout)
        while time.monotonic() < deadline:
            if _server_ready(self.base_url):
                return None
            if self._process.poll() is not None:
                return self._process.returncode
            time.sleep(_READY_POLL_SECONDS)
        return None

    def _release_job(self) -> None:
        if self._job is not None:
            self._job.close()
            self._job = None

    def close(self) -> None:
        if self._process is None:
            self._release_job()
            return
        if self._process.poll() is not None:
            self._process = None
            self._release_job()
            return

        if os.name == "nt":
            if self._job is not None:
                self._release_job()        # KILL_ON_JOB_CLOSE：關掉 job 就連子行程一起收掉
            else:
                subprocess.run(
                    ["taskkill", "/PID", str(self._process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
        else:
            try:
                os.killpg(self._process.pid, signal.SIGTERM)
            except OSError:
                self._process.send_signal(signal.SIGTERM)

        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                self._process.kill()
            else:
                try:
                    os.killpg(self._process.pid, signal.SIGKILL)
                except OSError:
                    self._process.kill()
            self._process.wait(timeout=5)
        finally:
            self._process = None
            self._release_job()


class GGUFTranslator(ChatTranslator):
    """本機模型翻譯器：確保 llama.cpp 服務在跑（必要時自行啟動），其餘交給 ChatTranslator。"""

    def __init__(
        self,
        cfg: ModelConfig,
        system_prompt: str,
        profile: catalog.ModelProfile | None = None,
        n_ctx: int | None = None,
    ) -> None:
        runtime = load_backend()
        server_url = (
            os.getenv("MODPACK_TRANSLATOR_SERVER_URL")
            or os.getenv("LLAMA_SERVER_URL")
            or runtime.get("server_url")
            or cfg.server_url
        )
        api_key = (
            os.getenv("MODPACK_TRANSLATOR_SERVER_API_KEY")
            or os.getenv("LLAMA_SERVER_API_KEY")
            or runtime.get("server_api_key")
            or cfg.server_api_key
        )
        profile = profile or catalog.selected_profile()
        model = (
            os.getenv("MODPACK_TRANSLATOR_SERVER_MODEL")
            or os.getenv("LLAMA_SERVER_MODEL")
            or profile.hf_filename
        )
        base_url = _normalize_base_url(server_url)
        self.profile = profile
        self._server = LocalModelServer(base_url)

        if not _server_ready(base_url) and cfg.auto_start_server:
            command = local_server_command(cfg, runtime, server_url, profile, n_ctx)
            if command:
                self._server.start(command, cfg.server_ready_timeout)

        status = _server_status(base_url)
        if status != "ready":
            self._server.close()
            detail = _server_log_tail()
            suffix = f"\n\nLast llama-server log:\n{detail}{_backend_help_from_log(detail)}" if detail else ""
            if status == "loading":
                suffix = (
                    f"\n\nThe server is still loading after {cfg.server_ready_timeout} seconds. "
                    "On slow disks, CPU-only systems, or low-memory Windows machines, "
                    "increase model.server_ready_timeout in configs/model.yaml."
                    f"{suffix}"
                )
            raise RuntimeError(
                "Local model server is not reachable. Run setup_windows.bat or "
                "setup_unix.sh first, or start llama-server manually and set "
                f"LLAMA_SERVER_URL.{suffix}"
            )

        super().__init__(
            base_url=f"{base_url}/v1",
            api_key=api_key,
            model=model,
            system_prompt=system_prompt,
            max_tokens=cfg.max_tokens,
            temperature=cfg.temperature,
            extra_body={"repeat_penalty": cfg.repeat_penalty},
        )

    def close(self) -> None:
        self._server.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


# ---------------------------------------------------------------- 雲端模型專用的錯誤處理
#
# 本機模型不經過這一段：本機 llama.cpp 不會限速、不收費、也不會斷網，錯誤照原本的
# 流程處理。雲端 API 的錯誤分三種，處理方式不同：
#
#   retry  暫時性（網路中斷、逾時、HTTP 429 請求太頻繁、服務端 5xx）→ 等一下再送同一條，
#          最多重試 max_retries 次（GUI 設定）。等待 2、4、8…秒逐步拉長、最長 60 秒；
#          服務有給 Retry-After 就照它等，而且所有並行中的請求一起等（見 _Cooldown）。
#          重試用完仍失敗＝網路或服務真的掛了 → 停下整輪（同 fatal）。
#   reject 只有這一條不行（HTTP 400 等、內容審查、輸出被截斷）→ 這條算失敗、列進
#          Failed Items，接著翻下一條。同一段原文再送一次，服務的判斷不會變，所以不重試。
#   fatal  之後每一條都會一樣失敗（API Key 失效、額度用完、模型下架）→ 停下整輪。
#          已完成的部分照常寫回並存進快取，排除問題後重新開始就從快取接著翻。
#
# 每一次錯誤都寫進執行紀錄：哪一種錯、HTTP 狀態、服務回應的內容、怎麼處理的。

_CLOUD_SETUP_HINT = "請按「選擇模型…」，在「雲端模型」上按滑鼠右鍵完成設定。"

_BACKOFF_FIRST = 2.0        # 第一次重試前等幾秒，之後每次加倍
_BACKOFF_MAX = 60.0
# 服務要求等這麼久以上（例如每日額度用完、要等到明天），就不是「等一下」能解決的。
_RETRY_AFTER_LIMIT = 600.0
# 開始前的連線測試遇到速率限制：服務要求的等待在這個秒數內就自動等完再測，最多測這麼多次；
# 要等更久就停下，講清楚要等多久——不讓使用者對著「連線中」乾等好幾分鐘。
_STARTUP_WAIT_LIMIT = 60.0
_STARTUP_ATTEMPTS = 3

_FATAL_STATUS = {
    401: "API Key 無效或已被撤銷",
    402: "帳戶餘額或額度不足",
    403: "這把 API Key 沒有使用這個模型的權限",
    404: "找不到這個 Endpoint 或模型名稱（模型可能已下架）",
}
_RETRY_STATUS = {
    408: "服務等候請求逾時",
    409: "服務暫時衝突",
}
# HTTP 429 依服務回應裡的原因代碼（error.code）說明；沒列到的一律當一般的速率限制。
_RATE_LIMIT_CODES = {
    "free_rate_limited": "免費模型目前容量不足",       # OrcaRouter 免費模型
}

# ---------------------------------------------------------------- 雲端模型的思考（reasoning）
#
# 會思考的模型先寫一段思考才寫譯文。思考的 token 也算在 max_tokens 裡、也照輸出價計費，
# 思考用完額度譯文就寫不出來。所以：
#   1. 送出時就關閉思考。各家服務的寫法不同，不認得的參數有的直接拒絕（HTTP 400）、
#      有的默默忽略，所以連線測試時依序試 _THINKING_OFF：第一組「服務接受、而且模型
#      真的沒有思考」的就用它。推薦模型不試這一串，用 orcarouter.py 裡查證過的參數。
#   2. 關不掉的模型把 max_tokens 放寬到 _THINKING_MAX_TOKENS，譯文才寫得完。只是上限，
#      實際用多少算多少；關得掉的模型維持設定檔的 max_tokens。
#   3. 回傳時去掉思考內容（_strip_thinking），不讓思考混進譯文。

_THINKING_OFF: tuple[dict[str, Any], ...] = (
    {"reasoning_effort": "none"},                           # OpenAI、OrcaRouter 統一寫法、Gemini
    {"thinking": {"type": "disabled"}},                     # DeepSeek、GLM、Kimi
    {"reasoning": {"enabled": False}},                      # OpenRouter 類的服務
    {"chat_template_kwargs": {"enable_thinking": False}},   # 自架 vLLM、SGLang、llama.cpp（Qwen3 等）
    {},                                                     # 都關不掉：照原樣送
)
_THINKING_MAX_TOKENS = 4096

# 有些服務把思考直接寫在回應文字裡：<think>…</think>譯文。開頭的 <think> 也可能在
# chat template 裡，回應只看得到結尾標籤。
_THINK_TAG = r"(?:think|thinking|thought|reasoning)"
_ANY_THINK_TAG = re.compile(rf"</?{_THINK_TAG}>", re.I)
_THOUGHT_THEN_ANSWER = re.compile(rf"^(.*?)</{_THINK_TAG}>", re.S | re.I)
_THOUGHT_UNFINISHED = re.compile(rf"^\s*<{_THINK_TAG}>", re.I)


def _strip_thinking(source: str, output: str) -> tuple[str, bool]:
    """去掉寫在譯文前面的思考內容：(譯文, 有沒有思考)。原文本身就有這種標籤時不動。"""
    if _ANY_THINK_TAG.search(source):
        return output, False
    if match := _THOUGHT_THEN_ANSWER.match(output):
        thought = _ANY_THINK_TAG.sub("", match.group(1)).strip()
        return output[match.end():].strip(), bool(thought)
    if _THOUGHT_UNFINISHED.match(output):
        return "", True     # 思考還沒寫完就停了（通常是 max_tokens 用完）
    return output, False


class CloudRequestRejected(RuntimeError):
    """雲端服務拒絕「這一條」。只有雲端模型會丟；runner 當成這條翻譯失敗。"""


class CloudFatalError(RuntimeError):
    """雲端模型整個不能用了。只有雲端模型會丟；翻譯流程停下整輪，不逐檔略過。"""


class CloudLimitReached(CloudFatalError):
    """服務的使用上限到了（例如每日請求數），要等很久才能再送：停下整輪，這不是故障。

    resume_at 是可以再送的時間（time.time() 的秒數），GUI 用它提醒使用者何時能繼續。
    """

    def __init__(self, message: str, wait: float) -> None:
        super().__init__(message)
        self.resume_at = time.time() + wait


# 服務要求等這麼久以上，多半是每日請求數上限用完、要等到隔天重置。
_DAILY_LIMIT_WAIT = 3600.0


def _limit_text(what: str, wait: float) -> str:
    """「要等多久、幾點可以再送」。超過一小時的多半是每日上限，一併說明。"""
    resume = datetime.fromtimestamp(time.time() + wait).strftime("%m/%d %H:%M")
    daily = "，看起來是每日請求數上限用完了" if wait >= _DAILY_LIMIT_WAIT else ""
    return f"{what}{daily}：服務要求等候{_wait_text(wait)}，約在 {resume} 後才能再送"


# ---------------------------------------------------------------- 雲端模型的批次翻譯
#
# 一次請求翻多條：送一個 JSON 物件 {"1": 原文, "2": 原文, …}，模型回傳 key 相同的 JSON。
# 編號一對一，不會對錯行；原文裡的 {0}、換行、引號都由 JSON 跳脫。每條回來後照樣逐條
# 驗證（見 pipeline/batch.py），沒過的不會進快取。system prompt 由整批分攤，不再每條重送。

_BATCH_RULES = (
    "\n\nBatch mode: the user message is a JSON object. Each value is a separate game text and its key is "
    "only an ID. Translate each value on its own, following every rule above. Reply with only a JSON object "
    "that has exactly the same keys, each mapped to its translation. Every key must appear exactly once. "
    "Never merge, split, reorder or skip entries, and never move text from one entry to another. "
    "Keep each value's line breaks as \\n."
)
# 用語庫：單條最多附 24 條，一批幾十條原文命中的詞多得多。
_BATCH_GLOSSARY_LIMIT = 200
# 輸出上限的估算：每條譯文的 token 數不超過原文字元數，另加 JSON 的 key、引號等。
_BATCH_TOKENS_PER_ITEM = 16
# 連線測試用的小批次：順便確認模型會照批次格式回答。
_PROBE_BATCH = ("Stone", "Iron Ingot")


def _classify_cloud_error(exc: BaseException) -> tuple[str, str] | None:
    """(處理方式, 中文說明)；不是 API 或網路錯誤回 None，照原樣往上丟。"""
    import httpx
    from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError

    if isinstance(exc, (APITimeoutError, httpx.TimeoutException)):
        return "retry", "等候回應逾時"
    if isinstance(exc, (APIConnectionError, httpx.TransportError)):
        return "retry", "網路連線中斷，或連不上 Endpoint"
    if isinstance(exc, APIStatusError):
        code = exc.status_code
        reason = _error_code(exc)
        if code == 429 and (reason == "insufficient_quota" or "insufficient_quota" in str(exc)):
            return "fatal", "帳戶額度已用完（HTTP 429 insufficient_quota）"
        if code == 429:
            what = _RATE_LIMIT_CODES.get(reason, "請求太頻繁（速率限制）")
            return "retry", f"{what}（HTTP 429{f' {reason}' if reason else ''}）"
        if code in _FATAL_STATUS:
            return "fatal", f"{_FATAL_STATUS[code]}（HTTP {code}）"
        if code in _RETRY_STATUS:
            return "retry", f"{_RETRY_STATUS[code]}（HTTP {code}）"
        if code >= 500:
            return "retry", f"服務端暫時故障（HTTP {code}）"
        return "reject", f"服務拒絕這條請求（HTTP {code}）"
    if isinstance(exc, APIError):
        return "reject", "服務在回應途中回報錯誤"
    return None


def _error_body(exc: BaseException) -> dict:
    """服務回應裡的 error 物件（OpenAI SDK 放在 exc.body）；沒有或不是 JSON 回空 dict。"""
    body = getattr(exc, "body", None)
    return body if isinstance(body, dict) else {}


def _error_code(exc: BaseException) -> str:
    code = _error_body(exc).get("code")
    return code if isinstance(code, str) else ""


def _service_hint(exc: BaseException) -> str:
    """服務在錯誤裡附的處理建議（OrcaRouter 免費模型限流時附儲值頁）。"""
    metadata = _error_body(exc).get("metadata")
    url = metadata.get("buy_credits_url") if isinstance(metadata, dict) else None
    if isinstance(url, str) and url.startswith("https://"):
        return f"服務的說明：儲值可以提高使用頻率（{url}）。"
    return ""


def _wait_text(seconds: float) -> str:
    return f"約 {seconds / 60:.0f} 分鐘（{seconds:.0f} 秒）" if seconds >= 90 else f" {seconds:.0f} 秒"


def _brief(exc: BaseException, limit: int = 300) -> str:
    """服務回應的內容，單行、截短。API Key 由 run_log 統一遮蔽。"""
    text = " ".join(str(exc).split()) or exc.__class__.__name__
    return text if len(text) <= limit else text[:limit] + "…"


def _backoff(attempt: int) -> float:
    """第 attempt 次重試（0 起算）前的等待秒數：2、4、8、16、32、60、60…"""
    return min(_BACKOFF_FIRST * 2 ** attempt, _BACKOFF_MAX)


def _retry_after(exc: BaseException) -> float | None:
    """服務指定的等待秒數；沒給回 None。

    先看標頭（retry-after-ms、Retry-After 的秒數或 HTTP 日期），再看回應內容的
    error.metadata.retry_after_seconds——OrcaRouter 免費模型限流時把它放在這裡。
    """
    headers = getattr(getattr(exc, "response", None), "headers", None)
    after = _header_retry_after(headers) if headers else None
    if after is not None:
        return after
    metadata = _error_body(exc).get("metadata")
    try:
        return max(0.0, float(metadata["retry_after_seconds"]))
    except (KeyError, TypeError, ValueError):
        return None


def _header_retry_after(headers) -> float | None:
    try:
        if headers.get("retry-after-ms"):
            return max(0.0, float(headers["retry-after-ms"]) / 1000)
    except ValueError:
        pass
    value = headers.get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def _wait(seconds: float, cancel_check: Callable[[], bool] | None) -> bool:
    """等待期間也能取消；回傳是否被取消。"""
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        if cancel_check is not None and cancel_check():
            return True
        time.sleep(min(0.5, left))
    return cancel_check is not None and cancel_check()


class _Cooldown:
    """所有並行請求共用的「暫停到某個時間點」。

    任何一條收到 HTTP 429 或 Retry-After，其他執行緒送下一個請求前也要等到那時候：
    N 條執行緒各自去撞同一道速率限制，只會讓服務限得更久。
    """

    def __init__(self) -> None:
        self._until = 0.0
        self._lock = threading.Lock()

    def extend(self, seconds: float) -> None:
        with self._lock:
            self._until = max(self._until, time.monotonic() + seconds)

    def remaining(self) -> float:
        with self._lock:
            return max(0.0, self._until - time.monotonic())


class _Pacer:
    """每分鐘最多送 rpm 個請求：所有執行緒共用，請求之間至少隔 60/rpm 秒。rpm 為 0＝不限。

    服務的速率限制（RPM）是在送出前就排隊避開，不是撞到 HTTP 429 才等——被拒的請求
    有的服務也算進每日額度。
    """

    def __init__(self, rpm: int) -> None:
        self._gap = 60.0 / rpm if rpm > 0 else 0.0
        self._next = 0.0
        self._lock = threading.Lock()

    def reserve(self) -> float:
        """預約下一個送出時間，回傳還要等幾秒。"""
        if not self._gap:
            return 0.0
        with self._lock:
            now = time.monotonic()
            at = max(now, self._next)
            self._next = at + self._gap
            return at - now


class OpenAICompatibleTranslator(ChatTranslator):
    """雲端模型：任何 OpenAI 相容的服務（OpenAI、OpenRouter、自架 vLLM…），費用自付。

    Endpoint、模型名稱、最大並行數與最大重試次數來自 GUI 存的 .env（或 configs/model.yaml
    的 remote），API Key 只從 .env 或環境變數讀（見 modpack_translator.model.cloud）。
    翻譯流程（快取、用語庫、佔位符驗證、重試、失敗項目）與本機模型相同；
    API 錯誤另有雲端專用的處理（見上方說明與 translate()）。
    """

    def __init__(self, cfg: ModelConfig, system_prompt: str) -> None:
        from modpack_translator.model import cloud, orcarouter

        remote = cfg.remote
        if not remote.base_url or not remote.model:
            raise RuntimeError(f"雲端模型的 Endpoint 或模型名稱還沒設定。{_CLOUD_SETUP_HINT}")
        api_key = cloud.api_key(cloud.key_env(remote.base_url, remote.api_key_env))
        if not api_key:
            raise RuntimeError(f"找不到雲端模型的 API Key。{_CLOUD_SETUP_HINT}")
        # 推薦模型各有查證過的請求參數（思考能關就關、關不掉設最低、不接受 temperature
        # 就不送）；其他模型在連線測試時自動找出關閉思考的寫法（見 _THINKING_OFF）。
        preset = orcarouter.recommended(remote.model)
        max_tokens, temperature = cfg.max_tokens, cfg.temperature
        if preset is not None:
            max_tokens = max(max_tokens, preset.min_max_tokens)
            temperature = temperature if preset.send_temperature else None
        super().__init__(
            base_url=cloud.normalize_base_url(remote.base_url),
            api_key=api_key,
            model=remote.model,
            system_prompt=system_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            extra_body=remote.extra_body,
            timeout=remote.timeout,
            max_retries=0,      # 重試由 translate() 自己做，每一次才記得進執行紀錄
        )
        self.concurrency = max(1, remote.max_concurrency)
        self.batch_size = max(1, remote.batch_size)
        self._max_retries = max(0, remote.max_retries)
        self._cooldown = _Cooldown()
        self._pacer = _Pacer(remote.rpm)
        self._rpm = remote.rpm
        self._lock = threading.Lock()
        self._check_connection(remote.base_url, (preset.extra_body,) if preset else _THINKING_OFF)

    def _complete(
        self,
        text: str,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Reply:
        return self._ask(text, self.messages(text), cancel_check, temperature, max_tokens)

    def _complete_batch(
        self,
        texts: list[str] | tuple[str, ...],
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Reply:
        joined = "\n".join(texts)
        return self._ask(joined, self._batch_messages(texts, joined), cancel_check, temperature, max_tokens)

    def _ask(self, source: str, messages, cancel_check, temperature, max_tokens) -> Reply:
        """送出並去掉回傳文字裡的思考內容（見 _strip_thinking）。"""
        reply = self._stream(messages, cancel_check, temperature, max_tokens)
        answer, thought = _strip_thinking(source, reply.text)
        return reply._replace(text=answer, reasoning=reply.reasoning or thought)

    def _batch_messages(self, texts, joined: str) -> list[dict[str, str]]:
        """批次請求：system prompt＋批次規則＋整批命中的用語；原文放成 JSON 物件。"""
        glossary = (self.glossary.prompt_block(joined, _BATCH_GLOSSARY_LIMIT)
                    if self.glossary is not None else "")
        payload = json.dumps({str(i): text for i, text in enumerate(texts, 1)}, ensure_ascii=False, indent=0)
        return [
            {"role": "system", "content": self._system_prompt + _BATCH_RULES + glossary},
            {"role": "user",   "content": payload},
        ]

    def _check_connection(self, base_url: str, candidates: tuple[dict[str, Any], ...]) -> None:
        """開始翻譯前先送一條極短的翻譯，順便找出關閉思考的參數。

        Endpoint、API Key、模型名稱或參數有錯時，每一條請求都會因同一個原因失敗，
        在這裡就停下，使用者馬上知道要改哪裡。
        candidates 依序試：服務不接受這組參數、或模型還在思考，就換下一組；都關不掉
        就用第一組服務接受的，並放寬 max_tokens。每輪開始前共送 1～5 次極短的請求
        （推薦模型固定 1 次）。
        """
        where = f"（Endpoint：{base_url}，模型：{self._model}）"
        own = self._extra_body          # configs/model.yaml 的 remote.extra_body 永遠優先
        chosen: tuple[dict[str, Any], Reply] | None = None
        for index, params in enumerate(candidates):
            self._extra_body = {**params, **own}
            reply = self._probe(where, may_reject=index + 1 < len(candidates))
            if reply is None:
                continue
            if chosen is None or not reply.reasoning:
                chosen = (params, reply)
            if not reply.reasoning:
                break
            if index + 1 < len(candidates):
                run_log.write(f"雲端模型連線測試：送 {_params_text(self._extra_body)} 後模型仍在思考，"
                              "改試下一種關閉思考的寫法")
        params, reply = chosen
        self._extra_body = {**params, **own}
        if reply.reasoning:
            self._max_tokens = max(self._max_tokens, _THINKING_MAX_TOKENS)
        if not reply.text:
            self.close()
            raise RuntimeError(
                f"雲端模型沒有回傳任何文字{where}（finish_reason={reply.finish_reason}）。"
                + ("這個模型的思考關不掉，而且光思考就用完了輸出額度，請改用其他模型。"
                   if reply.reasoning else "請確認這是對話（chat）模型。"))
        if self.batch_size > 1 and None in _parse_batch_or_none(reply.text, len(_PROBE_BATCH)):
            run_log.write(f"雲端模型連線測試：模型沒有照批次格式（JSON）回答，改回逐條翻譯（每條一次請求）\n"
                          f"模型回應：{_clip(reply.text)}")
            self.batch_size = 1
        run_log.write(
            f"雲端模型連線測試通過{where}\n"
            f"　最大並行數 {self.concurrency}、最大重試次數 {self._max_retries}、"
            f"每分鐘最多請求數 {self._rpm or '不限'}\n"
            f"　{f'批次翻譯：每次請求最多 {self.batch_size} 條' if self.batch_size > 1 else '逐條翻譯'}\n"
            f"　請求參數：{_params_text(self._extra_body)}、max_tokens {self._max_tokens}"
            f"{'' if self._temperature is not None else '、不送 temperature'}\n"
            + (f"　思考：這個模型關不掉思考，max_tokens 已放寬到 {self._max_tokens}，"
               "思考內容不會寫進譯文" if reply.reasoning else "　思考：沒有偵測到思考"))

    def _probe(self, where: str, may_reject: bool) -> Reply | None:
        """送一次連線測試。速率限制依服務要求自動等候再測（見 _startup_wait）。
        may_reject 時，服務不接受這組參數（HTTP 400 等）回 None，讓呼叫端換下一組。

        上限先放寬到 _THINKING_MAX_TOKENS：會思考的模型才寫得出譯文、才看得出它在思考。
        """
        attempt = 0
        cap = max(self._max_tokens, _THINKING_MAX_TOKENS)
        while True:
            self._hold(None)
            try:
                if self.batch_size > 1:
                    return self._complete_batch(_PROBE_BATCH, max_tokens=cap)
                return self._complete("Stone", max_tokens=cap)
            except Exception as exc:
                verdict = _classify_cloud_error(exc)
                if may_reject and verdict is not None and verdict[0] == "reject":
                    run_log.write(f"雲端模型連線測試：服務不接受 {_params_text(self._extra_body)}"
                                  f"（{verdict[1]}），改試下一種關閉思考的寫法\n"
                                  f"服務回應：{_brief(exc, 200)}")
                    return None
                time.sleep(self._startup_wait(exc, attempt, where))     # 等不了就丟出錯誤
                attempt += 1

    def _make_room_for_thinking(self) -> None:
        """翻譯途中才發現模型會思考（連線測試那條太短，模型沒想就答了）：放寬 max_tokens。"""
        with self._lock:
            if self._max_tokens >= _THINKING_MAX_TOKENS:
                return          # 別條執行緒已經放寬了
            old, self._max_tokens = self._max_tokens, _THINKING_MAX_TOKENS
        run_log.write(f"雲端模型：思考用完了輸出額度（max_tokens {old}），"
                      f"之後每條的上限放寬到 {_THINKING_MAX_TOKENS}，被截斷的那條重送")

    def _startup_wait(self, exc: BaseException, attempt: int, where: str) -> float:
        """連線測試失敗時：速率限制、且服務要求的等待夠短，回傳要等的秒數；其餘一律丟出
        把原因講清楚的錯誤（要等多久、服務的原因代碼與建議）。"""
        verdict = _classify_cloud_error(exc)
        if verdict is None:
            self.close()
            raise exc
        action, what = verdict
        after = _retry_after(exc)
        if action == "retry" and (after is not None or getattr(exc, "status_code", None) == 429):
            wait = max(after or 0.0, _backoff(attempt))
            if wait <= _STARTUP_WAIT_LIMIT and attempt + 1 < _STARTUP_ATTEMPTS:
                run_log.write(
                    f"雲端模型連線測試：{what}，依服務要求等{_wait_text(wait)}後再測一次"
                    f"（第 {attempt + 1}/{_STARTUP_ATTEMPTS - 1} 次）")
                return wait
            if wait > _STARTUP_WAIT_LIMIT:
                self.close()
                hint = _service_hint(exc)
                raise CloudLimitReached(
                    f"雲端模型連線測試：{_limit_text(what, wait)}。{where}"
                    + (f"\n{hint}" if hint else "")
                    + f"\n服務回應：{_brief(exc, 600)}", wait) from None
            what += f"，自動等候並重測 {attempt} 次後仍被限流，請稍後再試"
        elif action == "retry":
            what += "，可能是暫時性問題，請稍後再試"
        elif action == "reject":
            what += "：模型名稱可能打錯，或這個模型不接受 max_tokens、temperature 等參數"
        self.close()
        hint = _service_hint(exc)
        raise RuntimeError(
            f"雲端模型連線測試失敗：{what}。{where}"
            + (f"\n{hint}" if hint else "")
            + f"\n服務回應：{_brief(exc, 600)}"
        ) from None

    def translate(
        self,
        text: str,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
    ) -> str:
        """翻譯單條（雲端專用的錯誤處理見 _send）。被取消回空字串。"""
        reply = self._send(lambda cap: self._complete(text, cancel_check, temperature, cap), 0, cancel_check)
        return "" if reply is None else _checked_output(reply)

    def translate_batch(
        self,
        texts: list[str],
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
    ) -> list[str | None] | None:
        """一次請求翻譯多條。回傳與 texts 等長的模型輸出（模型漏掉的那條是 None）；
        被取消回 None。整批不能用（服務拒收、被截斷、回的不是 JSON）丟 CloudRequestRejected，
        由呼叫端把這批切小再送。輸出還沒驗證，逐條驗證是呼叫端的事。
        """
        budget = sum(len(text) + _BATCH_TOKENS_PER_ITEM for text in texts)
        reply = self._send(lambda cap: self._complete_batch(texts, cancel_check, temperature, cap),
                           budget, cancel_check)
        return None if reply is None else _parse_batch(_checked_output(reply), len(texts))

    def _hold(self, cancel_check: Callable[[], bool] | None) -> bool:
        """送出前先等：別條請求撞到速率限制時大家一起等，再照每分鐘上限排隊。回傳是否被取消。"""
        while (pause := self._cooldown.remaining()) > 0:
            if _wait(pause, cancel_check):
                return True
        return _wait(self._pacer.reserve(), cancel_check)

    def _send(self, request: Callable[[int], Reply], extra_tokens: int,
              cancel_check: Callable[[], bool] | None) -> Reply | None:
        """雲端專用：送出一次請求，依錯誤種類重試、讓這次失敗或停下整輪，每次錯誤都寫進
        執行紀錄。request 收到這次的 max_tokens（設定值＋extra_tokens）。回傳 None＝被取消。

        可能同時有 concurrency 條執行緒在呼叫：共用的狀態只有 _Cooldown、_Pacer（自帶鎖）。
        """
        attempt = 0
        while True:
            if self._hold(cancel_check):
                return None
            base = self._max_tokens
            try:
                reply = request(base + extra_tokens)
            except Exception as exc:
                if cancel_check is not None and cancel_check():
                    return None     # 取消時 close() 切斷連線造成的錯誤，不是故障
                verdict = _classify_cloud_error(exc)
                if verdict is None:
                    raise           # 例如 ContextOverflowError：交給 runner 切段
                action, what = verdict
                detail = _brief(exc)
                if action == "reject":
                    raise CloudRequestRejected(f"雲端 API：{what}；服務回應：{detail}") from exc
                if action == "fatal":
                    raise CloudFatalError(f"{what}。服務回應：{detail}") from exc
                if _wait(self._retry_delay(exc, what, detail, attempt), cancel_check):
                    return None
                attempt += 1
                continue
            if cancel_check is not None and cancel_check():
                return None         # 串流途中被取消，拿到的是半截
            if reply.finish_reason == "length" and reply.reasoning and base < _THINKING_MAX_TOKENS:
                self._make_room_for_thinking()
                continue        # 思考用完了額度：上限放寬後同一批再送，不算重試次數
            if attempt:
                run_log.detail(f"  ↳ 雲端 API 重試第 {attempt} 次後恢復正常")
            return reply

    def _retry_delay(self, exc: BaseException, what: str, detail: str, attempt: int) -> float:
        """暫時性錯誤：算出要等幾秒並寫進紀錄；重試次數用完或要等太久就停下整輪。"""
        if attempt >= self._max_retries:
            raise CloudFatalError(
                f"{what}，已重試 {self._max_retries} 次仍失敗。服務回應：{detail}") from exc
        after = _retry_after(exc)
        if after is not None and after > _RETRY_AFTER_LIMIT:
            raise CloudLimitReached(
                f"{_limit_text(what, after)}。{_service_hint(exc)}服務回應：{detail}", after) from exc
        delay = max(_backoff(attempt), after or 0.0)
        notes = [f"第 {attempt + 1}/{self._max_retries} 次重試"]
        if after is not None:
            notes.append(f"服務的 Retry-After：{after:g} 秒")
        if after is not None or getattr(exc, "status_code", None) == 429:
            self._cooldown.extend(delay)
            if self.concurrency > 1:
                notes.append("所有並行請求一起暫停")
        run_log.detail(
            f"  ↳ 雲端 API 錯誤：{what}，{delay:g} 秒後重試（{'；'.join(notes)}）\n"
            f"      服務回應：{detail}"
        )
        return delay


def _params_text(params: dict[str, Any]) -> str:
    return json.dumps(params, ensure_ascii=False) if params else "無額外參數"


def _clip(text: str, limit: int = 200) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def _parse_batch_or_none(text: str, count: int) -> list[str | None]:
    """批次回應 → 依編號排好的 count 條輸出；某條漏了或不是字串就是 None。看不懂整個回 [None]*count。

    模型偶爾把 JSON 包在 ```json 區塊裡、或前後多一句話：取第一個 { 到最後一個 } 再解析。
    """
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if 0 <= start < end else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return [None] * count
    values = (data.get(str(index)) for index in range(1, count + 1))
    return [value if isinstance(value, str) else None for value in values]


def _parse_batch(text: str, count: int) -> list[str | None]:
    values = _parse_batch_or_none(text, count)
    if all(value is None for value in values):
        raise CloudRequestRejected(f"雲端 API：批次回應不是預期的 JSON 物件；模型回應：{_clip(text)}")
    return values


def _checked_output(reply: Reply) -> str:
    """雲端服務正常回應、但內容不能用的情形：被內容審查擋下、被 max_tokens 截斷。"""
    if reply.finish_reason == "content_filter":
        raise CloudRequestRejected(
            "雲端 API：服務的內容審查擋下了這條（finish_reason=content_filter）")
    if reply.finish_reason == "length":
        # 截斷的譯文可能剛好通過驗證，變成「只翻一半」的中文被永久快取；
        # 當成失敗，runner 會切成較短的段落重送。
        raise CloudRequestRejected(
            "雲端 API：輸出達到 max_tokens 上限被截斷（finish_reason=length）"
            + ("，模型的思考用掉了大部分額度" if reply.reasoning
               else "，而且沒有任何文字" if not reply.text else ""))
    return reply.text


_PROVIDERS: dict[str, Callable[[ModelConfig, str], ChatTranslator]] = {
    "local": GGUFTranslator,
    "openai_compatible": OpenAICompatibleTranslator,
}


def create_translator(cfg: ModelConfig, system_prompt: str) -> ChatTranslator:
    """依 provider 建立翻譯器。新增服務商＝在 _PROVIDERS 加一筆。"""
    return _PROVIDERS[cfg.provider](cfg, system_prompt)
