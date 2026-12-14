# Minecraft模組包翻譯器 v1.6.1

**Language / 語言：** [English](README.md) | 繁體中文

[![下載次數](https://img.shields.io/github/downloads/Koudesuk/Modpack_Translator/total?label=%E4%B8%8B%E8%BC%89%E6%AC%A1%E6%95%B8&color=brightgreen)](https://github.com/Koudesuk/Modpack_Translator/releases)
[![Ko-fi](https://img.shields.io/badge/贊助我-Ko--fi-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/koudesuk)
[![Powered by OrcaRouter](https://img.shields.io/badge/Powered_by-OrcaRouter-2563eb)](https://www.orcarouter.ai/ref/ref_43a2c289f37ca6d89d99)

---

自動將 Minecraft 模組包從英文（`en_us`）翻譯為繁體中文（`zh_tw`）的工具，涵蓋語言檔、任務書與遊戲內指南書，底層使用 GGUF 格式的微調模型搭配 LoRA 適配器。提供圖形化介面（GUI）與命令列介面（CLI）。

---

## v1.6.1 更新內容

| 修正 | 說明 |
|---|---|
| **「GPU 層數」改了就生效** | 以前主視窗的 GPU 層數改了也沒用，模型服務一律使用初始化時寫入的值。現在下次開始翻譯就生效，不必重新執行初始化腳本，自動更新後也會保留。顯示卡記憶體放不下模型時（例如在較小的顯示卡上跑 12B），可以調低，讓其餘的層改由 CPU 計算。裝的是 CPU 後端時，這個欄位會是灰色、固定為 0 |
| **初始化視窗不再一閃就關** | 以前雙擊 `setup_windows.bat`，跑完視窗馬上關閉，看不到「初始化完成」，也看不到錯誤訊息。現在會停下來，按任意鍵才關閉。在命令提示字元裡執行或自動更新時照舊 |
| **OrcaRouter 登入帶上本程式的身分** | 「使用 OrcaRouter 登入」會一併送出本程式向 OrcaRouter 登記的 App ID |

## v1.6.0 更新內容

| 項目 | 說明 |
|---|---|
| **新增 Gemma 4 12B 翻譯模型** | 除了原本的 Gemma 4 E4B，新增 Google 官方量化感知訓練版 Gemma 4 12B QAT（Q4_0）。以模型沒看過的 Minecraft 官方字串實測，12B 的譯文更自然（chrF 高約 8 分），代價是每條慢約 1.5 倍、需要約 8 GB 顯示卡記憶體（加上日常程式的佔用，建議 12 GB 以上顯示卡）。比較見[選擇翻譯模型](#選擇翻譯模型) |
| **「選擇模型…」** | 主視窗的 LoRA 適配器與基礎模型兩個欄位，改成一顆「選擇模型…」：滑鼠移到模型上可查看優缺點，未下載的模型點一下即可下載，下載完才能切換；基礎模型與 LoRA 適配器自動配對，不會再配錯 |
| **雲端模型（自備 API Key，費用自付）** | 「選擇模型…」最後一列新增「雲端模型」：用你自己的 API Key 連線任何 OpenAI 相容的服務翻譯（左鍵啟用、右鍵設定）。優先推薦 OrcaRouter，可一鍵登入取得 API Key，並列出五個推薦模型的優缺點與費用粗估。API Key 只存在本機的 `.env`，不會寫進執行紀錄。詳見下方「雲端模型」一節 |
| **雲端批次翻譯** | 雲端服務多半限制每分鐘、每天的請求次數，所以雲端模型預設每次請求翻 100 條：一個 16.5 萬條的大型整合包從 16.5 萬次請求降到約 1,700 次。每條照樣逐條驗證，沒過的整包翻完後再集中重試 |
| **雲端專用的錯誤處理** | 依錯誤種類自動重試、只讓那一條失敗，或停下整輪；自動處理 HTTP 429／Retry-After，可設定每分鐘最多請求數；會思考的模型自動關閉思考；碰到每日用量上限時暫停並提醒幾點可以繼續，已翻好的都留在快取裡 |
| **初始化時先選模型** | setup 會先列出模型清單（附繁中說明與依顯示卡記憶體給的建議）讓你選，只下載選中的那一個，最後才安裝並測試後端。自動更新時不會跳出選單，沿用上次的選擇；只想匯入翻譯包的人可加 `--skip-model-download`，完全不下載模型 |
| **模型按需下載** | LoRA 適配器不再打包在 Release ZIP 裡，而是各自上傳為 Release 附件，用到哪個模型才下載哪個，下載後驗證檔案內容。模型越多，ZIP 也不會跟著變大 |
| **翻譯快取依模型分開** | 每個模型只沿用自己翻過的譯文，換成 12B 不會撿 E4B 的舊譯文；切換到還沒有快取的模型時會先提醒翻譯會比較久。既有快取歸 E4B，不需搬移 |
| **官方用語更新到 26.3** | 內建官方繁中譯名從 1,945 條增加到 2,241 條，涵蓋到最新正式版 Minecraft 26.3（例如 Packed Ice＝積冰） |
| **超長字串不再拖垮整個檔案** | 原文長到超出模型 context 時，改成依換行、格式標記或句子切段翻譯；切不開的那一條保留英文，同一個檔案的其他字串照常翻譯 |
| **大型模組包掃描與寫回大幅加速** | 同一個 jar 只開一次、也只重寫一次。以約 370 個模組、2,131 個待翻譯檔案的模組包實測，掃描從 1～2 分鐘降到約 10 秒；寫回從「每翻完一頁就把整個 jar 重寫一次」改成每個 jar 只寫一次（PneumaticCraft 從 232 次變成 1 次），匯入翻譯包時最明顯 |
| **中途被強制結束也不會遺失譯文** | 模型每翻好一條就立刻記進磁碟上的紀錄檔。不論是從工作管理員結束、停電或當機，下次重跑都直接從快取套用，不必讓模型重翻。快取檔也改成先寫暫存檔再替換，寫到一半被中斷不會整份損毀 |

---

## 系統需求

| 需求 | 版本 | 說明 |
|---|---|---|
| [Git](https://git-scm.com/downloads) | 任意版本 | clone 倉庫所需 |
| [Git LFS](https://git-lfs.com) | 任意版本 | 可選 — clone 倉庫時用來一併取得 LoRA 適配器；沒裝也行，程式會自動從 GitHub Release 下載 |
| [uv](https://docs.astral.sh/uv/) | 最新版 | 安裝並管理本專案使用的 Python runtime |
| GPU（可選） | NVIDIA CUDA 或支援的 AMD ROCm | 強烈建議；純 CPU 可用但速度非常慢 |
| [CUDA Toolkit](https://developer.nvidia.com/cuda-downloads) | 12.4 或更新版本 | **NVIDIA CUDA 後端必須安裝**；只有 Game Ready/Studio Driver 不夠。cuDNN 不需要 |
| 可用磁碟空間 | 約 6–8 GB | 依所選模型自動下載：E4B 約 5 GB、12B 約 7 GB（基礎模型＋LoRA 適配器） |

---

## 安裝步驟

### 第一步 — 安裝 uv

`uv` 是本專案使用的 Python 套件管理器，在您的電腦上安裝一次即可：

**Windows（PowerShell）：**
```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

**macOS / Linux：**
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### 第二步 — 安裝 Git LFS（可選）

LoRA 適配器在倉庫裡以 Git LFS 儲存。clone 前裝好 Git LFS，適配器會隨 clone 一起下載；沒裝也沒關係，初始化腳本或 GUI 的「選擇模型…」會自動從 GitHub Release 下載所選模型需要的適配器。下載 Release ZIP 的使用者可以略過這一步：



**Windows：** 從 [git-lfs.com](https://git-lfs.com) 下載安裝程式，或執行：
```powershell
winget install GitHub.GitLFS
```

**macOS：**
```bash
brew install git-lfs
```

**Linux（Ubuntu/Debian）：**
```bash
sudo apt install git-lfs
```

安裝完成後，為您的帳號啟用一次：
```bash
git lfs install
```

### 第三步 — Clone 倉庫

```bash
git clone <repository-url>
cd Modpack_Translator
```

有安裝 Git LFS 時，clone 會一併下載 `adapter/` 裡的適配器（E4B 約 66 MB、12B 約 131 MB）。沒裝 Git LFS 時只會拿到幾百位元組的指標檔，程式會把它當成「未下載」，用到時自動從 GitHub Release 下載正確的檔案；也可以自己執行 `git lfs pull`。

### NVIDIA GPU 使用者 — 安裝 CUDA Toolkit

如果要使用 CUDA 後端，請在執行初始化前先安裝 **CUDA Toolkit 12.4 或更新版本**：

```text
https://developer.nvidia.com/cuda-downloads
```

NVIDIA Game Ready/Studio Driver 只提供驅動程式函式庫；本專案使用的 CUDA `llama-cpp-python` wheel 還需要 CUDA runtime/cuBLAS 函式庫，例如 Windows 上的 `cudart64_12.dll` 與 `cublas64_12.dll`。初始化腳本會檢查這些函式庫，缺少時會印出明確錯誤訊息。

cuDNN **不需要**安裝。

### 第四步 — 執行後端初始化

初始化腳本會安裝 uv 管理的 CPython 3.12、建立 `.venv/`，接著依序：

1. **選擇翻譯模型** — 列出可用的模型，附上翻譯品質、速度、建議顯示卡記憶體與優缺點，並依偵測到的顯示卡記憶體給出建議。輸入編號後按 Enter。直接按 Enter 時：第一次安裝會選建議的模型；之後重跑初始化（或從舊版升上來、本機已經有模型）則沿用目前的模型。
2. **下載所選模型** — 只下載選中的那一個（基礎模型從 HuggingFace、LoRA 適配器從 GitHub Release），已經下載過的檔案會略過。
3. **偵測硬體並安裝、驗證本機推理後端**，最後寫入 `.runtime/backend.json`。

使用者不需要另外安裝 Python。之後想換模型不必重跑初始化，在 GUI 按「選擇模型…」即可，詳見[選擇翻譯模型](#選擇翻譯模型)。程式自動更新時會在背景重跑初始化，這時不會出現選單，而是沿用你上次選的模型。

> **只想匯入朋友翻譯包的人**：執行 `setup_windows.bat --skip-model-download`（macOS / Linux：`./setup_unix.sh --skip-model-download`），就完全不會下載模型。匯入翻譯用不到模型，詳見[翻譯分享](#翻譯分享)；日後想自己翻譯，再到「選擇模型…」下載即可。

**Windows：**
```bat
setup_windows.bat
```

初始化完成後，Windows 會在專案資料夾建立版本化 launcher，例如 `模組包翻譯器v1.6.1.exe`。之後直接雙擊它即可啟動程式，不需要開終端機手動輸入命令。若 launcher 遺失，請重新執行 setup，或手動建立：

```bat
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_windows_launcher.ps1
```

**macOS / Linux：**
```bash
./setup_unix.sh
```

硬體會自動選擇：

| 硬體 | 後端 |
|---|---|
| NVIDIA | CUDA `llama-cpp-python[server]` wheel |
| AMD Windows/Linux | AMD 預先編譯的 `llama.cpp` / `llama-server` binary |
| 僅 CPU | llama.cpp 官方預編譯的 `llama-server` binary（Windows/Linux） |

CPU 後端在 v1.5.0 從 `llama-cpp-python[server]` 的 CPU wheel 換成 llama.cpp 官方 binary。該 wheel 的 `ggml-cpu.dll` 是單一建置，在部分 CPU 上會執行到不支援的指令而崩潰（`0xc000001d`）；官方 binary 內含 14 種指令集變體，啟動時依實際 CPU 挑選。

重新執行初始化前請先關閉翻譯器。Windows 上正在執行的本機模型服務會鎖住 `.dll` 檔案，導致後端替換失敗。

---

## 後端初始化覆寫

一般使用者用自動偵測即可。若要強制指定後端：

**Windows：**
```bat
setup_windows.bat --backend cuda
setup_windows.bat --backend amd
setup_windows.bat --backend cpu
```

**macOS / Linux：**
```bash
./setup_unix.sh --backend cuda
./setup_unix.sh --backend amd
./setup_unix.sh --backend cpu
```

也可以直接指定翻譯模型（不顯示選單），或略過模型下載：

```bat
setup_windows.bat --model gemma4-e4b
setup_windows.bat --model gemma4-12b-qat
setup_windows.bat --skip-model-download
```

程式會透過 OpenAI-compatible 本機 HTTP API 呼叫模型。若您自行啟動相容 server，也可以設定 `LLAMA_SERVER_URL`，例如 `http://127.0.0.1:8080/v1`。

翻譯模型用 GUI 的「選擇模型…」切換即可，不必重新初始化；`configs/model.yaml` 的 context size（`n_ctx`）在每次啟動模型服務時讀取，改完重新開始翻譯就生效。主視窗的「GPU 層數」也一樣：顯示卡記憶體放不下模型時調低，下次翻譯就只把這麼多層放上 GPU。只有後端類型改變時，才需要重新執行初始化腳本，讓 `.runtime/backend.json` 重新產生。

---

## 設定檔說明

### `configs/model.yaml`

```yaml
model:
  provider: "local"      # local = 本機模型；openai_compatible = 雲端模型（GUI 選過後以 GUI 為準）
  base_gguf_path: ""     # 下載失敗時的備案：手動下載的基礎模型路徑（檔名須與所選模型相同）
  lora_scale: 1.0
  n_gpu_layers: -1       # 初始化時寫入的預設值（-1 = 全部卸載至 GPU，0 = 僅 CPU）；GUI 的「GPU 層數」優先
  n_ctx: 2048
  max_tokens: 512
  temperature: 0.05
  repeat_penalty: 1.1
  verbose: false
  server_url: "http://127.0.0.1:8080/v1"
  server_api_key: "llama.cpp"
  server_model: "local-model"
  auto_start_server: true
  server_ready_timeout: 600
  remote:                # provider 為 openai_compatible 時使用
    base_url: "https://api.orcarouter.ai/v1"   # 預設 OrcaRouter，可改成任何 OpenAI 相容的服務
    model: ""
    api_key_env: "MODPACK_TRANSLATOR_API_KEY"
    timeout: 120
    max_concurrency: 4
    max_retries: 8
    batch_size: 100
    rpm: 0
```

用哪個基礎模型、配哪個 LoRA 適配器不在這裡設定，而是由「選擇模型…」或初始化腳本決定（選擇存在 `.runtime/selected_model.json`）。可選的模型清單在 `src/modpack_translator/model/catalog.py`，新增模型只要在清單裡加一筆。

#### 雲端模型（自備 API Key，費用自付）

推薦使用 [OrcaRouter](https://www.orcarouter.ai/ref/ref_43a2c289f37ca6d89d99)：一把 API Key 就能使用上百種模型（OpenAI 相容），設定畫面可以一鍵登入取得 API Key。Endpoint 不強制，也可以改成任何 OpenAI 相容的服務。

1. 按「選擇模型…」，在清單最後的「雲端模型」上按**滑鼠右鍵**開啟設定。
   - 按「**使用 OrcaRouter 登入並取得 API Key**」：瀏覽器會開啟 OrcaRouter 的授權頁面，登入（或註冊）後按 Approve，翻譯器會自動取得 API Key 並存好（授權頁面 10 分鐘內有效）。也可以到 OrcaRouter 網站手動建立 API Key 再貼上。
   - Endpoint 預設為 `https://api.orcarouter.ai/v1`，可改成其他服務。
   - 模型名稱可從推薦清單挑選（滑鼠移到清單中的模型上可查看優缺點與費用），也可以直接輸入其他模型名稱；沒有預設模型。
   - 另外可設定最大並行數（Max Concurrency）與最大重試次數（Max Retries）。
2. 用**滑鼠左鍵**點「雲端模型」即可啟用。第一次使用、設定還不完整時，左鍵會先開啟設定，存好後再啟用。

推薦模型（非限制；價格為 2026-12 OrcaRouter 牌價，每百萬 token；每 1 萬條費用以預設的批次翻譯、每條約 50 輸入＋30 輸出 token 從寬粗估，不含推理 token。每次請求只翻 1 條時，每條都要重送一次 system prompt，費用約為 3.5 倍）：

| 模型 | 輸入／輸出價格 | 每 1 萬條粗估 | 備註 |
|---|---|---|---|
| `google/gemini-4-carbon` | US$4／US$20 | 約 US$8 | 大型多模態模型；會先思考（設為 low） |
| `anthropic/claude-opus-5.5` | US$4／US$20 | 約 US$8 | 旗艦模型；不開推理 |
| `anthropic/claude-sonnet-5.5` | US$2／US$10 | 約 US$4＋推理 | 推理無法關閉（設為 low），實際費用較高 |
| `google/gemini-3.8-flash` | US$0.75／US$3.75 | 約 US$1.5 | 最便宜、速度型；會先思考（設為 low） |
| `openai/gpt-6.1-terra` | US$1／US$5 | 約 US$2 | 推理可完全關閉；不接受 temperature |

設定存在專案根目錄的 `.env`（已列入 `.gitignore`，自動更新也會保留）：OrcaRouter 的 API Key 存在 `ORCA_KEY`，其他 Endpoint 的存在 `MODPACK_TRANSLATOR_API_KEY`，在兩者之間切換不必重打。API Key 不會寫進執行紀錄：紀錄與畫面輸出裡出現金鑰一律遮蔽，只會記下 Endpoint、模型名稱、並行數、重試次數、每次請求條數與每分鐘請求數。每個雲端模型的翻譯快取分開存；快取、用語庫、佔位符驗證、重試與失敗項目都與本機模型相同。

- **最大並行數**（預設 4，範圍 1–32）：同時送出幾個翻譯請求，越高越快，但也越容易撞到服務商的速率限制。本機模型固定逐條翻譯，不受這個設定影響。
- **最大重試次數**（預設 8，範圍 0–20）：遇到暫時性錯誤時，同一條最多重試幾次。重試前的等待時間是 2、4、8… 秒，最長 60 秒。
- **每次請求最多條數**（預設 100，範圍 1–500）：批次翻譯。雲端服務通常是用「請求次數」限制用量（例如免費模型每分鐘約 10 次、每天約 50 次），而不是 context 長度。所以程式會先把整包還沒翻的字串去掉重複、依原本的順序分批（同一個模組的字串排在一起，模型看得到上下文），一次請求翻 100 條，翻好的存進快取，之後的逐檔流程直接取用。以一個 21.7 萬組字串的大型模組包為例，需要問模型的不重複字串約 16.5 萬條，逐條翻要送 16.5 萬次請求，批次翻譯約 1,700 次。批次翻譯不會降低把關標準：
  - 每條回來都過跟逐條翻譯完全相同的驗證（佔位符、格式碼、換行、內容完整度、用語庫），沒過的不會存進快取、也不會寫進檔案。
  - 沒過的字串先記著，整包翻完後集中起來再批次重試，temperature 依 0.2 → 0.5 → 0.7 調高；模型照抄原文的照原規則保留英文、不重試。每一輪都沒過的，長文照原本的方式切段再翻，其餘列入 Failed Items。
  - 整批不能用（服務拒收、輸出被截斷、回的不是 JSON）就對半切開再送，把出問題的那條孤立出來，不會因為一條連累整批。
  - 說明書頁等長文會自動少放幾條（每批最多約 8,000 個原文字元）。
  - 開始前的連線測試會送一個 2 條的小批次；模型不會照批次格式回答時，自動改回逐條翻譯。設為 1 也等於逐條翻譯。本機模型一律逐條翻譯。
- **每分鐘最多請求數（RPM）**（預設不限）：照服務商的速率上限填，程式會在送出前自己排隊，不會撞到 HTTP 429 白白浪費請求。
- **達到使用上限時**：服務要求等候超過 10 分鐘（例如每日請求數用完）時，翻譯會暫停並跳出提醒，說明約在幾點可以繼續；視窗不在前景時工作列也會閃爍。已翻好的部分都存在快取裡，時間到後再按「開始翻譯」，只會送還沒翻的部分。
- **HTTP 429／Retry-After 自動處理**：服務回 429 或帶有 `Retry-After`／`retry-after-ms` 標頭時，依服務指定的時間等待，而且**所有並行中的請求一起暫停**，不會各自繼續撞限制。若服務要求等待超過 10 分鐘（例如每日額度用完），會直接停下整輪。
- **會思考的模型自動關閉思考**：思考（reasoning）用掉的 token 也算在 `max_tokens` 裡、也照輸出價計費，思考用完額度譯文就寫不出來。開始翻譯前的測試請求會順便關閉思考：推薦模型用各自查證過的參數；其他模型依序試 `reasoning_effort: "none"`、`thinking: {"type": "disabled"}`、`reasoning: {"enabled": false}`、`chat_template_kwargs: {"enable_thinking": false}`，採用第一個「服務接受、而且模型真的不再思考」的寫法（每輪開始前最多多 4 次極短的請求）。關不掉思考的模型會把 `max_tokens` 放寬到 4096，讓譯文寫得完；翻譯途中才發現模型在思考而被截斷時，也會自動放寬並重送那一條。思考內容（包括寫在回應裡的 `<think>…</think>`）一律不會寫進譯文。用了哪種寫法、有沒有偵測到思考，都會記進執行紀錄。

開始翻譯前會先送一條極短的測試請求，Endpoint、API Key 或模型名稱有錯時會立刻停下並說明原因。翻譯途中的 API 錯誤另有雲端專用的處理，每次錯誤都會記進執行紀錄：

| 錯誤 | 處理方式 |
|---|---|
| 網路中斷、逾時、請求太頻繁（HTTP 429）、服務端故障（HTTP 5xx） | 等一下再送同一條，最多重試「最大重試次數」次（見上方）。仍失敗就停下整輪 |
| API Key 無效（401）、額度不足（402、429 insufficient_quota）、沒有權限（403）、找不到模型（404） | 立刻停下整輪 |
| 服務拒收這一條（HTTP 400 等）、內容審查擋下、輸出達到 `max_tokens` 被截斷 | 只有這條算失敗，列入 Failed Items，接著翻下一條 |

整輪停下時，已翻好的部分都存在快取裡，已經處理完的檔案也照常寫回模組包（批次翻譯途中停下時，這一輪還沒寫進模組包，Failed Items 也保留上一次的內容）；排除問題後再按「繼續」，會從快取接著翻。也可以不用 GUI，直接在 `configs/model.yaml` 設 `provider: "openai_compatible"` 與 `remote`，再把 API Key 放進 `remote.api_key_env` 指定的環境變數（或 `.env`）。

### `configs/paths.yaml`

```yaml
paths:
  output_root: "outputs"
  resource_pack_dir: "outputs/resource_packs"
  translation_cache: "outputs/translation_cache.json"
```

### `configs/languages/zh_tw.yaml`

包含語言代碼、顯示名稱及翻譯模型的系統提示詞。除非要新增其他目標語言，否則請勿修改此檔案。

---

## GUI 使用方法

啟動圖形化介面：

```bash
uv run python main.py
```

Windows 使用者也可以直接雙擊版本化 launcher，例如 `模組包翻譯器v1.6.1.exe`；它會先檢查是否已完成 setup，再在背景執行 `uv run python main.py`，launcher 錯誤會寫到 `.runtime/launcher.log`。

啟動時，程式會在背景檢查最新 GitHub Release。有新版 release package 時才顯示更新視窗；沒有更新時不顯示任何訊息。自動更新會下載 release ZIP，若有 SHA256 檔會先驗證，接著套用新版原始碼、移除舊 `.venv` 與過期的本機後端 runtime 檔案、重新執行 setup，完成後再啟動新版程式。

**操作步驟：**

1. **模組包資料夾** — 點擊「瀏覽…」選擇模組包實例目錄（包含 `mods/`、`config/` 的資料夾）。
2. **翻譯模型** — 顯示目前使用的模型。按「選擇模型…」可切換或下載其他模型，基礎模型與 LoRA 適配器會自動配對，詳見[選擇翻譯模型](#選擇翻譯模型)。
3. **選項** — 勾選「翻譯模組 (.jar)」或「翻譯任務書」，並設定重試次數（預設 3）。
4. **掃描** — 點擊「🔍 掃描模組包」，掃描結果面板顯示目標數量與樣本字串。
5. **翻譯** — 點擊「▶ 開始翻譯」，進度條顯示百分比、速度、已用時間及預計剩餘時間。
6. **完成** — 翻譯完成後，進度條變綠，按鈕顯示「✓ 完成」。

**其他按鈕：**

| 按鈕 | 用途 |
|---|---|
| **自訂用語…** | 指定英文詞的固定譯法，詳見[用語庫與自訂用語](#用語庫與自訂用語) |
| **失敗項目…** | 重開手動補譯視窗，詳見[失敗項目與手動補譯](#失敗項目與手動補譯) |
| **匯出翻譯…**／**匯入翻譯…** | 把譯文打包給朋友，或套用朋友給的翻譯包，詳見[翻譯分享](#翻譯分享) |
| **執行紀錄** | 開啟 `outputs/run.log`，詳見[執行紀錄](#執行紀錄) |

### 選擇翻譯模型

主視窗「翻譯模型」一列顯示目前使用的模型，按「選擇模型…」開啟模型清單：

- 滑鼠移到模型上，會顯示翻譯品質、速度、建議顯示卡記憶體與優缺點。
- 名稱後面標「（未下載）」的模型，點一下會詢問是否下載（基礎模型＋LoRA 適配器）。下載進度顯示在視窗裡，可以取消，下次會從中斷處續傳。
- 下載好的模型，選取後按「使用此模型」（或雙擊）即可切換。基礎模型與 LoRA 適配器自動配對，不必自己指定檔案。
- 翻譯快取依模型分開存。切換到還沒翻過東西的模型時會先提醒：需要翻譯的字串都得由它從頭翻，整包翻譯會比較久。已經寫進模組包的中文不會被重翻；切回原本的模型時，它的快取都還在。「匯出翻譯…」「匯入翻譯…」也是針對目前所選模型的快取。

| 模型 | 品質 | 每條耗時 | 顯示卡記憶體 | 適合 |
|---|---|---|---|---|
| Gemma 4 E4B-it（Q4_K_M，預設） | 良好 | 約 0.7–0.9 秒 | 約 3.5 GB（建議 6 GB 以上） | 大多數電腦、顯示卡記憶體較小、沒有獨立顯示卡 |
| Gemma 4 12B QAT-it（Q4_0） | 較佳 | 約 1.0–1.5 秒 | 約 8 GB（建議 12 GB 以上） | 12 GB 以上顯示卡、想要更自然的譯文 |

> 數字為 RTX 4070 SUPER、`n_ctx` 2048 的實測。品質以模型沒看過的 Minecraft 官方字串比對官方譯文，12B 的 chrF 分數高約 8 分；12B 在格式標記很多的字串上約有 5% 整句沒翻（會列入失敗項目，可手動補譯）。`n_ctx` 加大只會多用顯示卡記憶體，不影響速度與品質；測試中最長的單條字串連同 system prompt 也只用到約 1,200 token，2048 已經足夠。

### 用語庫與自訂用語

程式內建 **2,241 條 Minecraft 官方繁中譯名**（取自 1.16.2 到最新正式版 26.3 的官方語言檔，同一個詞在不同版本譯法不同時以最新版為準），同時餵給三個環節，譯名才會前後一致：

- 原文整串就是某個詞條時直接取官方譯名，不經模型。這是本地模型最大的一筆省時，也保證原版名稱百分之百正確。
- 翻長句時把命中的詞條附進 prompt，讓模型沿用官方用語。
- 模型仍留英文原詞的，事後強制替換。

prompt 注入的比對不分大小寫，所以原文寫 `saturation value` 也命中得到 `Saturation` 詞條；事後替換維持大小寫敏感，以免動壞程式識別字。

「自訂用語…」用來指定自己要的譯法，優先序為 **自訂 > 模組名 > 官方用語**，可以直接覆蓋官方譯名；譯名留空代表停用該詞條，讓模型自由翻譯。設定存在 `outputs/custom_glossary.json`，自動更新不會清掉，CLI 也一樣會套用。

### 失敗項目與手動補譯

重試後仍無法翻譯的字串會寫入 `Failed Items/`，並依「難在哪裡」分成 `natural_text`、`markup_or_book_text`、`short_fragments`、`copy_or_skip_noise` 四類。報告檔名短且不重複，程式或模組包放在很深的資料夾裡也能正常輸出，完整來源位置寫在報告內容裡。若無失敗項目，此資料夾不會被建立。

翻譯結束時若有失敗項目，程式會列出所有字串讓您逐條手動補譯，按「套用」即直接寫回模組包；補上的譯文存於 `outputs/manual_translations.json`，下次翻譯會優先沿用、不會被模型蓋掉。只要沒關程式、也沒換模組包資料夾，就能用「失敗項目…」按鈕再開。

條目太多時別硬打，用視窗右上角的匯出／匯入：

1. **匯出失敗項目** 把整份清單存成 JSON（預設資料夾 `Failed Items/`）。檔案裡附了模型必須遵守的規則：`id`、`source`、`key`、`en_us` 原樣保留；`%s`、`%1$s`、`{0}`、`\n`、`§a`、`$(...)`、`[文字](連結)`、`<tag>` 這類佔位符與控制碼照原樣保留；原文幾行、譯文就幾行；專有名詞沿用 Minecraft 官方繁中譯名；不該翻的把 `zh_tw` 留空。
2. 把整個檔案交給任一線上大模型（GPT、Claude、Grok、Gemini 等），請它只填 `zh_tw` 欄位。
3. **匯入翻譯完成之失敗項目** 把結果讀回表格。此時模組包還沒被動到——檢查過（必要時直接在表格裡改）之後，按「套用」才會寫回去。

**原始檔案備份位置：**
- 模組 JAR → `mods_bak/`
- 任務設定 → `quests_bak/`
- 資源包 → `resourcepacks_bak/`
- 光影包 → `shaderpacks_bak/`
- 就地改寫的資料包檔案 → `data_bak/`

> 手動補譯是 GUI 專屬功能；CLI 不會讀取 `outputs/manual_translations.json`。自訂用語（`outputs/custom_glossary.json`）則兩種介面都會套用。

### 翻譯分享

一群朋友玩同一個模組包時，不必每個人都跑一次翻譯：

1. **負責翻譯的人** — 照平常流程翻完後，按「匯出翻譯…」存成一個 zip 翻譯包（預設存到桌面），傳給朋友。
2. **其他人** — 選好自己的模組包資料夾，按「匯入翻譯…」選那個 zip（不用解壓縮）。程式會先顯示翻譯包的來源與條數，確認後自動掃描並把譯文寫進模組包。

> **關於模型檔**：只匯入朋友的翻譯包、自己不翻譯的話，初始化時加上 `--skip-model-download` 就完全不會下載模型（見[第四步](#第四步--執行後端初始化)）。已經下載過的模型也可以直接刪除，不影響匯入：
>
> - Windows：`%USERPROFILE%\.cache\huggingface\hub\` 底下的 `models--unsloth--gemma-4-E4B-it-GGUF`（E4B）或 `models--google--gemma-4-12B-it-qat-q4_0-gguf`（12B）（路徑可以直接貼到檔案總管的網址列）
> - macOS / Linux：`~/.cache/huggingface/hub/` 底下的同名資料夾
>
> 程式自動更新時會重新執行 setup，所選模型若不在本機會再被下載一次，同樣可以在更新完成後再刪。日後想自己翻譯，在「選擇模型…」點一下即可重新下載。

- 匯入不會啟動翻譯模型，也不需要顯示卡；從來沒跑過翻譯的電腦也能直接匯入。
- 翻譯包存的是譯文對照表（`outputs/translation_cache.json` 與 `outputs/manual_translations.json` 的內容），不是翻好的檔案。匯入端依自己的模組包重新決定每條字串寫到哪裡，所以不會漏掉任何一種格式，jar 檔名也不必一致。
- 模組包版本與匯出者相同效果最好；版本不同只是少命中幾條，不會弄壞檔案。模組包裡已經是中文的內容不會被覆蓋，原始檔案一樣先備份到上面列的位置。
- 翻譯包的譯文會併入本機快取，只補本機沒有的、不蓋掉既有譯文，之後自己翻譯時也會沿用。
- 翻譯包裡沒有的字串保留英文。匯入完成後可按「失敗項目…」手動補，或重新掃描後按「開始翻譯」用本機模型補齊。
- 翻譯包收錄整台電腦的翻譯快取；翻過好幾個模組包的話，其他模組包的譯文也會一起帶上，不影響匯入結果。
- 每個 jar 只會改寫一次。以約 370 個模組的模組包實測，掃描約 10 秒、寫回約 1.5 分鐘；第一次匯入另外要加上備份原始檔的時間。

### 執行紀錄

`outputs/run.log` 完整記錄單次執行的每一條翻譯結果與每一次拒絕原因，不設行數上限。真正寫壞、讀不進來的檔案也會在這裡留一行，標明檔案與解析錯誤位置，不會無聲跳過。每次開啟程式時清空，所以裡面永遠只有最近一次執行的內容。回報問題時請附上這個檔案。

---

## CLI 使用方法

```bash
uv run python scripts/translate_modpack.py --modpack <路徑> [選項]
```

CLI 使用初始化腳本或 GUI「選擇模型…」選定的翻譯模型。

### 參數說明

| 參數 | 預設值 | 說明 |
|---|---|---|
| `--modpack PATH` | （必填） | 模組包實例資料夾路徑 |
| `--language FILE` | `configs/languages/zh_tw.yaml` | 語言設定檔 |
| `--model-config FILE` | `configs/model.yaml` | 模型設定檔 |
| `--paths-config FILE` | `configs/paths.yaml` | 路徑設定檔 |
| `--dry-run` | false | 僅掃描，不執行翻譯 |
| `--skip-mods` | false | 略過模組 JAR 掃描 |
| `--skip-quests` | false | 略過任務設定掃描 |
| `--max-steps N` | -1（全部） | 限制翻譯前 N 個目標（測試用） |
| `--retry N` | 0 | 後處理驗證失敗時每個字串的重試次數 |

### 使用範例

```bash
# 預覽將要翻譯的內容（不實際翻譯）
uv run python scripts/translate_modpack.py --modpack "C:/CurseForge/Instances/ATM10" --dry-run

# 完整翻譯，失敗時最多重試 3 次
uv run python scripts/translate_modpack.py --modpack "C:/CurseForge/Instances/ATM10" --retry 3

# 僅翻譯任務書
uv run python scripts/translate_modpack.py --modpack "C:/CurseForge/Instances/ATM10" --skip-mods --retry 2
```

CLI 跑的是與 GUI 完全相同的流程：

- 官方用語庫與 `outputs/custom_glossary.json` 的套用方式一模一樣。
- 輸出驗證也一樣：佔位符、格式引數數量、結構標記、換行、漏譯子句。被拒絕的字串最多重試 `--retry N` 次，仍失敗就回退原文並收進 `Failed Items/`。
- 執行紀錄共用：每次執行會清空並重寫 `outputs/run.log`。
- 手動補譯是 GUI 專屬：CLI 不會跳出補譯視窗，也不會讀 `outputs/manual_translations.json`。要補譯請開 GUI 跑一次（翻好的會走快取，很快）。

---

## 支援的檔案格式

| 格式代碼 | 副檔名 | 說明 |
|---|---|---|
| `json_lang` | `.json` | 標準模組語言檔（`assets/<mod>/lang/en_us.json`），資源包內的覆蓋檔同格式 |
| `legacy_lang` | `.lang` | 1.13 以前的舊式語言檔（`en_us.lang`），光影包的 `shaders/lang/` 同格式 |
| `patchouli_json` | `.json` | Patchouli 導覽書頁面 |
| `guideme_md` | `.md` | GuideME 遊戲內指南頁面（AE2 遊戲內按 G、Powah 等），JSX 元件標籤與連結原樣保留 |
| `citadel_txt` | `.txt` | Citadel 圖鑑書頁面（Alex's Mobs、Alex's Caves 等）。中文沒有空格無法自動斷行，程式會依模組官方譯本的慣例自行折行，避免文字衝出書頁 |
| `ftbq_snbt` | `.snbt` | FTB Quests 語言檔 |
| `ftbq_inline_snbt` | `.snbt` | FTB Quests 任務檔中的直接文字欄位 |
| `heracles_snbt` | `.snbt` | Heracles（Odyssey Quests）語言檔 |
| `heracles_inline_snbt` | `.snbt` | Heracles 直接文字欄位 |
| `bq_lang` | `.lang` | Better Questing 語言格式（1.12） |
| `kubejs_json` | `.json` | KubeJS 腳本翻譯檔 |
| `apoli_power` | `.json` | Origins／Apoli 能力與起源定義（`data/<ns>/powers`、`data/<ns>/origins`）中直接寫成字面文字的 `name`／`description`。條件、動作、修飾符子樹一律不碰——那裡的 `name` 是傷害類型之類的 ID，翻了能力會安靜失效 |

### 掃描範圍

| 位置 | 處理方式 |
|---|---|
| `mods/*.jar` | 譯文注入回 jar，原檔備份至 `mods_bak/` |
| `config/`、`kubejs/` | 就地寫入，原檔備份至 `quests_bak/` |
| `datapacks/`、`config/openloader/`、`global_packs/` | 資料夾型資料包的能力定義就地寫入，原檔備份至 `data_bak/`。zip 型資料包不處理 |
| `resourcepacks/` | zip 包注入回 zip、資料夾包就地寫入，原檔備份至 `resourcepacks_bak/`。這些包會覆蓋或新增 GUI 文字，那些鍵在模組 jar 裡並不存在，不掃就永遠是英文 |
| `shaderpacks/` | 就地寫入資料夾型光影包的 `shaders/lang/`，原檔備份至 `shaderpacks_bak/`。zip 光影包目前不處理 |

改寫時另外處理兩件以前會產出壞檔的事：

- 少數模組 jar 內含同名重複檔案，改寫時以最後一筆為準去重，不再產出遊戲讀不動的 jar。
- JSON 的尾逗號一律容忍（遊戲的 GSON 讀得動，Python 的 `json` 不收）。真正寫壞的檔案會在 `outputs/run.log` 留一行，標明檔案與解析錯誤位置。

---

## 支援的 Minecraft 版本

1.16.2、1.16.5、1.17、1.17.1、1.18、1.18.2、1.19、1.19.2、1.19.4、1.20、1.20.1、1.20.2、1.20.4、1.20.6、1.21、1.21.1、1.21.3、1.21.4、1.21.5

---

## 輸出結構

```
<模組包資料夾>/
├── mods/                ← 翻譯後的 JAR（原位修改）
├── mods_bak/            ← 原始 JAR 備份
├── config/              ← 翻譯後的任務設定（原位修改）
├── quests_bak/          ← 原始任務設定備份
├── resourcepacks/       ← 翻譯後的資源包（原位修改）
├── resourcepacks_bak/   ← 原始資源包備份
├── shaderpacks/         ← 翻譯後的光影包（原位修改）
└── shaderpacks_bak/     ← 原始光影包備份

<專案根目錄>/
├── outputs/
│   ├── translation_cache.json     ← 翻譯快取，再次執行時重複使用
│   ├── translation_cache.json.journal ← 還沒併進快取檔的最新譯文，下次執行自動併入
│   ├── manual_translations.json   ← 手動補譯的譯文，下次翻譯優先沿用
│   ├── custom_glossary.json       ← 自訂用語（由 GUI「自訂用語…」寫入）
│   └── run.log                    ← 本次執行的完整紀錄，開啟程式時清空
└── Failed Items/                  ← 重試後仍失敗的字串，每次翻譯重寫
    ├── natural_text/              ← 一般句子，最值得手動補譯的一類
    ├── markup_or_book_text/       ← 指南書頁面與標記密集的字串
    ├── short_fragments/           ← 極短字串與只有格式引數的內容
    └── copy_or_skip_noise/        ← 識別字與本來就不必翻譯的字串
```

`outputs/` 底下的檔案都不會被自動更新覆蓋。

---

## 常見問題

**Q：ZIP 使用者要怎麼更新？**
- 開啟程式即可。如果 GitHub Release 有新版，更新視窗會出現，按 **自動更新**。
- updater 會保留使用者輸出與備份，但會重建 `.venv` 和本機後端設定，避免依賴衝突。
- Release ZIP 由 GitHub Actions 根據 `v1.6.1` 這類 tag 自動產生，且只接受本倉庫 `main` 分支上的 tag。
- LoRA 適配器不包在 ZIP 裡，而是 Release 的獨立附件，用到哪個模型才下載哪個；更新時已經下載的適配器會保留，不會重新下載。

**Q：Windows Defender 說 launcher 是病毒，擋著不讓執行。**
- 這是誤判。launcher 是一支未經數位簽章的小型執行檔，防毒軟體的機器學習模型有時會把這類檔案標記為威脅（v1.4.1 曾被誤判為 `Trojan:Win32/Suschil!rfn`）。
- v1.5.0 已針對誤判成因調整：launcher 不再透過 `cmd.exe` 啟動程式，並加上完整的版本與發行者中繼資料。
- 若仍被攔截：先用 Release 頁面附的 `.zip.sha256` 確認檔案沒被竄改，再到 Windows 安全性 → 病毒與威脅防護 → 保護歷程記錄選擇「允許」。也歡迎回報給 [Microsoft](https://www.microsoft.com/en-us/wdsi/filesubmission) 以便修正誤判。
- 不想用 launcher 的話，直接執行 `uv run python main.py` 效果完全相同。

**Q：啟動時出現 `OSError: [WinError -1073741795] Windows Error 0xc000001d`。**
- 這是舊版 CPU 後端的問題：`llama-cpp-python` 的 CPU wheel 是單一建置，在部分 CPU 上會執行到不支援的指令而崩潰。
- v1.5.0 起 CPU 後端改用 llama.cpp 官方預編譯 binary，內含 14 種指令集變體、啟動時自動挑選。
- 從舊版升上來的使用者請重新執行 `setup_windows.bat` 或 `./setup_unix.sh`，讓後端換成新的。

**Q：我要回報問題，該附上什麼？**
- `outputs/run.log`，GUI 裡點「執行紀錄」按鈕即可開啟。
- 該檔案記錄單次執行的每一條翻譯結果、每一次被拒絕的譯文與原因、以及完整的例外堆疊，沒有行數上限。
- 每次開啟程式時會清空，所以裡面永遠只有最近一次執行的內容。

**Q：某個詞的譯名我不滿意，怎麼改？**
- GUI 點「自訂用語…」，加上「英文原詞 → 繁中譯名」即可。自訂用語優先序高於內建的官方用語，可以直接覆蓋官方譯名。
- 譯名留空代表停用該詞條，讓模型自由翻譯。
- 設定存在 `outputs/custom_glossary.json`，自動更新不會清掉。

**Q：掃描找不到任何可翻譯的檔案。**
- 確認選擇的是正確的資料夾，應包含 `mods/` 或 `config/` 子資料夾。
- 若模組包已完全翻譯，所有字串都會被略過。
- 確認至少勾選了一個翻譯選項。

**Q：本機模型服務啟動失敗。**
- 重新執行 `setup_windows.bat` 或 `./setup_unix.sh`。
- 重新初始化前請先關閉翻譯器。Windows 上正在執行的 server 可能鎖住後端檔案。
- NVIDIA CUDA 後端需要 CUDA Toolkit 12.4 或更新版本。cuDNN 不需要。
- 如果 log 只顯示 tensor loading 或 `VirtualLock`/`mlock` warning，通常是模型仍在載入，或舊的後端命令啟用了 memory locking。請重新執行 setup；新產生的 Python 後端預設會關閉 memory locking。
- 查看 `.runtime/llama-server.log`，裡面會有真正的 server 錯誤。

**Q：模型檔案遺失。**
- 在 GUI 按「選擇模型…」：缺檔的模型會標示「（未下載）」，點一下即可重新下載（基礎模型與 LoRA 適配器一起補齊）。
- 若基礎模型一直下載失敗，可手動從 HuggingFace 下載（各模型的 repo 與檔名列在 `src/modpack_translator/model/catalog.py`），再把檔案路徑填進 `configs/model.yaml` 的 `base_gguf_path`。檔名必須與所選模型的檔名相同，否則會被忽略，避免基礎模型和 LoRA 配錯。

**Q：GPU 沒有被使用 / 翻譯速度很慢。**
- 重新執行初始化，並檢查 `.runtime/backend.json` 內選到的後端。
- 確認主視窗的「GPU 層數」是 `-1`（全部層卸載至 GPU）。若它是灰色的 0，表示裝的是 CPU 後端，請重新執行初始化腳本改用顯示卡。
- AMD 加速使用 AMD 官方預編譯的 `llama.cpp` binary，支援範圍以 Windows/Linux 為主。

**Q：部分字串回退為英文。**
- 這發生在模型輸出未通過驗證時：
  - 佔位符遺失（例如翻譯後少了 `{0}`）；
  - 格式引數變多（譯文多用了一個 `%s`，遊戲讀到會直接丟例外），模組原本就帶錯的既有譯文一樣會被擋下重寫；
  - 結構標記遺失，或換行被壓縮；
  - 漏譯：多子句原文若譯出的內容量明顯不足，會被判定整個子句被吃掉而退回原文。以 144,580 條模組出貨的既有中英對照實測，誤判率 0.022%；
  - 譯文裡根本沒有中文。
- 原文是單行時，模型自己加的換行會直接移除而不是判失敗；命中舊快取時也就地修正。
- 原文長到超出模型的 context（`n_ctx`）時，會改成依換行、格式標記或句子切段翻譯；切不開的那一條保留英文，不影響同一個檔案的其他字串。
- 在 GUI 中增加重試次數，或在 CLI 使用 `--retry N` 參數。
- 每一次拒絕的原因都寫在 `outputs/run.log`，失敗項目另外整理於 `Failed Items/`。
- GUI 會在翻譯結束後把失敗項目列出來讓您手動補譯，也可以匯出給線上大模型翻好再匯入。

**Q：翻譯結果輸出在哪裡？**
- **模組 JAR**：翻譯結果直接注入模組 `.jar` 檔案，原始 JAR 備份至 `mods_bak/`。
- **任務設定**：在英文源檔旁邊產生新的語言檔（如 `zh_tw.json`），原始檔備份至 `quests_bak/`。
- **翻譯快取**：儲存於 `outputs/translation_cache.json`，再次執行時自動重複使用。翻譯途中每翻好一條會先記進旁邊的 `.journal` 紀錄檔，程式被強制結束也不會遺失，下次執行時自動併回快取。
