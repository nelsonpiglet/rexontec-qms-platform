"""
REXONTEC QMS — 公司內網資料儲存
取代原本的 Google Sheets / Google Drive：資料存在公司內網共用資料夾，
每張表一個 CSV（UTF-8 BOM，Excel 可直接開啟），照片附件存在「照片附件」資料夾。

提供與 gspread 相容的最小介面（Client / Spreadsheet / Worksheet），
讓原本的 utils/*_gsheet.py 只需把 get_client() 換成 get_local_client()。

模式（環境變數或 Streamlit Secrets 的 QMS_MODE）：
  intranet（預設）：讀寫公司內網共用資料夾（QMS_DATA_ROOT，未設定時用 DEFAULT_DATA_ROOT）
  demo            ：評審展示版，讀寫程式內附的去識別化資料 demo_data/
"""
from __future__ import annotations

import csv
import io
import os
import re
import threading
import time
from pathlib import Path

DEFAULT_DATA_ROOT = r"\\192.168.0.22\user\2. 管理資料(A)\4. 品保部\17.KPI-品保2025年度\QMS"

# 工作表 → 內網子資料夾
SHEET_FOLDERS = {
    "OQC_電調":       "OQC出廠檢驗",
    "OQC_馬達":       "OQC出廠檢驗",
    "IQC":            "IQC進料檢驗",
    "IPQC":           "IPQC巡檢",
    "SQM_異常登錄":   "SQM供應商",
    "SQM_SCAR":       "SQM供應商",
    "Config":         "系統設定",
    "users_signature": "系統設定",
    "返廠清單":       "維修保養",
    "返廠主單":       "維修保養",
    "返廠子件":       "維修保養",
    "客訴清單":       "客訴8D",
    "8D記錄":         "客訴8D",
}
OTHER_FOLDER   = "其他"
SETTINGS_DIR   = "系統設定"
ATTACH_DIR     = "照片附件"

_LOCK_STALE_SEC = 30
_REPLACE_RETRY_SEC = 10


class StorageError(RuntimeError):
    """內網儲存讀寫失敗（例如資料夾連不到、檔案被 Excel 開啟中）。"""


# ─────────────────────────────────────────────────────
# 路徑
# ─────────────────────────────────────────────────────
DEMO_DATA_DIR = Path(__file__).resolve().parent.parent / "demo_data"


def qms_mode() -> str:
    """'demo' 或 'intranet'。先看環境變數，再看 Streamlit Secrets。"""
    mode = os.environ.get("QMS_MODE", "")
    if not mode:
        try:
            import streamlit as st
            mode = str(st.secrets.get("QMS_MODE", ""))
        except Exception:
            mode = ""
    mode = mode.strip().lower()
    if not mode and Path("/mount/src").is_dir():
        # 未設定模式且執行於 Streamlit Cloud（雲端連不到公司內網）→ 一律展示版
        mode = "demo"
    return "demo" if mode == "demo" else "intranet"


def is_demo() -> bool:
    return qms_mode() == "demo"


def data_root() -> Path:
    if is_demo():
        return DEMO_DATA_DIR
    return Path(os.environ.get("QMS_DATA_ROOT") or DEFAULT_DATA_ROOT)


def sheet_path(title: str) -> Path:
    folder = SHEET_FOLDERS.get(title, OTHER_FOLDER)
    return data_root() / folder / f"{title}.csv"


def settings_path(filename: str) -> Path:
    """系統設定 JSON 檔（例如 iqc_parts.json）在內網的位置。"""
    return data_root() / SETTINGS_DIR / filename


def settings_read_path(filename: str, local_default: str) -> str:
    """讀設定：內網有就讀內網，否則讀程式內附的預設檔。"""
    p = settings_path(filename)
    try:
        if p.is_file():
            return str(p)
    except OSError:
        pass
    return local_default


def settings_write_path(filename: str) -> str:
    """寫設定：一律寫到內網「系統設定」資料夾。"""
    p = settings_path(filename)
    p.parent.mkdir(parents=True, exist_ok=True)
    return str(p)


def attach_root() -> Path:
    return data_root() / ATTACH_DIR


def check_access() -> tuple[bool, str]:
    """檢查內網資料夾可否讀寫；回傳 (成功, 訊息)。"""
    root = data_root()
    try:
        if not root.is_dir():
            return False, f"找不到內網資料夾：{root}"
        probe = root / f".qms_write_test_{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True, str(root)
    except Exception as e:
        return False, f"內網資料夾無法寫入：{root}（{type(e).__name__}: {e}）"


# ─────────────────────────────────────────────────────
# 檔案鎖（同一程式內用 RLock，跨電腦用 .lock 檔）
# ─────────────────────────────────────────────────────
_thread_locks: dict[str, threading.RLock] = {}
_thread_locks_guard = threading.Lock()


def _thread_lock(path: Path) -> threading.RLock:
    key = str(path).lower()
    with _thread_locks_guard:
        if key not in _thread_locks:
            _thread_locks[key] = threading.RLock()
        return _thread_locks[key]


class _FileLock:
    def __init__(self, path: Path):
        self.path = path
        self.lock_path = path.with_name(f".{path.name}.lock")
        self._tl = _thread_lock(path)
        self._fd = None

    def __enter__(self):
        self._tl.acquire()
        deadline = time.time() + _LOCK_STALE_SEC
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                self._fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self._fd, f"{os.getpid()}@{os.environ.get('COMPUTERNAME', '')}".encode())
                return self
            except FileExistsError:
                try:
                    if time.time() - self.lock_path.stat().st_mtime > _LOCK_STALE_SEC:
                        self.lock_path.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.time() > deadline:
                    self._tl.release()
                    raise StorageError(f"資料表正被其他電腦寫入中，請稍後再試：{self.path.name}")
                time.sleep(0.2)
            except Exception:
                self._tl.release()
                raise

    def __exit__(self, *exc):
        try:
            if self._fd is not None:
                os.close(self._fd)
            self.lock_path.unlink(missing_ok=True)
        finally:
            self._fd = None
            self._tl.release()


# ─────────────────────────────────────────────────────
# CSV 讀寫
# ─────────────────────────────────────────────────────
_read_cache: dict[str, tuple[float, int, list[list[str]]]] = {}


def _read_rows(path: Path, use_cache: bool = True) -> list[list[str]]:
    try:
        st_ = path.stat()
    except FileNotFoundError:
        return []
    key = str(path).lower()
    if use_cache:
        hit = _read_cache.get(key)
        if hit and hit[0] == st_.st_mtime and hit[1] == st_.st_size:
            return [list(r) for r in hit[2]]
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        rows = [list(r) for r in csv.reader(f)]
    _read_cache[key] = (st_.st_mtime, st_.st_size, rows)
    return [list(r) for r in rows]


def _write_rows(path: Path, rows: list[list[str]]) -> None:
    # 去掉尾端空白列
    while rows and not any(str(c) for c in rows[-1]):
        rows.pop()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    for r in rows:
        w.writerow(["" if c is None else str(c) for c in r])
    data = buf.getvalue().encode("utf-8-sig")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    deadline = time.time() + _REPLACE_RETRY_SEC
    while True:
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            if time.time() > deadline:
                tmp.unlink(missing_ok=True)
                raise StorageError(
                    f"無法寫入 {path.name}：檔案可能正被 Excel 或其他程式開啟，請關閉後再試。")
            time.sleep(0.3)
    _read_cache.pop(str(path).lower(), None)


def read_json(path: Path, default=None):
    import json
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path: Path, data) -> None:
    import json
    with _FileLock(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


# ─────────────────────────────────────────────────────
# A1 表示法
# ─────────────────────────────────────────────────────
_A1_RE = re.compile(r"^\$?([A-Za-z]+)\$?(\d+)$")


def _col_to_num(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n


def _a1_start(rng: str) -> tuple[int, int]:
    """'B3' 或 'A2:C2' → (row, col) 起點（1-based）。"""
    first = rng.split("!")[-1].split(":")[0]
    m = _A1_RE.match(first)
    if not m:
        raise ValueError(f"不支援的儲存格範圍：{rng}")
    return int(m.group(2)), _col_to_num(m.group(1))


def _set(rows: list[list[str]], r: int, c: int, value) -> None:
    while len(rows) < r:
        rows.append([])
    row = rows[r - 1]
    while len(row) < c:
        row.append("")
    row[c - 1] = "" if value is None else str(value)


# ─────────────────────────────────────────────────────
# gspread 相容物件
# ─────────────────────────────────────────────────────
class Cell:
    def __init__(self, row: int, col: int, value):
        self.row, self.col, self.value = row, col, value


class Worksheet:
    def __init__(self, title: str):
        self.title = title
        self.path = sheet_path(title)

    # ── 讀取 ──────────────────────────────────────
    def _rows(self) -> list[list[str]]:
        return _read_rows(self.path)

    @property
    def col_count(self) -> int:
        rows = self._rows()
        return max((len(r) for r in rows), default=0)

    @property
    def row_count(self) -> int:
        return max(len(self._rows()), 1000)

    def get_all_values(self, *args, **kwargs) -> list[list[str]]:
        rows = self._rows()
        width = max((len(r) for r in rows), default=0)
        return [r + [""] * (width - len(r)) for r in rows]

    def get_all_records(self, head: int = 1, numericise_ignore=None, **kwargs) -> list[dict]:
        from gspread.utils import numericise_all
        rows = self.get_all_values()
        if len(rows) < head:
            return []
        keys = rows[head - 1]
        ignore = numericise_ignore or []
        out = []
        for r in rows[head:]:
            vals = numericise_all(r, empty2zero=False, default_blank="",
                                  ignore=ignore)
            out.append(dict(zip(keys, vals)))
        return out

    def row_values(self, row: int, **kwargs) -> list[str]:
        rows = self._rows()
        if row > len(rows):
            return []
        r = list(rows[row - 1])
        while r and r[-1] == "":
            r.pop()
        return r

    def col_values(self, col: int, **kwargs) -> list[str]:
        vals = [(r[col - 1] if len(r) >= col else "") for r in self._rows()]
        while vals and vals[-1] == "":
            vals.pop()
        return vals

    def cell(self, row: int, col: int, **kwargs) -> Cell:
        rows = self._rows()
        v = rows[row - 1][col - 1] if row <= len(rows) and col <= len(rows[row - 1]) else None
        return Cell(row, col, v if v != "" else None)

    def acell(self, label: str, **kwargs) -> Cell:
        r, c = _a1_start(label)
        return self.cell(r, c)

    # ── 寫入（全部在檔案鎖內重新讀檔後修改）─────
    def _mutate(self, fn):
        with _FileLock(self.path):
            rows = _read_rows(self.path, use_cache=False)
            result = fn(rows)
            _write_rows(self.path, rows)
            return result

    def update_cell(self, row: int, col: int, value) -> None:
        self._mutate(lambda rows: _set(rows, row, col, value))

    def update(self, range_name=None, values=None, **kwargs) -> None:
        # 支援 update("A1", [[...]]) 與 update([[...]], "A1")（gspread 6 新順序）
        if isinstance(range_name, list) and (values is None or isinstance(values, str)):
            range_name, values = values, range_name
        range_name = range_name or kwargs.get("range_name") or "A1"
        values = values if values is not None else kwargs.get("values", [])
        r0, c0 = _a1_start(range_name)

        def fn(rows):
            for i, vals in enumerate(values):
                for j, v in enumerate(vals):
                    _set(rows, r0 + i, c0 + j, v)
        self._mutate(fn)

    def batch_update(self, data: list[dict], **kwargs) -> None:
        def fn(rows):
            for item in data:
                r0, c0 = _a1_start(item["range"])
                for i, vals in enumerate(item.get("values", [])):
                    for j, v in enumerate(vals):
                        _set(rows, r0 + i, c0 + j, v)
        self._mutate(fn)

    def append_row(self, values: list, **kwargs) -> None:
        self.append_rows([values])

    def append_rows(self, values: list[list], **kwargs) -> None:
        def fn(rows):
            while rows and not any(str(c) for c in rows[-1]):
                rows.pop()
            for v in values:
                rows.append(["" if c is None else str(c) for c in v])
        self._mutate(fn)

    def insert_row(self, values: list, index: int = 1, **kwargs) -> None:
        def fn(rows):
            while len(rows) < index - 1:
                rows.append([])
            rows.insert(index - 1, ["" if c is None else str(c) for c in values])
        self._mutate(fn)

    def insert_rows(self, values: list[list], row: int = 1, **kwargs) -> None:
        def fn(rows):
            for k, v in enumerate(values):
                rows.insert(row - 1 + k, ["" if c is None else str(c) for c in v])
        self._mutate(fn)

    def delete_rows(self, start_index: int, end_index: int | None = None) -> None:
        end_index = end_index or start_index

        def fn(rows):
            del rows[start_index - 1:end_index]
        self._mutate(fn)

    def resize(self, rows: int | None = None, cols: int | None = None) -> None:
        # CSV 不需要預先配置格數；保留介面相容
        return None

    def clear(self) -> None:
        self._mutate(lambda rows: rows.clear())


class Spreadsheet:
    """內網資料不分兩份試算表；所有工作表依名稱對應到資料夾。"""

    def __init__(self, key: str = ""):
        self.id = key
        self.title = "QMS（公司內網）"

    def worksheets(self) -> list[Worksheet]:
        root = data_root()
        titles = []
        for title in SHEET_FOLDERS:
            if sheet_path(title).exists():
                titles.append(title)
        other = root / OTHER_FOLDER
        if other.is_dir():
            titles += [p.stem for p in other.glob("*.csv")]
        return [Worksheet(t) for t in titles]

    def worksheet(self, title: str) -> Worksheet:
        if not sheet_path(title).exists():
            from gspread.exceptions import WorksheetNotFound
            raise WorksheetNotFound(title)
        return Worksheet(title)

    def add_worksheet(self, title: str, rows: int = 1000, cols: int = 26, **kwargs) -> Worksheet:
        p = sheet_path(title)
        with _FileLock(p):
            if not p.exists():
                _write_rows(p, [])
                p.touch()
        return Worksheet(title)


class LocalClient:
    def open_by_key(self, key: str = "") -> Spreadsheet:
        ok, msg = check_access()
        if not ok:
            raise StorageError(msg)
        return Spreadsheet(key)

    def open(self, title: str = "") -> Spreadsheet:
        return self.open_by_key(title)


_client = LocalClient()


def get_local_client() -> LocalClient:
    return _client


# ─────────────────────────────────────────────────────
# 照片附件（取代 Google Drive）
# ─────────────────────────────────────────────────────
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_name(name: str) -> str:
    name = _BAD_CHARS.sub("_", str(name)).strip(" .")
    return name or "file"


def save_attachment(category: str, subfolder: str, filename: str, data: bytes) -> str:
    """
    把上傳的檔案存到 照片附件/<category>/<subfolder>/<filename>，
    同名時自動加 _1、_2。回傳相對於資料根目錄的路徑（寫入資料表的值）。
    """
    parts = [ATTACH_DIR, _safe_name(category)]
    if subfolder:
        parts += [_safe_name(s) for s in str(subfolder).split("/") if s]
    folder = data_root().joinpath(*parts)
    folder.mkdir(parents=True, exist_ok=True)
    base = _safe_name(filename)
    stem, ext = os.path.splitext(base)
    target = folder / base
    n = 1
    while target.exists():
        target = folder / f"{stem}_{n}{ext}"
        n += 1
    target.write_bytes(data)
    return "/".join(parts + [target.name])


def attachment_folder_ref(category: str, subfolder: str = "") -> str:
    parts = [ATTACH_DIR, _safe_name(category)]
    if subfolder:
        parts += [_safe_name(s) for s in str(subfolder).split("/") if s]
    return "/".join(parts)


def is_local_ref(ref: str) -> bool:
    return bool(ref) and str(ref).replace("\\", "/").startswith(ATTACH_DIR + "/")


def resolve_ref(ref: str) -> Path | None:
    """資料表中的照片值 → 內網實際檔案路徑；不是內網路徑則回傳 None。"""
    if not is_local_ref(ref):
        return None
    p = data_root().joinpath(*str(ref).replace("\\", "/").split("/"))
    return p


def read_attachment(ref: str) -> bytes | None:
    p = resolve_ref(ref)
    if p is None or not p.is_file():
        return None
    return p.read_bytes()


def split_refs(value: str) -> list[str]:
    """照片欄位可能是逗號或換行分隔的多個值。"""
    if not value:
        return []
    return [s.strip() for s in re.split(r"[,\n]", str(value)) if s.strip()]
