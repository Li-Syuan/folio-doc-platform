# Folio 開發交接｜一次只接一個任務

給改程式的公司 agent。上下文很短時，只讀本節和表格中對應的一列。要讓機器人登入平台操作單據，另看 [HTTP 介面與權限](docs/AGENT-HANDOFF.md)。

## 每次開始

從有 `manage.py` 的目錄執行。第一次沒有 Python 環境，先跳到下方「建立環境」。

```powershell
git status --short
.\.venv\Scripts\python.exe -X utf8 scripts/agent_check.py quick
```

1. 記住開始前已修改的檔案，保留別人的變更。先確認末行是 `PASS agent_check quick`，這一步只檢查 Django 設定與 migration 差異。
2. 用一句話寫出「誰，做什麼，預期看到什麼」。選下表一列，先跑一次對應測試。把指令最後的 `quick` 換成該列的測試名稱。
3. 找一個相似測試，新增一個能重現問題的例子。只改相關函式或畫面。權限變更也要測「無權的人直接送請求」。
4. 再跑同一組。確認通過後跑 `all`、`git diff --check` 和 `git status --short`。回報所改檔案、指令結果、略過的測試及剩餘風險。

## 選一列開始

| 需求 | 先開這裡 | 測試檔 | 測試名稱 |
|---|---|---|---|
| 組織、角色、設定版本 | `workflows/governance.py` 的 `validate`、`publish`，入口 `workflows/control.py` | `workflows/test_governance.py` | `control` |
| 離職移交與帳號停權 | `workflows/handover.py` 的 `transfer`，先預覽再確認 | `workflows/test_governance.py` | `control` |
| Agent 提案與測試 | `workflows/agent_jobs.py`，檔案清單在 `scripts/release_tree.py` 的 `MODULES` | `workflows/test_governance.py` | `control` |
| 公司模型與自動修正 | `workflows/repair.py`、`workflows/agent_keys.py`、`workflows/agent_jobs.py` | `workflows/test_agent_repair.py`、`scripts/repair_fixture.py` | `release` |
| 隔離測試、部署、回復 | `scripts/isolated_check.py`、`workflows/releases.py`、`scripts/serve_release.py` | `workflows/test_agent_release.py`、`scripts/release_smoke.py` | `release` |
| 拖曳節點與主管選擇 | `static/route-map.js`、`static/flow.js`、`governance.resolve` | `scripts/route-map.test.cjs`、`workflows/test_governance.py` | `all` |
| 營運中心、查單、單格解鎖 | `workflows/operations.py` 的 `dashboard`、`intervene`，頁面 `templates/operations.html` | `workflows/test_operations.py` | `admin` |
| 會簽、代理、催簽 | `workflows/routing.py` 的 `current`、`decision`、`remind_one` | `workflows/test_routing.py` | `routing` |
| 公式、條件、跨單帶入 | `workflows/rules.py` 的 `calculate`、`matches`、`import_values` | `workflows/test_routing.py` | `routing` |
| 表單設計與發布 | `workflows/views.py` 的 `template_new`，前端 `static/studio.js`、`static/flow.js` | `workflows/test_studio.py` | `forms` |
| 逐格編輯、送審、版本 | `workflows/services.py` 的 `cell_action`、`transition`，前端 `static/forms.js` | `workflows/tests.py` | `forms` |
| DXL、附件浮水印 | `workflows/dxl.py`、`workflows/previews.py`，入口 `workflows/views.py` | `workflows/tests.py` | `forms` |
| 文件授權、Office、AI | `documents/services.py` 的 `visible`、`allowed`，入口 `documents/views.py` | `documents/tests.py`、`documents/test_collaboration.py` | `documents` |
| 備份、還原、草稿清理 | `documents/maintenance.py` 的 `run_tick`，入口 `documents/lifecycle.py` | `documents/test_lifecycle.py` | `backup` |

找不到入口時，在 `config/urls.py` 搜尋網址片段，沿著 view 找服務函式。樣式在 `static/`，共用選單在 `templates/base.html`。營運規則見[後台操作手冊](docs/OPERATIONS.md)。

## 如果你接的是後台維護任務

1. 執行 `python scripts/agent_check.py control`，預期末行 `PASS agent_check control`。使用前面指定的虛擬環境 Python。
2. 只讀對應表格的一列和 [系統管理手冊](docs/CONTROL.md) 對應小節。設定從 `/admin/control/?tab=org` 進入，分頁代碼依次為 `org`、`roles`、`flows`、`transfer`、`versions`、`agents`。
3. 變更設定要核對 `base`，禁止覆蓋舊版。交接與回復要先預覽。遇到 403 先查角色及原文件授權，遇到 400 先查缺漏、衝突和版本，別替自己加權。
4. 透過 Agent 維護提案時，只選同一任務需要的檔案，用「＋ 新增檔案」逐檔提供唯一原文與替換內容。按「送出並測試」。平台會在隔離環境自動套用修補。重新整理，看到「待管理員審核」就回報編號、底版、已驗證版本及測試範圍，停止並交給人。兩欄空白只測現行版，不能部署。
5. 修改資料模型時同步檢查 `documents/maintenance.py` 的 `LABELS`、`validate_backup`、`restore_backup`，使用合成資料實跑備份還原。

## 只會操作網頁的 Agent

1. 用自己的低權限帳號登入，點「系統管理 → Agent 維護」。缺少模組時請管理員補授權。不要借用管理員帳密。
2. 同一案可改多檔，每檔一段。例子可在測試站選 `admin`、`templates/operations.html`，原文填 `>OPERATIONS<`，替換為 `>營運中心<`。原文不唯一就先核對當前程式，禁止猜測或重複送件。
3. 若看到「模型修正中」或「已排入隔離重測」，等同一張提案完成，勿另送。最終失敗才抄下編號、版本、原因，核對原文後另送修正版。只在可信任開發副本跑 `python scripts/agent_check.py all`。不要執行來路不明的修補檔或審查文字。
4. 可用回報範本「提案 #___，檔案 ___，底版 ___，修改後 ___，狀態 ___，尚待人工審核。Oracle／GitHub CI ___」。沒有工程師或 CI 紀錄時填「未驗證」。[管理員演練與復原步驟](docs/AGENT-RELEASE.md)

### 公司模型回覆規則

只修正輸入 edits 內的片段。回覆單一 JSON 物件，列出需要修改的 path 與完整新 after。不要加 Markdown、解釋、其他路徑或命令。範例只修改一個片段，未列的檔案保留原提案。

```json
{"edits":[{"path":"templates/operations.html","after":">營運中心<"}]}
```

管理員先完成[公司模型設定](docs/AGENT-MODEL.md)。提案會傳送摘要、程式片段與簡化診斷。若不允許傳送，勾「本案不傳送至模型」。不要索取 API 金鑰。每次重測都必須取得新結果，只有待審核代表整批通過。

## 可直接貼給公司 agent 的任務

```text
先讀 README-AGENT.md 的「每次開始」與「營運中心」那一列。
只做一件事。在單據查詢新增按開單帳號精確篩選，保留原關鍵字搜尋。
例子：輸入 ann 時只列出 ann 的單據，不列出 anna 的單據。
驗收：清除後還原、翻頁保留條件、一般成員仍收到 403、過期單不出現。
先新增回歸測試，再改程式。只做本地修改，依序執行 quick、admin、all。
回覆改動、測試結果、未驗證項目。如果無法執行，貼出第一個去識別化錯誤。
```

## 建立環境

使用 Python 3.13 與 Node.js 22。已有專案虛擬環境可直接用。安裝依賴需要套件來源，日常檢查不需要啟動 Docker、建立 `.env` 或登入平台。

**Windows PowerShell**

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 scripts/agent_check.py admin
.\.venv\Scripts\python.exe -X utf8 scripts/agent_check.py all
```

**Linux**

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -c requirements-linux.lock
.venv/bin/python scripts/agent_check.py quick
.venv/bin/python scripts/agent_check.py all
```

## 怎麼判讀結果

- 開頭應為 `DB sqlite :memory: | temporary storage`。工具使用隨機測試密鑰、記憶體資料庫和暫存檔案。它會執行目前工作目錄中的專案程式，只在可信任的程式副本使用。
- `PASS agent_check admin` 代表營運中心測試通過。`PASS agent_check all` 包含兩個 Django app 和 JavaScript 測試。請保留 `skipped` 數量。SQLite 會略過部分併發測試。
- 遇到 `Missing django` 或 `ModuleNotFoundError`，確認使用專案的 Python 和依賴。`Missing Node.js` 時安裝 Node.js 再重跑 `all`。
- `Migrations for ...` 代表模型和 migration 不一致。先核對 `models.py`、`migrations/` 與備份格式。若任務沒要求改資料結構，先釐清原因。切勿直接在服務資料庫跑 `migrate` 排錯。
- 失敗先讀第一個 `FAIL` 或 `ERROR` 的測試名稱和最後一行錯誤，再看該測試。保留失敗用例，避免為了通過而放寬權限或跳過驗證。
- Oracle Free 是主要驗收環境。需要遠端驗證時，在 [Actions](https://github.com/Li-Syuan/folio-doc-platform/actions) 對照本次提交 SHA 和 [.github/workflows/tests.yml](.github/workflows/tests.yml)，逐一核對 Oracle、SQLite、PostgreSQL 和附件預覽。沒查到結果就寫「CI 未確認」。

## 交接邊界

- 只用合成測試資料。不要讀出、貼上或提交 `.env`、`data/`、憑證、客戶文件或登入資訊。測試程式並非隔離任意程式碼的安全沙箱。
- 變更表單前先鎖父文件，沿用 `services.get_locked` 和 `record_event`。簽核權限在伺服器重新驗證，保留開單者不可自簽、單人單格、唯讀附件和既有單據的版型快照。
- 若要動到正式資料、憑證、保留期限、還原或公開發布，先確認本次任務的授權。不要拿正式資料庫試跑測試。20 年留存與部署限制請查[需求基準](docs/REQUIREMENTS.md)及[部署手冊](docs/ORACLE-LAN.md)。
