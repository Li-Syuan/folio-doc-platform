# 公司模型與多檔維護

進入「系統管理 → Agent 維護 → 多檔與模型設定」。只開放超級管理員儲存。可先把自動修正關閉，單獨使用多檔提案。預設每案最多 4 檔，上限 8 檔，每檔一段唯一原文及其替換文字。

## 第一次接線

沿用 [unit-helper-spec 的 Assistants 接法](https://github.com/Li-Syuan/unit-helper-spec/blob/main/desktop_app/assistants_gateway.py) 與 [CompanyAssistant 的 Chat Completions 接法](https://github.com/Li-Syuan/unit-helper-spec/blob/main/desktop_app/gateways.py)。Folio 使用獨立憑證，沒有讀取 Windows 認證管理員或既有聊天紀錄。

1. 先確認公司允許把程式片段送到該服務，並核對公司端的存取與留存政策。請使用專門的程式修正助理，停用搜尋、外部工具、文件知識庫與寫入能力。
2. 用公司 HTTPS 網站登入。填入公司給的 API 根網址，含版本路徑，例如 `https://assistant.example.internal/v1`。勿填登入網址、尾端方法、查詢參數、金鑰或公用 OpenAI 端點。
3. 選擇模式。Assistants v2 填 `Assistant ID`，每次另建 thread，建立 message，啟動 run 時指定 `tool_choice=none`，輪詢後只讀同一 run 的文字。Chat Completions 填 `模型名稱`，使用 `POST /chat/completions`、`stream=false`。兩者都送 Bearer 授權，不跟隨重新導向。請勿將網址交給模型決定。
4. 在 HTTPS 後台填 API 金鑰並儲存。留空沿用現有金鑰。更換端點時須一併更換或移除後台金鑰。未使用後台金鑰時可用下方的主機設定。儲存只校驗格式，未向公司發送程式。開啟自動修正後，先在測試站以合成範例驗證。
5. 每張提案可自動修正 1–3 次，預設 1 次，另計首次測試。單次請求逾時 1–120 秒、模型等候上限 1–600 秒、提示上限 1–50000 字。當提案超出限制，請縮短片段。測試本身每輪限 300 秒。
6. 「設定版本 → Agent 模型與修正」可比較及回復設定。新設定套用到新送件。變更設定會停止舊提案後續的自動修正，已送出的模型請求可能繼續在公司端執行，回覆不會自動套用到其他版本。

## 金鑰與 CA

內網版使用隨專案提供的 Caddy 閘道。更新舊站時，請於網頁服務就緒後執行 `docker compose -f compose.yaml -f compose.lan.yaml up -d --no-deps --force-recreate gateway` 載入新設定。主機可經 [本機 HTTPS 管理頁](https://localhost:9443/admin/control/?tab=agents) 操作。請先依[內網指南](ORACLE-LAN.md)信任本站公開 CA，確認憑證有效後再輸入金鑰。直接使用 HTTP 只會顯示其餘設定，不會顯示金鑰欄位。

後台輸入的金鑰以 Fernet 加密，綁定端點及金鑰版本，存於 `agent_keys` 專用卷，與資料庫設定分開。金鑰衍生自部署站的 `DJANGO_SECRET_KEY`。測試容器不掛載此卷。作業系統及 Docker 管理權限仍須管制。請另行保管原始金鑰，工作區 ZIP 不含它。輪替、移除、換主機、還原舊設定或更換 Django 密鑰後，可能需重新輸入。舊設定不會復原已刪除的金鑰。

**選用的主機設定**。若公司要求固定可用端點或採主機注入金鑰，僅在主機 `data/agent.env` 設置下列項目。該檔由 agent-worker 單獨讀取，不要把金鑰放到通用 `.env` 或 Git。

```dotenv
FOLIO_AGENT_BASE_URL=https://assistant.example.internal/v1
# 只有主機提供金鑰時才需設定 UNITHELPER_API_KEY
# 若公司使用私人 CA，另指定以下路徑
# FOLIO_AGENT_CA=/run/agent-ca/company-ca.pem
```

主機提供金鑰時須同時設定 `FOLIO_AGENT_BASE_URL` 與 `UNITHELPER_API_KEY`，亦接受 `UNIT_HELPER_API_KEY`。若有設定主機端點，後台端點必須一致，即使用後台金鑰亦然。若移除後台金鑰且主機有提供金鑰，後續新提案會改用主機金鑰。停用模型請直接取消勾選自動修正。

私人 CA 的公開 PEM 檔放 `data/agent-ca/company-ca.pem`，不要放私鑰。更新主機設定後沿用原本 Compose 參數執行 `docker compose up -d --no-deps --force-recreate agent-worker`。禁止停用 TLS 憑證驗證。

## 每次送件與失敗處理

- 一張提案可跨多個已授權模組。多檔必須每檔都填原文，檔名不可重複。不想傳送片段時，勾「本案不傳送至模型」。舊客戶端省略 `policy_version` 時不啟用自動修正。
- 每次在單次隔離容器內套用整批差異並跑測試。只有隔離服務回報版本相符且測試失敗，才可能呼叫模型。逾時、服務異常、錯誤版本或單純檢查現行版本不會交給模型。
- 只傳送摘要、提案中的檔案路徑、模組、原文及替換片段和簡化診斷。不要放機密或單據。原始測試日誌、其他檔案和工作區資料不會附上。
- 回覆必須是 [README-AGENT 所列 JSON](../README-AGENT.md)。禁止變更原文或路徑、加入新檔、重複檔案及執行工具。修改後會重建整批差異，再排隊測試。遇到重複版本、格式錯誤、連線異常、撤權或超過次數時停止。
- 審查者可展開失敗版本查看差異，再逐檔核對最後版本。請核對業務行為，特別留意權限、資料外送或跳過檢查的變更。測試通過仍需另一位超級管理員核准及部署。詳見[部署與整批回復](AGENT-RELEASE.md)。

## 不使用公司憑證的驗收

在可信任開發副本執行 `python scripts/agent_check.py release`。再執行 `python scripts/release_smoke.py`。Docker 演練使用測試容器本身的 loopback、臨時 CA 和合成回覆，實跑 Chat Completions 的 HTTPS 對話、多檔失敗與重測、審核、部署及回復。同一演練也會透過 HTTPS 模擬 Assistants 的 thread、run 及指定回覆讀取。拒絕工具請求另有單元測試。請在公司測試站另驗證真實網路、TLS、憑證、Assistant ID、模型輸出格式及服務相容性。
