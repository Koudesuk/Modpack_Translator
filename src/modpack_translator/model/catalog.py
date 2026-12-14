"""可選用的翻譯模型清單，以及「這台電腦用哪一個、檔案在哪」。

只用標準函式庫：scripts/setup_backend.py 在套件可能壞掉的狀態下也要能 import。
huggingface_hub 只在查快取時延遲匯入，匯入失敗就當作沒下載。

新增模型＝在 MODEL_PROFILES 加一筆。初始化腳本、GUI 的「選擇模型…」與
tools/ 的效能測試都直接讀這份清單，不需要改別的地方。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

# src/modpack_translator/model/catalog.py → 上 3 層是專案根目錄
PROJECT_ROOT = Path(__file__).resolve().parents[3]
RUNTIME_DIR = PROJECT_ROOT / ".runtime"
# 自動更新會刪掉 backend.json 再重跑 setup，所以「選了哪個模型」必須另存一個檔，
# 否則選了 12B 的人一更新就被默默換回預設模型。
SELECTION_FILE = RUNTIME_DIR / "selected_model.json"

# LoRA 適配器不打包進 release zip，而是各自上傳成同一個 release 的附件，用到才下載：
# 模型越多，zip 也不會跟著變胖。先找與程式版本相同的 release，找不到（開發中、
# 尚未發布的版本）再退回最新版。
RELEASES_URL = "https://github.com/Koudesuk/Modpack_Translator/releases"
# Git LFS 指標檔只有一百多 bytes；沒裝 LFS 就 clone 的人拿到的就是它。
_MIN_LORA_BYTES = 1_000_000


@dataclass(frozen=True)
class ModelProfile:
    id: str                     # 存進 .runtime 的穩定代號；改名等於使用者的選擇失效
    name: str                   # 給人看的名稱
    hf_repo: str
    hf_filename: str
    # LoRA 檔名就是它的版本：重新訓練的適配器一定要換新檔名，否則已下載舊檔的
    # 使用者不會重新下載。sha256 用來驗證下載內容。
    lora_file: str              # 專案根目錄相對路徑
    lora_sha256: str
    download_gb: float          # 基礎模型＋LoRA
    vram_gb: int                # 建議的顯示卡記憶體（含 context 與餘裕）
    quality: str
    speed: str
    pros: tuple[str, ...]
    cons: tuple[str, ...]

    @property
    def lora_path(self) -> Path:
        return PROJECT_ROOT / self.lora_file


MODEL_PROFILES: tuple[ModelProfile, ...] = (
    ModelProfile(
        id="gemma4-e4b",
        name="Gemma 4 E4B-it（Q4_K_M）",
        hf_repo="unsloth/gemma-4-E4B-it-GGUF",
        hf_filename="gemma-4-E4B-it-Q4_K_M.gguf",
        lora_file="adapter/minecraft_translator_gemma4_e4b_lora.gguf",
        lora_sha256="39b2210bab8efb6b15516710185967fb166fc34a36a9aa32925e37595ea2f13c",
        download_gb=5.0,
        vram_gb=6,
        # 優缺點數字來自 tools/benchmark_models.py（RTX 4070 SUPER，n_ctx 2048）。
        quality="良好",
        speed="快",
        pros=(
            "速度快：實測每條約 0.7–0.9 秒，是 12B 的 1.5–1.8 倍",
            "顯示卡記憶體用量小（實測約 3.5 GB），6 GB 顯示卡就夠",
            "格式標記多的字串（<item>、$(…)、§ 格式碼）最穩定",
            "沒有獨立顯示卡時，CPU 模式也還能用",
        ),
        cons=(
            "沒看過的句子譯得較生硬：官方字串實測品質分數（chrF）比 12B 低約 8 分",
            "偶爾把少見的專有名詞留成英文",
        ),
    ),
    ModelProfile(
        id="gemma4-12b-qat",
        name="Gemma 4 12B QAT-it（Q4_0）",
        hf_repo="google/gemma-4-12B-it-qat-q4_0-gguf",
        hf_filename="gemma-4-12b-it-qat-q4_0.gguf",
        lora_file="adapter/minecraft_translator_gemma4_12b_qat_lora.gguf",
        lora_sha256="62040a33b4e4980e5b469e6c1effe962cd112e757e0f1d00eb4cc3121e35c1ab",
        download_gb=7.1,
        vram_gb=12,     # 實測佔 8–9.7 GB，再加上桌面與其他程式的佔用
        quality="較佳",
        speed="較慢",
        pros=(
            "沒看過的句子翻得更自然：官方字串實測品質分數（chrF）比 E4B 高約 8 分",
            "Google 官方量化感知訓練（QAT）版本，4-bit 量化的品質損失小",
        ),
        cons=(
            "每條翻譯時間是 E4B 的 1.5–1.8 倍，整包翻譯明顯變久",
            "顯示卡記憶體用量約 8 GB（實測），加上桌面與其他程式的佔用，建議 12 GB 以上顯示卡；不足時會非常慢",
            "格式標記多的字串約 5% 整句沒翻（列入失敗項目，可手動補譯）",
            "偶爾會補上原文沒有的內容",
            "CPU 模式幾乎不實用",
        ),
    ),
)

DEFAULT_MODEL_ID = MODEL_PROFILES[0].id


def get_profile(model_id: str | None) -> ModelProfile:
    """依代號取模型；不認得的代號（例如移除舊模型後殘留的選擇）一律回預設模型。"""
    for profile in MODEL_PROFILES:
        if profile.id == model_id:
            return profile
    return MODEL_PROFILES[0]


def describe(profile: ModelProfile) -> str:
    """多行繁中說明，給 GUI 的提示框與初始化腳本的選單共用。"""
    lines = [
        profile.name,
        f"翻譯品質：{profile.quality}　速度：{profile.speed}",
        f"建議顯示卡記憶體：{profile.vram_gb} GB 以上　下載大小：約 {profile.download_gb:g} GB",
        "優點：",
        *(f"  ＋ {item}" for item in profile.pros),
        "缺點：",
        *(f"  － {item}" for item in profile.cons),
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- 使用中的模型

# 翻譯引擎，值與 configs/model.yaml 的 provider 相同。
LOCAL_PROVIDER = "local"
CLOUD_PROVIDER = "openai_compatible"
PROVIDERS = (LOCAL_PROVIDER, CLOUD_PROVIDER)


def _read_selection() -> dict:
    try:
        data = json.loads(SELECTION_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _update_selection(**changes: object) -> None:
    """只改指定的欄位：初始化腳本存本機模型時，不能順手把「用雲端模型」的選擇洗掉。"""
    data = {**_read_selection(), **changes}
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    SELECTION_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def selected_model_id() -> str:
    """這台電腦目前選用的本機模型代號；沒有紀錄或紀錄壞掉都回預設模型。"""
    return get_profile(_read_selection().get("model_id")).id


def has_saved_selection() -> bool:
    """這台電腦選過本機模型了嗎（只選過雲端模型不算）。"""
    return "model_id" in _read_selection()


def save_selected_model(model_id: str) -> None:
    _update_selection(model_id=get_profile(model_id).id)


def selected_provider() -> str | None:
    """GUI 選的翻譯引擎；沒選過回 None＝沿用 configs/model.yaml 的 provider。"""
    provider = _read_selection().get("provider")
    return provider if provider in PROVIDERS else None


def save_selected_provider(provider: str) -> None:
    if provider not in PROVIDERS:
        raise ValueError(f"不認得的翻譯引擎：{provider}")
    _update_selection(provider=provider)


def selected_profile() -> ModelProfile:
    return get_profile(selected_model_id())


def selected_gpu_layers(default: int) -> int:
    """GUI「GPU 層數」的設定；沒設定過（或紀錄壞掉）回 default。

    跟模型的選擇存在同一個檔、不存 backend.json：自動更新會刪掉 backend.json 再重跑
    初始化，存在那裡一更新就被洗回預設。
    """
    value = _read_selection().get("gpu_layers")
    return value if type(value) is int else default


def save_gpu_layers(layers: int) -> None:
    _update_selection(gpu_layers=int(layers))


# ---------------------------------------------------------------- 翻譯快取歸屬

# v1.5.x 以前只有 E4B，outputs/translation_cache.json 裡的譯文全是它翻的，所以 E4B
# 沿用原檔名、不必搬移。綁的是模型代號而不是「預設模型」：日後預設換人，舊快取的
# 歸屬也不會跟著錯。
LEGACY_CACHE_MODEL_ID = "gemma4-e4b"


def cache_tag(provider: str = "local", remote_model: str = "", model_id: str | None = None) -> str | None:
    """翻譯快取檔名後綴；None＝沿用原本的 translation_cache.json。

    快取依模型分開：換成另一個模型後，它只會沿用自己翻過的譯文，不會撿別的模型的。
    `model_id` 留空＝目前選用的模型。
    """
    if provider != "local":
        return "api-" + re.sub(r"[^A-Za-z0-9._-]+", "_", remote_model or "unknown")
    model_id = get_profile(model_id).id if model_id else selected_model_id()
    return None if model_id == LEGACY_CACHE_MODEL_ID else model_id


# ---------------------------------------------------------------- 模型檔位置

def _resolve(path: str) -> Path:
    p = Path(path).expanduser()
    return p if p.is_absolute() else PROJECT_ROOT / p


def _hf_cached_file(repo: str, filename: str) -> Path | None:
    """在 HuggingFace 快取裡找檔案，不連網。

    不能只看 refs/main：同一個 repo 只要下載過任何新檔，refs/main 就會跳到最新
    commit，而那個 snapshot 資料夾裡不一定有我們的檔案。所以先照 refs/main 找，
    找不到再掃所有 snapshot，取最新的一份。
    """
    try:
        from huggingface_hub import constants, try_to_load_from_cache
    except Exception:
        return None
    try:
        hit = try_to_load_from_cache(repo, filename)
    except Exception:
        hit = None
    if isinstance(hit, str) and Path(hit).is_file():
        return Path(hit)
    snapshots = Path(constants.HF_HUB_CACHE) / f"models--{repo.replace('/', '--')}" / "snapshots"
    candidates = [p for p in snapshots.glob(f"*/{filename}") if p.is_file()]
    return max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None


def base_model_file(profile: ModelProfile, local_override: str = "") -> Path | None:
    """基礎模型 GGUF 的本機路徑；還沒下載回 None。

    `local_override` 是 configs/model.yaml 的 base_gguf_path（下載失敗時手動下載的
    備案）。只有檔名和這個模型的檔名相同才採用：否則選了 12B 卻套上 E4B 的基礎檔，
    LoRA 一載入就崩潰。
    """
    if local_override:
        path = _resolve(local_override)
        if path.is_file() and path.name.lower() == profile.hf_filename.lower():
            return path
    return _hf_cached_file(profile.hf_repo, profile.hf_filename)


def lora_ready(profile: ModelProfile) -> bool:
    path = profile.lora_path
    return path.is_file() and path.stat().st_size >= _MIN_LORA_BYTES


def lora_urls(profile: ModelProfile) -> list[str]:
    from modpack_translator.version import __version__

    name = Path(profile.lora_file).name
    return [
        f"{RELEASES_URL}/download/v{__version__}/{name}",
        f"{RELEASES_URL}/latest/download/{name}",
    ]


def is_downloaded(profile: ModelProfile, local_override: str = "") -> bool:
    return lora_ready(profile) and base_model_file(profile, local_override) is not None
