"""
REXONTEC 力科 — 維修系統照片上傳工具（公司內網）
存放結構：照片附件 / 維修照片 / {RMA_ID} / {檔名}
原本存在個人 Google Drive，已改存公司內網（utils/local_store.py）。
"""
from utils.local_store import save_attachment, attachment_folder_ref

CATEGORY = "維修照片"


def upload_photos(uploaded_files: list, rma_id: str) -> list[str]:
    if not uploaded_files:
        return []
    try:
        return [save_attachment(CATEGORY, rma_id, f.name, f.read()) for f in uploaded_files]
    except Exception as e:
        print(f"[內網] 照片儲存失敗：{e}")
        return []


def get_folder_link(rma_id: str) -> str | None:
    return attachment_folder_ref(CATEGORY, rma_id)
