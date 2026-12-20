# Agent 維護中心操作與復原

入口在「系統管理 → Agent 維護」。適用單台 Docker Compose 主機、一個 web、一個 scheduler 和一個 agent-worker。公司 Agent 使用獨立帳號，由人員保管超級管理員權限。日常操作見[給小模型的 README](../README-AGENT.md)。

## 送件與審查

1. 超級管理員先在「角色權限」給帳號「維護提案」，再在「Agent 維護」指定模組。可選檔案由 `scripts/release_tree.py` 的 `MODULES` 固定。每案最多 8 檔，預設 4 檔，跨模組需逐一取得授權。每檔一段，原文與替換各限 8000 字。套件、測試、資料庫遷移及部署腳本走人工 Git 審查。
2. 每人可有一件等待或測試中的工作。送件後重新整理。單檔兩欄空白只檢查現行版本。啟用[公司模型](AGENT-MODEL.md)後，測試失敗可在相同提案內修正及重測。填入差異時，系統重建修補檔並比對整份程式清單的 SHA-256。測試、核准和部署都會再次檢查底版及提案者權限。若底版已變動，請重新核對後送件。
3. 只有「待管理員審核」能核准。審核者須為提案人以外的超級管理員。檢查原文、替換、權限、外部連線、個資、備份及測試是否涵蓋修改。測試通過無法保證業務正確或程式無害。核准後的程式會以正式服務權限執行。可填理由退回，或在部署前匯出已審核修補檔。
4. 先備份並安排維護時段。按「部署已測試版本」會短暫重啟網頁與排程器。稍後重新整理，核對提案編號、版本和稽核紀錄，並實際操作受影響功能。每次只接受當前頁面的有效版本。請勿重送部署請求。

## 發生問題

| 現象 | 處理 |
| --- | --- |
| 隔離服務未就緒、逾時、測試失敗 | 查 `docker compose ps -a` 和 `docker compose logs --tail=50 agent-worker agent-sandbox`。確認映像來自同一版程式。排除問題後重新送件。工作不會轉回主機執行。 |
| 版本更換後無法啟動 | 監控程序等待同一版本的網頁健康檢查及排程器完成一輪工作。90 秒內未收到兩項確認，會要求切回切換前版本。再過 90 秒仍未確認時標記回復失敗，需主機管理員介入。監控程序必須保持運作。 |
| 兩項服務已就緒，但業務有異常 | 按「一鍵回復上一版程式」，重新整理確認成功後重測。僅保留上一版，回復後不能再退一版。這個操作保留資料、設定及附件，不會撤銷程式已產生的資料異動。 |
| 網頁完全無法操作 | 先查容器、Oracle、磁碟和監控服務。若確實需要捨棄所有線上修補，使用下方主機復原程序。 |

## 執行邊界與驗證

`agent-worker` 是可信任控制程序。它使用資料庫和維護鎖，透過專用 Unix socket 派送工作。`agent-sandbox` 每次接一件工作後結束，由 Docker 重啟。容器沒有外部網路、正式憑證、文件卷或 Docker socket。它以非 root 執行，根檔案系統唯讀，限制為 2 CPU、1 GiB 記憶體、96 個行程與 384 MiB 暫存空間。測試限時 300 秒，回傳狀態與版本摘要。平台不接受 shell 命令，也不把任意測試輸出送進後台。容器共用主機核心，遇到不可信來源建議再使用專用隔離主機。

每件提案執行 `scripts/agent_check.py all`，含 Django 檢查、遷移差異、記憶體 SQLite、JavaScript 語法與 Node 測試。SQLite 會略過部分併發案例。每件提案不會推送 Git 或啟動 GitHub CI。Oracle、PostgreSQL、附件預覽和完整整合測試請另核對包含該修改的 Git 提交。

在可信任的乾淨開發副本執行以下命令。最後一行需要 Docker Compose，會建立獨立的隨機專案、合成帳號和暫存資料卷，完成後清理該專案。

```sh
python scripts/agent_check.py release
python scripts/agent_check.py all
python scripts/release_smoke.py
```

演練會檢查隔離限制，送出會破壞營運中心的修補，確認無法核准，再送出含錯誤和可辨識文字的雙檔修改，經本機 HTTPS 模型模擬服務修正並重測，檢查一般帳號無法部署、超級管理員核准與部署、頁面文字生效及回復，最後比對文件數量。

## 映像升級及主機復原

程式版本存於本機資料庫的 `ReleaseState`，服務每次由基礎映像與核准的檔案重建。工作區 ZIP 含提案歷史，刻意排除可啟用的程式版本。請另外保存已審核的修補檔、對應映像與 Oracle 備份。新映像若與啟用中的修補版本不相符會拒絕啟動。升級前先將保留的修改納入 Git、重測，再回復至基礎映像或走下列程序。

限有 Docker 管理權的人員。先備份，確認沒有備份還原或部署正在進行，保留需要的差異。第一行只查看階段、識別碼與版本。只有確定要清除現行和上一版修補時才執行第二行，將 TOKEN 換成剛才的第二欄。使用內網部署時請沿用原本的 Compose 檔案參數。

```sh
docker compose run --rm --no-deps agent-worker python manage.py use_base_release
docker compose run --rm --no-deps agent-worker python manage.py use_base_release --confirm-token TOKEN
docker compose build web agent-sandbox
docker compose up -d --no-deps --wait web scheduler agent-worker agent-sandbox
```

主機復原會留下稽核紀錄。重新檢查兩項服務、登入與原業務功能。資料需另依備份流程還原。
