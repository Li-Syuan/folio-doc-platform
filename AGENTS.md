# Folio 開發入口

先讀 [README-AGENT.md](README-AGENT.md) 的「每次開始」，再依任務選一列表格。一次處理一個可驗收的行為。

- 在有 `manage.py` 的根目錄工作，先看 `git status --short`，保留既有變更。
- Windows 快速檢查用 `.\.venv\Scripts\python.exe -X utf8 scripts/agent_check.py quick`。Linux 用 `.venv/bin/python scripts/agent_check.py quick`。
- 將 `quick` 換成 `control`（系統管理）、`admin`、`routing`、`forms`、`documents` 或 `backup` 做局部測試。交付前跑 `all`，列出跳過、失敗和未驗證項目。
- 日常開發使用合成資料與暫存 SQLite。不要把 `.env`、`data/`、密碼、金鑰或真實單據放進提示、日誌或提交。
- 簽核與附件的權限由伺服器判斷。保留欄位鎖、稽核、版型快照和備份相容性。Oracle 併發與預覽服務要另外核對 CI。
- 管理設定與 Agent 提案先看 [系統管理手冊](docs/CONTROL.md)。現行版本測試通過後，修補檔仍需審查、在隔離開發副本套用並重測。
- 要串接執行中的平台，讀 [docs/AGENT-HANDOFF.md](docs/AGENT-HANDOFF.md)。
