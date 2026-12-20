# Folio · 企業文件工作空間

Notes/DXL forms and document management with Django, Oracle Free, ONLYOFFICE and Ollama.

管理員從側欄開啟[系統管理](http://localhost:8000/admin/control/)，可以設定組織與主管、角色權限、拖曳式簽核流程、離職交接、設定版本回復與 Agent 維護提案。[操作手冊與權限說明](docs/CONTROL.md)

[Agent 維護中心](http://localhost:8000/admin/control/?tab=agents) 可跨授權模組一次修補 1–8 個檔案。隔離容器套用整批修改並測試。管理員可[接入公司模型](docs/AGENT-MODEL.md)，設定失敗後自動修正及重測次數。僅整批通過的最終差異可由另一位超級管理員核准並部署。網頁與排程器同步切換，可一鍵回復上一版程式。請先讀[部署、演練與緊急復原](docs/AGENT-RELEASE.md)。內網使用者請在原 HTTPS 網站開啟「系統管理 → Agent 維護」。已啟用內網部署的主機可用[本機 HTTPS 入口](https://localhost:9443/admin/control/?tab=agents) 管理金鑰，請先核對並信任本站 CA。

**交給公司開發 agent 時，先給它 [README-AGENT.md](README-AGENT.md)**。裡面有小任務範本、程式位置、分區測試及失敗處理。維護程式不需要平台管理員密碼。

超級管理員可以從側欄或 Django 後台進入[營運中心](docs/OPERATIONS.md)，查看待簽、逾期與權限異常，處理單格鎖定、核對表單稽核鏈及檢查備份狀態。

繁體中文的企業表單與文件 MVP，支援視覺化表單設計、Notes DXL 匯入、逐格協作、條件式簽核、平行會簽、具名浮水印附件、Oracle、版本與備份，以及本機 AI 問答。

啟動後到 [表單與簽核](http://localhost:8000/forms/)，以管理員開啟「製程異常通報 → 設計表單」。試填「是否停線」並選「是」，就能看到必填的停線分鐘數。也可以用「新增表單」自行配置欄位。發布新版後，既有單據仍沿用原版型。

需求以 [20 年產品需求基準](docs/REQUIREMENTS.md) 為準。操作見 [表單與附件](docs/FORMS.md)、[Oracle／內網部署](docs/ORACLE-LAN.md)、[公司 agent 交接](docs/AGENT-HANDOFF.md)。

## 快速開始（Windows / PowerShell 7）

安裝並啟動 Docker Desktop，切換 Linux containers。在專案目錄執行：

```powershell
pwsh -File scripts/setup.ps1
```

開啟 <http://localhost:8000>。初始帳號為 `admin`、`reader`，隨機密碼保存在本機 `.credentials.local`，請用文字編輯器開啟。`reader` 只能讀取研發中心文件，不能下載或編輯。管理介面為 `/admin/`。

第一次需下載數 GB 的映像及約 1 GB 的模型，啟動可能需數分鐘。建議 Docker 至少配置 12 GB RAM。AI 預設使用 CPU，小型模型品質有限；可在 `.env` 更換 `AI_MODEL` 並下載對應 Ollama 模型。

### Linux / macOS

複製 `.env.example` 為 `.env`，將所有範例密碼與金鑰替換為各自不同的強隨機值，然後執行：

```sh
docker compose up -d --build
docker compose exec ollama ollama pull qwen2.5:1.5b
```

## 已實作

- 視覺化設計器可拖曳排序、試填、設定條件必填與附件要求，並保留版型歷史。
- Notes DXL 安全匯入、來源與 UNID 保留、開單時版型快照與欄位權限。
- 每格單一連線租約、不同格並行、手動中斷、閒置提醒與 30 分鐘伺服器期限。
- [後台管理](http://localhost:8000/admin/)可設定動態簽核關卡、多人會簽、限時代理、站內逾期催簽、跨表單帶入及四則運算。見[採購簽核範例](docs/FORMS.md#管理員設定採購簽核)。
- 變更後重新簽核、核准鎖定與 hash-chain 稽核。
- Office／PDF 附件隔離轉圖、個人浮水印、原始檔拒絕下載。
- Oracle 預設部署、可選 LAN HTTPS、20 年資料保留／年度快照與 agent 交接規格。

- 帳號登入／登出、Django 管理後台、部門及成員管理。
- 上傳 DOCX、XLSX、PPTX、PDF、TXT、MD（25 MB 上限）；名稱搜尋與部門篩選。
- 文件詳情、擷取文字預覽、Markdown／純文字編輯、新檔版本上傳。
- 版本不可覆寫；文字編輯檢查基礎版本，衝突回傳 HTTP 409。
- 同部門預設可閱讀；擁有者及管理員可修改、下載與授權其他使用者。
- 文件到期與封存後拒絕存取。到期、封存與授權撤銷可由管理後台設定。
- ONLYOFFICE Word、Excel、PowerPoint 即時多人共編；JWT 驗證、私有檔案端點、回存新版本。
- 線上協作者名單、管理員／擁有者中斷指定帳號在該文件的現有編輯連線；重新開啟即可編輯。
- Office 原生閒置偵測：30 分鐘中斷，提前 2 分鐘提醒；不以父頁面滑鼠活動推測 iframe 編輯活動。
- 平台回存版本／時間、儲存失敗提示、重複回呼內容去重。
- 歷史版本還原成新版本；共編期間禁止上傳替換與還原。
- 存取、修改、下載與授權稽核紀錄。
- 本機 Ollama 問答，僅檢索使用者可讀文件，附原文段落及版本來源。
- 響應式繁體中文介面與純虛構示範文件。

## 審批、差異與維護

- **審批工作台**：固定版本送審，由指定的另一位成員核准／退回，支援撤回與稽核；送審期間暫停編輯。
- **版本差異**：從文件歷史選擇兩個版本，比較文字、Excel 儲存格與公式、投影片內容。
- **暫存草稿**：私人草稿、文字自動暫存、衝突保護，存成正式文件後保留版本。
- **備份與排程**（管理員）：每天備份、日常保留 7 份，另保留年度及還原前 20 年封存；每小時清理超過 7 天未更新的暫存草稿。正式文件及歷史版本不因年齡刪除。
- 可手動備份、調整排程、下載備份與還原整個工作空間；還原前自動建立救援備份，檔案校驗與資料庫交易保護原資料。

操作規則、限制、備份範圍與隔離還原演練見 [生命週期與維護說明](docs/LIFECYCLE.md)。

## 使用流程

1. 以 admin 登入，從文件總覽開啟「產品設計規格書」。
2. 點「線上編輯」，修改內容後儲存並關閉編輯器；稍候返回詳情頁確認版本增加。ONLYOFFICE 關閉最後一個編輯器後通常需要數秒回存，Ctrl+S 強制儲存亦會建立版本。
3. 開啟 AI 知識助理，詢問「文件發布前需要完成哪些審核？」。
4. 用 reader 登入比較權限：可讀研發文件，沒有編輯及下載權限，也無法查到其他部門文件。

## 架構

```text
Browser → Django / Waitress :8000 → Oracle Free
                   │             → 私有版本檔案
                   ├─ JWT → ONLYOFFICE :8082
                   └─ 檢索可讀文字 → Ollama（內部網路）
```

Web 與 Office 連接埠只綁定 `127.0.0.1`；Oracle 1521 僅綁 loopback，Ollama 不對主機公開。容器間經 Compose 私有網路連接。`ALLOW_PRIVATE_IP_ADDRESS` 僅為 ONLYOFFICE 連到 `web` 容器而啟用。

## 已知限制與部署邊界

這是可部署內網 HTTPS 的 MVP，尚未經正式企業資安驗收。不要直接當成網際網路服務部署。

- 網頁內容一旦可讀，無法可靠防止截圖、拍照、開發工具擷取或複製。浮水印與 Office 選單限制僅是操作提示與嚇阻，並非 DRM。此版本沒有端點 DLP、VDI 或不可移除浮水印。
- 預設本機模式 HTTP cookie 未設 Secure；LAN overlay 會啟用 Secure cookies 與 HTTPS。正式部署另需公司 CA、反向代理、SSO/MFA、登入限流、備份、惡意檔掃描、權限審查與監控。
- 尚未整合 AD/LDAP、OCR、語意向量搜尋、非同步索引、跨企業租戶隔離與外部不可改寫稽核儲存。
- AI 使用簡易關鍵字段落檢索（最多 300 份可讀文件、每份前 60,000 字），並非完整企業 RAG。擷取文字最多 200,000 字；PDF 最多 100 頁；試算表每張表最多 2,000 列／50 欄。
- AI 不會執行工具；生成內容仍可能出錯或受文件提示注入影響，請核對來源。
- Office 共編期間，上傳替換及還原會被拒絕（409）。關閉全部編輯器、等待平台回存完成後才可操作。
- 手動中斷先要求 Office 儲存，再中斷連線；送出指令不等於平台已收到檔案，請查看回存時間。尚未上傳的本機修改可能遺失。
- 平台授權表單撤銷編輯時會要求中斷現有編輯。直接使用 Django admin 改權限／停用帳號不保證即時中斷既有 Office session，應先用文件頁中斷。到期／撤權不會收回瀏覽器已載入內容。
- callback 按文件工作階段處理，允許接收先前已授權工作階段的最後回存；不因最後離開者或被中斷者的登入狀態而遺失其他人的共編成果。
- 線上名單依 Office 回呼更新，介面每 5 秒刷新，並非每個瀏覽器分頁的精確連線清單。
- SQLite 僅供本機開發測試。Compose 使用 Oracle 的 row lock 序列化版本更新。
- 檔案儲存與資料庫不是同一交易，寫入失敗可能留下未引用檔案；正式環境需清理與一致性備份策略。

## 維護

```sh
docker compose ps
docker compose logs --tail=100 web
docker compose exec web python manage.py test
docker compose stop
docker compose up -d
```

資料保存在 named volumes；`docker compose down` 保留資料，**不要使用 `down -v`，除非確定要清除全部資料**。升級前請同時備份 Oracle、`oracle_documents`、附件原始檔、`backups` 與 gateway CA；舊 PostgreSQL／documents 卷只用於遷移回復。

## 開發測試

Python 3.13，安裝 `requirements.txt` 後設定 `DJANGO_SECRET_KEY`，建立 `data/`，執行：

```sh
python manage.py test
python manage.py check
node --test scripts/*.test.cjs
```

## 授權

Folio 自有程式碼採 MIT。Oracle Free、LibreOffice、Poppler、ONLYOFFICE Document Server、Ollama、PostgreSQL 與模型分別遵循其上游授權，並未重新授權為 MIT。ONLYOFFICE Community Edition 的 AGPL 條件、品牌及連線限制請參考上游；對外商業部署前自行評估相應授權。

參考：[ONLYOFFICE callbacks](https://api.onlyoffice.com/docs/docs-api/usage-api/callback-handler/)、[ONLYOFFICE DocumentServer](https://github.com/ONLYOFFICE/DocumentServer)、[Ollama](https://github.com/ollama/ollama)。
