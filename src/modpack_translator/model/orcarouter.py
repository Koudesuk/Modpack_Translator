"""OrcaRouter：雲端模型優先推薦的服務商（OpenAI 相容），以及「用 OrcaRouter 登入」取得 API Key。

本專案參加了 OrcaRouter 的開源計畫（OSS Program）。這裡是 provider entry：

    name     = "OrcaRouter"
    base_url = "https://api.orcarouter.ai/v1"
    env_key  = "ORCA_KEY"

Endpoint 不強制：GUI 預先帶入 OrcaRouter，使用者仍可改成任何 OpenAI 相容的服務。
翻譯走 Chat Completions（/v1/chat/completions）——推薦的 Gemini 模型在 OrcaRouter 上
不支援 Responses API，Chat Completions 是五個推薦模型都支援的格式。

登入流程是 OAuth 2.0 Authorization Code + PKCE（RFC 7636），loopback 回呼（RFC 8252）：
瀏覽器開授權頁 → 使用者按 Approve → 轉回 http://127.0.0.1:<port>/cb → 用 code 與
verifier 換到 API Key。網址與參數照 OrcaRouter 開源計畫給的設定流程。

只用標準函式庫。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

NAME = "OrcaRouter"
PROVIDER_ID = "orcarouter"
BASE_URL = "https://api.orcarouter.ai/v1"
KEY_ENV = "ORCA_KEY"

REF = "ref_43a2c289f37ca6d89d99"
REFERRAL_URL = f"https://www.orcarouter.ai/ref/{REF}"
# ref 只把「透過登入流程新註冊」的使用者算給本專案；之後的用量要算進合作夥伴報表，
# 需要 OrcaRouter 發的 app identity。拿到後填在這裡（不是秘密，跟 OAuth client_id 一樣
# 隨程式發布），並在合作夥伴後台登記回呼網址 http://127.0.0.1/cb——主機與路徑必須
# 完全相同，只有 port 可以不同（RFC 8252 §7.3）。留空＝不送，同意畫面顯示「未驗證」。
APP_ID = ""
AUTH_URL = "https://www.orcarouter.ai/auth"
KEY_EXCHANGE_URL = "https://api.orcarouter.ai/api/v1/auth/keys"
CALLBACK_PATH = "/cb"
LOGIN_TIMEOUT = 600.0           # 授權碼 10 分鐘就過期，等更久也沒用
_EXCHANGE_TIMEOUT = 30.0
PRICES_AS_OF = "2026-12"

# 費用粗估的依據（預設的批次翻譯，每次請求 100 條）：
# * 逐條翻譯時每條約 550 個輸入 token（system prompt 約 460＋用語＋原文），以一整包約 6.6 萬條、
#   原文平均約 47 字元的實測為準。
# * 批次翻譯的 system prompt、批次規則與用語由整批分攤，每條剩約 10～20 個 token，加上原文與
#   JSON 的編號、引號，從寬估每條 50 個輸入 token；輸出含 JSON 的編號，從寬估 30 個 token。
# 逐條翻譯（每次 1 條）的費用約為這個估計的 3.5 倍。
_TOKENS_IN_PER_STRING = 50
_TOKENS_OUT_PER_STRING = 30


@dataclass(frozen=True)
class RecommendedModel:
    """推薦的雲端模型。非限制：使用者也可以自己輸入其他模型名稱。"""

    id: str
    name: str
    price_in: float             # US$／每百萬輸入 token（OrcaRouter 牌價）
    price_out: float            # US$／每百萬輸出 token（推理 token 也照這個價格計）
    pros: tuple[str, ...]
    cons: tuple[str, ...]
    # 送出請求時的參數。依 OrcaRouter 模型資料（/v1/models 的 supported_parameters
    # 與官方說明）訂定：推理能關就關、關不掉就設最低；不接受 temperature 的就不送。
    extra_body: dict = field(default_factory=dict)
    send_temperature: bool = True
    min_max_tokens: int = 0     # 推理 token 也算在 max_tokens 內，關不掉推理的模型要放寬

    @property
    def cost_per_10k(self) -> float:
        """每翻譯 1 萬條字串的粗估費用（US$），不含推理 token。"""
        per_string = _TOKENS_IN_PER_STRING * self.price_in + _TOKENS_OUT_PER_STRING * self.price_out
        return 10_000 * per_string / 1_000_000

    @property
    def cost_text(self) -> str:
        """給人看的費用：10 美元以下留一位小數（US$1.5 不能顯示成 US$2）。"""
        cost = self.cost_per_10k
        return f"US${cost:.1f}".replace(".0", "") if cost < 10 else f"US${cost:.0f}"


RECOMMENDED_MODELS: tuple[RecommendedModel, ...] = (
    RecommendedModel(
        id="google/gemini-4-carbon",
        name="Google Gemini 4 Carbon",
        price_in=4.0, price_out=20.0,
        pros=(
            "Google Gemini 4 家族的大型多模態模型（官方定位：長文件、長上下文的工作）",
            "支援 temperature，重試時調整 temperature 換一種寫法的策略有效",
        ),
        cons=(
            "五個推薦裡最貴的等級（與 Claude Opus 5.5 同價），約為 Gemini 3.8 Flash 的 5 倍",
            "屬於會先思考（reasoning）的模型，本程式設為最低的 low；思考的 token 以輸出價計費，"
            "實際費用可能高於估計",
        ),
        extra_body={"reasoning_effort": "low"},
        min_max_tokens=2048,
    ),
    RecommendedModel(
        id="anthropic/claude-opus-5.5",
        name="Anthropic Claude Opus 5.5",
        price_in=4.0, price_out=20.0,
        pros=(
            "Anthropic 的旗艦模型（官方定位：高難度推理與長時間任務）",
            "推理（extended thinking）是選用功能，本程式不開啟，不會多付推理費用",
            "支援 temperature，重試策略有效",
        ),
        cons=(
            "五個推薦裡最貴的等級（與 Gemini 4 Carbon 同價），約為 Gemini 3.8 Flash 的 5 倍",
        ),
    ),
    RecommendedModel(
        id="anthropic/claude-sonnet-5.5",
        name="Anthropic Claude Sonnet 5.5",
        price_in=2.0, price_out=10.0,
        pros=(
            "Anthropic 的主力日常模型（官方定位：日常工作中穩定可靠的輸出）",
            "價格是 Opus 5.5 的一半",
        ),
        cons=(
            "官方說明推理永遠開啟、無法關閉（本程式設為最低的 low），推理 token 以輸出價計費，"
            "實際費用會高於估計，回應也較慢",
            "推理開啟時不能自訂 temperature，重試時無法刻意換寫法",
        ),
        extra_body={"reasoning_effort": "low"},
        send_temperature=False,
        min_max_tokens=4096,
    ),
    RecommendedModel(
        id="google/gemini-3.8-flash",
        name="Google Gemini 3.8 Flash",
        price_in=0.75, price_out=3.75,
        pros=(
            "五個推薦裡最便宜",
            "Flash 是 Google 主打速度的系列（官方說明：目前最聰明的 Flash 模型）",
            "支援 temperature，重試策略有效",
        ),
        cons=(
            "小型快速模型，很長或格式標記很多的說明文字，品質可能不如大型模型",
            "屬於會先思考（reasoning）的模型，本程式設為最低的 low；思考的 token 以輸出價計費",
        ),
        extra_body={"reasoning_effort": "low"},
        min_max_tokens=2048,
    ),
    RecommendedModel(
        id="openai/gpt-6.1-terra",
        name="OpenAI GPT-6.1 Terra",
        price_in=1.0, price_out=5.0,
        pros=(
            "價格便宜，僅次於 Gemini 3.8 Flash",
            "推理可以完全關閉（本程式設為 none），費用最容易預估",
        ),
        cons=(
            "不接受 temperature 參數：無法壓低隨機性，同一句重翻的用詞可能不同",
            "GPT-6.1 系列的中階模型（官方定位低於同系列的 Sol）",
        ),
        extra_body={"reasoning_effort": "none"},
        send_temperature=False,
    ),
)


def recommended(model_id: str) -> RecommendedModel | None:
    for model in RECOMMENDED_MODELS:
        if model.id == model_id.strip():
            return model
    return None


def describe(model: RecommendedModel) -> str:
    """多行繁中說明，給 GUI 的提示框用。"""
    return "\n".join([
        f"{model.name}（{model.id}）",
        f"價格：輸入 US${model.price_in:g}／輸出 US${model.price_out:g}（每百萬 token，"
        f"{PRICES_AS_OF} 的 {NAME} 牌價，實際以 {NAME} 網站為準）",
        f"費用粗估：每翻譯 1 萬條字串約 {model.cost_text}"
        f"（批次翻譯，每次 100 條；逐條翻譯約 3.5 倍。大型整合包約 6～16 萬條；不含推理 token）",
        "優點：",
        *(f"  ＋ {item}" for item in model.pros),
        "缺點：",
        *(f"  － {item}" for item in model.cons),
    ])


def is_endpoint(base_url: str) -> bool:
    return urlparse(base_url.strip()).hostname == urlparse(BASE_URL).hostname


# ---------------------------------------------------------------- 用 OrcaRouter 登入（PKCE）

class LoginError(RuntimeError):
    """登入沒有完成；訊息可以直接給使用者看（不含授權碼或 verifier）。"""


def login(
    app_name: str,
    open_browser: Callable[[str], object],
    cancelled: Callable[[], bool],
    timeout: float = LOGIN_TIMEOUT,
) -> str:
    """開瀏覽器讓使用者授權，回傳新發的 API Key。取消、拒絕、逾時、換 key 失敗都丟 LoginError。"""
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = secrets.token_urlsafe(24)

    server = _CallbackServer(state)
    try:
        open_browser(auth_url(server.server_port, challenge, state, app_name))
        code = server.wait_for_code(cancelled, timeout)
    finally:
        server.server_close()
    return _exchange(code, verifier)


def auth_url(port: int, challenge: str, state: str, app_name: str) -> str:
    """授權頁網址，參數照 OrcaRouter 開源計畫的設定流程；有 APP_ID 時一併帶上。"""
    params = {
        "callback_url": f"http://127.0.0.1:{port}{CALLBACK_PATH}",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "app_name": app_name,
        "ref": REF,
    }
    if APP_ID:
        params["app_id"] = APP_ID
    return AUTH_URL + "?" + urlencode(params)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _exchange(code: str, verifier: str) -> str:
    request = Request(
        KEY_EXCHANGE_URL,
        data=json.dumps({"code": code, "code_verifier": verifier}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=_EXCHANGE_TIMEOUT) as response:
            body = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        if exc.code == 403:
            raise LoginError("授權碼無效或已過期（HTTP 403），請重新登入一次。") from None
        raise LoginError(f"{NAME} 換發 API Key 失敗（HTTP {exc.code}），請稍後再試。") from None
    except (URLError, TimeoutError, OSError) as exc:
        raise LoginError(f"連不上 {NAME}（{exc.__class__.__name__}），請確認網路後再試。") from None
    except ValueError:
        raise LoginError(f"{NAME} 回傳的內容看不懂，請稍後再試。") from None
    key = body.get("key") if isinstance(body, dict) else None
    if not isinstance(key, str) or not key.strip():
        raise LoginError(f"{NAME} 沒有回傳 API Key，請稍後再試。")
    scope = body.get("scope", "api")
    if scope != "api":
        # 官方建議：拿到的權限和要求的不同就不要用。connector 範圍的 key 不能呼叫模型。
        raise LoginError(f"{NAME} 發的 API Key 權限是「{scope}」而不是 api，無法用來翻譯。")
    return key.strip()


_PAGE = """<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<title>{title}</title><body style="font-family:sans-serif;max-width:36em;margin:4em auto;line-height:1.6">
<h2>{title}</h2><p>{body}</p></body></html>"""


class _CallbackServer(HTTPServer):
    """只聽 127.0.0.1、只收 /cb 的一次性回呼伺服器。port 由系統挑（RFC 8252 §7.3）。"""

    def __init__(self, state: str) -> None:
        self.expected_state = state
        self.code: str | None = None
        self.error: str | None = None
        super().__init__(("127.0.0.1", 0), _CallbackHandler)
        self.timeout = 0.5          # handle_request() 最多卡這麼久，才來得及檢查取消

    def wait_for_code(self, cancelled: Callable[[], bool], timeout: float) -> str:
        deadline = time.monotonic() + timeout
        while self.code is None and self.error is None:
            if cancelled():
                raise LoginError("已取消登入。")
            if time.monotonic() > deadline:
                raise LoginError(f"等了 {timeout / 60:.0f} 分鐘還沒完成授權，已停止等待。請重新登入。")
            self.handle_request()
        if self.error is not None:
            raise LoginError(self.error)
        return self.code


class _CallbackHandler(BaseHTTPRequestHandler):
    server: _CallbackServer

    def log_message(self, *args) -> None:      # 網址裡有授權碼，不印到任何地方
        pass

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path != CALLBACK_PATH:
            self._reply(404, "找不到頁面", "這不是模組包翻譯器的登入回呼網址。")
            return
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        if not secrets.compare_digest(params.get("state", ""), self.server.expected_state):
            # state 不符就不是這次登入發出去的請求（可能是 CSRF），不收，繼續等正確的回呼。
            self._reply(400, "登入驗證失敗", "這個登入回應不是由模組包翻譯器發出的，已拒絕。")
            return
        if "error" in params:
            denied = params["error"] == "access_denied"
            self.server.error = (f"你在 {NAME} 拒絕了授權。" if denied
                                 else f"{NAME} 回報授權錯誤：{params['error']}")
            self._reply(200, "已取消授權", "沒有取得 API Key。可以關閉這個分頁，回到模組包翻譯器。")
            return
        if not params.get("code"):
            self._reply(400, "登入失敗", f"{NAME} 沒有回傳授權碼。")
            return
        self.server.code = params["code"]
        self._reply(200, "授權完成", "已收到授權，模組包翻譯器正在取得 API Key。可以關閉這個分頁了。")

    def _reply(self, status: int, title: str, body: str) -> None:
        page = _PAGE.format(title=title, body=body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(page)
