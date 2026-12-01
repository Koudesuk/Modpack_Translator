from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator

from modpack_translator.model import orcarouter

MC_PACK_FORMAT: dict[str, int] = {
    "1.16.2": 6,  "1.16.5": 6,
    "1.17":   7,  "1.17.1": 7,
    "1.18":   8,  "1.18.2": 8,
    "1.19":   9,  "1.19.2": 12, "1.19.4": 13,
    "1.20":  15,  "1.20.1": 15, "1.20.2": 18,
    "1.20.4": 22, "1.20.6": 32,
    "1.21":  34,  "1.21.1": 34,
    "1.21.3": 42, "1.21.4": 46, "1.21.5": 55,
}


def mc_version_to_pack_format(version: str) -> int:
    if version in MC_PACK_FORMAT:
        return MC_PACK_FORMAT[version]
    known = ", ".join(sorted(MC_PACK_FORMAT))
    raise ValueError(f"Unknown Minecraft version '{version}'. Known versions: {known}")


class RemoteAPIConfig(BaseModel):
    """OpenAI 相容的雲端 API（provider 為 openai_compatible 時才會用到）。

    GUI 設定的 base_url、model 存在 .env，會蓋過這裡的值（見 apply_machine_settings）。
    API key 只從 .env 或環境變數讀，不寫進設定檔：configs/ 會隨程式碼分享、也會被自動更新覆蓋。
    Endpoint 預設是優先推薦的 OrcaRouter，使用者可以改成任何 OpenAI 相容的服務。
    """
    base_url: str = orcarouter.BASE_URL
    model: str = ""             # 不預設：在 GUI 從推薦清單挑，或自行輸入
    # 自訂 Endpoint 的 API Key 變數名稱；OrcaRouter 固定用 ORCA_KEY（見 cloud.key_env）。
    api_key_env: str = "MODPACK_TRANSLATOR_API_KEY"
    timeout: float = 120.0
    max_concurrency: int = 4    # 同時送出的請求數（Max Concurrency）
    max_retries: int = 8        # 網路中斷、HTTP 429、5xx 時同一條最多重試幾次（Max Retries）
    batch_size: int = 100       # 每次請求最多翻幾條（批次翻譯）；1＝逐條翻譯
    rpm: int = 0                # 每分鐘最多送幾個請求（服務商的 RPM 上限）；0＝不限
    # 服務商特有的參數原樣送出。本機 llama.cpp 的 repeat_penalty 不能送給雲端服務，
    # 多數服務遇到不認得的參數會整個請求回 400。
    extra_body: dict[str, Any] = Field(default_factory=dict)


class ModelConfig(BaseModel):
    # local = 本機 llama.cpp（預設）；openai_compatible = 雲端模型（OpenAI 相容 API）
    # GUI「選擇模型…」的選擇存在 .runtime/selected_model.json，會蓋過這裡的值。
    provider: Literal["local", "openai_compatible"] = "local"

    # 要用哪個基礎模型＋LoRA 由 modpack_translator.model.catalog 的選擇決定。
    # base_gguf_path 只是下載失敗時的備案：手動下載的 GGUF，檔名須與所選模型相同。
    base_gguf_path: str = ""
    lora_scale: float = 1.0

    n_gpu_layers: int = -1
    n_ctx: int = 2048
    max_tokens: int = 512
    temperature: float = 0.05
    repeat_penalty: float = 1.1
    verbose: bool = False
    server_url: str = "http://127.0.0.1:8080/v1"
    server_api_key: str = "llama.cpp"
    server_model: str = "local-model"
    auto_start_server: bool = True
    server_ready_timeout: int = 600
    server_start_command: str | list[str] | None = None

    remote: RemoteAPIConfig = Field(default_factory=RemoteAPIConfig)


class PathsConfig(BaseModel):
    output_root: Path
    resource_pack_dir: Path
    translation_cache: Path                     # 目前所選模型的快取檔（load_config 換好）
    translation_cache_base: Path | None = None  # paths.yaml 寫的原始路徑，其他模型的快取由它推得

    @field_validator("*", mode="before")
    @classmethod
    def expand_path(cls, v):
        if isinstance(v, str):
            return Path(v).expanduser()
        return v

    def create_output_dirs(self) -> None:
        self.output_root.mkdir(parents=True, exist_ok=True)
        self.resource_pack_dir.mkdir(parents=True, exist_ok=True)
        self.translation_cache.parent.mkdir(parents=True, exist_ok=True)


class LanguageConfig(BaseModel):
    code: str
    display_name: str
    system_prompt: str


class AppConfig(BaseModel):
    model: ModelConfig
    paths: PathsConfig
    language: LanguageConfig


def _load_yaml(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_config(
    model_yaml: str | Path,
    paths_yaml: str | Path,
    language_yaml: str | Path,
) -> AppConfig:
    model_raw    = _load_yaml(model_yaml)
    paths_raw    = _load_yaml(paths_yaml)
    language_raw = _load_yaml(language_yaml)

    model = ModelConfig(**model_raw["model"])
    apply_machine_settings(model)
    paths = PathsConfig(**paths_raw["paths"])
    paths.translation_cache_base = paths.translation_cache
    paths.translation_cache = model_cache_path(
        paths.translation_cache, model.provider, model.remote.model)
    return AppConfig(
        model=model,
        paths=paths,
        language=LanguageConfig(**language_raw["language"]),
    )


def apply_machine_settings(model: ModelConfig) -> None:
    """套用這台電腦在 GUI 做的選擇，configs/model.yaml 只當預設值。

    * 本機或雲端模型：.runtime/selected_model.json（「選擇模型…」寫入）。
    * 雲端模型的 Endpoint、模型名稱、最大並行數、最大重試次數、每次請求條數、每分鐘請求數：
      .env（右鍵「雲端模型」寫入）。
      API Key 不進設定物件，由翻譯器建立連線時才讀。
    """
    from modpack_translator.model import catalog, cloud

    remote = model.remote
    model.provider = catalog.selected_provider() or model.provider
    remote.base_url = cloud.get(cloud.BASE_URL_ENV) or remote.base_url
    remote.model = cloud.get(cloud.MODEL_ENV) or remote.model
    remote.max_concurrency = cloud.get_int(cloud.CONCURRENCY_ENV, remote.max_concurrency, cloud.CONCURRENCY_RANGE)
    remote.max_retries = cloud.get_int(cloud.RETRIES_ENV, remote.max_retries, cloud.RETRIES_RANGE)
    remote.batch_size = cloud.get_int(cloud.BATCH_SIZE_ENV, remote.batch_size, cloud.BATCH_SIZE_RANGE)
    remote.rpm = cloud.get_int(cloud.RPM_ENV, remote.rpm, cloud.RPM_RANGE)


def model_cache_path(
    base: Path,
    provider: str = "local",
    remote_model: str = "",
    model_id: str | None = None,
) -> Path:
    """翻譯模型的快取檔。本機模型看 `model_id`（留空＝目前所選），雲端模型看模型名稱。

    在載入設定時就換好，GUI、CLI、翻譯包匯出／匯入讀到的 `paths.translation_cache`
    自然一致。手動補譯（manual_translations.json）不分模型——人工修正對每個模型都適用。
    """
    from modpack_translator.model.catalog import cache_tag

    tag = cache_tag(provider, remote_model, model_id)
    return base if tag is None else base.with_name(f"{base.stem}.{tag}{base.suffix}")
