"""
REXONTEC — 內網資料連線診斷頁面
檢查公司內網資料夾能否讀寫，以及各資料表的筆數。
"""
import streamlit as st

st.set_page_config(page_title="連線診斷", page_icon="🔧", layout="wide")

from utils.auth import require_login
require_login(admin_only=True)

from utils import local_store as ls

st.title("🔧 內網資料連線診斷")
st.caption("資料存放在公司內網共用資料夾（原本的個人 Google Sheets / Drive 已停用）")
st.divider()

st.subheader("步驟 1：內網資料夾")
ok, msg = ls.check_access()
if ok:
    st.success("✅ 內網資料夾可讀寫")
    st.code(msg, language=None)
else:
    st.error(f"❌ {msg}")
    st.info("請確認電腦已連上公司網路（或 VPN），並能在檔案總管開啟上面的路徑。")
    st.stop()

st.divider()
st.subheader("步驟 2：資料表")
rows = []
for title, folder in ls.SHEET_FOLDERS.items():
    p = ls.sheet_path(title)
    if p.exists():
        n = max(len(ls.Worksheet(title).get_all_values()) - 1, 0)
        rows.append({"資料表": title, "資料夾": folder, "筆數": n, "狀態": "✅"})
    else:
        rows.append({"資料表": title, "資料夾": folder, "筆數": 0, "狀態": "尚未建立"})
st.dataframe(rows, use_container_width=True, hide_index=True)

st.divider()
st.subheader("步驟 3：照片附件")
att = ls.attach_root()
if att.is_dir():
    for sub in sorted(p for p in att.iterdir() if p.is_dir()):
        n = sum(1 for f in sub.rglob("*") if f.is_file())
        st.write(f"📁 {sub.name}：{n} 個檔案")
else:
    st.info("尚未有照片附件資料夾")
