# Oracle、內網與長期保存

Compose 預設使用 Oracle Free 23、專用 `folio` schema；Oracle 管理員密碼與執行帳號密碼分開，只從 `.env` 讀取。1521 僅綁 loopback 供本機測試，內網不公開 DB。Oracle Free 是開發驗證環境，不應據此推定正式版本、容量或企業授權足夠。

Oracle 避免了 CLOB 的 DISTINCT 與不支援的部分唯一索引；待審唯一性使用 nullable unique active_key。實際 Oracle 測試另外建立／刪除 `test_folio` schema，不接觸執行中的 `folio`。CI 的 system 帳號只用於隔離測試建 schema，正式 web／scheduler 不使用 system。

依據：[Django Oracle notes](https://docs.djangoproject.com/en/5.2/ref/databases/#oracle-notes)、[Oracle Free 容器設定](https://github.com/gvenzl/oci-oracle-free/blob/main/README.md)。

## 內網啟動

`.env` 加上 `LAN_HOST`（憑證與瀏覽器用的名稱或 IP）、`LAN_BIND_IP`（此主機的實際內網 IP）。使用固定 IP／DHCP reservation，換網路後重新核對。

```powershell
docker compose -f compose.yaml -f compose.lan.yaml up -d --build
docker compose -f compose.yaml -f compose.lan.yaml ps
```

平台 `https://<LAN_HOST>:8443`；保留的 Office 編輯器 `https://<LAN_HOST>:8444`。Caddy 使用內部 CA，並以 [default_sni](https://caddyserver.com/docs/caddyfile/options#default_sni) 支援未送 SNI 的 IP 客戶端。web 啟用 Secure cookies 與指定 CSRF origin。內網連接埠只綁 LAN_BIND_IP，勿設定路由器 port forwarding。另有 [本機 HTTPS 後台](https://localhost:9443/admin/control/?tab=agents) 只綁 `127.0.0.1:9443`，沿用同一公開 CA，不需新增 9443 的防火牆規則。資料庫、AI 與附件轉換器均不對 LAN 開 port。

目前測試主機為 `192.168.0.81`／Wi-Fi。防火牆必須由 Windows 管理員執行以下腳本；本次工具程序沒有作業系統管理員權限，新增規則被拒絕，不能當作已放行。主機直接連 8443 也被拒絕／拒連；目前只有容器私有路徑的 HTTPS 流程通過，尚未完成主機或實體客戶端的 LAN 驗收。

```powershell
pwsh -File scripts/enable-lan-firewall.ps1 -ServerAddress 192.168.0.81 -InterfaceAlias 'Wi-Fi'
```

規則限定 Private/Domain、指定 IP／網卡、LocalSubnet 與 8443/8444。勿關閉整個防火牆。若公司有端點防火牆或 AP client isolation，請由 IT 設定。

### 客戶端憑證

匯出 **公開 root.crt**（不是 root.key），本機存到忽略目錄：

```powershell
New-Item -ItemType Directory -Force data/lan
docker compose -f compose.yaml -f compose.lan.yaml cp gateway:/data/caddy/pki/authorities/local/root.crt data/lan/folio-root.crt
Get-FileHash data/lan/folio-root.crt -Algorithm SHA256
```

由 IT 透過可信管道核對指紋，在測試客戶端安裝 CA，或換成公司 CA 簽發的憑證。不要略過瀏覽器憑證警告、使用 `verify=False`，也不要公開 CA 私鑰。若瀏覽器顯示防毒軟體或企業 HTTPS 檢查服務的未受信任憑證，請勿輸入帳密或模型金鑰。請 IT 核對端點政策與信任鏈。使用 `verify='data/lan/folio-root.crt'` 只適用於實際收到本站 CA 所簽憑證的客戶端。

第二台電腦應先執行 `Test-NetConnection 192.168.0.81 -Port 8443`，再以不同帳號登入。共同開同一單據，驗證同格互斥、不同格可存、手動斷線與重新取得、簽核失效重簽、附件到期拒絕及浮水印。單機多個 HTTP session 經 LAN IP 測試不能代替真正第二台電腦驗收。

## 從舊 PostgreSQL 遷移

先停止 web、scheduler，保留 PostgreSQL 與原檔案 volume。切換前後必須使用**相同 migrations**，先在舊庫 migrate 再建立新格式快照；舊 schema 的 ZIP 會拒絕直接跨版還原。

1. 對舊 PG 啟動臨時 web 容器，覆寫 `DB_VENDOR=postgres`、`POSTGRES_HOST=db`，並把 `/app/data` 指向舊 `folio_documents`。執行 migrate、`workspace_snapshot create`，保存輸出的檔名。
2. 啟動 Oracle，執行 `docker compose run --rm --no-deps web python manage.py migrate --noinput`。
3. 執行 `docker compose run --rm --no-deps web python manage.py workspace_snapshot restore --name <經驗證的檔名>`。程序先留救援快照、驗證 hash、以不同檔名寫入還原代，再交易匯入資料。
4. 核對帳號、文件數、版本數、附件 hash、授權、審批、AI 檢索與原檔讀取。建立並保留 Oracle 的新快照。
5. 新部署使用 `folio_oracle_documents`，不得讓新排程刪到保留作回復的 `folio_documents`。舊 PG volume 及原始檔案卷保持封存；回復需整組 DB＋對應檔案＋相符程式版本，不能只切 DB 連線。

本次既有資料已由 PG 備份移入 Oracle，舊 PG 與舊 documents volume 保留，未刪除。正式大規模遷移需要額外容量及停機窗口。

## 20 年備份與恢復

日常完整 ZIP 預設保留 7 份；每年第一份成功備份另外固定保留至少 20 年，還原前救援備份同樣固定。法律保留中的文件存在時，新固定備份沒有到期日。ZIP 包含帳號／授權、正式文件全部版本、DXL 原始來源、表單、格子、審批、稽核與附件原始 bytes，manifest 校驗 SHA-256；預覽圖片可從原檔重建，不作唯一保存格式。

```powershell
docker compose exec web python manage.py workspace_snapshot create
docker compose exec web python manage.py workspace_snapshot validate --name <檔名>
docker compose exec web python manage.py workspace_snapshot verify
```

全庫還原必須先關閉 Office 編輯器並釋放表單格子；全部 session 會失效，所有鎖 token 清除，需重新登入。還原前的救援快照保留當時資料。

長期封存索引 `BackupArchive`、維護排程／工作佇列屬操作資料，不隨業務快照回滾；災難重建要另外保存其匯出或整個 Oracle 備份。JSON 快照包含密碼 hash 與私有資料，**不可放到 GitHub**。

本機 ZIP 仍可能被系統管理員刪除，不是 WORM。正式運行必須補上異地加密備份、不可改寫儲存／離線副本、Oracle RMAN 與歸檔日誌、CA／金鑰保管、監控告警、季度抽查與年度完整還原。訂出 RPO／RTO 並實測；目前沒有 PITR／HA 保證。快照驗證目前最多 10 GiB／50 MiB metadata，超過需改串流快照與分批匯出，不能無限制沿用 MVP。不得刪除過往支援還原所需的 schema、原始碼 release 與環境 lockfile。
