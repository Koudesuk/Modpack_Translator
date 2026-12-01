"""雲端模型（OpenAI 相容 API）的連線設定：Endpoint、模型名稱、API Key、最大並行數、最大重試次數。

Endpoint 預設是優先推薦的 OrcaRouter（見 orcarouter.py），使用者可以改成任何服務。
全部存在專案根目錄的 `.env`：
* `.env` 列在 .gitignore、release 打包時排除，自動更新也會保留它
  （scripts/updater.py 的 PRESERVE_FILES）。
* configs/ 會被自動更新覆蓋、也可能隨程式碼分享出去，所以不放那裡。

API Key 只在這個模組和翻譯器之間傳遞，不進 AppConfig。每次讀出或存入都向
run_log 登記，之後寫進執行紀錄的內容一律把它遮蔽——即使服務商在錯誤訊息裡
原樣回傳金鑰也一樣。Endpoint 與模型名稱可以記進紀錄，方便查問題。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from modpack_translator import run_log
from modpack_translator.model import orcarouter
from modpack_translator.model.catalog import PROJECT_ROOT

ENV_FILE = PROJECT_ROOT / ".env"
BASE_URL_ENV = "MODPACK_TRANSLATOR_API_BASE_URL"
MODEL_ENV = "MODPACK_TRANSLATOR_API_MODEL"
CONCURRENCY_ENV = "MODPACK_TRANSLATOR_API_MAX_CONCURRENCY"
RETRIES_ENV = "MODPACK_TRANSLATOR_API_MAX_RETRIES"
BATCH_SIZE_ENV = "MODPACK_TRANSLATOR_API_BATCH_SIZE"
RPM_ENV = "MODPACK_TRANSLATOR_API_RPM"
DEFAULT_KEY_ENV = "MODPACK_TRANSLATOR_API_KEY"

# GUI 可選的範圍；手改 .env 超出範圍時夾回範圍內。
CONCURRENCY_RANGE = (1, 32)
RETRIES_RANGE = (0, 20)
BATCH_SIZE_RANGE = (1, 500)     # 每次請求最多幾條；1＝逐條翻譯
RPM_RANGE = (0, 10000)          # 每分鐘最多請求數；0＝不限

_ENV_HEADER = (
    "# 模組包翻譯器的雲端模型設定（GUI「選擇模型…」→ 右鍵「雲端模型」寫入）。\n"
    "# 這個檔案含 API Key：不要分享、不要上傳。\n"
)
_NEEDS_QUOTES = re.compile(r"[\s#\"'\\]")


@dataclass(frozen=True)
class CloudSettings:
    base_url: str
    model: str
    api_key: str

    @property
    def complete(self) -> bool:
        return bool(self.base_url and self.model and self.api_key)


def read_env() -> dict[str, str]:
    """解析 `.env`；檔案不存在或讀不到回空 dict。"""
    try:
        text = ENV_FILE.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    values: dict[str, str] = {}
    for line in text.splitlines():
        name, value = _parse_line(line)
        if name:
            values[name] = value
    return values


def get(name: str) -> str:
    """`.env` 優先，其次是系統環境變數：GUI 存的值必須生效，不能被舊的環境變數蓋掉。"""
    return read_env().get(name) or os.environ.get(name, "")


def get_int(name: str, default: int, limits: tuple[int, int]) -> int:
    """整數設定；沒設定或不是整數就用 `default`，超出範圍夾回 `limits`。"""
    try:
        value = int(get(name) or default)
    except ValueError:
        value = default
    return min(max(value, limits[0]), limits[1])


def key_env(base_url: str, default: str = DEFAULT_KEY_ENV) -> str:
    """這個 Endpoint 的 API Key 存在哪個變數。

    OrcaRouter 用它 provider entry 的 ORCA_KEY，其他 Endpoint 用 `default`
    （configs/model.yaml 的 remote.api_key_env）。分開存：在兩者之間切換不必重打 key。
    """
    return orcarouter.KEY_ENV if orcarouter.is_endpoint(base_url) else default


def api_key(name: str = DEFAULT_KEY_ENV) -> str:
    key = get(name)
    run_log.add_secret(key)
    return key


def settings(base_url: str, model: str, default_key_env: str = DEFAULT_KEY_ENV) -> CloudSettings:
    """`base_url`、`model` 是 load_config 合併好的值（.env 優先，configs/model.yaml 次之）。"""
    return CloudSettings(base_url, model, api_key(key_env(base_url, default_key_env)))


def save_settings(
    base_url: str,
    model: str,
    key: str,
    max_concurrency: int,
    max_retries: int,
    default_key_env: str = DEFAULT_KEY_ENV,
    *,
    batch_size: int | None = None,
    rpm: int | None = None,
) -> None:
    """batch_size、rpm 為 None＝不動 .env 裡原本的值。"""
    run_log.add_secret(key)
    values = {
        BASE_URL_ENV: normalize_base_url(base_url),
        MODEL_ENV: model.strip(),
        CONCURRENCY_ENV: str(max_concurrency),
        RETRIES_ENV: str(max_retries),
        key_env(base_url, default_key_env): key,
    }
    if batch_size is not None:
        values[BATCH_SIZE_ENV] = str(batch_size)
    if rpm is not None:
        values[RPM_ENV] = str(rpm)
    _upsert(values)


def save_key(name: str, key: str) -> None:
    """只存 API Key（用 OrcaRouter 登入拿到 key 時立刻存：使用者之後按取消也不會弄丟）。"""
    run_log.add_secret(key)
    _upsert({name: key})


def normalize_base_url(url: str) -> str:
    """OpenAI SDK 會自己接上 /chat/completions；使用者貼完整網址時要切掉，否則路徑重複、回 404。"""
    url = url.strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if url.endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
    return url


# ---------------------------------------------------------------- internals

def _parse_line(line: str) -> tuple[str, str]:
    line = line.strip()
    if not line or line.startswith("#"):
        return "", ""
    if line.startswith("export "):
        line = line[len("export "):].lstrip()
    name, sep, value = line.partition("=")
    if not sep:
        return "", ""
    return name.strip(), _unquote(value.strip())


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return re.sub(r"\\(.)", r"\1", value[1:-1])
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1]
    return re.split(r"\s+#", value, maxsplit=1)[0].rstrip()


def _quote(value: str) -> str:
    if not _NEEDS_QUOTES.search(value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _upsert(values: dict[str, str]) -> None:
    """只改這幾個鍵，其他行（使用者自己加的設定、註解）原樣保留。

    先寫暫存檔再換名：寫到一半當掉也不會把整個 .env 弄壞。
    """
    try:
        lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        lines = _ENV_HEADER.splitlines()
    out: list[str] = []
    written: set[str] = set()
    for line in lines:
        name, _value = _parse_line(line)
        if name not in values:
            out.append(line)
        elif name not in written:           # 同一個鍵重複出現只留一行
            out.append(f"{name}={_quote(values[name])}")
            written.add(name)
    out += [f"{name}={_quote(value)}" for name, value in values.items() if name not in written]

    tmp = ENV_FILE.with_name(ENV_FILE.name + ".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, ENV_FILE)
