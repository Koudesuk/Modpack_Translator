# Minecraft Modpack Translator v1.6.1

**Language / 語言：** English | [繁體中文](README_zh.md)

[![Downloads](https://img.shields.io/github/downloads/Koudesuk/Modpack_Translator/total?label=downloads&color=brightgreen)](https://github.com/Koudesuk/Modpack_Translator/releases)
[![Ko-fi](https://img.shields.io/badge/Support%20me%20on-Ko--fi-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/koudesuk)
[![Powered by OrcaRouter](https://img.shields.io/badge/Powered_by-OrcaRouter-2563eb)](https://www.orcarouter.ai/ref/ref_43a2c289f37ca6d89d99)

---

A tool that automatically translates Minecraft modpacks from English (`en_us`) to Traditional Chinese (`zh_tw`) — language files, quest books, and in-game guidebooks — using a fine-tuned GGUF model with LoRA adaptation. Supports both a graphical user interface and a command-line interface.

---

## What's New in v1.6.1

| Fix | Description |
|---|---|
| **"GPU 層數" (GPU layers) now takes effect** | The GPU layer count in the main window used to be ignored: the model server always used the value written at setup. It now applies from the next translation run without re-running setup, and is kept across auto-updates. When a model doesn't fit in GPU memory (e.g. 12B on a smaller GPU), lower it so the remaining layers run on the CPU. With the CPU backend installed, the control is greyed out at 0 |
| **The setup window stays open** | Double-clicking `setup_windows.bat` used to close the window the moment setup ended, so neither "初始化完成" nor any error could be read. The window now waits for a key press. Running it from a command prompt, or through auto-update, works as before |
| **OrcaRouter sign-in identifies the app** | "使用 OrcaRouter 登入" now sends this app's registered OrcaRouter App ID with the sign-in request |

## What's New in v1.6.0

| Feature | Description |
|---|---|
| **New Gemma 4 12B translation model** | Alongside the original Gemma 4 E4B, Google's quantization-aware-trained Gemma 4 12B QAT (Q4_0) is now available. On official Minecraft strings neither model was trained on, 12B translates more naturally (about 8 chrF points higher), at the cost of roughly 1.5× the time per string and about 8 GB of GPU memory (with everyday apps also using the GPU, a 12 GB+ GPU is recommended). See [Choosing a translation model](#choosing-a-translation-model) |
| **"選擇模型…" (Choose model)** | The LoRA adapter and base model fields in the main window are replaced by a single "選擇模型…" button: hover a model to see its pros and cons, click a model that isn't downloaded yet to download it, and switch once it's ready. The base model and LoRA adapter are paired automatically, so they can no longer be mismatched |
| **Cloud models (bring your own API key, you pay)** | "雲端模型" is now the last entry in "選擇模型…": translate through any OpenAI-compatible service with your own API key (left-click to switch to it, right-click for settings). OrcaRouter is recommended: one click signs you in and fetches an API key, and five recommended models are listed with their pros, cons and rough cost. The API key stays in the local `.env` and never goes into the run log. See "Cloud models" below |
| **Cloud batch translation** | Cloud services usually limit requests per minute and per day, so cloud models send 100 strings per request by default: a large pack with 165,000 strings to translate needs about 1,700 requests instead of 165,000. Every string is still checked on its own, and failures are retried together after the whole pack is done |
| **Cloud-only error handling** | Retries, fails just one string, or stops the run depending on the error; handles HTTP 429 / Retry-After automatically, with an optional requests-per-minute cap; turns off thinking on reasoning models; when a daily usage limit is hit, pauses and tells you when you can continue, with everything translated so far kept in the cache |
| **Pick the model during setup** | Setup first lists the models (with Traditional Chinese descriptions and a suggestion based on your GPU memory), downloads only the one you pick, and installs and tests the backend last. Auto-update shows no menu and keeps your last choice; if you only import translation packs, add `--skip-model-download` and no model is downloaded at all |
| **Models download on demand** | The LoRA adapters are no longer packed into the Release ZIP; each is a separate Release asset, downloaded only for the model you use and verified after download. Adding models no longer makes the ZIP bigger |
| **Translation cache per model** | Each model reuses only its own translations, so switching to 12B never picks up old E4B output; switching to a model with no cache yet first warns that translating will take longer. The existing cache belongs to E4B and needs no migration |
| **Official terms updated to 26.3** | The built-in official Traditional Chinese names grew from 1,945 to 2,241, covering up to the latest release, Minecraft 26.3 (e.g. Packed Ice = 積冰) |
| **One huge string no longer sinks a whole file** | A source string too long for the model's context is now translated in pieces split at line breaks, markup, or sentence ends; one that cannot be split stays in English while the rest of the file is translated as usual |
| **Much faster scanning and writing for large modpacks** | Each jar is opened once and rewritten once. On a modpack of about 370 mods with 2,131 files to translate, scanning dropped from 1–2 minutes to about 10 seconds, and writing changed from "rewrite the whole jar after every page" to one rewrite per jar (PneumaticCraft: 232 rewrites → 1). Importing translation packs benefits the most |
| **Nothing is lost if translation is killed midway** | Every string the model finishes is written to a journal on disk immediately. Whether the app is ended from Task Manager, the power goes out, or it crashes, the next run applies those strings from the cache without asking the model again. The cache file itself is now written to a temporary file and swapped in, so an interrupted save can no longer corrupt it |

---

## Prerequisites

| Requirement | Version | Notes |
|---|---|---|
| [Git](https://git-scm.com/downloads) | any | Required to clone the repo |
| [Git LFS](https://git-lfs.com) | any | Optional — fetches the LoRA adapters together with a clone; without it the app downloads them from the GitHub Release |
| [uv](https://docs.astral.sh/uv/) | latest | Installs and manages this project's Python runtime |
| GPU (optional) | NVIDIA CUDA or supported AMD ROCm | Strongly recommended; CPU works but is very slow |
| [CUDA Toolkit](https://developer.nvidia.com/cuda-downloads) | 12.4 or newer | **Required for NVIDIA CUDA backend**; Game Ready/Studio Driver alone is not enough. cuDNN is not required |
| Free disk space | ~6–8 GB | Downloaded for the model you pick: ~5 GB for E4B, ~7 GB for 12B (base model + LoRA adapter) |

---

## Installation

### Step 1 — Install uv

`uv` is a fast Python package manager. Install it once on your machine:

**Windows (PowerShell):**
```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

**macOS / Linux:**
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### Step 2 — Install Git LFS (optional)

The LoRA adapters are stored in Git LFS. With Git LFS installed before cloning, they come down with the clone; without it, setup or the GUI's "選擇模型…" (Choose model) downloads the adapter your chosen model needs from the GitHub Release. Users of the Release ZIP can skip this step.

**Windows:** Download the installer from [git-lfs.com](https://git-lfs.com), or:
```powershell
winget install GitHub.GitLFS
```

**macOS:**
```bash
brew install git-lfs
```

**Linux (Ubuntu/Debian):**
```bash
sudo apt install git-lfs
```

Then enable it once for your user account:
```bash
git lfs install
```

### Step 3 — Clone the repository

```bash
git clone <repository-url>
cd Modpack_Translator
```

With Git LFS installed, the clone also fetches the adapters in `adapter/` (~66 MB for E4B, ~131 MB for 12B). Without Git LFS you only get pointer files of a few hundred bytes; the app treats those as "not downloaded" and fetches the real files from the GitHub Release when needed. You can also run `git lfs pull` yourself.

### NVIDIA GPU users — Install CUDA Toolkit

If you want to use the CUDA backend, install **CUDA Toolkit 12.4 or newer** before running setup:

```text
https://developer.nvidia.com/cuda-downloads
```

The NVIDIA Game Ready/Studio Driver provides the driver library, but this project's CUDA `llama-cpp-python` wheel also needs CUDA runtime/cuBLAS libraries such as `cudart64_12.dll` and `cublas64_12.dll` on Windows. The setup script checks for these libraries and prints a clear error if they are missing.

cuDNN is **not** required.

### Step 4 — Run the backend setup

The setup script installs uv-managed CPython 3.12, creates `.venv/`, and then:

1. **Lets you choose the translation model** — it lists the available models with their translation quality, speed, recommended GPU memory, and pros and cons, and suggests one based on the GPU memory it detects. Type a number and press Enter. Pressing Enter alone picks the suggested model on a first install; when you rerun setup later (or upgrade from an older version that already has a model), it keeps the current model.
2. **Downloads the chosen model only** — the base model from HuggingFace and the LoRA adapter from the GitHub Release; files already on disk are skipped.
3. **Detects your hardware, installs and validates the local inference backend**, and writes `.runtime/backend.json`.

Users do not need to install Python separately. To switch models later you don't need to re-run setup — use "選擇模型…" in the GUI, see [Choosing a translation model](#choosing-a-translation-model). Auto-update re-runs setup in the background; it shows no menu then and keeps the model you chose last.

> **Only importing a friend's translation pack?** Run `setup_windows.bat --skip-model-download` (macOS / Linux: `./setup_unix.sh --skip-model-download`) and no model is downloaded at all. Importing never uses the model — see [Sharing translations](#sharing-translations). If you later want to translate yourself, download a model from "選擇模型…".

**Windows:**
```bat
setup_windows.bat
```

After setup, Windows builds a versioned launcher such as `模組包翻譯器v1.6.1.exe` in the project folder. Double-click it to start the app without opening a terminal. If the launcher is missing, run setup again or build it manually:

```bat
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_windows_launcher.ps1
```

**macOS / Linux:**
```bash
./setup_unix.sh
```

Hardware selection is automatic:

| Hardware | Backend |
|---|---|
| NVIDIA | CUDA `llama-cpp-python[server]` wheel |
| AMD Windows/Linux | AMD prebuilt `llama.cpp` / `llama-server` binary |
| CPU only | llama.cpp's official prebuilt `llama-server` binary (Windows/Linux) |

As of v1.5.0 the CPU backend uses llama.cpp's official binary instead of the `llama-cpp-python[server]` CPU wheel. That wheel ships a single `ggml-cpu.dll` build which executes unsupported instructions on some CPUs and crashes (`0xc000001d`); the official binary ships 14 instruction-set variants and picks one at startup based on the actual CPU.

Close the app before re-running setup. On Windows, a running local model server can lock `.dll` files and prevent backend replacement.

---

## Backend Setup Overrides

Auto-detection should be enough for normal users. To force a backend:

**Windows:**
```bat
setup_windows.bat --backend cuda
setup_windows.bat --backend amd
setup_windows.bat --backend cpu
```

**macOS / Linux:**
```bash
./setup_unix.sh --backend cuda
./setup_unix.sh --backend amd
./setup_unix.sh --backend cpu
```

You can also pick the translation model directly (no menu), or skip the model download:

```bat
setup_windows.bat --model gemma4-e4b
setup_windows.bat --model gemma4-12b-qat
setup_windows.bat --skip-model-download
```

The application talks to the model through an OpenAI-compatible local HTTP API. You can also start your own compatible server and set `LLAMA_SERVER_URL`, for example `http://127.0.0.1:8080/v1`.

Switch the translation model with "選擇模型…" in the GUI — no setup re-run needed. The context size (`n_ctx`) in `configs/model.yaml` is read each time the model server starts, so a change takes effect on the next translation run. The same goes for "GPU 層數" (GPU layers) in the main window: lower it when the model doesn't fit in GPU memory, and the next run puts only that many layers on the GPU. Only a backend type change requires re-running setup so `.runtime/backend.json` is regenerated.

---

## Configuration Files

### `configs/model.yaml`

```yaml
model:
  provider: "local"      # local = on-device model; openai_compatible = cloud model (a choice made in the GUI takes precedence)
  base_gguf_path: ""     # Fallback if the download fails: a manually downloaded base model (file name must match the chosen model)
  lora_scale: 1.0
  n_gpu_layers: -1       # Default written by setup (-1 = all GPU, 0 = CPU only); "GPU 層數" in the GUI overrides it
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
  remote:                # used when provider is openai_compatible
    base_url: "https://api.orcarouter.ai/v1"   # OrcaRouter by default; any OpenAI-compatible endpoint works
    model: ""
    api_key_env: "MODPACK_TRANSLATOR_API_KEY"
    timeout: 120
    max_concurrency: 4
    max_retries: 8
    batch_size: 100
    rpm: 0
```

Which base model and LoRA adapter to use is not set here; it is decided by "選擇模型…" or the setup script (the choice is stored in `.runtime/selected_model.json`). The list of available models lives in `src/modpack_translator/model/catalog.py`; adding a model means adding one entry there.

#### Cloud models (bring your own API key; you pay for usage)

[OrcaRouter](https://www.orcarouter.ai/ref/ref_43a2c289f37ca6d89d99) is the recommended provider: one API key gives you hundreds of models through an OpenAI-compatible API, and the settings dialog can fetch the key for you with one click. The endpoint is not locked; you can switch to any OpenAI-compatible service.

1. Click "選擇模型…" and **right-click** "雲端模型" (cloud model) at the bottom of the list to open its settings.
   - Click "**使用 OrcaRouter 登入並取得 API Key**" (sign in with OrcaRouter). Your browser opens OrcaRouter's consent page. Sign in (or sign up) and click Approve, and the translator receives and stores the API key automatically. The consent page is valid for 10 minutes. You can also create a key on the OrcaRouter website and paste it in.
   - The endpoint defaults to `https://api.orcarouter.ai/v1` and can be changed.
   - Pick a model from the recommended list (hover over a model in the list to see its pros, cons, and cost) or type any other model name. There is no default model.
   - You can also set Max Concurrency and Max Retries.
2. **Left-click** "雲端模型" to switch to it. If the settings are still incomplete (for example on first use), left-clicking opens the settings first and switches once they are saved.

The recommended models are suggestions, not a restriction. Prices are OrcaRouter's list prices as of 2026-12, per million tokens. The cost per 10,000 strings is a generous rough estimate for the default batch translation, assuming about 50 input and 30 output tokens per string, and excludes reasoning tokens. With one string per request the system prompt is resent for every string, which costs about 3.5 times as much.

| Model | Input / output price | Rough cost per 10k strings | Notes |
|---|---|---|---|
| `google/gemini-4-carbon` | US$4 / US$20 | about US$8 | Large multimodal model; thinks first (set to low) |
| `anthropic/claude-opus-5.5` | US$4 / US$20 | about US$8 | Flagship model; reasoning off |
| `anthropic/claude-sonnet-5.5` | US$2 / US$10 | about US$4 + reasoning | Reasoning cannot be turned off (set to low), so the real cost is higher |
| `google/gemini-3.8-flash` | US$0.75 / US$3.75 | about US$1.5 | Cheapest, speed-oriented; thinks first (set to low) |
| `openai/gpt-6.1-terra` | US$1 / US$5 | about US$2 | Reasoning can be fully off; does not accept temperature |

Settings are stored in `.env` in the project root. That file is gitignored and kept by auto-update. The OrcaRouter API key is stored as `ORCA_KEY` and keys for other endpoints as `MODPACK_TRANSLATOR_API_KEY`, so switching between them does not require re-entering a key. The API key never goes into the run log: any occurrence of it in the log or the on-screen output is masked. Only the endpoint, model name, concurrency, retry count, batch size and RPM are recorded. Each cloud model has its own translation cache. Caching, the glossary, placeholder validation, retries, and failed items work the same as with the local model.

- **Max Concurrency** (default 4, range 1–32) is how many translation requests are in flight at once. A higher value is faster but more likely to hit the provider's rate limit. The local model always translates one string at a time and ignores this setting.
- **Max Retries** (default 8, range 0–20) is how many times one string is retried after a transient error. The wait before each retry is 2, 4, 8, … seconds, up to 60 seconds.
- **Batch Size** (default 100, range 1–500) is how many strings go into one request. Cloud services usually limit you by request count (free models often allow about 10 requests a minute and 50 a day), not by context length. So the app first collects every untranslated string in the pack, removes duplicates, and sends them in batches in their original order (strings from the same mod stay together, which gives the model context). Results go into the cache, and the normal file-by-file pass then picks them up. For a large pack with 217,000 strings, about 165,000 unique strings need the model: one request per string would take 165,000 requests, while batches of 100 take about 1,700. Batching does not lower the bar:
  - Every string in a reply goes through exactly the same checks as a single translation (placeholders, formatting codes, line breaks, completeness, glossary). Nothing that fails reaches the cache or the files.
  - Strings that fail are set aside and retried together in batches after the whole pack is done, with temperature raised 0.2 → 0.5 → 0.7. A string the model copies unchanged stays in English and is not retried, as before. Long texts that fail every round are split and translated piece by piece as before; anything else goes into Failed Items.
  - If a whole batch is unusable (rejected, cut off, or not JSON), it is split in half and resent, which isolates the bad string instead of losing the batch.
  - Long texts such as guide pages get smaller batches automatically (at most about 8,000 source characters per batch).
  - The startup test sends a two-string batch. If the model does not answer in the batch format, the app falls back to one string per request. Setting the batch size to 1 does the same. The local model always translates one string at a time.
- **RPM** (default unlimited) is the most requests to send per minute. Enter your provider's rate limit and the app queues requests itself instead of hitting HTTP 429 and wasting requests.
- **Usage limits**: if the service asks for a wait longer than 10 minutes (for example, the daily request quota is used up), translation pauses and a notice says roughly when you can continue. The taskbar icon also flashes if the window is in the background. Everything translated so far is in the cache, so pressing Start Translation after that time only sends what is left.
- **HTTP 429 / Retry-After handling**: when the service returns 429 or sends a `Retry-After` / `retry-after-ms` header, the app waits as long as the service asks, and **all in-flight requests pause together** instead of each hitting the limit again. If the service asks for a wait longer than 10 minutes (for example, a daily quota is used up), the whole run stops.
- **Thinking is turned off automatically**: reasoning tokens count toward `max_tokens` and are billed as output, so a model that spends its budget thinking never writes the translation. The startup test request also turns thinking off. Recommended models use their own verified parameters. For any other model the app tries `reasoning_effort: "none"`, `thinking: {"type": "disabled"}`, `reasoning: {"enabled": false}` and `chat_template_kwargs: {"enable_thinking": false}` in that order, and keeps the first one the service accepts that actually stops the thinking (at most 4 extra tiny requests per run). If thinking cannot be turned off, `max_tokens` is raised to 4096 so the translation still fits. If a model only starts thinking mid-run and a string gets cut off, the limit is raised and that string is resent. Thinking content, including `<think>…</think>` written into the reply, never ends up in a translation. The run log records which parameter was used and whether thinking was detected.

Before translating, the app sends one very short test request. If the endpoint, API key, or model name is wrong, it stops right away and explains why. API errors during translation have cloud-only handling, and every error is written to the run log:

| Error | Handling |
|---|---|
| Network drop, timeout, rate limit (HTTP 429), server error (HTTP 5xx) | Resend the same string after a wait, up to Max Retries times (see above). If it still fails, the whole run stops |
| Invalid API key (401), no credit (402, or 429 `insufficient_quota`), no permission (403), model not found (404) | The whole run stops immediately |
| The service rejects this one string (HTTP 400 etc.), a content filter blocks it, or the output is cut off at `max_tokens` | Only this string fails. It goes into Failed Items and translation continues with the next string |

When a run stops, everything translated so far is in the cache and files already processed are written back to the modpack. (If it stops during batch translation, nothing has been written to the modpack yet in that run, and Failed Items keeps its previous contents.) Once the problem is fixed, click "繼續" (continue) to resume from the cache. Without the GUI, set `provider: "openai_compatible"` and `remote` in `configs/model.yaml`, then put the API key in the environment variable named by `remote.api_key_env` (or in `.env`).

### `configs/paths.yaml`

```yaml
paths:
  output_root: "outputs"
  resource_pack_dir: "outputs/resource_packs"
  translation_cache: "outputs/translation_cache.json"
```

### `configs/languages/zh_tw.yaml`

Contains the language code, display name, and system prompt for the translation model. Do not modify unless you are adding support for a different target language.

---

## GUI Usage

Launch the graphical interface:

```bash
uv run python main.py
```

On Windows, users can also double-click the versioned launcher EXE, such as `模組包翻譯器v1.6.1.exe`. It checks that setup has been run, launches `uv run python main.py` in the background, and writes launcher errors to `.runtime/launcher.log`.

On startup, the app checks the latest GitHub Release in the background. If a newer release package is available, it shows an update dialog; if there is no update, it shows nothing. Auto-update downloads the release ZIP, verifies its SHA256 file when present, applies the new source files, removes the old `.venv` and stale local backend runtime files, runs setup again, and then restarts the app.

**Step-by-step workflow:**

1. **Modpack Folder** — Click "瀏覽…" to select your modpack instance directory (the folder containing `mods/`, `config/`, etc.).
2. **翻譯模型 (Translation model)** — Shows the model in use. Click "選擇模型…" to switch to or download another model; the base model and LoRA adapter are paired automatically — see [Choosing a translation model](#choosing-a-translation-model).
3. **Options** — Check "翻譯模組 (.jar)" and/or "翻譯任務書". Set retry count (default: 3).
4. **Scan** — Click "🔍 掃描模組包". The result panel shows the number of targets and sample strings.
5. **Translate** — Click "▶ 開始翻譯". The progress bar shows percentage, speed, elapsed time, and ETA.
6. **Done** — When complete, the progress bar turns green and the button shows "✓ 完成".

**Other buttons:**

| Button | Purpose |
|---|---|
| **自訂用語…** (Custom terms) | Pin a fixed translation for an English term — see [Glossary and custom terms](#glossary-and-custom-terms) |
| **失敗項目…** (Failed items) | Reopen the manual correction dialog — see [Failed items and manual correction](#failed-items-and-manual-correction) |
| **匯出翻譯…** / **匯入翻譯…** (Export / Import) | Pack your translations for friends, or apply a pack a friend sent you — see [Sharing translations](#sharing-translations) |
| **執行紀錄** (Run log) | Open `outputs/run.log` — see [Run log](#run-log) |

### Choosing a translation model

The "翻譯模型" (Translation model) row in the main window shows the model in use. Click "選擇模型…" (Choose model) to open the model list:

- Hover a model to see its translation quality, speed, recommended GPU memory, and pros and cons.
- A model marked "（未下載）" (not downloaded) asks whether to download it (base model + LoRA adapter) when you click it. Progress is shown in the dialog; you can cancel, and the next download resumes where it stopped.
- Select a downloaded model and click "使用此模型" (Use this model), or double-click it, to switch. The base model and LoRA adapter are paired automatically — no files to pick.
- The translation cache is kept per model. Switching to a model that has never translated anything first shows a reminder: every string that needs translating will be translated from scratch by that model, so a full modpack takes longer. Chinese already written into a modpack is never re-translated, and switching back keeps the other model's cache intact. "匯出翻譯…" / "匯入翻譯…" (export / import) also work on the selected model's cache.

| Model | Quality | Time per string | GPU memory | Best for |
|---|---|---|---|---|
| Gemma 4 E4B-it (Q4_K_M, default) | Good | ~0.7–0.9 s | ~3.5 GB (6 GB+ recommended) | Most PCs, smaller GPUs, no dedicated GPU |
| Gemma 4 12B QAT-it (Q4_0) | Better | ~1.0–1.5 s | ~8 GB (12 GB+ recommended) | 12 GB+ GPUs, more natural translations |

> Measured on an RTX 4070 SUPER at `n_ctx` 2048. Quality was scored against official translations of Minecraft strings neither model was trained on: 12B scores about 8 chrF points higher. On markup-heavy strings 12B leaves about 5% untranslated (listed under failed items for manual correction). A larger `n_ctx` only uses more GPU memory and changes neither speed nor quality; the longest single string tested used about 1,200 tokens including the system prompt, so 2048 is enough.

### Glossary and custom terms

The app ships **2,241 official Traditional Chinese Minecraft terms** (taken from the official language files of 1.16.2 through the latest release, 26.3; where versions disagree, the newest wins), used at three points so the result stays consistent:

- When the whole source string matches a term, the translation is taken directly without invoking the model. This is the single biggest time saving, and it makes every vanilla name exactly right.
- For longer sentences, matching terms are appended to the prompt so the model keeps the official wording.
- Any English term the model leaves behind is substituted afterwards.

Term matching for prompt hints is case-insensitive, so a source writing `saturation value` still receives the `Saturation` entry; the final substitution stays case-sensitive so identifiers are never damaged.

"自訂用語…" pins your own translation for an English term. Priority is **custom > mod name > official glossary**, so a custom entry can override an official name; leaving a translation blank disables that term and lets the model translate it freely. Custom terms are stored in `outputs/custom_glossary.json`, which auto-update never clears, and they apply to the CLI as well.

### Failed items and manual correction

Strings that could not be translated after all retries are written to `Failed Items/`, grouped by why they are hard (`natural_text`, `markup_or_book_text`, `short_fragments`, `copy_or_skip_noise`). Report filenames are short and unique, so reports work even when the app or the modpack sits in a deeply nested folder; the full source target is named inside each report. If no items fail, the folder is not created.

When translation finishes with failures, the app lists every one of them so you can fill in translations by hand; clicking "套用" writes them straight back into the modpack. Corrections are stored in `outputs/manual_translations.json` and take priority on later runs, so the model never overwrites them. The "失敗項目…" button reopens the dialog as long as the app is still open and the modpack folder has not changed.

For long lists, use the export/import buttons at the top right of the dialog instead of typing:

1. **匯出失敗項目** writes the whole list to JSON (default folder: `Failed Items/`). The file carries the rules the model has to follow: keep `id`, `source`, `key` and `en_us` untouched; keep placeholders such as `%s`, `%1$s`, `{0}`, `\n`, `§a`, `$(...)`, `[text](link)` and `<tag>` intact; keep the same number of lines; use official Minecraft Traditional Chinese names; leave `zh_tw` empty for anything that should not be translated.
2. Hand the file to any online model (GPT, Claude, Grok, Gemini …) and ask it to fill in `zh_tw` only.
3. **匯入翻譯完成之失敗項目** reads the result back into the table. Nothing is written to the modpack at this point — review the rows, edit them directly in the table where needed, then press "套用".

**Original files are always backed up:**
- Mod JARs → `mods_bak/`
- Quest configs → `quests_bak/`
- Resource packs → `resourcepacks_bak/`
- Shader packs → `shaderpacks_bak/`
- Data pack files edited in place → `data_bak/`

> Manual correction is GUI-only; the CLI does not read `outputs/manual_translations.json`. Custom glossary terms (`outputs/custom_glossary.json`) apply to both interfaces.

### Sharing translations

When a group of friends plays the same modpack, not everyone has to run the translation:

1. **The translator** — Translate as usual, then click "匯出翻譯…" to save a single zip translation pack (the Desktop is suggested) and send it to your friends.
2. **Everyone else** — Select your own modpack folder, click "匯入翻譯…", and pick that zip (no need to unzip it). The app shows where the pack came from and how many entries it holds; after you confirm, it scans your modpack and writes the translations in.

> **About the model files**: if you only import packs from friends and never translate yourself, run setup with `--skip-model-download` and no model is downloaded (see [Step 4](#step-4--run-the-backend-setup)). A model you already downloaded can be deleted without affecting imports:
>
> - Windows: `models--unsloth--gemma-4-E4B-it-GGUF` (E4B) or `models--google--gemma-4-12B-it-qat-q4_0-gguf` (12B) under `%USERPROFILE%\.cache\huggingface\hub\` (paste the path straight into the File Explorer address bar)
> - macOS / Linux: the same folders under `~/.cache/huggingface/hub/`
>
> Auto-update re-runs setup, which downloads the chosen model again if it is missing; you can delete it again after the update. If you later want to translate yourself, click the model in "選擇模型…" to download it again.

- Importing never starts the translation model and needs no GPU. A PC that has never run a translation can import directly.
- A pack holds the translation memory (the contents of `outputs/translation_cache.json` and `outputs/manual_translations.json`), not translated files. The importer decides where every string goes from its own modpack, so no file type can be missed and jar file names don't have to match.
- It works best when both sides run the same modpack version; a different version only means fewer matches, never broken files. Text that is already Chinese is not overwritten, and originals are backed up to the locations listed above.
- The pack's entries are merged into your local cache — only filling gaps, never replacing existing entries — so your own later runs reuse them too.
- Strings the pack doesn't cover stay English. After the import, use "失敗項目…" to fill them by hand, or rescan and click "▶ 開始翻譯" to finish them with your local model.
- A pack contains the whole translation cache of that PC; if it has translated several modpacks, their entries come along too. This doesn't affect the result.
- Each jar is rewritten only once. On a modpack of about 370 mods, scanning takes about 10 seconds and writing about 1.5 minutes; the first import also spends time backing up the original files.

### Run log

`outputs/run.log` records every translation result and every rejection reason for a single run, with no line limit. Files that are genuinely broken are named there together with the parse error instead of being skipped in silence. The log is cleared each time the app starts, so it always describes the most recent run only. Attach this file when reporting an issue.

---

## CLI Usage

```bash
uv run python scripts/translate_modpack.py --modpack <path> [options]
```

The CLI uses the translation model chosen in setup or in the GUI's "選擇模型…".

### Options

| Flag | Default | Description |
|---|---|---|
| `--modpack PATH` | (required) | Path to the modpack instance folder |
| `--language FILE` | `configs/languages/zh_tw.yaml` | Language config file |
| `--model-config FILE` | `configs/model.yaml` | Model config file |
| `--paths-config FILE` | `configs/paths.yaml` | Paths config file |
| `--dry-run` | false | Scan only, no translation |
| `--skip-mods` | false | Skip mod JAR scanning |
| `--skip-quests` | false | Skip quest config scanning |
| `--max-steps N` | -1 (all) | Limit to first N targets (for testing) |
| `--retry N` | 0 | Retry count per string when postprocessor rejects output |

### Examples

```bash
# Dry run to preview what will be translated
uv run python scripts/translate_modpack.py --modpack "C:/CurseForge/Instances/ATM10" --dry-run

# Full translation with 3 retries per failed string
uv run python scripts/translate_modpack.py --modpack "C:/CurseForge/Instances/ATM10" --retry 3

# Translate quest files only
uv run python scripts/translate_modpack.py --modpack "C:/CurseForge/Instances/ATM10" --skip-mods --retry 2
```

The CLI runs the same pipeline as the GUI:

- The official glossary and `outputs/custom_glossary.json` are applied exactly the same way.
- Output validation is identical — placeholders, format-argument count, structural markup, line breaks, dropped clauses. Rejected strings are retried up to `--retry N` times, then fall back to English and are collected in `Failed Items/`.
- The run log is shared: every run clears and rewrites `outputs/run.log`.
- Manual correction is GUI-only. The CLI neither shows the correction dialog nor reads `outputs/manual_translations.json`, so run the GUI once if you want to fix the failed items.

---

## Supported File Formats

| Format Key | Extension | Description |
|---|---|---|
| `json_lang` | `.json` | Standard mod language file (`assets/<mod>/lang/en_us.json`); resource pack overrides use the same format |
| `legacy_lang` | `.lang` | Pre-1.13 mod language file (`en_us.lang`); shader pack `shaders/lang/` uses the same format |
| `patchouli_json` | `.json` | Patchouli guidebook pages |
| `guideme_md` | `.md` | GuideME in-game guide pages (AE2 — press G in game — Powah, etc.). JSX component tags and links are preserved verbatim |
| `citadel_txt` | `.txt` | Citadel guidebook pages (Alex's Mobs, Alex's Caves, etc.). Chinese has no spaces for the renderer to break on, so the output is wrapped following the convention of each mod's own official translation, keeping text inside the page |
| `ftbq_snbt` | `.snbt` | FTB Quests language files |
| `ftbq_inline_snbt` | `.snbt` | FTB Quests direct text fields in quest files |
| `heracles_snbt` | `.snbt` | Heracles (Odyssey Quests) language files |
| `heracles_inline_snbt` | `.snbt` | Heracles inline text fields |
| `bq_lang` | `.lang` | Better Questing language format (1.12) |
| `kubejs_json` | `.json` | KubeJS script translation files |
| `apoli_power` | `.json` | Origins/Apoli power and origin definitions (`data/<ns>/powers`, `data/<ns>/origins`) whose `name`/`description` are written as literal text instead of lang keys. Condition, action and modifier subtrees are never touched — the `name` in there is an identifier such as a damage type, and translating it breaks the power silently |

### Scan Scope

| Location | Handling |
|---|---|
| `mods/*.jar` | Translations injected back into the JAR; originals backed up to `mods_bak/` |
| `config/`, `kubejs/` | Written in place; originals backed up to `quests_bak/` |
| `datapacks/`, `config/openloader/`, `global_packs/` | Power definitions in folder-based data packs are written in place; originals backed up to `data_bak/`. ZIP data packs are not handled |
| `resourcepacks/` | ZIP packs are injected back into the ZIP, folder packs are written in place; originals backed up to `resourcepacks_bak/`. These packs add or override GUI text with keys that exist in no mod JAR, so without scanning them those strings stay English forever |
| `shaderpacks/` | `shaders/lang/` of folder-based packs is written in place; originals backed up to `shaderpacks_bak/`. ZIP shader packs are not handled |

Two things that used to produce broken output are handled while rewriting:

- A few mod JARs contain duplicate entries for the same path. Rewrites de-duplicate them (last entry wins) instead of producing a JAR the game cannot read.
- Trailing commas are accepted in JSON everywhere — the game's GSON reader tolerates them, Python's `json` does not. Files that are genuinely broken get a line in `outputs/run.log` naming the file and the parse error.

---

## Supported Minecraft Versions

1.16.2, 1.16.5, 1.17, 1.17.1, 1.18, 1.18.2, 1.19, 1.19.2, 1.19.4, 1.20, 1.20.1, 1.20.2, 1.20.4, 1.20.6, 1.21, 1.21.1, 1.21.3, 1.21.4, 1.21.5

---

## Output Structure

```
<modpack-folder>/
├── mods/                ← translated JARs (in-place)
├── mods_bak/            ← original JAR backups
├── config/              ← translated quest configs (in-place)
├── quests_bak/          ← original quest config backups
├── resourcepacks/       ← translated resource packs (in-place)
├── resourcepacks_bak/   ← original resource pack backups
├── shaderpacks/         ← translated shader packs (in-place)
└── shaderpacks_bak/     ← original shader pack backups

<project-root>/
├── outputs/
│   ├── translation_cache.json     ← reused on subsequent runs
│   ├── translation_cache.json.journal ← newest translations not yet merged into the cache; merged on the next run
│   ├── manual_translations.json   ← manual corrections, applied first on later runs
│   ├── custom_glossary.json       ← custom terms (written by the GUI's "自訂用語…")
│   └── run.log                    ← full log of this run, cleared when the app starts
└── Failed Items/                  ← strings that failed after all retries; rewritten every run
    ├── natural_text/              ← ordinary sentences — the ones worth correcting by hand
    ├── markup_or_book_text/       ← guidebook pages and markup-heavy strings
    ├── short_fragments/           ← very short strings and bare format arguments
    └── copy_or_skip_noise/        ← identifiers and strings that need no translation
```

Nothing under `outputs/` is ever overwritten by auto-update.

---

## FAQ

**Q: How do ZIP users update the app?**
- Open the app. If a newer GitHub Release exists, click **Auto update** in the update dialog.
- The updater preserves user outputs and backups, but rebuilds `.venv` and the local backend setup to avoid dependency conflicts.
- Release ZIPs are generated by GitHub Actions from tags such as `v1.6.1`, and only from tags on this repository's `main` branch.
- The LoRA adapters are not inside the ZIP; each is a separate Release asset, downloaded only for the model you use. Adapters you already downloaded are kept across updates.

**Q: Windows Defender flags the launcher as malware and blocks it.**
- This is a false positive. The launcher is a small, unsigned executable, and antivirus machine-learning models sometimes flag such files (v1.4.1 was misidentified as `Trojan:Win32/Suschil!rfn`).
- v1.5.0 addresses the causes: the launcher no longer starts the app through `cmd.exe`, and it carries full version and publisher metadata.
- If it is still blocked: verify the download against the `.zip.sha256` file attached to the Release page, then go to Windows Security → Virus & threat protection → Protection history and choose "Allow". Reporting the file to [Microsoft](https://www.microsoft.com/en-us/wdsi/filesubmission) helps get the false positive corrected.
- You can skip the launcher entirely and run `uv run python main.py` instead — the result is identical.

**Q: Startup fails with `OSError: [WinError -1073741795] Windows Error 0xc000001d`.**
- This came from the old CPU backend: the `llama-cpp-python` CPU wheel is a single build that executes unsupported instructions on some CPUs and crashes.
- As of v1.5.0 the CPU backend uses llama.cpp's official prebuilt binary, which ships 14 instruction-set variants and selects one automatically at startup.
- If you upgraded from an older version, re-run `setup_windows.bat` or `./setup_unix.sh` so the backend is replaced.

**Q: What should I attach when reporting a problem?**
- `outputs/run.log` — click the "執行紀錄" button in the GUI to open it.
- It records every translation result, every rejected translation with its reason, and full exception tracebacks for a single run, with no line limit.
- It is cleared each time the app starts, so it only ever contains the most recent run.

**Q: I don't like how a particular term was translated. Can I change it?**
- Click "自訂用語…" in the GUI and add an English term with your preferred translation. Custom terms take priority over the built-in official glossary, so they override official names.
- Leaving the translation blank disables that term and lets the model translate it freely.
- Settings are stored in `outputs/custom_glossary.json`, which auto-update never clears.

**Q: Scan finds 0 translatable files.**
- Make sure you selected the correct folder. It should be the instance root containing `mods/` or `config/`.
- If the modpack was already translated, all strings will be skipped.
- Check that at least one translation option is checked.

**Q: Local model server fails to start.**
- Re-run `setup_windows.bat` or `./setup_unix.sh`.
- Close the app before re-running setup. A running server can lock backend files on Windows.
- For NVIDIA CUDA backend, install CUDA Toolkit 12.4 or newer. cuDNN is not required.
- If the log only shows tensor loading or a `VirtualLock`/`mlock` warning, the model is usually still loading or an old backend command enabled memory locking. Re-run setup; generated Python backends disable memory locking by default.
- Check `.runtime/llama-server.log` for the real server error.

**Q: Model files are missing.**
- Click "選擇模型…" in the GUI: a model with missing files is marked "（未下載）" (not downloaded); click it to download the base model and LoRA adapter again.
- If the base model download keeps failing, download it manually from HuggingFace (each model's repo and file name are listed in `src/modpack_translator/model/catalog.py`) and put the file path in `base_gguf_path` in `configs/model.yaml`. The file name must match the chosen model's file name, otherwise it is ignored — that keeps a base model from being paired with the wrong LoRA.

**Q: GPU is not being used / translation is slow.**
- Run setup again and check the selected backend in `.runtime/backend.json`.
- Make sure "GPU 層數" (GPU layers) in the main window is `-1` (all layers on the GPU). If it is greyed out at 0, the CPU backend is installed: run setup again to switch to the GPU.
- AMD acceleration uses AMD's prebuilt `llama.cpp` binaries on supported Windows/Linux systems.

**Q: Some strings fall back to English.**
- This happens when the model output fails validation:
  - a missing placeholder (e.g. `{0}` dropped from the translation);
  - a higher format-argument count than the source — an extra `%s` makes the game throw when it reads that string, so this is rejected even for translations the mod shipped itself;
  - missing structural markup, or collapsed line breaks;
  - a dropped clause: output drastically shorter than a multi-clause source is rejected instead of passing every structural check. Measured against 144,580 shipped en→zh pairs, the false-positive rate is 0.022%;
  - no Chinese at all in the output.
- Line breaks the model adds on its own are removed rather than rejected when the source is a single line; cached entries are repaired in place on reuse.
- A source string too long for the model's context (`n_ctx`) is translated in pieces split at line breaks, markup, or sentence ends instead; one that cannot be split stays in English without affecting the other strings in the same file.
- Increase the retry count in the GUI or with `--retry N` on the CLI.
- Every rejection reason is written to `outputs/run.log`; failed items are additionally collected in `Failed Items/`.
- The GUI lists failed items after translation so you can fill them in by hand, or export them for an online model and import the result back.

**Q: Where is the translated output?**
- **Mod JARs**: Translations are injected directly into the mod `.jar` files. Original JARs are backed up to `mods_bak/`.
- **Quest configs**: A new language file (e.g., `zh_tw.json`) is written next to the English source. Originals are backed up to `quests_bak/`.
- **Translation cache**: Stored at `outputs/translation_cache.json` for reuse on subsequent runs. While translating, every finished string is first recorded in the `.journal` file next to it, so nothing is lost if the app is killed; the next run merges it back into the cache.
