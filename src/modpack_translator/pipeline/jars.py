"""讀寫 jar／zip 內檔案的唯一入口。

zip 格式改一個檔就得把整個 jar 重寫一次；開一個 jar 也得先解析整份目錄表
（大型模組 jar 有上萬個項目）。模組包裡同一個 jar 常有上百個翻譯目標——每頁
Patchouli、GuideME 各算一個——逐一開、逐一重寫的話，光一個 jar 就要重寫上百次。

`jar_session()` 區塊內只處理「目前這個 jar」：
* 讀：共用同一個已開啟的 ZipFile。
* 寫：先累積在記憶體，之後讀同一個檔案會讀到累積的新內容。
* 換到別的 jar、呼叫 `flush_writes()` 或離開區塊時，才把累積的寫入一次寫回。

區塊外照舊：每次讀都開了就關，每次寫都立刻重寫整個 jar。
"""

from __future__ import annotations

import os
import threading
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_local = threading.local()


class JarWriteError(Exception):
    """累積的寫入沒能寫回 jar。這些檔案的譯文都沒寫進去，暫存已丟棄。"""

    def __init__(self, jar: Path, files: int) -> None:
        super().__init__(f"{jar}（{files} 個檔案）")
        self.jar = jar
        self.files = files


class _Session:
    def __init__(self) -> None:
        self.jar: Path | None = None
        self.zf: zipfile.ZipFile | None = None
        self.writes: dict[str, bytes] = {}

    def use(self, jar: str | os.PathLike[str]) -> None:
        jar = Path(jar)
        if jar != self.jar:
            self.close()
            self.jar = jar

    def close(self) -> None:
        """關閉目前的 jar，並把累積的寫入寫回。必須先關：Windows 上開著的檔案不能被取代。"""
        jar, zf, writes = self.jar, self.zf, self.writes
        self.jar, self.zf, self.writes = None, None, {}
        if zf is not None:
            zf.close()
        if not writes:
            return
        try:
            rewrite_jar(jar, writes)
        except Exception as exc:
            raise JarWriteError(jar, len(writes)) from exc


def _session() -> _Session | None:
    return getattr(_local, "session", None)


@contextmanager
def jar_session() -> Iterator[None]:
    previous = _session()
    _local.session = session = _Session()
    try:
        yield
    finally:
        _local.session = previous
        session.close()


def flush_writes(keep: str | os.PathLike[str] | None = None) -> None:
    """現在就把累積的寫入寫回；`keep` 是接下來要處理的 jar，正在累積的就是它時先不寫。

    換 jar 時區塊本身也會寫回，但那時的錯誤會落在下一個目標頭上；由迴圈在目標
    之間明確呼叫，失敗才記得到正確的 jar。失敗丟 JarWriteError。
    """
    session = _session()
    if session is None or (keep is not None and Path(keep) == session.jar):
        return
    session.close()


def read_member(jar: str | os.PathLike[str], member: str) -> bytes | None:
    """jar 內某個檔案的內容；沒有這個檔案回 None。"""
    session = _session()
    if session is None:
        with zipfile.ZipFile(jar) as zf:
            return _read(zf, member)
    session.use(jar)
    if member in session.writes:
        return session.writes[member]
    if session.zf is None:
        session.zf = zipfile.ZipFile(jar)
    return _read(session.zf, member)


def write_members(jar: str | os.PathLike[str], replacements: dict[str, bytes]) -> None:
    session = _session()
    if session is None:
        rewrite_jar(Path(jar), replacements)
        return
    session.use(jar)
    session.writes.update(replacements)


def _read(zf: zipfile.ZipFile, member: str) -> bytes | None:
    try:
        return zf.read(member)
    except KeyError:
        return None


# ------------------------------------------------------------------ 重寫 jar

_JAR_SIGNATURE_SUFFIXES = (".SF", ".DSA", ".RSA", ".EC")


def rewrite_jar(jar_path: Path, replacements: dict[str, bytes]) -> None:
    tmp_path = jar_path.with_name(f"{jar_path.name}.tmp")
    try:
        with zipfile.ZipFile(jar_path, "r") as src, zipfile.ZipFile(tmp_path, "w") as dst:
            infos = {info.filename: info for info in src.infolist()}
            replacement_paths = set(replacements)

            # ZIP 格式允許同名 entry 重複，少數模組 jar 確實如此。src.read(name)
            # 只會回傳最後一筆，照原樣逐項複製會把所有重複項寫成同一份內容，並在
            # 輸出 jar 留下重複。以「最後一筆為準」去重，與 zipfile 的查表語意一致；
            # 保持原始順序（MANIFEST 之類仍在前）。
            last_index = {info.filename: i for i, info in enumerate(src.infolist())}
            for i, info in enumerate(src.infolist()):
                if info.filename in replacement_paths or _is_signature_file(info.filename):
                    continue
                if last_index[info.filename] != i:
                    continue
                dst.writestr(_clone_zip_info(info), src.read(info.filename))

            for path, data in replacements.items():
                info = _clone_zip_info(infos[path], filename=path) if path in infos else _new_zip_info(path)
                dst.writestr(info, data)

        os.replace(tmp_path, jar_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def _is_signature_file(path_in_jar: str) -> bool:
    upper = path_in_jar.upper()
    return upper.startswith("META-INF/") and upper.endswith(_JAR_SIGNATURE_SUFFIXES)


def _clone_zip_info(info: zipfile.ZipInfo, filename: str | None = None) -> zipfile.ZipInfo:
    cloned = zipfile.ZipInfo(filename or info.filename, date_time=info.date_time)
    cloned.comment = info.comment
    cloned.extra = info.extra
    cloned.internal_attr = info.internal_attr
    cloned.external_attr = info.external_attr
    cloned.create_system = info.create_system
    cloned.compress_type = info.compress_type
    return cloned


def _new_zip_info(path_in_jar: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(path_in_jar)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    return info
