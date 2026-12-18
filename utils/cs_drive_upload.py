"""
REXONTEC 力科 — 客訴8D附件上傳工具（公司內網）
存放結構：照片附件 / 客訴8D附件 / {8D編號} / {子資料夾} / {檔名}
原本存在個人 Google Drive，已改存公司內網（utils/local_store.py）。
"""
import streamlit as st

from utils.local_store import save_attachment, attachment_folder_ref, data_root

CATEGORY = "客訴8D附件"
HAS_DRIVE = True   # 保留舊名稱，頁面以此判斷是否可上傳


def upload_8d_files(uploaded_files, d8_id: str, subfolder: str = "") -> list:
    """
    上傳附件到內網
    uploaded_files : list of st.UploadedFile
    d8_id          : '8D-2026-0001'
    subfolder      : '照片' / '驗證附件' / '熱像圖' / '測試資料'
    return         : list of 內網相對路徑（寫入資料表）
    """
    if not uploaded_files:
        return []
    sub = f"{d8_id}/{subfolder}" if subfolder else d8_id
    refs = []
    try:
        for f in uploaded_files:
            refs.append(save_attachment(CATEGORY, sub, f.name, f.read()))
    except Exception as e:
        st.warning(f"⚠️ 附件存到內網失敗：{e}\n請確認可連到內網資料夾 {data_root()}")
    return refs


def get_folder_link(d8_id: str) -> str:
    """回傳 8D 附件資料夾在內網的相對路徑。"""
    return attachment_folder_ref(CATEGORY, d8_id)
