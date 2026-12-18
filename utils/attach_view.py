"""
REXONTEC QMS — 照片附件顯示（公司內網）
資料表中的照片欄位可能是：內網相對路徑（照片附件/...）或舊的網址。
"""
from __future__ import annotations

import os

import streamlit as st

from utils.local_store import split_refs, is_local_ref, resolve_ref, data_root

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}


def show_attachments(value: str, width: int | None = None, max_items: int = 8,
                     columns: int = 4, caption: str | None = None) -> int:
    """顯示照片欄位內容；回傳顯示的項目數。"""
    refs = split_refs(value)[:max_items]
    if not refs:
        return 0
    cols = st.columns(min(len(refs), columns)) if width is None and len(refs) > 1 else None
    for i, ref in enumerate(refs):
        target = cols[i % len(cols)] if cols else st.container()
        with target:
            _show_one(ref, width, caption)
    return len(refs)


def _show_one(ref: str, width: int | None, caption: str | None):
    if is_local_ref(ref):
        p = resolve_ref(ref)
        if p is None or not p.is_file():
            st.caption(f"⚠️ 找不到檔案：{ref}")
            return
        name = p.name
        if p.suffix.lower() in IMAGE_EXT:
            st.image(p.read_bytes(), caption=caption or name,
                     width=width, use_container_width=width is None)
        else:
            st.download_button(f"📎 {name}", data=p.read_bytes(), file_name=name,
                               key=f"dl_{ref}")
    elif ref.startswith("http"):
        st.markdown(f'<a href="{ref}" target="_blank" style="font-size:12px">🔗 查看附件</a>',
                    unsafe_allow_html=True)
    else:
        st.caption(ref)


def folder_unc(ref: str) -> str:
    """內網相對資料夾路徑 → 可貼到檔案總管的完整路徑。"""
    return os.path.join(str(data_root()), *ref.replace("\\", "/").split("/"))
