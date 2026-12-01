from __future__ import annotations

import re

from modpack_translator.pipeline.preprocessor import decode, strip_preamble

_PH_RE = re.compile(r"\{(\d+)\}")

# 軟性 token：Minecraft 色碼 / 格式碼（裝飾性，遺失不影響結構正確性）
# 例如：&b &r &6 §c §r &k &l &m &n &o
_SOFT_TOKEN_RE = re.compile(r"^[&§][0-9a-fklmnorA-FKLMNOR]$")


def inspect_output(raw_translation: str, source_text: str, tokens: list[str]) -> tuple[str, str | None]:
    """清理並驗證模型輸出，回傳 (還原過 token 的模型輸出, 不合格的原因；合格為 None)。

    採用分層驗證（tiered validation）：
    - 硬性 token（格式字串 %1$s、結構佔位符 {key}、\\n 等）遺失 → 不合格
    - 軟性 token（色碼 &b、§c 等）遺失 → 仍接受翻譯（文字正確，只是少色彩標記）

    不合格時也把模型輸出交回去：紀錄檔要看得出模型到底寫了什麼、少了哪個標記，
    才分得清是模型的問題還是編碼方式的問題。
    """
    text = strip_preamble(raw_translation)
    text = decode(text, tokens)

    # decode 後仍有越界的 {N}：模型自己生出了原文沒有的佔位符
    extra = sorted({int(m.group(1)) for m in _PH_RE.finditer(text)} - set(range(len(tokens))))
    if extra:
        return text, "模型輸出未通過後處理：多了原文沒有的佔位符 " + "、".join(
            f"{{{i}}}" for i in extra[:4])

    # 分層驗證：只有硬性 token 遺失才拒絕翻譯
    missing = [t for t in tokens if t not in text and not _SOFT_TOKEN_RE.match(t)]
    if missing:
        return text, "模型輸出未通過後處理：結構標記遺失 " + "、".join(
            repr(t) for t in missing[:4])

    return normalize_line_shape(text, source_text), None


_CJK = "㐀-鿿"
_CJK_JOIN_RE = re.compile(rf"(?<=[{_CJK}])[ \t]*\n+[ \t]*(?=[{_CJK}])")
_ANY_NEWLINE_RE = re.compile(r"[ \t]*\n+[ \t]*")


def normalize_line_shape(text: str, source_text: str) -> str:
    """原文是單行時，把模型自己加的換行拿掉。

    Origins 能力面板、物品 tooltip 這些地方本來就會自動折行，多出來的換行只會讓
    同一份清單忽寬忽窄。原文本來就有換行的一律不動——那是作者排的版，
    `_preserves_internal_newlines` 另外負責確認它沒被壓掉。

    注意 `source_text` 是編碼後的原文：字面的兩字元 "\\n" 早就變成 token 了，
    這裡看到的 `\\n` 必定是真換行（0x0A）。
    """
    if "\n" not in text or "\n" in source_text:
        return text
    text = _CJK_JOIN_RE.sub("", text)        # 中文之間直接接起來，不留空格
    return _ANY_NEWLINE_RE.sub(" ", text).strip()
