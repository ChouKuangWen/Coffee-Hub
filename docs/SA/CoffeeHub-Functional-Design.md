# Coffee Hub — 整合式 FRD

| 項目 | 內容 |
|---|---|
| 文件版本 | v0.1，待使用者人工審查 |
| 整理日期 | 2026-12-01 |
| 需求基準 | [Coffee Hub SRS v0.3](CoffeeHub-System-SRS-v0.2-修訂正式版.md)，現行 SYS-FR／SYS-NFR、資料規則及 Chapter 13 |
| 檢查方式 | 靜態讀取程式、Models、Schemas、SQL、Vue 與 Compose；未啟動服務、執行測試或連線 Database |
| 文件用途 | 第一版唯一一份功能與必要技術設計；不另建立 SD、TASK 或 Gap Analysis 文件 |

本文件的技術細節均為**建議設計，待審查**，SRS 已核准的業務規則維持不變。文件仍為 v0.1 草案，尚未核准開發，也不表示設計已完成實作或通過測試。API 與 DTO 的主要定義集中於 8.1，資料結構 Schema 集中於 8.2，各章流程均引用這些契約。

## Chapter 1 — 文件目的及設計原則

SRS 主要定義系統的功能需求與業務規則，FRD 則進一步說明各項功能的實作方式。本文件所描述的設計，代表後續預計開發或調整的內容，不表示相關功能已經完成。既有功能的實作狀況以目前可查證的程式碼為準。若遇到 SRS 尚未明確規範的功能或特殊情況，應先記錄並確認，不得自行擴充功能或變更既定的業務規則。

技術組合沿用單一 Vue 3 專案，搭配 Vite／Vue Router／Pinia／Axios；後端使用 FastAPI／Pydantic／SQLAlchemy Async／asyncmy，資料庫使用 MySQL。保留 API、Service、CRUD 分層，由 Service 控制 Transaction；同一個 Transaction 中的流程，不能呼叫會自行 Commit 的共用函式。不引入新 Framework、Queue 或微服務。

第一版只供隔離測試、驗收及作品展示，使用虛構資料，以本機 Docker Compose 驗收。沿用 `APP_ENV=test` 與 `ENABLE_SIMULATED_CHECKOUT` 控制模擬異動；GCP／GCS 另外驗證，不作為本機啟動的必要條件。不新增金流、物流、退款、退貨、AI、部分取消或自動拆單。

DEC-005、040 不作實作依據；分別依 DEC-049 單一 Seller 結帳與 DEC-056 精簡效能驗收。SRS Chapter 11 及 Appendix 只作歷史參考。Repository 中既有的驗收報告只適用於各自記錄的版本與範圍，不代表本次定稿需求已全部通過。

### 1.1 系統架構與一般 Request

```mermaid
flowchart LR
    B["桌面與手機瀏覽器"] --> N["Nginx：提供 Vue 靜態檔、處理 HTTPS、反向代理 API 至 FastAPI"]
    N --> V["單一 Vue 3：FrontLayout / AdminLayout"]
    V --> X["Axios / Pinia / Router Guard"]
    X --> N
    N --> A["FastAPI：Middleware / Dependencies / API"]
    A --> S["Service：授權、業務流程及 Transaction"]
    S --> C["CRUD / SQLAlchemy Model"]
    C --> D[("MySQL InnoDB")]
    S --> I{"圖片儲存模式"}
    I --> L["Local：Host 指定目錄，Backend 可寫"]
    I --> G["GCP：GCS"]
    N --> R["Local media：同目錄唯讀映射"]
    R --> L
```

上圖說明預計採用的架構，其中 Local 儲存、Layout 與 HTTPS 設定仍待實作。本機已有的 GCS emulator 是 GCS 模擬服務，不能視為 Local 儲存已完成。GCP 沿用既有部署方向，但本版不要求部署 Cloud Run／Cloud SQL。

| 層級／既有位置 | 責任與邊界 |
|---|---|
| Vue Views、Components、Stores、api.js | 負責輸入、導覽、畫面狀態與 API 呼叫；成交價、資料歸屬及最終權限仍由後端決定。 |
| Nginx | 提供 Vue 靜態檔案、處理 HTTPS 連線，並將 API 請求反向代理至 FastAPI。前後端透過同一來源存取，是此部署架構的效果，不是反向代理的定義。 |
| FastAPI Middleware | 負責對應的安全檢查、請求處理及相關設定，包含 CORS／CSRF、安全標頭、限流與 request_id。前端路由限制或 Nginx 路徑代理都不能取代 FastAPI 後端的角色權限驗證。 |
| API／Pydantic Schema | 解析 Path／Query／Body、呼叫依賴、驗證輸入，並使用明確列出欄位的 Response DTO |
| Dependencies | 驗證 JWT／Session、帳號是否啟用，以及目前資料庫角色與版本；敏感讀取或寫入操作仍須在 Service 取得鎖後重新驗證 |
| Service | 檢查操作是否允許、取得必要鎖定，並處理金額、狀態、完整 Transaction、Audit Log 與錯誤轉換。 |
| CRUD／Model | SQL 查詢、INSERT／UPDATE／DELETE 與 flush；Model 定義欄位、關聯及約束，不自行 Commit 核心業務 |
| MySQL／圖片儲存 | InnoDB 保證同一資料庫內 Transaction 的原子性。檔案／GCS 無法與 MySQL 一起原子 Commit，因此須先保存操作意圖，再以重試處理未完成的操作。 |

一般 Request 會由瀏覽器經 Nginx 送到 Middleware。通過 Schema／Dependencies 驗證後，再交給 Service，透過 CRUD／Model 讀寫資料，最後組成 DTO 回傳。需要 Commit 的 API 只在 Service 成功完成必要業務與 Audit Log 後回成功。唯讀查詢不會為了清理收件資料而寫入 DB，但敏感查閱仍先可靠保存自己的 Audit Log。

### 1.2 環境差異

| 項目 | 本機開發／驗收 | 選擇性 GCP 驗證 |
|---|---|---|
| 執行 | 同一 Vue／FastAPI／MySQL 的隔離 Compose project | 沿用部署設定方向；驗證版本與結果另列 |
| 圖片 | Host 指定目錄 bind mount；無 GCP key、無 GCS 前置條件 | GCS bucket／環境前綴與權限隔離 |
| 憑證 | 明列同源 HTTPS／本機信任憑證；HTTP 工程測試不能冒稱正式驗收 | HTTPS、受控 secrets，不能複製本機不安全例外 |
| 資料 | 全部虛構，開發與驗收 DB／圖片／備份目錄分開 | 獨立雲端測試資料與儲存範圍，不混用開發資料 |

### 1.3 人工審查決策與 SRS 待核准澄清

本次將 REV-01～21 整合至 FRD，不修改 SRS、DEC 或程式。REV 是人工審查方向，不代表設計已實作／驗收。DEC-056 依現有 SRS 繼續有效，不重訂固定負載或 P95 門檻。

**SRS 待核准澄清集中於下表。** 後文的商品與會員欄位限制是 REV 的目標設計，閱讀時須一併參考此註記，不能視為已與 SRS 完全一致。批准修改 FRD，不代表已核准修改 SRS，也不會讓有衝突的權限自動生效。

| REV／範圍 | 現有 SRS 依據與差異 | FRD 整合方式與邊界 |
|---|---|---|
| REV-02 商品建立 | Chapter 3.2、FR-006 第 1 點對 Admin 全域商品操作的描述較廣，未排除建立 | 僅 Seller 建立、owner_id 後端取得是 REV 方向，保留待核准澄清，不透過 FRD 直接取消 SRS 原有權限 |
| REV-07／08 商品更新 | 同上，Admin 全域修改與僅所屬 Seller 改售價／庫存／基本欄位不一致或範圍不明 | 正常建單扣庫存／合法取消退庫存不受限制；Admin 保留已核准上下架、必要圖片管理，其他直接修改不假稱已獲 SRS 一致授權 |
| REV-04 會員個資更新 | FR-004 第 1 點的「Admin 可管理授權範圍會員」未明確限定代改欄位 | REV 禁止 Admin 代改他人的 username／Email／電話／地址；合法查閱、停用及 Seller 審核保留，SRS 管理範圍待核准澄清 |

有上述差異的 API、矩陣與驗收均屬 REV 方向，不能用其測試結果宣稱 SRS 衝突已消除。既有 Admin 歸屬商品不自動轉給 Seller 或改寫 owner_id；遇到無適格 Seller 可執行的修改，列異常處理，不新增管理修改例外。

## Chapter 2 — 既有系統與修改範圍

以下以靜態檢查結果說明目前程式與目標設計的差距。「部分完成」表示已有程式，但仍未完全符合現行需求；「可沿用」表示可作為開發基礎，實際行為仍須依本版需求測試。

| 功能 | 本次靜態確認與依據（路徑相對 Repo） | 實作方向 |
|---|---|---|
| 登入／Token：部分完成 | `backend/app/services/auth_service.py`、`core/jwt.py`、`dependencies.py` 已檢查帳號啟用狀態、目前角色、token_version 與 Session 撤銷狀態。`api/auth.py` 目前只有共用登入入口。 | 沿用 JWT 與撤銷機制，新增 Admin 登入入口及角色限制，並調整回應，避免輸出完整 Token。 |
| 會員／Seller 審核：部分完成 | `services/account_service.py` 已提供申請、Admin 審核、同帳號升級、撤銷憑證及停用後商品下架。`schemas/users.py`／`api/users.py` 已有個資維護與審核介面。 | 沿用既有流程，補上會員摘要、敏感詳情及本人資料更新契約。REV-04 的差異依 1.3 保留待澄清註記。 |
| 商品：部分完成 | `services/product_service.py` 已處理商品歸屬鎖定、價格驗證與軟下架。`schemas/products.py` 的讀取結構仍共用 owner_email 欄位。 | 沿用 CRUD，分開公開與管理用 DTO。REV-02／07／08 的欄位授權差異依 1.3 待 SRS 澄清，目前實作不能視為已符合需求。 |
| 圖片：部分完成 | `services/image_service.py` 已檢查圖片實際內容，並處理 EXIF 清理、資產登記、引用與延後清理。`core/gcp_storage.py` 及儲存流程目前仍依賴 GCS。 | 沿用安全檢查與操作意圖紀錄，新增指定目錄的本機儲存。現有安全等待期的預設值不代表 SRS 已核准的政策。 |
| 購物車：部分完成 | `api/cart.py` 已限制只能操作本人資料，並提供數量驗證與鎖定；購物車不預留庫存。目前尚未比對買家與商品 owner_id。 | 補上後端自購檢查，並將 `views/Cart.vue` 改為選取同一 Seller 的商品，另行輸入收件資料。 |
| 模擬訂單：部分完成 | `services/order_service.py:create_order_service` 已在同一個 Transaction 建立明細、扣庫存並移除選取品項。目前只比對品項雜湊，尚未限制單一 Seller 或禁止自購，也未保存收件資料與 username。 | 沿用既有 Transaction 流程，補齊 DEC-049／051／053，並將收件內容納入冪等比對。 |
| 訂單查詢：部分完成 | `seller_order_view` 目前只回傳本人品項合計等摘要。`schemas/orders.py`／`models/orders.py` 尚無收件資料與買家帳號欄位；明細 DTO 已包含必要的歷史交易欄位。 | 補上列表與詳細 DTO、歷史欄位、依狀態遮罩及敏感查閱 Audit Log。保留明細的必要輸出，並驗證其他 API 無法繞過限制。 |
| 取消／庫存：部分完成 | `request_cancellation` 目前只允許買家申請，`review_cancellation` 只允許 Admin 審核。出貨依本人商品明細彙總處理，但未檢查是否有待審申請。`models/order_cancellation.py` 已保存原因與審核紀錄。 | 改為買賣雙方皆可申請、由對方審核，並新增 Admin 特殊取消。一般核准與特殊取消共用安全退庫存流程，舊混合單仍受限制。 |
| Audit Log：部分完成 | `services/audit_log_service.py` 已支援在同一個 Transaction 寫入、Admin 查詢、Fail Closed 及到期清理。目前 SENSITIVE_READ 仍分類為保存三年，敏感讀取 helper 也只允許 Admin 使用。 | 依 DEC-055 將三類敏感查閱改為保存一年，並增加 Seller 的授權讀取；Seller 仍不得查詢 Audit Log。 |
| 收件清理／備份：尚未找到完整實作 | Orders 尚無收件欄位或專用的訂單結束時間。`backend/scripts` 也未見完整的收件清理與正式備份還原程序。 | 新增清理、受控備份還原及結果追蹤機制；本次不操作目前資料。 |
| Vue 前後台：部分完成 | `frontend/src/router.js` 目前共用登入入口，Router Guard 的角色限制尚不完整，只有 AuditLogs 設有特定角色檢查。`views/Users.vue` 已有 Seller 申請審核，`Orders.vue` 則仍使用待調整的舊版 Admin 一般取消審核流程。 | 沿用畫面元件與 Stores，分開 Layout、路由及登入入口，並替換舊取消操作。 |
| Docker：部分完成 | `docker-compose.yml` 已使用 MySQL volume，但仍掛載 GCP key。integration／local Compose 依賴測試 fixture，本機圖片透過 fake-gcs-server 提供；demo 則有靜態圖片。 | 整理可重現的本機設定，明確指定 host 圖片目錄。emulator 或 demo 靜態圖不能代替新圖片上傳的驗收。 |
| 系統運作狀態檢查與測試：部分完成 | `main.py:/health` 目前只回傳 ok，確認後端有回應，尚未完整檢查相依服務是否可用。`backend/tests/unit`、`tests/integration` 已有帳號、建單、取消、圖片與 Audit 測試；`docs/acceptance` 保存舊版本報告。 | 補上相依服務檢查並更新舊案例。不能直接將舊版測試結果視為本版已通過驗收。 |

資料定義已核對 `models`、`schemas`、`database/init.sql` 與 `database/migrations/001`～`005`。本次只檢查結構定義，尚未確認實際執行環境中的 MySQL Schema 或 Migration 版本；實作前仍須唯讀核對實際環境。

### 2.1 依賴與相容性

| 修改群組 | 主要既有模組／依賴 | 必須一起檢查的相容性 |
|---|---|---|
| 登入與登入狀態 | `api/auth.py` → `auth_service.py` → `core/jwt.py`／`models/refresh_token.py`；所有受保護 API 都使用 `dependencies.py`。 | TokenResponse 原本會回傳完整 Token。改為 Cookie-only 後，須同步調整 Login.vue／api.js，並檢查使用 Bearer 的工具是否仍依賴舊回應。 |
| 帳號管理 | `account_service.py` 與 `user_service.py` 共用 Users、seller_applications、憑證撤銷及 Audit Log。 | 一般 PUT 不得修改角色或停用帳號。資料更新與停用同時發生時，須重新驗證狀態；舊 DELETE 會員入口仍只執行停用。 |
| 建單與取消 | `api/orders.py`／`schemas/orders.py`／`order_service.py`／`crud/orders.py` | 舊版建單尚未納入 recipient，請求指紋也未包含收件資料，因此新舊程式不能同時提供不相容的建單契約。新版一般取消改由交易另一方審核，出貨則以單一 Seller 訂單為單位；舊版 Admin 一般審核及依不同賣家商品明細彙總處理出貨的邏輯，不能直接套用到新單。 |
| 明細與查詢 | `schemas/order_items.py`、`order_items_service.py`、`crud/order_items.py` | 目前 OrderItemReadWithDetail 已包含必要的歷史交易欄位，不直接回傳完整 ORM 關聯資料，可沿用此方向。後續仍須檢查訂單歸屬與授權，並驗證新增收件欄位後無法繞過敏感資料讀取限制；不能因此誤稱既有 DTO 已洩漏完整會員資料。 |
| 圖片 | `product_service.py` → `image_service.py` → `gcp_storage.py`／ImageAsset | 目前 _scope、URL 與 cleanup 都以 GCS bucket 為基礎。新增 Local 儲存時，須同步檢查圖片路徑、網址與清理機制。既有 GCS URL 不改寫，圖片也不自動刪除。 |
| Vue | `router.js`、Navbar.vue、Login.vue、Cart.vue、Orders.vue、Users.vue、AuditLogs.vue | Navbar 目前只為 Customer 載入購物車，須補上 Seller 的買家入口。列表分頁與 DTO 調整時，畫面也須同步更新，並移除舊版 Admin 一般審核按鈕。 |
| 啟動與資料結構 | `main.py`、`models/base.py`、`core/config.py`、init.sql／001～005、Compose／Nginx | 須同時核對 Models 與實際 DDL。既有 init.sql 會執行 DROP DATABASE，只能用於已確認全新且隔離的資料庫。 |

本次不變更相依套件版本。`backend/tests` 與 `docs/acceptance` 可用來查找舊案例與證據，但不能將舊版 PASS 視為本次設計已通過測試。舊 API 呼叫端應在同一開發階段完成調整，不增加永久雙軌寫入機制，也不更換 Framework 版本。

## Chapter 3 — 帳號、登入與權限

### 3.1 入口與 Session

沿用同一套 Users／role_id 與 Session 機制，不新增 AdminUsers。前台 `/login` 呼叫 `POST /auth/login`，只允許角色 2／3；管理後台 `/admin/login` 呼叫新增的 `POST /auth/admin/login`，只允許角色 1。兩個入口都沿用 OAuth2 表單的 `username`、`password`。其中 `username` 實際填入的是 Email，畫面須標示「登入 Email」，避免與訂單保存的 `Users.username` 混淆。

建立 Session、簽發 Cookie 前，先檢查登入入口與目前角色是否相符。錯誤入口回 403，不簽發新憑證；Admin 由一般入口可看到管理登入提示，但不能取得買家權。成功回 `{user_id, role_id, role, redirect_to}`，不在 JSON 回傳 Access Token／Refresh Token。`GET /auth/me` 回本人安全欄位，不回傳密碼、Token 或撤銷機制的內部欄位。

沿用 HttpOnly Cookie `access_token`、`refresh_token`，並以簽章 double-submit CSRF 驗證請求；Axios 須帶上 Cookie 與 `X-CSRF-Token`。正式驗收使用同源 HTTPS，Cookie 設為 Secure、SameSite=Lax、Path=/。只有明確隔離的 HTTP 工程測試可關閉 Secure，這類測試不能算作 HTTPS 或跨裝置驗收通過。CORS 只允許明確列出的來源，登入與登出也須驗證 CSRF。

同一瀏覽器工作階段共用 Cookie，因此只允許一個登入操作身分（REV-01），不支援前後台各自登入不同帳號。切換身分時，須清除舊 Store、購物車、敏感資料及不適用的分頁結帳鍵；其他分頁在操作前也須重新驗證目前身分。沿用既有 Session 系統，不另建第二套。Token 不得寫入 localStorage、sessionStorage、URL 或日誌；REV-10 只允許在分頁保存非敏感的 checkout_key。

使用 RefreshToken.jti 作為 Session ID（JWT sid），以 `token_version` 記錄全裝置撤銷版本。更新憑證時，先檢查 Session 是否有效、是否到期、帳號是否啟用及版本是否相符，再依目前 Database 角色簽發 Access Token。一般登出只撤銷目前 sid，讓該 Session 更新前後的 Access Token 都失效；角色變更或停用則在同一個 Transaction 中遞增版本並撤銷全部 Session，重新啟用也不恢復舊 Token。

多個 API 同時收到 401 時，Axios 透過共用的 refresh Promise，等待同一次 Refresh Token 更新程序，避免重複更新。Refresh 成功後，一般適用請求最多自動重新發送一次；結帳 `POST /orders/` 不得由 Axios 攔截器自動重新發送（REV-09／10）。結帳結果不明時，應使用 `checkout_key` 查詢原訂單結果；若需重新提交，必須由使用者主動操作，並遵守原有請求鍵與內容的冪等規則。Refresh 失敗時，清除 Pinia 登入狀態及相關敏感資料，再依目前所在區域導向 `/login` 或 `/admin/login`。

### 3.2 角色與資料授權

| 操作 | 後端判定 |
|---|---|
| 註冊／個資維護 | 註冊固定 Customer；本人依權限改 username、Email、電話、地址；REV-04 禁止 Admin 代改他人個資，SRS 管理範圍依 1.3 待澄清；拒絕 role_id、is_active、token_version 混入 |
| Seller 申請 | 啟用 Customer，無待審申請；沿用 `/users/seller-applications`，重複待審 409；等待期間仍可購物 |
| Seller 審核／停用 | 有效 Admin；核准只處理啟用 Customer，同帳號升級；審核、撤銷與必要 Audit Log 都在同一個 Transaction 中完成。拒絕保持 Customer；停用 Seller 全商品下架，重啟不自動上架 |
| 購物車／建單 | 啟用 Customer 或 Seller，僅本人資料；Admin 403；Seller 自購拒絕 |
| 商品與圖片 | REV-02／07／08：僅 Seller 建立、自有 Seller 改基本欄位／售價／庫存；Admin 保留已核准上下架及必要圖片管理，SRS 差異依 1.3；上傳與關聯均重新驗證 |
| 訂單與取消 | 按 Chapter 6 的買家／銷售查詢模式、歸屬、狀態及欄位限制；不能靠猜測 ID 或前端 mode 取得權限 |
| 管理與 Audit Log | 管理動作檢查目前 Database Admin；Audit Log 僅授權 Admin，查閱本身亦留事件 |

每個受保護 API 都使用共用機制檢查登入、帳號是否啟用、目前角色與版本。寫入或敏感讀取時，取得鎖後仍須重新驗證，避免帳號在前次檢查後被停用或變更角色，卻仍可操作。Router Guard 只負責導向，不能代替 API 授權。

### 3.3 功能權限矩陣

V 表示仍須通過啟用、目前角色、歸屬及狀態檢查；「全域」也不授權任意改歷史。訪客能開啟登入頁不代表已取得受保護權限。

| 功能 | 訪客 | Customer | Seller | Admin |
|---|---|---|---|---|
| 公開上架商品／圖片 | V | V | V | V |
| 註冊 Customer／一般登入 | V | 一般入口 | 一般入口 | 一般入口登入拒絕，不授買家權 |
| 管理登入／管理 API | 只可開登入頁 | 拒絕 | 拒絕 | V |
| 本人允許的個資維護 | 拒絕 | V 本人 | V 本人 | 不得代改他人（REV-04；依 1.3 待澄清），不另擴張本人權限 |
| Seller 申請／審核 | 拒絕 | 本人申請 | 不重複申請 | 審核 |
| 會員管理／停用 | 拒絕 | 拒絕 | 拒絕 | V |
| 建立商品（REV-02） | 拒絕 | 拒絕 | V，owner_id 後端決定 | REV 方向拒絕；依 1.3 待 SRS 澄清 |
| 基本欄位／售價／庫存直接修改（REV-07／08） | 拒絕 | 拒絕 | 僅所屬 Seller | REV 方向拒絕；依 1.3 待 SRS 澄清 |
| 上下架／必要圖片管理 | 拒絕 | 拒絕 | 僅自有 | 保留既有核准授權 |
| 會員列表／敏感詳情（REV-03／05） | 拒絕 | 僅本人資料 | 僅本人資料 | 列表不含 Email／電話／地址；詳情不必填理由，但 Audit 失敗拒絕 |
| 購物車／模擬建單 | 拒絕 | 本人 | 本人，禁止自購 | 拒絕 |
| 購買訂單 | 拒絕 | 本人全單 | 本人全單 | 授權管理查詢 |
| 銷售訂單／完整收件 | 拒絕 | 拒絕 | 本人單，依欄位／狀態／Audit 限制 | 授權管理查詢 |
| 一般取消申請／審核 | 拒絕 | 本人買單／對方 Seller 申請 | 本人買單或銷售單／交易另一方申請 | 不作一般審核 |
| 特殊取消 | 拒絕 | 拒絕 | 拒絕 | 三種未出貨狀態、原因與可信證據 |
| 待出貨→已出貨 | 拒絕 | 拒絕 | 本人銷售單且無 pending | 不由此新增 Seller 出貨權 |
| 已出貨→已完成 | 拒絕 | 拒絕 | 拒絕 | V |
| Audit Log 查詢 | 拒絕 | 拒絕 | 拒絕 | V，查閱亦留事件 |
| 圖片清理 dry-run／實刪 | 拒絕 | 拒絕 | 拒絕 | 4.1 的受控維護條件 |
| 一般硬刪訂單／明細 | 拒絕 | 拒絕 | 拒絕 | 拒絕 |

### 3.4 登入、Refresh、Logout 與撤銷流程

```mermaid
sequenceDiagram
    participant UI as Vue
    participant API as FastAPI
    participant SV as Auth / Account Service
    participant DB as MySQL
    UI->>API: GET /auth/csrf
    API-->>UI: CSRF 值與 HttpOnly Cookie
    UI->>API: POST 對應登入入口，表單與 CSRF
    API->>SV: 驗證輸入／入口角色
    SV->>DB: 鎖 Users，檢查密碼、啟用與角色
    alt 入口或帳號不符合
        SV->>DB: 保存適用拒絕事件
        API-->>UI: 401 或 403，不簽發新 Cookie
    else 符合
        SV->>DB: 建 Session 與必要 Audit Log，Commit
        API-->>UI: 200，Set-Cookie，安全角色摘要
    end
    UI->>API: POST /auth/refresh-token，Cookie 與 CSRF
    API->>SV: 呼叫 Refresh 流程
    SV->>DB: Users → Session，重驗版本／撤銷／時效並 Commit
    API-->>UI: 成功更新 Access Cookie；否則 401
    UI->>API: POST /auth/logout，Cookie 與 CSRF
    API->>SV: 撤銷目前 sid
    SV->>DB: Users → Session，撤銷與 Audit 同交易 Commit
    API-->>UI: 200，清 Cookie
    Note over API,DB: Admin 核准角色／停用：Users → Session，版本遞增並撤銷全部，與業務及 Audit 同交易
```

JWT 的簽章與到期檢查只能確認 Token 本身是否有效，不代表帳號目前仍啟用；每次受保護請求也要查 Session／目前角色／版本。測試使用同一帳號的兩個 sid：登出 A 後 A 的舊 Access 與 Refresh 都失效、B 仍可用；停用或角色異動後 A／B 都失效，重新啟用帳號後也不能恢復舊憑證。

**設計原因與驗證：** JWT 搭配資料庫 Session 與版本檢查，才能立即撤銷憑證，不必等 JWT 到期。代價是每次受保護 API 都須查詢 DB，但可沿用既有程式，比新增 Redis 黑名單簡單；以 AUTH-02／AUTH-03 驗證。共用 Users 可避免兩套身分資料不同步，登入入口分區只區分操作範圍，最終仍由後端授權。一般登出只影響目前裝置；角色變更不能保留舊權限，因此必須撤銷全部裝置的憑證。

## Chapter 4 — 商品、圖片與購物車

### 4.1 商品與圖片

商品價格沿用 `Decimal(10,2)`，須為正數；庫存須為非負整數，前後端採相同限制。公開列表與詳情只回傳上架商品及必要欄位，不包含 owner_email 或 Users 關聯。管理查詢另用管理 DTO；本人或 Admin 查詢下架商品時，不能因使用公開路由而讓資料變成可公開存取。

商品寫入依 REV-02／07／08：只有 Seller 可建立商品，只有所屬 Seller 可直接修改售價、庫存及名稱、說明、產地、烘焙度等基本欄位。Admin 保留已核准的上下架與必要圖片管理，SRS 差異見 1.3。正常結帳扣庫存與合法取消退庫存仍由訂單 Service 執行。一般 DELETE 只將商品下架，不硬刪商品，也不改寫歷史明細。

沿用 Pillow 實體解碼、格式與宣告一致驗證、EXIF 清理、隨機檔名及既有限流，維持 JPEG／PNG／WebP、5 MiB、1 主圖＋最多 3 副圖。尺寸／像素等工程限制沿用現有可設定值並寫進 Schema 與錯誤提示，不能將程式中的安全等待天數視為已核准的保存政策。

保留 ImageAsset 登記與兩階段流程，不建立新的儲存平台：

1. 重新驗證商品歸屬，先 Commit 上傳意圖與必要 Audit Log，再儲存檔案。
2. 本機使用 `IMAGE_STORAGE_BACKEND=local` 與指定 `IMAGE_ROOT`；容器內路徑例如 `/data/product-images`，由 Compose bind mount 對應 host 明確目錄。使用隨機產生的相對路徑，拒絕路徑穿越、符號連結逃逸與任意外部 URL。
3. 本機先寫同目錄暫存檔再原子 rename；GCP 使用既有 GCS 上傳及 generation 條件操作。以簡單 local／gcs 分支沿用共用流程，不要求新 Framework。
4. 儲存成功後重新驗證權限並標為 ready；商品儲存時只接受本商品 ready 資產，新圖關聯成功才把舊圖列為等待清理；至少等待 30 天後，才可列為符合清理資格的候選。DB 操作失敗時仍保留可追蹤的意圖紀錄，不能立刻刪除舊圖。
5. 清理逐筆重新驗證環境、物件身分、保全及所有商品引用（含下架商品）；過安全期才刪。失敗保留候選、記固定錯誤碼並重試，不刪仍被使用的檔案。舊未登記 URL 不自動接管或刪除。

本機 Nginx `/media/` 以唯讀方式對應圖片目錄，不列出目錄內容，也不執行檔案；GCS URL 只在雲端提供。商品下架後，公開 API 不再輸出圖片 URL，但既有直連網址不保證立即失效。GCS 用量監控與預算告警只適用雲端；本機不初始化 GCS Client，也不掛載 GCP key。

依 REV-06，圖片成功解除引用或完成替換後，至少等待 30 天，才有資格列為可清理候選。解除引用時先記錄等待狀態與 cleanup_after，不表示已可刪除；實際清理仍須重新確認引用、環境、權限及保全。若圖片再次被引用，取消本次清理資格，下次解除引用時重新起算。

圖片等待期與備份最長 30 天是不同政策，不能共用設定。未曾引用或上傳失敗的資產，不得自行套用此起算點；清理條件未確認前，維持受控處理。

現有 `api/upload.py` 與 `process_image_cleanup` 將 dry-run／實際清理均限 Admin，實際刪除另檢查 `IMAGE_DELETE_ENABLED`；這是程式現況，不代表新增任意全域刪圖權。目標設計維持啟用且授權 Admin 的受控入口，Seller 即使只查 dry-run 也拒絕，不得清理他人圖片。實際清理逐筆重新驗證管理授權、資產與商品歸屬、引用、環境、保全及已確認安全等待期；SRS 未明確授權的額外範圍不得開放，改由既有核准範圍內的受控維護程序處理。

### 4.2 購物車

沿用 GET／POST `/cart`、PATCH／DELETE `/cart/{id}` 與現有 Cart Store。後端加入及更新品項時驗證商品、啟用、數量及本人歸屬，並拒絕 `Products.owner_id == actor.user_id`；建單仍獨立再驗。加車不扣庫存、不預留，查詢購物車時看到有庫存，不代表結帳一定成功。

Vue 依 Seller 分組，只能選同一 Seller 的部分或全部品項結帳；切換組別時不得自動合併不同 Seller 的品項。舊自有商品標為不可結帳，仍可由本人移除，不自動刪其他有效品項。下架品項不顯示公開圖片 URL，不能參與建單。

### 4.3 CRUD 與圖片異常流程

| 操作 | 處理步驟 | 失敗與相容處理 |
|---|---|---|
| 建立商品 | REV-02 方向：驗啟用 Seller → 鎖操作者 → Schema 驗價格／庫存 → owner_id 後端決定 → flush 商品 → 必要 Audit → Commit；依 1.3 待 SRS 澄清 | 不接受自行指派其他 owner；圖片先建立商品後再上傳，避免沒有商品就能綁任意圖片 |
| 更新／下架 | 事先讀取識別資料 → 鎖 Users／Products 後重新驗證角色、歸屬與欄位白名單 → Seller 自有更新／Admin 核准管理欄位（REV，依 1.3）→ Audit → Commit | 下架只改 is_active；調價不改舊明細，停用 Seller 不允許重新上架 |
| 加車 | 驗買家 → 鎖本人與既有品項／商品 → 非自購、上架、數量與當前庫存檢查 → 新增或累加 → Commit | 不預留；商品不存在／下架 404、自購 403、當前量不足 409；不刪其他品項 |
| 改數量／刪品項 | 以本人 user_id 限定查詢，數量更新重新驗證商品；DELETE 只刪本人指定品項 | 非本人 404；刪除下架或失效品項時，不要求商品先恢復有效 |
| 上傳／替換 | 驗內容 → 保存 uploading 意圖 → 寫暫存並完成儲存 → ready → PATCH 商品引用 → 舊圖進入至少 30 天等待 | decode／儲存／DB 任一失敗，原圖引用不變；孤立新檔依意圖重試或延後清理 |
| 圖片清理 | 授權 Admin、dry-run 預設 → 候選重新驗證 → 保存 deleting 意圖 → 實體條件刪除 → deleted | 外部刪成功而 DB 失敗，維持 deleting 重試；NotFound 可完成同一刪除意圖，不等於可刪任意路徑 |

儲存操作沿用既有呼叫的用途，建議提供 `put_new(asset, bytes)`、`inspect(asset)`、`delete_if_match(asset, identity)` 的 local／gcs 分支。Local 以受控路徑及已登記的 hash 識別檔案；GCS 則使用 bucket／object_name／generation。不能只憑檔名推測另一環境的檔案，也不能讓使用者輸入決定 IMAGE_ROOT 或 bucket。Local 的暫存檔與正式檔須位於同一檔案系統，rename 後仍須完成登記；流程中斷時，依操作意圖紀錄與檔案檢查結果恢復。

**設計取捨：** 本系統沿用現有的 ImageAsset 圖片管理流程，讓本機儲存與 GCS 共用相同的圖片登記、狀態管理及清理機制，避免另外建立一套圖片服務。

由於 MySQL 的 Transaction 無法同時控制圖片檔案的儲存與刪除，因此系統需要記錄圖片處理的中間狀態。當上傳、替換或刪除過程發生錯誤時，才能追蹤處理進度並進行後續修復。

後續透過 IMG-01／IMG-02 驗證圖片儲存失敗、重試及引用狀態變更等情境。本機測試通過不代表 GCS 雲端功能也已通過驗證。

本文所稱的 Local Storage 是指伺服器上的圖片儲存目錄，並非瀏覽器的 `localStorage`。

## Chapter 5 — 模擬訂單與 Transaction

### 5.1 API 與資料契約

修改現有 `POST /orders/`，沿用 `checkout_key` UUID 作 Idempotency Key，不另引入同義 Header。前端在每次結帳嘗試開始時產生請求鍵。若無法確認是否成功，重試時須保留原鍵與原內容；修改內容時須使用新鍵，不能在 timeout 後直接換鍵重送。

```json
{
  "checkout_key": "00000000-0000-4000-8000-000000000001",
  "items": [{"cart_item_id": 12, "quantity": 2}],
  "recipient": {"name": "測試收件人", "phone": "0900000000", "address": "虛構測試地址"}
}
```

Pydantic 使用 `extra=forbid`，不接受未定義的輸入欄位。品項不可為空或重複，quantity 須為正整數。三項收件欄位 trim 後都不可空白，儲存上限分別為 50／20／255 字元；電話不限定台灣手機格式，也不新增真實地址驗證。每次最多 100 品項的既有工程限制用來防止濫用，不是 DEC-056 的負載驗收門檻。

不接受 user_id、username、seller_id、單價、小計、total 或狀態由前端指定。後端讀取鎖定後的 `Users.username` 及可信商品資料；收件資料只取本次獨立輸入，不讀會員電話／地址。

建單成功回傳 201。相同請求鍵成功重送時，回傳 200、同一 order_id 及 `replayed=true`，只提供原訂單目前允許顯示的資料，不恢復清理前的內容。主要欄位為 order_id、status、buyer_username、seller_id、currency=TWD、total、created_at、items、recipient_state、recipient。金額以兩位小數字串傳輸，避免 JavaScript 浮點誤差；回應只能包含本人購買的訂單。

### 5.2 Transaction 與鎖定

沿用 InnoDB 行鎖與目前買家序列化方式，不假設所有 SQL 都遵守同一套全域鎖定順序。下表描述各流程主動取得的行鎖；新 Orders／OrderItems 是在 Products 驗證後 INSERT，不是先鎖住尚未存在的訂單。只鎖本次授權與一致性所需資料，多筆 Users／Products 分別按 ID 升冪處理，不為了符合鎖定順序而增加無關的鎖。

| 流程 | 主動鎖定與後續寫入 |
|---|---|
| 建單／購物車 | 建單：相關 Users → 既有同鍵 Orders 查詢 → 本人 CartItems → Products，驗證後 INSERT Orders／OrderItems／扣減紀錄，再 UPDATE 庫存、DELETE 本次購物車；購物車異動沿用買家 Users → CartItems → Products |
| 取消／出貨／完成 | 沿用操作者 Users → 既有 Orders；鎖本次需要的申請與明細，退庫存才鎖 Products。修改後的雙方取消與特殊取消須共用同一訂單序列化方式，不任意追加無關會員鎖 |
| 商品異動／停用 | 商品沿用操作者與擁有者 Users → Products；圖片關聯再鎖 ImageAsset。停用沿用操作者與目標 Users，撤銷 Session 並 UPDATE 該 Seller 商品；bulk UPDATE 的實際掃描／鎖定順序仍須核對，不視為已有逐筆升冪保證 |
| 圖片清理 | 現有程序為 Users → 所屬 Products → ImageAsset，再查鎖引用 Products，可能再次涉及其他商品；此路徑不符合原先宣告的單向鎖序，須與商品關聯流程一起實測 |

INSERT／UPDATE／DELETE、唯一鍵檢查及 FK 驗證，也可能取得紀錄或索引範圍鎖，因此上表不是完整的資料庫鎖定順序證明。已核對的 FK 包含 Orders→Users、OrderItems→Orders／Products／Users、CartItems→Users／Products 及 ImageAsset→Products／Users；新增庫存紀錄的 FK 也須納入分析。

CartItem.product、OrderItems.order／product 與 Products.owner 使用 joined 關聯。鎖定查詢須明確限制關聯載入，例如沿用 lazyload，並檢查實際產生的 SQL，避免不必要的聯表鎖。同時須控制 autoflush 與顯式 flush 的時點，不能只依 Python 函式順序判斷實際鎖定順序。

事先查到的識別資料只作為鎖定時的參考；取得鎖後用 current read／populate_existing 重新驗證身分、角色版本、歸屬、狀態、數量與庫存，不能沿用 ORM 舊值。識別不符即 Rollback，不在持有後段鎖時補鎖前段資料。單靠靜態分析無法證明不會發生 Deadlock；須以 MySQL Integration Test 驗證建單、商品修改、取消、出貨、停用及圖片關聯／清理競爭，依實際 SQL 與鎖等待結果調整，目前尚未實測，不能視為已解決。

1. 驗證測試環境、登入與 Request 格式，計算規範化請求指紋。預查所選購物車取得相關買家／Seller ID，按序鎖 Users，重新驗證啟用、角色與憑證版本。
2. 在同一個 Service 管理的 Transaction 查 `(user_id, checkout_key)`。已有成功訂單，先比較指紋；一致回原結果，不依賴已清空的購物車；不一致 409，不改原單。唯一索引保留作最後防線。
3. 尚無成功結果時，鎖本人選取 CartItems；要求全部存在且數量與請求相符。鎖 Products 後重新驗證實際 owner_id 與已鎖 Seller 一致；若識別改變則 Rollback，不在較晚階段追加較前面的鎖。
4. 驗證全部商品同一 Seller、非自購、商品上架、Seller 啟用、價格合法、庫存足夠。跨 Seller／自購／任一失效整次拒絕，不部分建單，也不自動拆單。
5. 用 Decimal 計算各小計及總額，驗證 `DECIMAL(10,2)` 範圍。建立一張 Orders 及全部 OrderItems，保存買家帳號、獨立收件、商品名稱、成交單價、數量與 Seller ID，不保存商品圖片。
6. 持鎖扣庫存，寫每個明細的扣減紀錄，只刪除本次選取 CartItems；其他 Seller 與未選品項保留。所有必要 Audit Log 同 Transaction 寫入並 flush。
7. 成功載入回應所需資料後 Commit；任一步驟失敗，包含明細、收件、庫存紀錄、清車或必要 Audit Log，全部 Rollback。禁止在內層 CRUD／helper 提前 Commit。

SQLAlchemy 驗證依賴可能已觸發 autobegin，實作須讓 Service 接管該 Session 的同一 Transaction，不能直接巢狀呼叫 `begin()`，也不能把 Savepoint 當成整個 Transaction。未知失敗回安全錯誤，不輸出 SQL 或收件 payload。Deadlock／Lock Timeout 一律完整 Rollback，回 503 TRANSACTION_RETRY；結帳後端不自動重試（REV-09）。使用者可用相同 checkout_key 與不變內容明確再次嘗試。Commit 結果不明須另以新 Transaction 安全查證，不得宣稱一定失敗；此查證不是重新執行建單。

### 5.3 冪等與並行

系統會根據購物車品項、購買數量，以及收件人的姓名、電話和地址，計算一組「結帳內容驗證碼」，用來確認同一個 checkout_key 是否重複提交相同的結帳內容。

驗證碼使用 HMAC-SHA256 計算，避免額外保存完整的結帳請求及收件資料。系統會記錄驗證碼的版本，以便日後更換金鑰時，仍能正確比對舊訂單。

如果使用相同的 checkout_key，且結帳內容一致，系統會回傳原本的訂單，不會再次扣除庫存；如果內容不同，則回傳 HTTP 409，拒絕此次請求。結帳資料清理後，也不能透過重新提交請求來覆寫或恢復已清除的收件資訊。

為避免同一位買家同時修改購物車與建立訂單，系統會先鎖定該買家的 Users 資料，使這些操作依序執行。當不同買家同時購買相同商品時，則透過 Products 行鎖控制庫存存取。取得鎖後，系統會重新確認最新庫存，只有庫存足夠的訂單才能成功建立。

只有已完成 Commit 的訂單，才能作為重複結帳時的查詢結果。如果訂單已成功建立，但因網路中斷而未收到回應，使用者再次提交相同的 checkout_key 與結帳內容時，系統應回傳原訂單，不得重新建單或扣除庫存。

舊版的 checkout_fingerprint 只包含購買品項資訊，未包含收件資料，因此不能直接當成新版的結帳內容驗證碼。舊版結帳鍵的識別與處理方式依 Chapter 8 規定，不得因此重新建立訂單或覆寫原有資料。

為進一步防止重複建單，資料庫使用 (user_id, checkout_key) 的 UNIQUE Constraint（唯一約束），確保同一位買家不能使用相同的結帳鍵建立多張訂單。

如果建立訂單時發生唯一鍵衝突，且已確認是 (user_id, checkout_key) 所造成，系統須先完整 Rollback 本次 Transaction，再開啟新的 Transaction，重新驗證使用者身分並查詢是否已有相同結帳鍵的成功訂單。不得在已失敗的 Transaction 中繼續執行查詢。

找到原訂單後，系統會依該訂單保存的結帳內容驗證碼版本進行比對：

內容相同： 回傳 HTTP 200、原訂單資料及 replayed=true，不再次扣除庫存。

內容不同： 回傳 HTTP 409，拒絕使用相同結帳鍵提交不同內容。

無法確認結果： 回傳適當的錯誤，例如 HTTP 503，不得直接認定訂單成功或失敗。

舊版結帳內容驗證碼仍依 Chapter 8 的相容規則處理。已知的結帳鍵競爭情況應妥善處理，避免直接產生未處理的 HTTP 500 錯誤。其他資料庫完整性錯誤（IntegrityError）也不能直接視為重複結帳。

### 5.4 分頁保存與結帳結果恢復（REV-10）

為避免使用者在結帳過程中因網路中斷或重新整理頁面，而無法確認訂單是否成功，前端會將本次結帳使用的 `checkout_key` 暫存在瀏覽器該分頁的 `sessionStorage` 中。此資料須與目前已驗證的使用者身分對應，避免不同帳號混用。

`sessionStorage` 只允許保存 `checkout_key`，不得保存收件人姓名、電話、地址、完整結帳請求或 Token。這些資料只會暫時保留在目前頁面的記憶體中，且 `checkout_key` 不能取代後端的身分與權限驗證。

當使用者重新整理頁面時，前端應先確認目前的登入身分，再利用保存的 `checkout_key` 查詢原本的結帳結果。系統不得自動重新送出結帳請求，也不能自行補齊已遺失的收件資料或產生新的結帳鍵重新下單。

**結帳結果查詢 API**

新增 `GET /orders/checkout-result/{checkout_key}`，提供 Customer 與 Seller 查詢自己先前的結帳結果。

後端必須確認使用者目前已登入且帳號有效，並根據 `actor.user_id` 與 `checkout_key` 查詢已完成 Commit 的訂單。前端不得自行指定 `user_id`，也不能查詢其他買家的結帳結果。

查詢結果分為以下三種情況：

- **HTTP 200：** 找到已成功建立的訂單，回傳 `CheckoutResult`，內容僅包含必要的訂單摘要，不包含收件人資料（`recipient`）。
- **HTTP 404（CHECKOUT_RESULT_NOT_FOUND）：** 目前查不到已確認成功的訂單。這不代表原本的結帳一定失敗，因為原請求仍可能正在處理。
- **HTTP 503（CHECKOUT_RESULT_UNKNOWN）：** 資料庫暫時無法確認訂單結果，應告知使用者目前無法查證。

如果查不到訂單，前端應顯示「尚無可確認結果」，讓使用者自行選擇再次查詢，或前往自己的訂單列表確認。**不得因為查詢不到結果，就自動重新建立訂單。**

**重新結帳與資料清除**

如果使用者仍停留在原本的結帳頁面，而且尚未遺失原始結帳內容，可以由使用者主動操作，使用相同的 `checkout_key` 與相同內容重新提交，並依原有的冪等規則處理。

但如果頁面已重新整理，導致原本的收件資料及完整結帳內容遺失，即使還保有 `checkout_key`，也不能自行拼湊資料後重新送出。

當系統確認原訂單已成功建立後，可以清除該次保存的 `checkout_key`。使用者登出或切換帳號時，也須清除不再適用的結帳鍵；其他分頁在操作前則須重新確認目前登入的身分。

前端清除資料只是狀態管理措施，不能取代後端的權限驗證。即使其他使用者取得相同的 `checkout_key`，也不得因此查閱原買家的訂單。

### 5.5 建單 Sequence 與實作邊界

```mermaid

sequenceDiagram
    participant UI as Cart.vue
    participant API as Orders API
    participant SV as Order Service
    participant DB as MySQL

    UI->>API: POST /orders/（checkout_key、items、recipient）
    API->>SV: 驗證 Schema、登入、CSRF 與測試環境
    SV->>DB: 開始 Transaction，鎖定 Users，查詢同鍵訂單

    alt 已有訂單，且結帳內容驗證碼相同
        SV->>DB: 確認目前查閱權限與資料狀態，結束讀取 Transaction
        SV-->>API: 回傳原訂單，replayed=true
        API-->>UI: HTTP 200，不重複建單或扣庫存

    else 已有訂單，但結帳內容驗證碼不同
        SV->>DB: 結束或 Rollback 本次 Transaction
        API-->>UI: HTTP 409 IDEMPOTENCY_CONFLICT

    else 尚無已成功建立的同鍵訂單
        SV->>DB: 鎖定 CartItems 與 Products，重新確認商品及庫存
        SV->>DB: INSERT Orders，flush 取得 order_id
        SV->>DB: 建立明細並保存買家帳號與收件資料
        SV->>DB: 扣除庫存、寫入 DEDUCT、移除本次購物車品項、保存 Audit Log

        alt 所有必要操作成功
            SV->>DB: flush 所有變更，準備 DTO，Commit
            API-->>UI: HTTP 201，replayed=false
        else Commit 前發生錯誤
            SV->>DB: 完整 Rollback
            API-->>UI: 回傳對應的安全錯誤，不保留部分建單
        else Commit 結果無法確認
            SV->>DB: 使用新的 Transaction 查詢原 checkout_key
            Note over SV,DB: 確認已提交才回原單，否則回結果不明
            API-->>UI: HTTP 200 原單或 503 CHECKOUT_RESULT_UNKNOWN
        end
    end

    Note over UI,DB: checkout_key 暫存於分頁 sessionStorage，不自動重新 POST
    UI->>API: 重新整理後 GET /orders/checkout-result/{checkout_key}
    API->>SV: 重新驗證買家身分與結帳鍵
    SV->>DB: 查詢本人已 Commit 的訂單，不重新建單
    API-->>UI: 200 訂單摘要／404 尚無結果／503 無法查證

```

建立訂單時，後端須依序完成資料驗證與權限檢查，確認所有條件符合後，才能正式寫入訂單。

首先，檢查請求大小、Schema 欄位格式、CSRF、登入狀態、帳號是否啟用及角色權限，再確認目前環境允許執行模擬結帳，並計算本次請求的「結帳內容驗證碼」。

接著，取得必要的資料庫鎖，重新確認使用者權限，並檢查相同的 `checkout_key` 是否已有成功建立的訂單。如果已存在，應比對結帳內容驗證碼，依原有冪等規則回傳原訂單或拒絕請求，不再執行建單與扣庫存。

如果尚未建立訂單，則繼續確認購物車品項及購買數量、商品是否屬於同一 Seller、是否為自購、商品與 Seller 的狀態，以及最新價格和庫存。全部驗證通過後，才建立訂單及相關紀錄。

已成功提交的訂單，即使原本的購物車品項已被清除，或商品後來下架，也不影響原訂單的查詢與重送結果。但後端仍須確認目前使用者具有查閱該訂單的權限，並遵守相關資料保存與清理規則。

**SQLAlchemy 的資料寫入與提交：**

`flush()` 會將 SQLAlchemy Session 中尚未送出的資料庫操作送至 MySQL 執行，例如新增 Orders 後取得 `order_id`。但 `flush()` 不等於 `Commit`，因此不能在此階段就通知前端結帳成功。

本系統的模擬訂單建立後，預設狀態為「待出貨」，不代表已完成付款，也不會產生付款成功事件。

SQLAlchemy 可能在 `flush()` 時依照 ORM 的相依關係安排 SQL 寫入順序，因此開發時須檢查實際執行的 SQL，不能單憑 Python `add()` 的呼叫順序判斷資料何時寫入。

訂單、明細、庫存異動、購物車更新及必要 Audit Log 都必須在同一個 Transaction 中完成。只有所有必要操作成功後才能 `Commit`；如果過程中發生錯誤，則須 `Rollback`，避免留下不完整的訂單資料。

### 5.6 冪等結果與故障處理

**結帳內容驗證碼的產生與管理**

為確認相同 `checkout_key` 是否重複提交相同的結帳內容，系統會根據購買品項、數量及收件資料，產生一組「結帳內容驗證碼」。

計算前須先統一資料格式，確保相同內容能產生相同的驗證碼：

- 購物車品項依 `cart_item_id` 由小到大排序，購買數量 `quantity` 使用整數。
- 收件人的姓名、電話及地址只移除前後空白，不修改中間的文字或電話內容。
- 使用 UTF-8 編碼及固定的 JSON 欄位順序，確保資料格式一致。

驗證碼使用 HMAC-SHA256 計算，避免為了比較重複請求，而額外保存一份完整的結帳資料。

系統須保存驗證碼版本，記錄對應的計算方式、資料處理規則及金鑰識別資訊，但不得將實際簽章金鑰存入資料庫。

當驗證碼規則或金鑰更換時，既有訂單仍須使用原本的版本進行比對，不得直接套用新規則重新計算。建議結帳內容驗證碼與 JWT 使用不同的簽章金鑰，並在輪替金鑰時保留舊版驗證能力，避免影響既有訂單的重複請求處理。

**結帳結果與故障處理**

| 情境 | 系統處理方式 | 資料庫與驗證重點 |
|---|---|---|
| 相同結帳鍵、相同內容 | 回傳 HTTP 200、原訂單及 `replayed=true` | 不重新建立訂單、扣庫存或清除購物車 |
| 相同結帳鍵、不同內容 | 回傳 HTTP 409 `IDEMPOTENCY_CONFLICT` | 不修改原訂單，也不新增任何資料 |
| 不同結帳鍵、相同內容 | 視為新的結帳請求，重新檢查購物車及庫存 | 已被清除的購物車品項不能再次結帳；系統不會自動恢復購物車 |
| 兩位買家同時購買最後一件商品 | 先取得商品鎖的交易先檢查並處理庫存；預期一筆成功回傳 201，另一筆因庫存不足回傳 409 | 最終庫存為 0，只有一筆扣庫存紀錄（DEDUCT），不留下失敗訂單 |
| 相同結帳鍵發生 UNIQUE Constraint 衝突 | 先完整 Rollback，再使用新的 Transaction 查詢原訂單 | 只將 `(user_id, checkout_key)` 的唯一鍵衝突視為重複結帳，不得忽略其他資料庫錯誤 |
| 發生 Deadlock 或 Lock Timeout | 完整 Rollback，回傳 HTTP 503 `TRANSACTION_RETRY`，後端不自動重試 | 使用者可主動使用相同結帳鍵及原內容再次嘗試 |
| Commit 已送出，但連線中斷或結果不明 | 使用新的資料庫 Transaction 查詢原結帳鍵，確認訂單是否已建立 | 確認成功才回傳原訂單；無法確認時回傳 HTTP 503 `CHECKOUT_RESULT_UNKNOWN`，前端保留原鍵 |
| 確認尚未 Commit，且發生非預期的資料寫入錯誤 | 完整 Rollback，回傳 HTTP 500 `CHECKOUT_FAILED` 及 `request_id` | 不得將資料庫原始錯誤訊息或收件個資回傳給前端，也不得記錄敏感內容 |

**設計原因與驗證方式**

本系統每張訂單只允許包含同一位 Seller 的商品，讓訂單金額、出貨、取消及資料存取權限都有明確歸屬，不需要額外處理跨 Seller 拆單。此部分透過 ORD-01／ORD-02 驗證。

建立訂單時，所有資料庫操作都在同一個 Transaction 中完成，包括建立訂單與明細、扣除庫存、更新購物車及寫入必要紀錄。相較於分多次 Commit 再處理失敗補償，這種方式較容易維護，也能確保資料庫操作的一致性。

庫存控制使用 InnoDB 行鎖，讓不同買家同時購買相同商品時，必須依序取得商品鎖並重新確認庫存，避免直接使用過期庫存造成超賣。不過，同時競爭相同商品仍可能產生鎖定等待或 Deadlock，因此必須透過實際測試確認。

為防止重複建單，系統使用 `checkout_key` 搭配資料庫唯一約束，而不只是依靠前端停用結帳按鈕。同時使用 HMAC-SHA256 產生結帳內容驗證碼，辨識相同結帳鍵是否提交了不同內容，並避免額外保存完整收件資料。相對的，系統也須妥善管理驗證碼版本與簽章金鑰。

上述設計透過 TX-01～TX-03 及 IDEM-01～IDEM-03 進行驗證，包括重複結帳、不同內容衝突、庫存競爭、Transaction 失敗及結果不明等情境。只有完成實際測試後，才能確認這些機制是否正確運作，不能僅憑設計文件認定已解決所有並行問題。

## Chapter 6 — 訂單查詢、狀態與取消

### 6.1 查詢 DTO 與欄位控制

沿用買家 `/orders/user/{user_id}`、銷售 `/orders/seller`、Admin `/orders/all` 及詳細 `/orders/{id}`；列表統一分頁。Seller 詳細沿用 `sales=true`，後端仍須獨立驗證，不能因參數存在就授權。

| 模式 | 列表與詳細回應 |
|---|---|
| 本人買單 | 列表摘要；詳細含保存的帳號、成交明細與尚未清理的本人收件資料；非本人查詢時拒絕 |
| Seller 銷售列表 | 訂單編號、保存的 buyer_username、status、created_at、單一 Seller 訂單商品總額及操作能力；完全不回 recipient 物件 |
| Seller 銷售詳細 | 本人單的保存商品名稱／單價／數量／小計／總額；非終止狀態經可靠審計才回完整收件；取消／完成立即電話地址 `***`、姓名保留至清理；清理後三項不再回原值 |
| Admin | 依管理權查詢；完整敏感資料及 Audit Log 結果須先完成可靠查閱審計，不因管理角色免除 |
| 舊混合單 | 買家／Admin 維持既有授權；Seller 只回可信歸屬的本人商品及本人品項合計，不回整單 total、其他 Seller 商品或完整收件資料，也不開放一般取消 |

收件狀態區分 `provided`、`missing`、`cleared`；已逾期但尚未實際清理另以 `expired` 顯示「已逾期，待清理」，不回收件三欄。畫面依權限顯示，缺資料為「未提供」，實際清理完成才為「已清理」；遮罩另以 `recipient_masked` 表達，不能把遮罩或禁止回傳當成 Database 已清除。缺歷史 username 顯示「未提供」，不從 Users 補值；明細名稱／Seller 缺少可信來源亦保留缺漏，不修改歷史資料。

所有讀取都使用明確列出欄位的 DTO，不直接將 Order.user、OrderItems.order／product／owner 等 ORM 關聯轉成回應。現有 `/order_items` 查詢也使用相同授權與 DTO，不能透過表頭 total 或會員欄位繞過限制。直接 POST／PATCH／DELETE 明細及 DELETE 訂單仍須拒絕。Seller 即使看得到買家 username，也不因此取得 `/users/{buyer_id}` 的查詢權限。

### 6.2 狀態轉換與取消

| 來源／操作 | 操作者與條件 | 成功結果 |
|---|---|---|
| 模擬建單 | 啟用買家、符合 Chapter 5 | 新單待出貨；待付款／已付款只保留受控測試用途，不新增付款 API |
| 待付款／已付款／待出貨，申請取消 | 本人買家或該單 Seller、原因 trim 後非空、非舊混合單、無待審 | 新 pending 申請；訂單與庫存不變，禁止出貨 |
| pending，拒絕 | 交易另一方；review_note trim 後 1～500 字必填，不得申請人或第三方 | rejected，保留備註／審核人／時間／結果；原申請原因、訂單與庫存不變 |
| pending，同意 | 交易另一方，訂單仍可取消且可信扣庫存 | approved，正式已取消並退一次；同一 Transaction |
| 未出貨三種狀態，特殊取消 | 啟用授權 Admin、非空原因、可信整單扣減與安全退還 | 已取消、退一次、結束原 pending；不需雙方同意，同一 Transaction |
| 待出貨→已出貨 | 本人 Seller，無 pending；新單全部明細同 Seller | 整張單標示模擬已出貨，不新增真物流 |
| 已出貨→已完成 | 啟用授權 Admin | 完成並記可信終止時間，不代表實際送達 |
| 已出貨／已完成／已取消，要求取消 | 任一角色 | 409，不開放一般或特殊取消 |

修改現有取消 API，新增 `POST /orders/{id}/special-cancel`；原因沿用現有最多 500 字工程限制，不能空白。一般審核的 decision 沿用 approved／rejected；REV-11 要求 rejected 的 review_note trim 後必填 1～500 字，approved 可省略或 null（提供文字時最多 500 字）。缺少、空白或超長拒絕備註回 422，無申請／訂單／庫存異動；不能改寫原申請原因。伺服器依申請人與交易雙方識別審核人，前端不能指定 reviewed_by。

取消申請、審核、出貨、完成與特殊取消，都依 Chapter 5.2 先鎖定操作者 Users 與同一 Orders，再鎖定必要的申請和明細，重新確認最新狀態及 pending；需要退庫存時才鎖相關 Products。申請／決定與必要 Audit Log 在同一個 Transaction 中保存。拒絕申請時，也須在取得鎖後確認申請仍為 pending，不能覆寫 Admin 已結束的申請。Orders 行鎖與唯一約束共同限制同一訂單只能有一筆 pending。

特殊取消成功後，將 pending 標記為 `closed_by_admin`，記錄執行者、原因與時間，不將此結果記成買賣方同意；原原因與審核歷史不覆寫。若一般核准先成功，後到的特殊取消回衝突，不再退庫存；反之一般審核不得成功。相同已完成決定的重送可回原結果，不新增事件或庫存異動；不同決定 409。

Admin 特殊取消須記原因及必要前後值，但不能修改成交價、商品明細或原始收件資料。其他「例外更正」不是通用 PATCH 授權；本版只提供上表已核准操作，不新增任意改歷史／庫存或硬刪入口。獨立測試清理不在業務 API 內，也不得當作個資到期清理。

### 6.3 退庫存與舊單安全

一般核准與特殊取消共用退庫存 Service。退還前須確認訂單未出貨、尚未退還，且所有明細與商品都可識別、數量合法，整單退還也不會造成數值溢位。新單以 Chapter 8 的扣退紀錄作為可信證據；`stock_deducted` 只是相容旗標，不能單靠它或目前的 Products.stock 判定曾經扣庫存。

取得 Products 鎖後逐項退庫存，插入唯一 RETURN 紀錄，將訂單設為已取消，並設定 stock_returned_at、terminal_at。必要時一併結束 pending，保存必要 Audit Log，最後只 Commit 一次。任一步驟失敗都須全部 Rollback；之後以獨立 Session 保存必要異常及 request_id，不包含完整收件資料。若診斷紀錄也無法可靠保存，須發出受控告警並回傳失敗，不能回報取消成功。

舊混合單不拆單、不改原 Seller／金額，不套新版一般取消或部分取消。只允許 Admin 依特殊規則評估整張未出貨訂單的可信扣減與完整退還範圍；無法證實、原商品不存在或歸屬缺漏時維持原狀，回 `STOCK_EVIDENCE_REQUIRED` 等可追查錯誤。不得由 Migration 假造扣減或從現值補歷史；取得可信證據後仍須重新走同一授權與 Transaction。

### 6.4 訂單與申請生命週期圖

```mermaid
stateDiagram-v2
    state "待付款" as Unpaid
    state "已付款" as Paid
    state "待出貨" as Ready
    state "已出貨" as Shipped
    state "已完成" as Completed
    state "已取消" as Cancelled
    [*] --> Ready: 新模擬訂單
    note left of Unpaid
        待付款與已付款僅保留受控測試資料
        本版不提供付款／改為已付款 API
    end note
    Unpaid --> Cancelled: 對方同意一般取消或 Admin 特殊取消
    Paid --> Cancelled: 對方同意一般取消或 Admin 特殊取消
    Ready --> Cancelled: 對方同意一般取消或 Admin 特殊取消
    Ready --> Shipped: 本人 Seller，無待審申請
    Shipped --> Completed: Admin
    Cancelled --> [*]
    Completed --> [*]
```

圖中未列出的狀態轉換，不代表可以執行；取消仍須有可信證據，且取消與退庫存須在同一個 Transaction 中完成。pending 是取消申請狀態，不是新增的訂單狀態；申請及拒絕時原訂單狀態不變。一般申請 lifecycle 為 `pending → approved / rejected`，Admin 特殊取消可使 `pending → closed_by_admin`；所有終結狀態不可改寫決定。被拒後若再次提出且仍符合條件，建立新申請，保留舊結果，不能覆蓋舊原因。

```mermaid
sequenceDiagram
    participant P as 買家或 Seller
    participant Q as 交易另一方
    participant A as Admin 特殊入口
    participant SV as Order Service
    participant DB as MySQL
    P->>SV: POST 取消申請，非空原因
    SV->>DB: 鎖操作者／Orders，驗歸屬、狀態、非混合、無 pending
    SV->>DB: INSERT pending 與必要 Audit，Commit
    SV-->>P: 201，未取消、未退庫存
    Q->>SV: PATCH 申請，同意或拒絕
    SV->>DB: 鎖操作者／Orders／申請，重驗是交易另一方
    alt 拒絕
        SV->>DB: 驗拒絕備註必填，rejected 與 Audit 同交易 Commit，庫存不變
    else 同意
        SV->>DB: 驗可信 DEDUCT、未退還、未出貨；鎖明細／Products
        SV->>DB: 寫 RETURN、退庫存、已取消／terminal_at、approved、Audit
        alt 必要步驟皆成功
            SV->>DB: Commit
            SV-->>Q: 200，同一結果只退一次
        else 任一步驟失敗
            SV->>DB: Rollback 全部異動
            SV-->>Q: 409 或安全服務錯誤
        end
    end
    A->>SV: POST special-cancel，非空原因
    SV->>DB: 鎖同一 Orders，重驗 Admin／三種狀態／證據
    Note over SV,DB: 已被一般核准取消則衝突；否則退還與 closed_by_admin 同交易，不會雙退
```

買家申請時對方是該單 Seller；Seller 申請時對方是 order.user_id，使用可信交易雙方 ID，不以審核請求自行指定。Admin／其他 Seller 不是一般流程的「對方」。服務只鎖需要的操作者與訂單等資料，若新增 FK 或授權查詢會影響鎖定行為，依 5.2 實測處理。

### 6.5 競爭處理與退還證據

| 競爭／缺漏 | 在 Orders 鎖內的判斷 | 對外結果 |
|---|---|---|
| 兩筆同時申請 | 第一次建立 pending，後者 current read 看到 pending | 第二筆 409 CANCELLATION_PENDING；不新增第二筆 |
| 同意對拒絕 | 只允許 pending 決定一次 | 先成功者保留；不同後續決定 409，不覆寫 |
| 同意對出貨 | pending 本身已禁止出貨 | 出貨 409；若先合法出貨完成才提出申請，申請 409 |
| 一般同意對特殊取消 | 只允許一組取消與退還 Commit | 後者重讀終止狀態，不再 INSERT RETURN 或退庫存 |
| 完成後／取消後重送狀態更新 | 比對同一已成功操作結果，不創造反向轉換 | 同目標可回原結果；不同／非法目標 409 |
| 舊混合單或證據不足 | 不從即時 Products／stock 推測歷史 | 一般申請拒絕；特殊取消無法證實則 409 並留下異常 |

新單退還前，須逐筆確認明細有一筆 order／item／product／quantity 都相符的 DEDUCT，且沒有 RETURN；表頭也須尚未退還，全單尚未出貨。UNIQUE(order_item_id,kind) 用來防止第二筆 RETURN，庫存與狀態仍須在同一個 Transaction 更新。即使 INSERT RETURN 成功，也不能省略原始扣減證據的檢查。

舊單若有可信既有 Audit／原始扣減紀錄，可供人工核對整單證據；缺少新版 ledger，不代表歷史訂單一定未曾扣庫存，也不能自動補一筆虛構 DEDUCT。確認舊證據後的受控處理須保留 evidence_ref，不開放前端自行提交一個字串當可信證據。歷史證據與核准清單未確認前維持拒絕，不阻擋新單流程開發。

**設計取捨與驗證：** Orders 行鎖讓同一訂單的狀態決定依序執行，pending 唯一約束與 RETURN 唯一鍵則提供資料層的最後防線。這比只靠前端按鈕防重複可靠，但仍須重新驗證狀態並處理競爭錯誤。CAN-01～CAN-05 應同時送出請求，核對庫存及申請歷史，不能只檢查最後的 HTTP 回應。

## Chapter 7 — Audit Log 與資料保存

### 7.1 分類與可靠保存

| 分類 | 保存期限 | 方式 |
|---|---|---|
| Seller 完整收件、Admin 他人敏感個資、Admin Audit Log 查閱 | 1 年 | `SENSITIVE_READ`，可靠 Commit 前不得回受保護結果 |
| 高風險管理及訂單重要異動 | 3 年 | 沿用 ACCOUNT／ORDER 等分類，含特殊取消與必要前後值；必要 Audit Log 失敗主異動 Rollback |
| 一般業務異動／圖片清理 | 1 年 | 本版沿用同步 DB 寫入，失敗可安全重試；不引入記憶體 Queue 當可靠保存 |
| 一般登入失敗及一般安全拒絕 | 90 天 | 固定必要事件資訊，不記密碼、完整 JWT／Cookie 或請求內容 |

保存期限從事件發生時間起算。同一事件符合多個分類時，採較長的期限；法規或已核准的保全要求可暫緩清理。查閱分類與管理異動必須分開，不能因操作者是 Admin 就全部改存一年，也不能將一般敏感查閱一律當作訂單異動保存三年。

REV-03 的 Admin 會員列表只回最小摘要，不把完整敏感詳情預載在列表。REV-05 的 Admin 合法查閱會員敏感詳情不必另填理由；仍記操作者、對象、時間、行為與結果，且必要 Audit 失敗 Fail Closed。不得把此規則誤套到仍須原因的特殊取消。

敏感讀取先依角色完成授權，再使用共用記錄函式。在同一次讀取處理中，鎖定並重新驗證操作者及目標訂單狀態，組成只含允許欄位的 DTO，再寫入操作者 user_id、對象／訂單、UTC 時間、行為與結果。必要紀錄 Commit 後，才可送回資料。

此處的成功表示已授權並準備回應，不保證使用者實際收到封包。保存失敗時回傳 503，不提供完整電話、地址、受保護會員個資或 Audit Log 結果。現有 helper 若會自行 Commit，也不能因此提前提交其他業務異動。

Audit Log 使用白名單欄位，不存完整收件姓名／電話／地址、完整 Token／Cookie、任意 payload 或原始例外。Admin 特殊取消原因為必要紀錄，但須有獨立受控欄位與輸入提示，避免複製不必要個資；現有 `safe_data` 不支援原因及完整前後狀態時要明確補欄位，不能靜默丟失必要紀錄。查 Audit Log 只新增一筆查閱事件，寫事件本身不再呼叫查閱 API。

舊查閱事件可能仍標示為保存三年。依 REV-21，先以唯讀 dry-run 根據可信 category／action／事件時間，列出原值、建議分類與期限、判斷依據及保全狀態。人工核准後，才能用與一般 Migration 分離的受控程序調整；執行前須重新確認核准範圍及資料未變，並記錄執行結果。

未確認的紀錄不能自行刪除或縮短期限，保全資料也維持不動。核准調整期限不代表同時核准刪除，到期清理仍須經既有受控程序。無法確認分類或事件時間時不得猜值；Repository 中「敏感查閱三年已核准」的註解不作為現行政策依據。

### 7.2 收件資料生命週期

訂單處於待付款、已付款、待出貨或已出貨時，保留收件資料，並沿用既有授權及完整資料查閱的 Audit Log 規則。取消／完成時，在狀態 Transaction 明確設定 `terminal_at`，不使用 ORM `onupdate` 的 status_updated_at 作唯一清理依據；Seller 讀取立刻遮罩電話／地址。

到達 `terminal_at + 90 天` 時，排程使用獨立的 DB Session，分批鎖定 Orders。重新確認狀態、期限、保全與尚未清理的標記後，將收件三個欄位設為 NULL，設定 recipient_cleared_at，並記錄必要的清理結果，最後在同一個 Transaction 中 Commit。保留 buyer_username、Orders、OrderItems、成交價量、Seller、狀態、庫存紀錄、取消與必要 Audit Log。重跑對已清理單跳過；中斷或寫入失敗 Rollback 並重試，不能先標已清理卻保留原值。

所有查詢共用唯讀的生命週期 helper，檢查可信起算時間及核准保全。已滿 90 天且沒有有效暫緩例外時，即使背景尚未清理，也不得回傳收件姓名、電話或地址；只回傳 expired 狀態及原有授權允許的非收件訂單資料。

實際 Database 清理由獨立排程或受控維護程序執行，一般 GET 不必先寫入清理才能回應。清理失敗仍須追蹤、告警及重試，查詢已禁止回傳個資不代表已完成 90 天清理。既有授權、敏感查閱 Audit Log 的 Fail Closed、保全及必要查閱紀錄寫入都維持不變；即使有保全，Seller 查閱終止訂單時仍須遮罩。

舊訂單缺少可信 terminal_at 時，不能用 created_at、Migration 執行日或任意 status_updated_at 推算。保留原狀與原有遮罩，列入需人工確認的異常，不能宣稱已符合 90 天清理要求。只有可信狀態異動證據經確認才可補正時間；沒有證據時的保存處置須人工決定，不自訂期限。原本沒有收件資料時顯示「未提供」，完成清理後顯示「已清理」；兩者都不能從 Users 補回資料，或填入固定假值。

### 7.3 備份與還原（REV-12～19）

備份透過受控維護模式，確保 MySQL 與本機圖片處於一致狀態（REV-12）。Backend 須阻擋新的業務寫入，不能只停用 Vue 按鈕；範圍包含建單、取消、商品與圖片替換，以及收件和圖片清理。進行中的 Transaction 與跨 DB／檔案操作意圖流程，須先安全完成或確認中止。

若無法確認一致性，本次備份就算失敗，不能直接 dump 後宣告成功，也不能強制 Commit 或直接中斷 Transaction。維護期間仍須受控保存必要系統安全紀錄，不能為了完全停止寫入而取消 Fail Closed。取得可驗證的一致資料點及圖片檔案集後，才依受控流程解除維護；即使重試已用盡，也不能忽略尚未解決的一致性問題。

MySQL 維持每日自動備份（REV-16），host 在排程時段須能執行必要作業，網站則不必全天開啟。每次排程第一次失敗即告警，最多自動補試 2 次，總計最多 3 次嘗試（REV-17）；補試間隔仍是待確認的技術設定。每次補試都須重新檢查環境、目的地及維護一致性，不完整、未校驗或未驗證的備份都不能標為成功。

兩次補試都失敗時，保留失敗狀態及告警，交由人工處理，不得無限補試。漏跑的排程也不能事後記成當日成功。

本機備份存於與 MySQL 原始資料及本機圖片原始資料磁碟分離的實體裝置（REV-18），例如另一實體硬碟、外接硬碟或受控 NAS。不同資料夾／同磁碟另一分割區／Docker volume 不等於實體隔離。預先記錄核准裝置身分（如實體序號、volume 識別與掛載對應；NAS 使用核准端點／儲存識別及管理紀錄），不能只比對磁碟代號。目的地不存在、裝置不符、容量不足或不可寫，判定失敗並告警（REV-19），不得自動 fallback 到原始磁碟。備份用最小權限、加密、校驗與受控權限，不公開供下載。

使用 host 排程呼叫上述程序，記每次排程／嘗試的開始、結束、裝置身分、版本、資料點、校驗與失敗碼；至少每月一次隔離還原演練。服務關閉仍須符合每日備份要求，單靠開機補跑不宣稱已符合候選 RPO。

備份原則最長 30 天，排程刪到期檔及其副本，先排除核准保全／法規例外。DB 與本機圖片依上述受控維護模式備份，還原核對引用；雲端圖片另驗 GCS 復原，不能把容器 volume 的持久化視為備份。

還原時使用隔離環境，先封鎖受保護資料查詢，再核對 Schema、版本、資料與圖片引用。接著重新套用到期收件清理、既有清理標記與保全清單，確認一致性後才開放查詢。若清理起算時間不明、缺少保全依據或清理失敗，須維持封鎖並交人工處理。

還原後也須撤銷從備份恢復的舊 Session，避免憑證狀態倒退。候選 RTO／RPO 的計算依 7.6，定義了計算方法不代表已實際達標。

### 7.4 事件、Log 與清理流程

| 建議 action／category | 必要資料（不含完整敏感值） | 時機與保存 |
|---|---|---|
| SELLER_REVIEW／ACCOUNT、USER_DISABLE／ACCOUNT、角色異動 | actor、target、原因若適用、前後角色／啟用／版本異動結果 | 與高風險異動同 Transaction，3 年 |
| SIMULATED_CREATE／ORDER、CANCELLATION_REQUEST／REVIEW、SPECIAL_CANCEL、SHIP、COMPLETE | actor、order、申請、必要狀態／庫存變更及原因 | 與必要訂單異動同 Transaction，3 年 |
| RECIPIENT_CLEANUP／ORDER | order、時間、清理結果／數量，不存三個被清理原值 | 與清理標記在同一個 Transaction 中保存，依訂單異動 3 年；保全例外仍適用 |
| SELLER_RECIPIENT_READ／SENSITIVE_READ | actor、order、READ、時間與結果 | 敏感 DTO 送出前可靠 Commit，1 年 |
| ADMIN_MEMBER_READ／SENSITIVE_READ、ADMIN_AUDIT_READ／SENSITIVE_READ | actor、對象、查閱行為／安全篩選摘要與結果數 | 受保護結果送出前可靠 Commit，1 年，不遞迴 |
| PRODUCT_UPDATE／PRODUCT、IMAGE_ASSOCIATE／IMAGE、IMAGE_CLEANUP／IMAGE | 對象、必要欄位變更／資產 ID 與結果 | 沿用 DB 可靠寫入；外部操作意圖／結果分開記，1 年 |
| LOGIN_FAILED／AUTH、ACCESS_DENIED／SECURITY | 固定路由樣板、狀態、request_id、已知 actor（若可驗證） | 90 天；不得記密碼、URL Query 或原始 Body |
| 一般系統 Log | request_id、固定錯誤碼、類型、服務與環境識別 | 故障診斷，不代替必要 Audit；本文件不自行指定額外保存期限 |

action 名稱是建議實作命名；實際保存期限依事件行為判定，不能只靠 action 字串推定。Audit 的 expires_at 用 UTC 事件時間：年限採日曆年，同月同日，2/29 遇非閏年為 2/28；90 天為時間差。清理篩選 `expires_at <= now`、已分類且未保全；未分類、NULL 時間／期限不猜值。這沿用現有 retention helper 的方向，但把敏感查閱改為一年。

```mermaid
flowchart TD
    REQ["敏感資料查閱"] --> AUTH{"身分、角色、歸屬及狀態合法？"}
    AUTH -->|否| DENY["401/403/404，不含受保護資料"]
    AUTH -->|是| LIFE{"收件是否已逾期且無核准暫緩？"}
    LIFE -->|是| OMIT["只組非收件 DTO，expired，不執行清理寫入"]
    LIFE -->|否| DTO["按角色／狀態組允許 DTO"]
    DTO --> NEED{"是否含需審計的敏感查閱結果？"}
    NEED -->|否| OUT["回授權結果"]
    NEED -->|是| SAVE["必要查閱 Audit Log 可靠 Commit"]
    SAVE --> OK{"保存成功？"}
    OK -->|否| CLOSED["503，丟棄受保護結果，不記敏感值"]
    OK -->|是| OUT
    OMIT --> OUT
```

圖中的逾期判斷只適用於收件資料。Admin 查閱 Audit Log 時，即使結果不含收件欄位，仍須留下查閱紀錄。DTO 必須使用本次 Transaction 讀到、且允許提供的資料版本；Commit 後不得再以 lazy-load 載入新的關聯資料。敏感回應禁止快取。若送出前重新讀資料，須重新走相同檢查，不能用先前 Audit 授權任意後續查詢。

| 情境 | 查詢回應 | Database／維護處理 |
|---|---|---|
| 終止未滿 90 天 | Seller 只姓名、電話地址遮罩；本人買家／Admin 依授權 | 尚未到期，不清理 |
| 已滿 90 天，背景未跑／失敗 | 無有效保全時三欄均不回，expired | 獨立程序清理，故障記錄、告警、重試，不改 GET 成清理寫入 |
| 已清理 | cleared，顯示已清理，不回傳原值 | NULL 三欄＋cleared_at，不再回填；重跑不修改歷史資料 |
| 核准暫緩 | 依既有授權，不繞過 Seller 遮罩 | 保存必要核准依據，未核准不自動當保全；解除後重新驗證原期限 |
| 舊 terminal_at 不可信 | 保留既有遮罩，列異常，不宣稱已完成到期處理 | 人工確認證據，不捏造時間或自訂永久保留 |

維護批次流程：讀可信時間／環境 → 取得小批候選 → 每批取得鎖後重新驗證 → 清理三個收件欄位並記錄結果 → Commit → 記最後成功與失敗追蹤。重試仍使用相同判斷，不用「上次跑過」跳過未成功提交的資料。故障 Log 只記 ID／碼，不輸出原個資。若到期持續失敗，須告警並人工追查；查詢擋住資料不是清理達成證據。

### 7.5 備份／還原作業步驟

| 步驟 | 作業與檢查 | 失敗處理 |
|---|---|---|
| 備份前 | 核對 project／DB／圖片、Migration、獨立裝置身分／容量／權限，進維護並處理在途 Transaction／圖片操作 | 範圍不明或目的地不合格即失敗告警，不 fallback 原始磁碟 |
| 製作備份 | 確認寫入已安全排空／中止後，MySQL 一致性讀取與固定圖片集，加密／校驗，記可信資料點與版本 | 失敗告警並最多補試 2 次；每次重新驗證前置條件；未驗證不標成功、不覆蓋最後可用備份 |
| 保存清理 | 校驗完成後解除維護；按 30 天與核准保全檢查所有副本 | 清理失敗告警並重試，不把保全副本當成違規任意刪除 |
| 還原準備 | 新隔離 DB／圖片目錄，封鎖受保護查詢，核對加密／校驗與基準 | 校驗或版本不符不還原、不接現有資料 |
| 還原後檢查 | Schema／金額／明細／庫存與圖片引用，重套到期收件清理、保全及 Session 撤銷 | 任一步驟失敗保持封鎖，保留原服務與可追查結果 |
| 開放與演練 | 全部必要檢查成功才開放；至少每月一次演練，記量測及人工結論 | 不以「dump 成功」代替還原成功，不宣稱未測的 RTO／RPO 已達成 |

**設計取捨：** 敏感查閱採同步可靠的 Audit，實作比記憶體 Queue 簡單，也符合 Fail Closed；代價是 Audit DB 故障時，敏感查詢會暫時不可用，以 AUD-01／AUD-02 驗證。查詢只阻擋逾期收件值，實際清理由獨立程序執行，可避免一般讀取為清理而取得寫鎖，但須監控排程是否落後。Local 與 DB 透過維護時段備份，比即時協調跨資源備份簡單，適合本機展示。維護方式及候選復原時間依本次 REV 定義，實際設定與量測仍須驗證。

### 7.6 候選 RTO／RPO 的計算與證據（REV-13～15）

候選 RTO 的 1 工作天是累計 8 個工作小時。Asia/Taipei 工作時段為 09:00–12:00、13:00–18:00，工作日依適用的台灣行事曆確認；驗收紀錄須保存採用的行事曆版本與依據。補試間隔及行事曆來源／版本仍待設定，不自行另訂休假日。

RTO 從最早可驗證的故障時間起算，不是管理者開始修復的時間（REV-14）。須保留實際起點，再計算起點到終點之間落在工作時段內的時間。午休、夜間與非工作日不計入工作小時，但不能因此將故障起點改成隔日上班或開始維修時間。證據不足時須註明無法確認的部分，不得假造較有利的時間。計畫性正常關機不算故障，也不能利用停止展示的時段虛增可用率或改寫事故紀錄。

只有核心功能、安全與資料一致性已通過復原檢查，且能安全提供核心服務時才記 RTO 終點（REV-15）；包括必要授權、建單／取消庫存一致性、圖片引用、到期收件清理及 Session 撤銷，不能只因容器已啟動或 /health 回 ok，就視為完成復原。復原檢查是恢復服務的必要證據，不等於完整系統 UAT 已完成。

候選 RPO 維持 24 個實際經過小時，不換算為工作時數。驗證時比較可信故障時間與實際可還原資料點的差距，不能以備份檔案修改時間或作業完成時間代替資料點。紀錄須包含故障、開始修復與安全恢復時間、工作時數計算、可還原資料點及檢查結果；候選值是否達標，仍須依實測判定。

## Chapter 8 — API 與 Database 變更

### 8.1 第一版主要 API

本節定義 Coffee Hub 第一版主要 API 的功能、角色權限、共用 DTO、輸入輸出規則及錯誤處理方式，作為系統功能設計與前後端開發的共同依據。

各 API 的完整 Request／Response 範例、Path／Query／Body 參數說明、欄位驗證規則，以及成功與失敗的 JSON 回應，另統一記載於 `CoffeeHub-API-Specification.md`。

獨立 API 文件須遵守本 FRD 的功能、權限、資料契約與 Database 設計，不得自行新增或修改未核准的業務規則。若兩份文件出現差異，應先核對 FRD 與 SRS，再修正不一致之處。

下表定義目標 API 契約。「修改」表示仍需調整，不代表現有路徑已能依新規格使用。既有成功 JSON 盡量沿用，新增列表統一 `{items,total,page,limit}`；錯誤採 `{detail,code,request_id}`，422 保留安全的欄位錯誤，不回傳原始輸入值。

| Method／Endpoint | 現況與角色 | 主要輸入／輸出及變更 |
|---|---|---|
| POST `/auth/register` | 修改；訪客 | 沿用 Customer 欄位與固定 role_id=3；拒絕偽造角色 |
| POST `/auth/login`、新增 `/auth/admin/login` | 修改／新增；入口限定角色 | OAuth2 表單；Cookie＋安全角色摘要，入口錯誤不簽發 |
| GET `/auth/me`、GET `/auth/csrf`、POST `/auth/refresh-token`、POST `/auth/logout` | 沿用並驗證；有效 Session | 本人資料／CSRF／Cookie 更新／目前 Session 撤銷，Token 不回 JSON |
| GET／POST `/users/seller-applications`、PATCH `/{application_id}` | 沿用並驗證；Customer 本人／Admin | POST 申請，PATCH `{decision}`；核准撤銷全部 Session |
| GET／PUT `/users/{user_id}`、PATCH `/{user_id}/activation` | GET 本人／授權 Admin，PUT 本人，activation 限 Admin | REV-04 不代改他人個資（依 1.3 待澄清）；Admin 敏感 GET 不需填理由，但可靠 Audit 不可省略 |
| GET `/products`、`/products/{id}`、`/products/dashboard`；POST／PATCH／DELETE 商品 | 查詢原授權保留；寫入依 REV-02／07／08，SRS 待澄清見 1.3 | POST 僅 Seller；基本欄位／售價／庫存 PATCH 僅所屬 Seller；Admin 僅核准上下架及必要圖片管理，DELETE 只下架 |
| POST `/upload/` | 修改；啟用 Seller 僅自有商品、授權 Admin 管理範圍 | multipart `product_id,file` 回 image_id／URL；上傳與關聯均檢查歸屬，新增 local 儲存 |
| POST `/upload/cleanup` | 修改；僅啟用且授權 Admin，Seller／Customer 禁止 dry-run 與實際清理 | 預設 dry_run；實際刪除僅作受控維護，須確認授權範圍、安全等待期及明確開啟 IMAGE_DELETE_ENABLED，不能只因具 Admin 角色就啟用破壞性清理 |
| GET／POST `/cart`、PATCH／DELETE `/cart/{id}` | 修改；買家本人 | product_id／quantity，補自購驗證；Admin 拒絕 |
| POST `/orders/` | 修改；買家 | Chapter 5 契約，單 Seller＋收件＋冪等；新單 201／成功重送 200 |
| GET `/orders/user/{user_id}`、`/seller`、`/all`、`/{id}` | 修改；本人／Seller／Admin | 分頁摘要、模式專用 DTO；詳細回成交明細與允許收件，不回 ORM 關聯 |
| GET `/orders/checkout-result/{checkout_key}` | 新增；有效 Customer／Seller 僅本人鍵 | 200 安全訂單摘要，不含收件；404 不代表原請求一定失敗，503 不可查證；不自動重新建單 |
| POST／GET `/orders/{id}/cancellation-requests` | 修改；交易雙方／Admin 授權查閱 | `{reason}`／必要取消歷史；舊混合一般申請拒絕 |
| PATCH `/orders/cancellation-requests/{id}` | 修改；交易另一方 | `{decision,review_note}`：rejected 時備註 trim 後 1～500 必填，approved 可省略；無 Admin 一般審核 |
| POST `/orders/{id}/special-cancel` | 新增；授權 Admin | `{reason}`，回訂單與 pending 結束結果，不提供任意狀態或退還量輸入 |
| PATCH `/orders/{id}/status` | 修改；Seller／Admin | `{status}`，只允許出貨／完成矩陣，檢查 pending |
| GET `/order_items/...` | 修改；按訂單及品項授權 | 只回歷史成交欄位，不輸出訂單／會員關聯；明細寫入與刪除仍拒絕 |
| GET `/audit-logs`、POST `/audit-logs/cleanup` | 修改；Admin | 沿用篩選／分頁與 dry_run；一年敏感查閱、查閱 Fail Closed，不新增匯出 |
| GET `/health`、新增 `/health/ready` | 沿用／新增；最小公開資訊 | 存活與 DB／當前圖片儲存分開；ready 失敗 503，不回憑證／路徑。核心 Transaction 用測試單驗證，不在健康檢查持續建單 |

統一失敗語意：401 憑證無效；403 角色／入口／自購／CSRF 拒絕；404 不存在或不可揭露的他人資源（同類查詢一致）；409 購物車變更、庫存不足、跨 Seller、冪等衝突、非法狀態、待審或缺少可信證據；422 欄位錯誤；413／415 圖片超限／格式；429 沿用限流；503 必要查閱 Audit Log 或相依服務暫時不可用。500／502 只回安全訊息及追蹤碼，不能假成功。

#### 8.1.1 共用型別、DTO 與輸入

以下定義建議的目標契約。Path ID 須為正整數；日期使用帶 `Z` 的 ISO 8601 UTC 字串，money 使用兩位小數字串，bool 不接受整數替代。新增或修改的寫入 Schema 使用 `extra=forbid`。

分頁 Query 建議使用 `page=1`、`limit=25`，limit 為 1～100，page 為正整數；依 created_at DESC、主鍵 DESC 穩定排序。保留既有商品篩選功能，名稱、產地等字串只作參數化篩選。

| DTO | 欄位與型別 | 輸出限制 |
|---|---|---|
| LoginResult | user_id:int、role_id:int、role:string、redirect_to:string | 不含 Token／jti；redirect_to 由後端固定映射，不接受任意外站導向 |
| SelfUser | user_id:int、username:string、email:string、phone:string、address:string、role_id:int、is_active:bool、created_at:datetime | 本人資料；不作 Admin 會員列表，不含 password_hash、token_version／Session |
| AdminUserSummary | user_id:int、username:string、role_id:int、is_active:bool、created_at:datetime? | REV-03 最小會員摘要；不回 Email／電話／地址，不將完整資料藏在前端 |
| AdminMemberDetail | user_id:int、username:string、email:string、phone:string、address:string、role_id:int、is_active:bool、created_at:datetime | 僅授權 Admin 單筆敏感查閱，無查閱理由必填欄位；必要 Audit 保存前不回結果 |
| CheckoutResult | checkout_key:UUID、order:OrderSummary | 僅本人已 Commit 結果，不含收件資料；鍵本身不授權，不構成重送結帳 |
| PublicProduct | product_id:int、owner_id:int、name:string、price:money、stock:int、is_active:bool、main_image:string?、sub_images:string[]、既有咖啡規格 | 公開只上架；不含 owner_email／Users 關聯；owner_id 供 Seller 分組／自購 UI，後端仍重新驗證 |
| CartItemView | cart_item_id:int、product_id:int、quantity:int、product:商品摘要、checkout_eligible:bool、ineligible_code:string? | 摘要至少含 owner_id、名稱、price、stock、is_active、允許圖片；invalid／self 品項可顯示但不可選 |
| OrderSummary | order_id:int、status:六狀態字串、created_at:datetime、buyer_username:string?、total:money?、currency:"TWD"、legacy:bool、allowed_actions:string[] | 列表無 recipient；缺歷史帳號以 null 加前端「未提供」，不是查 Users；舊混合 Seller 見下述 LegacySalesView |
| OrderLine | order_item_id:int、product_id:int?、product_name:string?、seller_id:int?、price:money、quantity:int、subtotal:money、shipped_at:datetime? | 名稱／價量來自成交資料，不含即時 Product／Order／User 物件 |
| RecipientView | name:string?、phone:string?、address:string? | 依 6.1 及 7.2，非授權／expired／cleared 不輸出原值；列表完全省略 |
| OrderDetail | OrderSummary＋seller_id:int?、items:OrderLine[]、recipient_state:provided/missing/cleared/expired、recipient_masked:bool、recipient:RecipientView?、pending_cancellation:CancellationView? | sales=true 必須本人銷售單；allowed_actions 由伺服器計算，不授予新能力 |
| LegacySalesView | order_id、status、created_at、legacy=true、items:本人可信 OrderLine[]、seller_total:money、allowed_actions | 不含全單 total／未授權收件／其他 Seller 明細；不得以加總全單後裁切明細冒充隔離 |
| CancellationView | cancellation_id:int、order_id:int、requested_by:int、reason:string、status:pending/approved/rejected/closed_by_admin、created_at:datetime、reviewed_by:int?、reviewed_at:datetime?、review_note:string?、closed_by:int?、closed_at:datetime?、closure_reason:string? | 僅授權交易方／Admin；終結與原因不可任意覆寫 |
| AuditView | id:int、user_id:int?、category:string、action:string、target_type:string?、target_id:string?、status:string、created_at:datetime、request_id:string?、retention_class:string、expires_at:datetime?、is_held:bool、受控 before_data／after_data／reason | 僅 Admin；禁止完整個資／Token／Cookie，request_id 不承載任意前端輸入 |

| Request 名稱 | 欄位與驗證 |
|---|---|
| Register | username:string 1～50、email:EmailStr≤100、password:string、phone:string≤20、address:string≤255、role_id 僅可省略或 3；密碼沿用既有 hash／驗證規則，不自行新增業務密碼政策 |
| LoginForm | application/x-www-form-urlencoded：username=登入 Email、password；不是訂單 buyer_username |
| UserUpdate | username／email／phone／address 可省略但提供時不可 null；受儲存長度限制；只供本人依權限更新，Admin 不代改他人（REV-04，依 1.3）；禁止其他欄位 |
| ProductCreate | REV-02 僅 Seller；name 必填、price>0 最多兩位小數、stock 0～2147483647 及既有咖啡規格；owner_id 後端取得，前端指定拒絕；SRS 待澄清見 1.3 |
| SellerProductUpdate | REV-07／08 僅所屬 Seller，允許基本欄位／售價／庫存及既有本人管理欄位；PATCH 省略不改、核心欄不得 null，禁止 owner_id 轉移；SRS 待澄清見 1.3 |
| AdminProductModeration | 僅已核准 is_active、main_image／sub_images 等必要圖片管理白名單；name／description／country／roast_level 等基本欄位、price／stock 一律拒絕，不靜默忽略；REV 方向與 SRS 差異見 1.3 |
| CartAdd／CartUpdate | Add：product_id:int>0、quantity:int 1～2147483647，累加後也驗範圍；Update：quantity 為最終數量；Delete 無 Body |
| Checkout | 5.1 JSON；checkout_key UUID、items 1～100 筆且 cart_item_id 唯一，quantity 正整數且與購物車相符；recipient 三項獨立必填，長度 50／20／255 |
| CancellationCreate／Review／Special | Create／Special：reason trim 後 1～500；Review：decision=approved/rejected；rejected 時 review_note trim 後 1～500 必填，approved 可省略或 null（文字最多 500）；不接受狀態／操作者／退還量 |
| ImageCleanup／AuditCleanup | 沿用 dry_run=true；Image limit 1～20 預設 10，Audit limit 1～100 預設 100；兩者都需各自授權與明確刪除開關，不能由 Body 改開關 |

#### 8.1.2 主要操作契約表

T 表示由 Service 控制寫入 Transaction；R 表示唯讀操作。若唯讀操作會提供敏感結果，仍須依 A 執行可靠的查閱 Audit Transaction。所有使用 Cookie 的寫入操作都須驗證 CSRF；Path 不存在或使用者無權查詢時，不得洩漏資料是否存在。

| API ID／Method／完整路徑 | 角色、用途與 Request | 成功 Status／Response | 主要失敗 code／Status | Transaction／SRS |
|---|---|---|---|---|
| API-01 POST `/auth/register` | 訪客；Register | 200 `{message}`（沿用） | INVALID_INPUT/422、ACCOUNT_CONFLICT/409 | T；FR-001 |
| API-02 POST `/auth/login` | Customer／Seller；LoginForm | 200 LoginResult＋Cookie | LOGIN_FAILED/401、LOGIN_ENTRY_FORBIDDEN/403 | T；FR-002 |
| API-03 POST `/auth/admin/login` | Admin；LoginForm | 200 LoginResult＋Cookie | 同 API-02 | T；FR-002／013～014 |
| API-04 GET `/auth/me` | 有效登入本人；無 Body | 200 SelfUser | AUTH_INVALID/401 | R；FR-002 |
| API-05 GET `/auth/csrf` | 可未登入；無 Body | 200 `{csrf_token:string}`＋CSRF Cookie，no-store | SERVICE_UNAVAILABLE/503 | 無業務寫入；FR-002／013 |
| API-06 POST `/auth/refresh-token` | 有效 Refresh Session，無 Body | 200 LoginResult（角色與當前導向）＋Access Cookie | AUTH_INVALID/401、CSRF_REJECTED/403 | T；FR-003 |
| API-07 POST `/auth/logout` | 本人有效 Session，無 Body | 200 `{message}`，清 Cookie | AUTH_INVALID/401、AUDIT_UNAVAILABLE/503 | T；FR-003 |
| API-08 POST／GET `/users/seller-applications` | POST 啟用 Customer 無 Body；GET 本人／Admin | POST 201 SellerApplication；GET 200 `{items:SellerApplication[]}` | APPLICATION_PENDING/409、ROLE_FORBIDDEN/403 | POST T，GET R；FR-001／017 |
| API-09 PATCH `/users/seller-applications/{application_id}` | Admin；`{decision:approved/rejected}`，id>0 | 200 SellerApplication | APPLICATION_DECIDED/409、ROLE_FORBIDDEN/403 | T；FR-001／017 |
| API-10 GET／PUT `/users/{user_id}` | GET 本人／授權 Admin，無理由 Body；PUT 僅本人 UserUpdate，禁止 Admin 代改他人（REV-04，依 1.3） | GET 200 SelfUser 或 AdminMemberDetail；PUT 200 SelfUser | RESOURCE_NOT_FOUND/404、MEMBER_UPDATE_FORBIDDEN/403、FIELD_FORBIDDEN/422、ACCOUNT_CONFLICT/409、AUDIT_UNAVAILABLE/503 | GET R/A，PUT T；FR-004／013 |
| API-11 PATCH `/users/{user_id}/activation` | Admin；`{is_active:bool}` | 200 `{message}` | ROLE_FORBIDDEN/403、RESOURCE_NOT_FOUND/404 | T；FR-004／017 |
| API-12 GET `/users/` | Admin；分頁 Query | 200 `{items:AdminUserSummary[],total,page,limit}`，不含 Email／電話／地址 | ROLE_FORBIDDEN/403 | R；FR-004／013；若另屬既有必要事件仍依 Audit 政策，不因摘要額外擴成完整敏感查閱 |
| API-13 GET `/products`、GET `/products/{product_id}` | 公開上架；列表 page／limit、既有 category／country／roast_level／sort_by_sales | 200 分頁 PublicProduct／單筆 PublicProduct | RESOURCE_NOT_FOUND/404、INVALID_INPUT/422 | R；FR-005 |
| API-14 GET `/products/dashboard` | Seller 只自有／Admin 全域；page／limit | 200 `{items:PublicProduct[],total,page,limit}`（管理可含下架） | ROLE_FORBIDDEN/403 | R；FR-006 |
| API-15 POST `/products/`、PATCH `/products/{product_id}`、DELETE `/products/{product_id}` | REV：POST 僅 Seller（ProductCreate）；PATCH 自有 SellerProductUpdate／AdminProductModeration；DELETE 沿用核准下架，無 Body；SRS 待澄清見 1.3 | POST 201／PATCH 200 商品 DTO；DELETE 204 | ROLE_FORBIDDEN/403、PRODUCT_FIELD_FORBIDDEN/403、RESOURCE_NOT_FOUND/404、INVALID_INPUT/422、IMAGE_REFERENCE_INVALID/409 | T；FR-006～007；REV-02／07／08 未消除 SRS 差異 |
| API-16 POST `/upload/` | Seller 自有／Admin；multipart product_id／file | 200 `{image_id,image_url,filename,message}` | IMAGE_TOO_LARGE/413、IMAGE_FORMAT_INVALID/415、ROLE_FORBIDDEN/403、STORAGE_UNAVAILABLE/503 | 兩階段 T＋外部 I/O；FR-007 |
| API-17 POST `/upload/cleanup` | 僅受控 Admin；ImageCleanup | 200 `{dry_run,candidates,deleted,skipped,failed}` | ROLE_FORBIDDEN/403、CLEANUP_NOT_ENABLED/403、STORAGE_UNAVAILABLE/503 | 分批 T＋外部 I/O；FR-019 |
| API-18 GET／POST `/cart` | 買家本人；POST CartAdd | GET 200 `{items:CartItemView[],total}`，POST 201 CartItemView | SELF_PURCHASE_FORBIDDEN/403、RESOURCE_NOT_FOUND/404、INSUFFICIENT_STOCK/409 | GET R，POST T；FR-008 |
| API-19 PATCH／DELETE `/cart/{cart_item_id}` | 買家本人；PATCH CartUpdate | 200 CartItemView／204 無 Body | RESOURCE_NOT_FOUND/404、INSUFFICIENT_STOCK/409、SELF_PURCHASE_FORBIDDEN/403 | T；FR-008 |
| API-20 POST `/orders/` | 買家本人；Checkout | 201／重送 200 OrderDetail＋replayed:bool | MIXED_SELLER_CHECKOUT/409、SELF_PURCHASE_FORBIDDEN/403、CART_CHANGED/409、INSUFFICIENT_STOCK/409、IDEMPOTENCY_CONFLICT/409、TRANSACTION_RETRY/503 | T；FR-009／012／018 |
| API-21 GET `/orders/user/{user_id}`、`/orders/seller`、`/orders/all` | 本人買家／Seller／Admin 專用查詢；page／limit | 200 `{items:OrderSummary或LegacySalesView[],total,page,limit}` | RESOURCE_NOT_FOUND/404、ROLE_FORBIDDEN/403 | R/A；FR-010 |
| API-22 GET `/orders/{order_id}` | 買家本人／Seller 自有銷售／Admin；sales:bool=false | 200 OrderDetail 或 LegacySalesView | RESOURCE_NOT_FOUND/404、AUDIT_UNAVAILABLE/503 | R/A；FR-010／012／015 |
| API-23 POST／GET `/orders/{order_id}/cancellation-requests` | POST 本人買家或 Seller，CancellationCreate；GET 交易方或 Admin | POST 201 CancellationView；GET 200 CancellationView[] | CANCELLATION_PENDING/409、LEGACY_ORDER_RESTRICTED/409、ORDER_STATE_CONFLICT/409 | POST T，GET R/A；FR-011 |
| API-24 PATCH `/orders/cancellation-requests/{cancellation_id}` | 僅交易另一方；Review，拒絕備註必填 | 200 CancellationView | INVALID_INPUT/422（拒絕缺備註／空白／超長）、SELF_REVIEW_FORBIDDEN/403、REVIEW_CONFLICT/409、STOCK_EVIDENCE_REQUIRED/409 | T；FR-011／018；REV-11 |
| API-25 POST `/orders/{order_id}/special-cancel` | 受權且啟用 Admin；Special | 200 `{order:OrderSummary,cancellation:CancellationView或null}` | ORDER_STATE_CONFLICT/409、STOCK_EVIDENCE_REQUIRED/409、ROLE_FORBIDDEN/403 | T；FR-011／018 |
| API-26 PATCH `/orders/{order_id}/status` | Seller 出貨／Admin 完成；`{status:已出貨或已完成}` | 200 OrderSummary，不因變更順便多回敏感值；完整資料另走詳細查閱 | CANCELLATION_PENDING/409、ORDER_STATE_CONFLICT/409、ROLE_FORBIDDEN/403 | T；FR-011 |
| API-27 GET `/order_items/{order_item_id}`、`/order_items/by_order/{order_id}`、`/order_items/` | 本人買家／自有 Seller／Admin；by_order 可帶 sales:bool，最後全域列表僅 Admin | 200 OrderLine／`{items:OrderLine[],total}`／Admin 既有列表 | RESOURCE_NOT_FOUND/404、ROLE_FORBIDDEN/403 | R/A；FR-010／012～013 |
| API-28 GET `/audit-logs` | Admin；page／limit、category／action／user_id／target_type／target_id／status／request_id／since／until | 200 `{items:AuditView[],total,page,limit}` | AUDIT_UNAVAILABLE/503、INVALID_INPUT/422、ROLE_FORBIDDEN/403 | R/A；FR-015／020 |
| API-29 POST `/audit-logs/cleanup` | 受控 Admin；AuditCleanup | 200 `{dry_run,candidates,deleted}` | CLEANUP_NOT_ENABLED/403、AUDIT_UNAVAILABLE/503 | T；FR-015／020 |
| API-30 GET `/health`、`/health/ready` | 公開最小存活／相依狀態，不接受 Body | 200 `{status:ok或ready}`，不可用 503 `{status:not_ready,request_id}` | SERVICE_UNAVAILABLE/503 | R；FR-016 |
| API-31 GET `/orders/checkout-result/{checkout_key}` | 有效 Customer／Seller 僅本人；Path UUID，無 Body／user_id | 200 CheckoutResult，不含 recipient | AUTH_INVALID/401、ROLE_FORBIDDEN/403、CHECKOUT_RESULT_NOT_FOUND/404、CHECKOUT_RESULT_UNKNOWN/503 | R，禁止觸發建單或清理；FR-009～010／013；REV-10 |

SellerApplication 定義沿用 `application_id:int,user_id:int,status:pending/approved/rejected,created_at:datetime,reviewed_by:int?,reviewed_at:datetime?`，不與 CancellationView 混用。`GET /auth/csrf` 是允許匿名的例外，不能被共用「所有 /auth 都須登入」擋住。固定路徑如 `/products/dashboard`、`/orders/checkout-result/{checkout_key}`、`/orders/seller` 及 `/order_items/by_order/...` 必須先於對應動態整數 ID 路由註冊。

舊 `/users` POST／DELETE 若保留，只沿用已核准 Admin 建 Customer／停用效果；禁止任意建 Admin／Seller 或硬刪。舊 `/orders/{id}` DELETE 及 `/order_items` POST／PATCH／DELETE 需先驗證登入與角色，再回 409 HISTORY_IMMUTABLE，不轉成一般修改入口。這些相容入口不增加新功能。

#### 8.1.3 代表回應與錯誤

```json
{
  "order_id": 301,
  "status": "待出貨",
  "created_at": "2026-11-30T02:00:00Z",
  "buyer_username": "demo_buyer",
  "seller_id": 20,
  "currency": "TWD",
  "total": "500.00",
  "legacy": false,
  "allowed_actions": ["request_cancellation"],
  "items": [{"order_item_id": 700, "product_id": 40, "product_name": "測試咖啡", "seller_id": 20, "price": "250.00", "quantity": 2, "subtotal": "500.00", "shipped_at": null}],
  "recipient_state": "provided",
  "recipient_masked": false,
  "recipient": {"name": "測試收件人", "phone": "0900000000", "address": "虛構測試地址"},
  "pending_cancellation": null,
  "replayed": false
}
```

上例是買家建單結果；Seller 完整詳細查閱還須 Audit，取消後 phone／address 改為 `"***"`，清理／無資料時 recipient=null。列表沒有 recipient，不能只把 phone／address 改 CSS 隱藏。數值／時間皆為範例，不是實際建單或測試成功紀錄。

```json
{
  "detail": "此請求鍵已用於其他結帳內容，請查詢原訂單。",
  "code": "IDEMPOTENCY_CONFLICT",
  "request_id": "00000000-0000-4000-8000-000000000002"
}
```

422 的 detail 可為 `{loc:[string或int],msg:string,type:string}[]`，沿用現有安全 validation handler 的方向；其他錯誤 detail 為字串。錯誤碼為穩定分類，不能拼接原始 SQL／檔案路徑／PII。Middleware 的 401／403／429／未預期 500 也須帶 request_id 並符合相同安全規則。

### 8.2 結構設計與索引

以下是預計新增或修改的設計。本次未建立 SQL，也尚未確認實際資料庫是否已套用既有 001～005。

| 結構 | 已有欄位與必要增量 |
|---|---|
| users／refresh_tokens／seller_applications | 已有 is_active、token_version、sid 對應 jti、申請與審核；沿用，不建立第二套帳號 |
| orders | 已有 checkout_key／fingerprint、stock_deducted、stock_returned_at；新增 seller_id（nullable FK）、buyer_username VARCHAR(50)、recipient_name VARCHAR(50)、recipient_phone VARCHAR(20)、recipient_address VARCHAR(255)、recipient_cleared_at、terminal_at、recipient_hold／必要核准依據、checkout_fingerprint_version。舊欄位新增採 nullable，不以假值補滿 |
| order_items | 已有 product_name、seller_id、price、quantity、shipped_at；沿用歷史欄位，新單全明細 seller_id 必須等於表頭；不以 Products 現名／現價補舊值 |
| order_cancellations | 沿用原因、申請／審核者與時間；增加 `closed_by_admin` 處理結果及 closure 原因／執行者欄位。新增 generated nullable pending_order_id（status=pending 時等於 order_id）與 UNIQUE，其他狀態為 NULL，以限制同單一筆 pending |
| stock_movements（新增） | movement_id、order_id、order_item_id、product_id、kind=DEDUCT／RETURN、quantity、actor_id、evidence_ref、created_at；UNIQUE(order_item_id,kind)，FK 不允許業務硬刪連帶清掉證據。庫存數值與紀錄同 Transaction，新增紀錄不可作任意庫存調整入口 |
| audit_logs | 已有 retention_class／expires_at／is_held／request_id；新增敏感查閱分類值，補受控必要原因欄位；沿用白名單、保全與分類清理，不把完整個資寫 before／after |
| image_assets | 已有環境、bucket、object_name、generation、hash、狀態與清理期限；新增 storage_backend，local 不強填假 bucket，唯一身分改為 backend＋環境＋儲存範圍＋object_name；必要調整 bucket 可空及索引，保留舊 GCS 資料 |

索引沿用 `(user_id,checkout_key)` UNIQUE；補 orders `(seller_id,created_at,order_id)`、買家列表排序索引及 `(status,terminal_at,recipient_cleared_at)` 清理索引；取消 pending 唯一索引、stock_movements 唯一鍵及 order_id 查詢索引。保留 audit expires_at 索引，查詢索引按實測 EXPLAIN 補必要組合，不預先建立大量索引。

金額以 Decimal 單價乘整數數量，再加總各小計，不使用 float 計算後四捨五入。單價沿用現有兩位小數，總額溢位時須拒絕。新資料以 UTC 儲存，API 明確標示 UTC，畫面轉為 Asia/Taipei；應用程式與 MySQL Session 時區也須固定為 UTC。舊時間須先核對原時區才能改值。收件資料原本缺漏或已清理，透過欄位與 cleared_at 區分，不能填入固定假姓名。

#### 8.2.1 orders 與 order_items

下表定義要沿用或新增的核心欄位；「無」表示無預設、由 Service 明確提供。N／Y 分別為 NOT NULL／可 NULL；時間新設計使用 DATETIME(6)，UTC 由程式明確給值，既有欄位若需提高精度，須先評估相容性，不直接改舊時間。

| Table.Column | 狀態／Type | NULL／Default | Key／用途與來源 |
|---|---|---|---|
| orders.order_id | 既有 INT | N／AUTO_INCREMENT | PK |
| orders.user_id | 既有 INT | Y／NULL | FK users.user_id，原買家，查詢需歸屬；不因缺 username 就回填 |
| orders.status | 既有 VARCHAR(50) | N／待付款 | Service 新模擬單明設待出貨；只允許六種 SRS 狀態 |
| orders.total | 既有 DECIMAL(10,2) | N／無 | 後端明細加總；0～99999999.99 儲存範圍，新有效訂單須有正價量 |
| orders.checkout_key | 既有 VARCHAR(36) | Y／NULL | 新單必填 UUID；UNIQUE(user_id,checkout_key) |
| orders.checkout_fingerprint | 既有 VARCHAR(64) | Y／NULL | 新版 HMAC hex；不存完整請求 |
| orders.checkout_fingerprint_version | 新增 VARCHAR(40) | Y／NULL | 新單必填，如 canonical-v1:key-01，識別規範化與金鑰；舊版保持 NULL |
| orders.seller_id | 新增 INT | Y／NULL | FK users.user_id，RESTRICT；新單必填且不同買家，舊混合／未知保持 NULL |
| orders.buyer_username | 新增 VARCHAR(50) | Y／NULL | 取得鎖後讀 Users.username，新單必填；舊缺漏不補 |
| orders.recipient_name | 新增 VARCHAR(50) | Y／NULL | 本次獨立輸入，新單必填；到期清理可 NULL |
| orders.recipient_phone | 新增 VARCHAR(20) | Y／NULL | 同上，不能取 Users.phone |
| orders.recipient_address | 新增 VARCHAR(255) | Y／NULL | 同上，不能取 Users.address |
| orders.terminal_at | 新增 DATETIME(6) | Y／NULL | 正式完成／取消的可信時點，只由狀態 Service 在同一個 Transaction 中設定，沒有 onupdate |
| orders.recipient_cleared_at | 新增 DATETIME(6) | Y／NULL | 實際清理成功時點，與三欄清空在同一個 Transaction 中完成 |
| orders.recipient_hold | 新增 BOOLEAN | N／FALSE | 僅核准保全可用，不對一般 API 開放任意切換 |
| orders.recipient_hold_ref | 新增 VARCHAR(100) | Y／NULL | 核准依據識別，不含完整個資；hold=true 時必須有可信依據 |
| orders.stock_deducted | 既有 BOOLEAN | N／FALSE | 相容旗標，新單與 DEDUCT 在同一個 Transaction 中寫入；不是唯一可信證據 |
| orders.stock_returned_at | 既有 DATETIME | Y／NULL | 與 RETURN／正式取消在同一個 Transaction 中設定 |
| orders.created_at | 既有 DATETIME | Y（舊模型允許）／現有時間 default | 新單確保有效 UTC 建立時間；舊 NULL 不偽造 |
| orders.status_updated_at | 既有 DATETIME | Y／現有 onupdate | 可供原介面參考，不拿它代替 terminal_at |
| order_items.order_item_id | 既有 INT | N／AUTO_INCREMENT | PK |
| order_items.order_id | 既有 INT | N／無 | FK orders；既有 CASCADE／ORM delete-orphan 僅記錄結構現況，業務 API 不可刪父單 |
| order_items.product_id | 既有 INT | Y／NULL | FK products，既有 SET NULL；新單必須有效，舊商品缺漏不可猜 |
| order_items.product_name | 既有 VARCHAR(100) | Y／NULL | 新單必填下單時商品名稱，之後不改 |
| order_items.seller_id | 既有 INT | Y／NULL | FK users；新單必填且等於 orders.seller_id |
| order_items.price | 既有 DECIMAL(10,2) | N／無 | 可信成交單價，不從目前價格重算歷史 |
| order_items.quantity | 既有 INT | N／無 | 正整數；新單驗≤2147483647 |
| order_items.shipped_at | 既有 DATETIME | Y／NULL | 授權出貨時設定，不作付款／真物流證據 |

`currency` 固定 TWD 為契約常數，第一版不另加多幣別欄位；subtotal 仍以歷史 price×quantity 計算，不另外重複儲存。`legacy` 由可信新建單版本與歷史資料完整性判斷，不把目前 Product.owner 當歷史 Seller。新單完整性由 Service 在同一個 Transaction 中驗證；跨表明細 Seller 一致性不能靠單一 CHECK constraint 完成。

#### 8.2.2 order_cancellations

| Column | 狀態／Type | NULL／Default | Key／用途 |
|---|---|---|---|
| cancellation_id | 既有 INT | N／AUTO_INCREMENT | PK |
| order_id | 既有 INT | N／無 | FK orders，index；本次要取消的整單 |
| requested_by | 既有 INT | N／無 | FK users；由登入操作者取得，不接受 Body 指定 |
| reason | 既有 VARCHAR(500) | N／無 | trim 後非空；保留原申請原因 |
| status | 既有 VARCHAR(20)，擴充允許值 | N／pending | pending／approved／rejected／closed_by_admin，取消申請狀態不是 Orders 狀態 |
| created_at | 既有 DATETIME | N／CURRENT_TIMESTAMP | 新寫入明設 UTC；不改舊值 |
| reviewed_by／reviewed_at | 既有 INT／DATETIME | Y／NULL | reviewed_by FK users；一般審核由交易另一方設定 |
| review_note | 既有 VARCHAR(500) | Y／NULL | REV-11：新 rejected 必須 trim 後 1～500，approved 可空；在 Schema／Service 驗證，不補造舊拒絕備註 |
| closed_by／closed_at | 新增 INT／DATETIME(6) | Y／NULL | closed_by FK users；特殊取消成功時，在同一個 Transaction 中設定，不假稱對方核准 |
| closure_reason | 新增 VARCHAR(500) | Y／NULL | 特殊取消原因；不覆寫原 reason／review_note |
| pending_order_id | 新增 INT GENERATED ALWAYS AS | Y／依運算 | STORED：`CASE WHEN status='pending' THEN order_id ELSE NULL END`，UNIQUE |

MySQL 唯一索引允許多筆 NULL，所以同一訂單能保留多筆終結歷史，但只有一筆 pending。新增約束前若發現重複 pending，停止相關步驟交人工確認，不能隨意核准、刪除或關閉其中一筆來通過 Migration。

#### 8.2.3 stock_movements（新表）

| Column | Type | NULL／Default | Key／用途與來源 |
|---|---|---|---|
| movement_id | BIGINT | N／AUTO_INCREMENT | PK |
| order_id | INT | N／無 | FK orders RESTRICT；index |
| order_item_id | INT | N／無 | FK order_items RESTRICT；與 kind 組 UNIQUE |
| product_id | INT | N／無 | FK products RESTRICT；原扣退商品，新單由明細取得 |
| kind | VARCHAR(10) | N／無 | 僅 DEDUCT／RETURN；CHECK＋Schema／Service 驗證 |
| quantity | INT | N／無 | >0，方向由 kind 表達，避免同時使用負數與種類造成誤讀 |
| actor_id | INT | N／無 | FK users RESTRICT；實際已驗證的建單者／核准者／Admin |
| evidence_ref | VARCHAR(100) | Y／NULL | 舊單受控退還所依可信證據識別；新 RETURN 可依既有 DEDUCT 對應；不接受前端隨填當證據 |
| created_at | DATETIME(6) | N／無 | 在同一個 Transaction 中以 UTC 寫入 |

約束為 UNIQUE(order_item_id,kind)、INDEX(order_id,movement_id)；Service 同時檢查 item.order_id、product_id 與數量一致。新單 RETURN 必須對應原 DEDUCT 相同商品與數量，不從現存 stock 推算；核准處理舊單時 RETURN 必須附已確認的 evidence_ref。舊單在人工確認真實證據前不建立虛構 DEDUCT；沒有新 ledger 不自動批次修復。

**設計原因與驗證：** ledger（庫存異動紀錄）比單一 stock_deducted bool 多一張表，但能追查哪張訂單、哪項商品及數量曾經扣減或退還。唯一鍵可防止重複記錄同一方向的異動，卻不能代替 Transaction 與數量核對。只存 bool 不足以追查逐項證據，因此保留 ledger，並以 CAN-03／CAN-05 驗證；不將它擴充為一般庫存調整平台。

#### 8.2.4 audit_logs 增量

| Column | 狀態／Type | NULL／Default | 用途與索引 |
|---|---|---|---|
| id | 既有 BIGINT | N／AUTO_INCREMENT（核對 init.sql） | PK |
| user_id | 既有 INT | Y／NULL | 保留操作者 ID，現有非 FK；匿名失敗可 NULL，不從客戶端猜操作者 |
| category／action | 既有 VARCHAR(50)／VARCHAR(100) | N／無 | 事件分類／動作，受控名稱 |
| target_type／target_id | 既有 VARCHAR(50)／VARCHAR(100) | Y／NULL | 對象種類與識別，不存完整查詢 payload |
| status | 既有 VARCHAR(20) | N／SUCCESS | 結果，不能提前記成功後把失敗業務當成功 |
| before_data／after_data | 既有 JSON | Y／NULL | 白名單狀態、ID、必要金額／庫存值，無完整收件個資 |
| reason | 新增 VARCHAR(500) | Y／NULL | 必要特殊取消／管理原因；輸入提示不得含不必要個資，查閱仍受 Admin 授權 |
| request_id | 既有 VARCHAR(100) | Y／NULL | 伺服器 request_id；索引按實際查詢評估 |
| created_at | 既有 DATETIME | 依原 Schema／新事件必填 | 可信 UTC 事件時間，舊時間不重造 |
| retention_class | 既有 VARCHAR(30)，擴充分類 | N／UNCLASSIFIED | HIGH_RISK／BUSINESS／SENSITIVE_READ／SECURITY／UNCLASSIFIED；分類映射見 7.4 |
| expires_at | 既有 DATETIME | Y／NULL | 到期索引；未知分類／時間保持 NULL，不清理 |
| is_held | 既有 BOOLEAN | N／FALSE | 保全例外，不能被一般使用者調整 |

既有 error_message、ip_address、user_agent 等欄位，不表示可存放任意文字。本版寫入程式不得保存原始 Exception、Cookie 或請求 Body。reason 須保留業務所需的意義，不能因 safe_data 不支援就直接忽略；若內容混入完整敏感資料，須在輸入與受控處理時排除，不能改用一般 Log 保存原文。

#### 8.2.5 image_assets 的兩種儲存模式

| Column | 狀態／Type | NULL／Default | 用途／Local 與 GCS 差異 |
|---|---|---|---|
| image_id | 既有 VARCHAR(36) | N／無 | PK，伺服器 UUID |
| product_id／uploaded_by | 既有 INT／INT | N／無 | FK products／users，RESTRICT；由授權商品與操作者決定 |
| storage_backend | 新增 VARCHAR(10) | N（分階段收緊）／無 | local／gcs；舊可信 GCS 資產標 gcs，不能把 emulator 當實際雲端驗收 |
| environment | 既有 VARCHAR(30) | N／無 | 開發／驗收隔離識別 |
| storage_scope | 新增 VARCHAR(100) | N（分階段收緊）／無 | 伺服器設定的儲存範圍識別，Local 為目錄設定 ID，GCS 對應 bucket；不存任意 host 路徑 |
| bucket | 既有 VARCHAR(63)，改可空 | Y／NULL | gcs 必填，local NULL；不填假 bucket |
| object_name | 既有 VARCHAR(255) | N／無 | 受控相對路徑／GCS key；禁止 ../、絕對路徑與跨環境前綴 |
| public_url | 既有 VARCHAR(512) | N／無 | UNIQUE；local `/media/...` 相對 URL，gcs 可信 base＋bucket／key |
| content_sha256 | 既有 VARCHAR(64) | N／無 | 正規化後檔案 hash，驗資產身分 |
| generation | 既有 BIGINT | Y／NULL | GCS generation；local NULL，改驗受控路徑及 hash |
| content_type | 既有 VARCHAR(20) | N／無 | 實體解碼後 MIME，不只信 Content-Type |
| size_bytes／width／height | 既有 INT | N／無 | 正規化後大小／尺寸，皆驗正值及上限 |
| state | 既有 VARCHAR(20) | N／uploading | uploading／ready／deleting／deleted；引用由 Products 主副圖欄位判斷，不另造「已引用」假狀態 |
| cleanup_after | 既有 DATETIME | Y／NULL | INDEX；解除引用／替換成功時間＋至少 30 天（REV-06）才可入可清理候選；重新引用清掉期限，再解除重新起算；仍重新驗證引用／環境／權限／保全 |
| cleanup_attempts | 既有 INT | N／0 | 重試次數，不記原始敏感例外 |
| last_error | 既有 VARCHAR(50) | Y／NULL | 固定可追查錯誤碼 |
| is_held | 既有 BOOLEAN | N／FALSE | 核准保全不刪 |
| created_at | 既有 DATETIME | N／CURRENT_TIMESTAMP | 新資料 UTC |

新 UNIQUE(storage_backend,environment,storage_scope,object_name) 取代只含 bucket 的物件唯一鍵，避免 local NULL bucket 使唯一性失效。建立前先查重複及來源；舊 public_url 不因新增 scope 改網址。不額外為每種儲存建立資料表。

#### 8.2.6 主要 ER 與資料完整性

```mermaid
erDiagram
    USERS ||--o{ PRODUCTS : owns
    USERS o|--o{ ORDERS : buys
    USERS o|--o{ ORDERS : sells
    USERS ||--o{ CART_ITEMS : has
    USERS ||--o{ REFRESH_TOKENS : sessions
    USERS ||--o{ SELLER_APPLICATIONS : applies
    PRODUCTS ||--o{ CART_ITEMS : selected
    ORDERS ||--o{ ORDER_ITEMS : contains
    PRODUCTS o|--o{ ORDER_ITEMS : referenced
    USERS o|--o{ ORDER_ITEMS : historical_seller
    ORDERS ||--o{ ORDER_CANCELLATIONS : requests
    ORDER_ITEMS ||--o{ STOCK_MOVEMENTS : evidence
    ORDERS ||--o{ STOCK_MOVEMENTS : relates
    PRODUCTS ||--o{ STOCK_MOVEMENTS : changes
    USERS ||--o{ STOCK_MOVEMENTS : operates
    PRODUCTS ||--o{ IMAGE_ASSETS : images
    USERS ||--o{ IMAGE_ASSETS : uploads
    USERS ||--o{ ORDER_CANCELLATIONS : requests_or_reviews
    AUDIT_LOGS {
        bigint id PK
        int user_id "既有非 FK"
        string target_type
        string target_id
    }
```

圖為目標結構，Orders.seller_id 與 stock_movements 等新增部分尚未存在；AUDIT_LOGS 的 actor／target 是邏輯識別，故不虛構 FK。Users 仍只有一套，角色表沿用。完整索引及 nullable 以本節表格為準；關聯圖不授權刪除任何歷史父子資料。

### 8.3 Migration 與舊資料

沿用 schema_migrations、增量 SQL 與單一執行程序，後續版本接在已核對的 005 之後，實際編號於開發時確認。不覆寫既有 Migration，不把帶 DROP DATABASE 的 init.sql 套到既有資料庫。新安裝結構與增量結果須分別驗證一致。

先備份並確認可以還原，再對隔離副本執行 dry-run。檢查內容包括結構、FK、Migration、重複 pending、單 Seller／混合／缺少歸屬資料的訂單、金額與明細、既有扣減證據、終止時間及 Audit 分類。MySQL DDL 會自動 Commit，因此每個步驟都須檢查結構是否已存在；全部步驟成功後才能記錄版本，失敗則可重跑，不使用 --force。

新增欄位先允許 NULL，部署期間暫停相關寫入，待新程式與結構都就緒後才開放。不能從 Users／Products 補入 username、收件資料、成交名稱、價格或 Seller。只有既有成交明細已保存可信 Seller，且整單一致時，才能在審查後建立表頭歸屬；沒有證據就維持 legacy，也不能因此取得新增欄位的查閱權限。舊混合單不拆單或轉換，缺少扣減證據的舊單也不建立假的 stock_movements。

舊訂單若只有舊版 checkout_key／指紋，先辨識為 legacy：同鍵不得再建單或覆寫；有可信舊請求比對依據時才回原結果，無法確認新版內容一致時回 409 提示查詢原單，不把缺收件資訊當成與任意新收件相同。需要補正可信舊庫存證據、終止時間或調整舊 Audit 到期日的資料寫入，必須先人工確認清單，使用與一般 Migration 分離的受控程序（REV-20／21）；未核准不回填、不縮短保存期限或刪除。

收件欄位清理、FK／ORM cascade 與服務層拒絕刪除須共同驗證。破壞性回退不採直接 DROP 新欄位；版本回退先關閉異動、保留新資料並還原到隔離副本驗證，不以回退恢復過期個資。

#### 8.3.1 執行順序、檢查與恢復

| 順序 | 前置與工作 | 成功判定／失敗恢復 |
|---|---|---|
| 0 只讀盤點 | 確認 DB／project／版本、001～005 的實際欄位及標記、FK／引擎／重複資料、備份及可還原性 | 不一致先列差異，不能只因 schema_migrations 有一列就假設全結構正確 |
| 1 相容欄位 | 新增 Orders、取消 closure、Audit reason 及 Image backend／scope 的 nullable 階段 | 每個 DDL 檢查已存在欄位的型別與 default，不能存在就盲目跳過 |
| 2 新表與約束 | 建 stock_movements、必要索引及 pending generated UNIQUE | 重複 pending／無效 FK 等先停止，不自動刪／補資料；DDL 成功但後步失敗仍保留，記未完成 |
| 3 可信結構補正 | 只依已確認資產來源填 storage_backend／scope；舊單證據核對／補正、Audit dry-run 清單核准與調整皆由獨立受控程序另處理，不在一般 Migration 自動進行 | 無可信值保持相容狀態，不填假 bucket／Seller／收件；無法收緊約束則暫不開啟相關新寫入 |
| 4 切換程式 | 先關相關寫入，新程式與新 Schema 對齊，再跑最小安全案例 | 舊程式無新欄位驗證不得繼續寫新單；相容 API 回清楚錯誤，不能雙軌接受缺收件建單 |
| 5 標記與驗證 | 所有該版本步驟成功後才記 Migration；比對新安裝與升級結果 | 重跑不能重複加欄／鍵，既有業務列數與歷史值不變；記錄實際 schema 結果 |

Migration 檔案名稱接續現有 005，具體拆分在開發時依以上依賴決定，不能將本文件的段落直接當成可執行的 SQL。MySQL DDL 會自動 Commit，失敗後不能靠一個 Rollback 還原所有 DDL；採暫停寫入、核對已完成步驟、修正後續跑，必要時從已驗證備份還原到隔離環境。不用 --force，不能提前寫入版本標記。

新安裝以確認為空的隔離 DB 建完整目標結構；舊環境用代表性 NULL／混合單／舊鍵／未知時間／保全資料跑增量。兩者比較欄位型別、NULL、default、FK、索引與 Service 行為；MIG-01／MIG-02 驗重跑及中段失敗。**取捨：** 保留 nullable 舊欄位比猜值補滿安全，代價是 DTO 與授權需處理缺漏；不能為了讓 Schema 整齊一致，就以破壞性方式重建資料庫。

## Chapter 9 — Vue 前後台與 Docker

前端沿用 Hash Router、既有 Views／Components／Stores／Axios，不另建 Vue 專案。新增 FrontLayout 與 AdminLayout，並共用基本表單、表格及登入元件；`/admin/login` 不放在需要登入的 Layout 裡。Admin 登入後進入 `/admin`，Customer／Seller 則進入前台。前台提供本人購物、訂單及 Seller 申請功能，Seller 另有自有商品與銷售訂單入口。

路由 meta 設 `requiresAuth`、`roles`、`area`，重新整理先 `/auth/me`；未登入直達管理頁導管理登入，已登入非 Admin 拒絕且不載入管理資料。前台商品管理與 Admin 管理可共用元件，但查詢模式與導覽分開。Admin 不顯示買家購物車，直接 API 仍 403。登出、停用或角色失效後清除訂單／收件／Audit Log Store，受保護回應加 `Cache-Control: no-store`，瀏覽器返回亦不得續讀快取資料。

Cart.vue 增加依 Seller 選取品項、獨立必填收件資料，以及保留同次結帳嘗試 payload 的處理。Orders.vue 分開本人購買訂單與銷售訂單；列表不預先載入完整收件資料，只有授權的詳細查詢才取得。取消按鈕依申請人、交易另一方及 pending 狀態顯示。移除舊版 Admin 一般核准按鈕，特殊取消另提供原因輸入與結果確認；資料清理不提供修改收件資料的功能。

Compose 沿用現有服務，整理為不需 GCP key／fake-gcs／fixture 路徑即可啟動的本機組合；MySQL named volume 與圖片 host bind mount 均明確標示用途，不使用來源不明既有 volume。開發／驗收使用不同 project、env、DB 與圖片／備份目錄。secret 不入 Repo、不寫報告；Nginx 代理 auth、users、products、cart、orders、order_items、upload、audit-logs 與 media，核對 CSP 不阻擋本機圖片。

同源 HTTPS 可由既有 Nginx 加本機信任憑證；手機使用受控區網網址及可驗證憑證，不能將不安全 Cookie 的例外設定套用到公開環境。MySQL／後端優先只在內部網路，對外只開必要展示入口。本機容器重建後圖片與 DB 都須保留；未授權讀備份、任意 host 路徑與其他測試專案資料均禁止。

維護模式須由 Backend 及受控維護命令共同執行，直接 API／排程也不能繞過業務寫入封鎖；新寫入回 503 MAINTENANCE_MODE，已在途作業須完成或確認安全中止後才備份。唯讀可維持必要授權查詢，敏感查閱仍保存必要 Audit；不能為備份取消安全紀錄。若無法確認進行中的作業是否已結束，或跨資源意圖紀錄的狀態，須停止備份並告警，不新增強制 Commit 或任意修資料能力。

系統運作狀態檢查分為存活檢查與 ready。ready 檢查 MySQL 及目前選用的圖片儲存是否可用；local 模式不能因未連接 GCS 而判定失敗。備份與清理使用簡單的 host 排程或一次性維護命令，透過獨立 Session 沿用同一程式庫，不新增常駐 Queue。命令須明確指定環境並驗證操作範圍，失敗時保留安全追蹤碼並告警，不能以自動刪資料來補救。

### 9.1 頁面、Route 與 API 對照

以下為同一 Hash Router 的目標 route，例如管理登入實際網址為 `/#/admin/login`，不要求建立第二個前端或第二套帳號。

| Layout／Route | 頁面與允許角色 | 主要 API／沿用位置 |
|---|---|---|
| Front `/home`、`/product/:id` | 訪客及所有角色公開瀏覽 | API-13；沿用 Home.vue／ProductDetail.vue，補自購及 Admin 不顯示買家操作 |
| Front `/register`、`/login` | 註冊／一般登入頁可開啟；一般登入只角色 2／3 | API-01／02／05；沿用 Register.vue／Login.vue，共用表單而非第二套帳號 |
| Front `/profile` | Customer／Seller 本人資料與 Seller 申請 | API-04／08／10；由 Users.vue 分離本人操作，不先取全會員列表 |
| Front `/cart` | Customer／Seller | API-18～20；Cart.vue，按 Seller 勾選及獨立收件表單 |
| Front `/orders`、`/orders/:id` | 本人買單列表／詳情 | API-21～24，買家模式；Orders.vue 分頁／詳細／對方申請待審 |
| Front `/seller/products` | Seller 自有商品／圖片 | API-14～16；Products.vue，owner_id 不能輸入或轉移 |
| Front `/seller/orders`、`/seller/orders/:id` | Seller 銷售單／授權收件與取消 | API-21～24／26，sales=true；與本人買單模式隔離，清換模式快取 |
| Admin `/admin/login` | 登入頁公開可開啟，成功限 Admin | API-03／05；共用登入表單元件，成功進管理首頁 |
| Admin `/admin` | Admin 管理首頁 | API-04；沿用 Dashboard.vue 的必要管理摘要，不載買家 cart |
| Admin `/admin/users`、`/admin/seller-applications` | Admin 會員摘要／敏感詳情／停用／Seller 審核；不得代改他人個資（REV-04，見 1.3） | API-08～12；列表只 AdminUserSummary，詳情另外授權查閱 |
| Admin `/admin/products` | 全域查詢、核准上下架及必要圖片管理；REV 不提供建立／基本欄位／價量編輯（SRS 待澄清見 1.3） | API-14～16；後端同樣限制，不只隱藏欄位，不預設開放維護刪除 |
| Admin `/admin/orders`、`/admin/orders/:id` | Admin 全域查詢／特殊取消／完成 | API-21／22／23(GET)／25／26；無一般取消核准按鈕 |
| Admin `/admin/audit-logs` | 授權 Admin | API-28；AuditLogs.vue，無未核准匯出，查閱失敗不顯示舊結果 |

現有 `/products` 原本混公開／管理用途，目標拆為公開 `/home`／商品詳情與 `/seller/products`／`/admin/products`；原入口可依已驗證角色導向相應頁，不能只為保持網址而保留 Customer 管理能力。API endpoint 不因前端 route 改名就一律重命名。

### 9.2 Store、畫面狀態與操作流程

| 狀態位置 | 責任 | 清除與風險控制 |
|---|---|---|
| auth Store（沿用） | `/auth/me` 的安全本人摘要、初始化中／已登入狀態 | 不存 Token；401 refresh 失敗／登出／身分切換清除；角色異動重新登入 |
| cart Store（沿用） | 本人購物車資料、loading／error、從 API 刷新 | Seller 同樣可用；登出／切換帳號 reset；不讓 Admin 呼叫 cart；顯示總額只是預覽 |
| Cart.vue 結帳嘗試 | 記憶體保留 recipient 與固定 payload，分頁 sessionStorage 僅保存非敏感 checkout_key | 重整後依已驗證身分呼叫 API-31，不自動 POST；不存收件／Token，成功恢復、登出或切換身分清不適用鍵；他人取得鍵亦不能查結果 |
| 訂單／Audit 頁局部狀態 | 分頁摘要、目前授權詳細及請求版本 | 不另建不必要全域 Store；離頁／模式／帳號切換清除；過期 Promise 回來不得填回另一帳號畫面 |

登入時，先取得 CSRF，再向對應入口送出表單。成功後取得 `/auth/me`，清除舊身分資料並設定 auth Store；Customer／Seller 有需要時再載入本人 cart，最後導向預先定義的路由。跨分頁切換身分後，頁面重新取得焦點或進入受保護路由時，須重新驗證 me。後端每次仍須檢查目前權限，不能只靠快取角色放行。

結帳時先重新載入 cart，讓買家勾選同一 Seller 的商品，並填寫三項必填的獨立收件資料。產生請求鍵後，只將鍵存入分頁 sessionStorage，payload 留在記憶體；送出期間顯示 loading。成功後清除鍵、更新 cart，並開啟本人訂單。

收到 503 TRANSACTION_RETRY 時，後端與 Axios 都不自動重送；只有使用者仍保有原內容時，才能明確用原鍵重試。Commit 結果不明或頁面重新整理後，依 API-31 查證。404 不表示原請求一定失敗，503 也不能改用新鍵建單；若只剩鍵，不得從會員資料或儲存空間補造收件內容。

取消操作先從詳情取得 allowed_actions／pending，再填寫非空白原因送出申請。待對方處理期間，畫面須顯示待審，且不得出貨。對方同意時可省略備註；拒絕則須填寫 trim 後 1～500 字的 review_note，成功後重新載入詳情。

Admin 特殊取消另提示整單取消及原因，不能因畫面出現一般審核按鈕，就讓所有角色使用相同方式送出。收到 409 表示狀態已改變，須重新載入結果，不得覆寫對方決定。

Loading 時保留安全摘要、停用當前提交按鈕；列表空顯示「目前沒有資料」，缺歷史值／已清理／逾期待清理各自明示。401 導對應登入，403 不顯示未授權資料，409 提醒重載，422 對應欄位，429 顯示稍後再試，503 明示未取得敏感結果或結果待確認。Error 畫面顯示 request_id，不重新顯示先前送出的完整收件欄位；後退／BFCache 恢復時先重新驗證，不能只依 no-store 推定記憶體畫面已清空。

### 9.3 Compose 與持久資料配置

| 服務／資料 | 建議目標配置 | 驗證方式 |
|---|---|---|
| frontend／Nginx | 對外唯一展示 HTTP(S) 入口；提供同一 Vue build、代理 API 與唯讀 media | 路由重整、HTTPS／Cookie、CSP／CSRF／所有必要代理都驗；不把 GCS emulator 當必要服務 |
| backend | 內部網路連 MySQL，Local IMAGE_ROOT bind mount 可寫 | 無 GCP key 也可啟動、上傳、關聯與健康檢查 |
| mysql | Compose project 專用 named volume；對外 DB port 非展示必需 | 核對 DB 名／datadir／Migration；重建容器保留，不使用 `down -v` 作一般重啟 |
| host 圖片 | 明確絕對目錄設定對應 backend `/data/product-images`，Nginx 讀同目錄 | 上傳後重建、替換與引用保護；拒絕穿越及跨環境檔案 |
| host 備份 | 原始資料磁碟外的核准實體裝置；核對裝置身分／掛載，不只看代號；加密、不公開映射 | 缺裝置／容量不足／不可寫／裝置不符均失敗，不 fallback 原始磁碟；30 天及保全例外、還原封鎖可測 |
| 維護排程 | host 每日可執行必要作業，網站不必全天開；Backend 阻擋業務寫入並安全處理在途 Transaction／圖片操作 | 失敗告警，最多補試 2 次；間隔待設定；漏跑／不完整不標成功，候選 RTO／RPO 仍需實測 |

沿用現有 Compose service，不要求新增常駐服務。環境變數至少明確區分 APP_ENV、DB 設定、IMAGE_STORAGE_BACKEND、IMAGE_ROOT、storage_scope、Cookie／CORS、模擬異動開關及受控刪除開關；範例只給名稱，不寫密碼／JWT key。啟動前驗證目錄與環境不混用；雲端 storage_scope／bucket、成本告警另依環境管理。已有 integration fixtures 可繼續測試，但不能讓一般展示必須依賴臨時 fixture 絕對路徑。

## Chapter 10 — 開發順序與驗收

### 10.1 六個實作階段

各階段都須同步完成相關 API 契約、結構 Migration 與必要 Audit Log，不能等到最後才補。第五階段雖然集中處理保存期限、清理與復原，前三階段的操作仍須符合必要 Audit Log 的成功條件。

| 階段 | 修改範圍／依賴 | 必要測試與完成條件 | SRS 對應 |
|---|---|---|---|
| 1 帳號與前後台基礎 | auth／account／dependencies、登入 API、Router／Layout；沿用帳號 Migration | 正反入口、Admin 非買家、偽造角色拒絕、Seller 核准、至少兩 Session 驗單登出與全裝置撤銷、CSRF；授權失效立即拒絕，不靠 Guard | SYS-FR-001～004、013～014、017；SYS-NFR-001～003、006 |
| 2 商品、圖片、購物車 | 依賴 1；商品 DTO、local 儲存／ImageAsset 增量、購物車及 Vue | 本人隔離、自購直接 API 拒絕、價格／庫存更新、公開下架隱藏、5 MiB／格式／1+3、替換失敗保原圖、引用保護、本機重建保留且不需 GCS；加車不扣庫存 | SYS-FR-005～008、019；SYS-NFR-002～004、008～009 |
| 3 模擬結帳 | 依賴 1／2；Orders／明細／庫存紀錄增量、Service Transaction、收件表單與冪等 | 同 Seller 一單，混合／自購整次拒絕；缺收件拒絕；可信價格／username、防偽造；其他品項保留；故障全 Rollback、最後一件競爭、相同請求鍵與內容回原單、異內容 409、timeout 無自動重試、分頁僅存鍵與本人結果恢復查詢 | SYS-FR-008～009、012～013、018；SYS-NFR-002～005 |
| 4 查詢、取消與出貨 | 依賴 3；角色 DTO、雙方取消、Admin 特殊、pending 唯一約束與鎖序 | Seller 自有完整明細、小計總額一致；其他 Seller 拒絕；雙方原因必填、對方審核、拒絕備註必填且不退、自核與重複 pending 拒絕、待審禁出貨、一般／特殊／出貨競爭只一結果；缺證據不取消不退，舊混合不一般取消，不修改歷史資料 | SYS-FR-010～013、018；SYS-NFR-002～004 |
| 5 Audit Log、清理與復原 | 基礎 Audit Log 已在前段；補三類一年、90 天收件清理、30 天備份、還原封鎖與維護排程 | 注入敏感審計寫入／Commit 失敗回 503 且無資料；查 Audit 不遞迴；1 年／3 年／90 天分類；終止即遮罩、90 天邊界與重跑、保全、舊缺時間異常；清理不刪歷史、無 Users 回填；備份期限及還原先清理、圖片 DB 一致、維護模式／獨立裝置／告警補試、候選 RTO 計算、每日備份／每月演練證據 | SYS-FR-004、010～012、015～016、020；SYS-NFR-004、007、009 |
| 6 整合驗收 | 依賴前五階段；更新既有 tests、Compose 與前後台全流程 | 多角色端到端、直接 API／ID 越權、所有旁路 DTO、瀏覽器、環境隔離、ready、備份復原與套件弱點；實際結果完整追蹤，不把未執行／跳過視為 PASS | SYS-FR-001～020；SYS-NFR-001～009 |

### 10.2 驗收方式與證據

測試沿用 `backend/tests/unit` 與既有 MySQL integration 基礎。先更新舊版「跨 Seller 共單、Admin 一般審核、敏感查閱三年」的預期，再補新規則案例。Unit Test 驗證輸入、DTO、遮罩、分類與指紋；MySQL 8 Integration Test 驗證實際鎖定、唯一鍵、Rollback、時間與 Migration。SQLite／mock 不能作為並行庫存或 MySQL DDL 已通過的證據。

並行測試使用兩個獨立 DB Session，透過 barrier 同步啟動請求，測試兩名買家搶最後一件、同鍵同時結帳、重複申請、兩次審核、一般核准與特殊取消競爭、取消與出貨競爭，以及停用與建單競爭。每次都須核對 Orders／OrderItems／stock_movements／Products.stock／CartItems／pending／必要 Audit Log，不能只檢查 HTTP 回應。

另涵蓋 Chapter 5.2 的商品異動／圖片清理鎖競爭及實際 FK／flush 行為；針對 checkout 唯一鍵競爭驗證完整 Rollback、新 Transaction 查詢、同指紋回原單、異指紋 409 與查不到已提交結果時安全失敗。圖片清理測 Seller dry-run／刪除皆拒絕，解除引用未滿 30 天不得實刪；收件查詢測背景清理延遲或失敗時仍不回逾期個資，GET 不執行收件清理寫入，且未誤報 Database 已清理。

在建表頭、明細、收件、扣庫存、清車、必要審計、取消退還及結束 pending 等位置注入失敗，驗證未部分 Commit；另測 Commit 已成功但 HTTP 回應遺失。以受控時間測終止未滿／正滿 90 天、保全、重跑、備份還原及敏感查閱保存期限，不用真實個資。

核心功能採適量測試資料，須涵蓋訪客、Admin、Seller、Customer、不同賣家及有缺漏的舊單。不設定固定帳號數、商品數、並行請求量或 P95 門檻，也不要求大型負載測試。商品查詢與分頁仍須驗證，交易並行安全測試也不能因效能驗收精簡而省略。

使用 Windows Chrome／Edge、Android Chrome、iPhone Safari 執行核心買家流程；Admin 後台須在桌面完整可用，手機至少可基本閱讀與操作。模擬瀏覽器尺寸不能代替 Safari 裝置的驗收證據。若使用前端 E2E 工具，先沿用可用工具，不因文件調整而強制新增 Framework。

每個階段都須記錄 SRS／案例 ID、Git SHA、日期、執行者、Docker／MySQL／Migration 版本、實際資料量與並行條件，以及操作步驟、預期與實際結果。結果使用 PASS／FAIL／SKIPPED／NOT RUN／NOT IMPLEMENTED，並附缺陷及證據位置。報告不得包含 secrets 或完整收件內容。既有報告不能直接標為本版通過，本次也未執行上述測試。

### 10.3 可轉成自動化的核心案例

下列都是**待執行**案例，不是本次測試結果。REV-02／04／07／08 涉及 SRS 權限差異，其案例只驗證本次 REV 方向，仍須一併參考 1.3 的 SRS 待核准澄清，不能記為已解決 SRS 符合性。FR／NFR 分別對應正式 SYS-FR／SYS-NFR。

測試程式可直接呼叫 ASGI API，搭配實際 MySQL，建立隔離 fixture、兩個獨立 AsyncSession 及 barrier。一般測試憑證須透過合法登入與 CSRF 流程取得，不能為了 PASS 而停用安全機制。表內的故障注入點只供測試替身或測試設定使用，不新增公開故障 API。

| Test ID／需求 | 前置條件 | 操作步驟 | 預期 API | 預期 DB／失敗分支 |
|---|---|---|---|---|
| AUTH-01；FR-002／013～014、NFR-001～003 | 各一啟用 Customer／Seller／Admin、正確 CSRF | 三角色各登入正確入口，再交叉錯誤入口；未登入直達管理頁 | 正確 200，Admin 到管理首頁；錯入口 403；未登入頁導管理登入 | 錯入口不建新 Session／不發新 Cookie；失敗 Audit 不含密碼；停用帳號即使密碼對也 401 |
| AUTH-02；FR-003、NFR-001 | 同一買家兩個合法 sid A／B | A refresh 後以 A 登出，再分別拿 A 新舊 Access／Refresh 及 B 呼叫 me／refresh | A 全 401；B 200；未附 CSRF 的 logout 403 | 只撤銷 A，B 未被撤銷；logout Audit 失敗時不得宣告登出成功 |
| AUTH-03；FR-001～004／017、NFR-001～002 | Customer 有 A／B；另有 Seller 與商品 | Admin 核准 Customer 申請、用舊 A／B 請求；另停用 Seller 再重啟 | 舊憑證全 401；重新登入取得新角色；停用時登入拒絕 | 同帳號 role_id=2、版本增、全部 sid 撤銷；Seller 商品全下架、重啟不自動上架；注入 Audit 失敗則相關異動全 Rollback |
| SEC-01；FR-004／010／013／020、NFR-002～003 | Customer、Seller A／B、Admin 及不同歸屬資料 | 直接 API 改 role_id、查他人單／會員、呼叫管理及 Audit API、Admin 呼叫 cart／checkout | 422／403／404，無受限資料；Admin 買家操作 403 | 角色、商品、訂單與庫存不變；錯誤及 Log 不含 payload／Token |
| CART-01；FR-008／009、NFR-002～004 | Seller A 自有商品與 B 商品、舊自有 cart 項 | A 直接 API 加自有商品、更新／結帳舊自有項，再買 B 商品 | 自購 403，B 商品可成功；UI 自有項不可選 | 自購失敗不建單／扣庫存／清其他品項；購物車加入 B 不扣庫存 |
| ORD-01；FR-008～009／012／018、NFR-004 | 買家 cart 有 A1、A2、B1，全部有效 | 只勾 A1、填三項虛構收件、送 checkout；再改產品／會員名稱 | 201，一張單；歷史查詢仍是下單時名稱／username | 一個 Seller、一張 Orders 與 A1 明細／DEDUCT、只刪 A1；A2／B1 保留，金額價量一致，收件不同會員也可保存 |
| ORD-02；FR-009、NFR-003～004 | cart 有 A／B 商品與足夠庫存 | 送跨 Seller 請求；分別漏三項收件、偽造 username／total | 混合 409、缺必填或多餘欄位 422 | 兩種情境都零新增訂單／ledger／清車，庫存不變；不能變成自動拆單 |
| TX-01；FR-009／018、NFR-004 | 一筆有效 checkout；記錄原庫存與 cart | 依序在表頭 flush、明細、收件寫入、扣庫存、DEDUCT、清車、Audit、Commit 前注入例外，每輪新 fixture | 500／503 安全失敗，不回已建立成功 | 每輪 Orders／Items／ledger 皆無部分提交、庫存與 cart 回原狀；驗 Audit 失敗也全回滾 |
| TX-02；FR-009／018、NFR-004～005 | 商品 stock=1，兩買家各 quantity=1、各自 cart | barrier 同時送兩個不同買家有效 checkout | 一筆 201、一筆 409 INSUFFICIENT_STOCK | stock=0、一張成功訂單／DEDUCT；失敗方 cart 保留；重跑多次皆不負庫存 |
| TX-03；FR-009／018、NFR-004 | 真 MySQL、可觀測鎖等待；商品更新／停用／圖片引用 fixture | 依 5.2 並行建單與相關操作，另注入 deadlock／timeout 錯誤 | 合法單一結果或 503 TRANSACTION_RETRY，不能假成功 | 全 Rollback，確認後端及 Axios 沒有自動重送 checkout；使用者可原鍵原內容明確重試；查實際 SQL／FK／autoflush，不預設永不 Deadlock；REV-09 |
| IDEM-01；FR-009／018、NFR-004 | 有效相同鍵與內容、可保留原請求 | 同時送兩次，再順序重送；注入 checkout UNIQUE 衝突走恢復分支 | 201＋200，原 order_id、replayed=true；衝突恢復為 200 | 一張單、一組明細與 DEDUCT，只扣清一次；恢復先 Rollback 再新 Transaction，其他 IntegrityError 不被吞 |
| IDEM-02；FR-009、NFR-004 | 已成功的鍵，及未提交成功的獨立 fixture | 同鍵改 quantity／品項／收件任一項；另不同鍵用已清 cart_item_id 重送 | 同鍵 409；新鍵舊 cart 409 CART_CHANGED | 原資料不改、不再扣；不同鍵不享原鍵 replay，不能自動回填 cart |
| IDEM-03；FR-009、NFR-004 | 可在 Commit 後模擬 HTTP 回應遺失 | 第一請求 Commit 後斷回應，以原鍵重試；另模擬恢復查詢不可用 | 可確認成功時 200 原單；無法確認時 503 CHECKOUT_RESULT_UNKNOWN | 始終至多一單；不使用失效 Transaction 查結果、不因不確定換新鍵建單 |
| CAN-01；FR-011／018、NFR-002～004 | 有可信新單、未出貨 | 買家申請→Seller 同意可省備註；另單 Seller 申請→買家填 review_note 拒絕；測缺、空白與 501 字備註 | 合法 201／200；rejected 備註不合格 422；自核／第三方 403 | 同意只退一次；拒絕維持狀態／庫存，保存備註且不改原申請原因；422 零業務異動；REV-11 |
| CAN-02；FR-011、NFR-004 | 未出貨新單 | 兩方 barrier 同時申請；存在 pending 時 Seller 嘗試出貨 | 最多一筆 201，另一筆 409；出貨 409 | 一筆 pending、訂單仍未出貨、不退庫存；無待審且先出貨時後申請拒絕 |
| CAN-03；FR-011／018、NFR-004 | 一筆 pending、有完整 DEDUCT | 同時同意兩次，另以 Admin 特殊取消與一般同意競爭 | 可重送原成功結果或衝突；不同決定不得覆寫 | 一筆 RETURN／明細，庫存只加原量一次；Admin 勝出時 pending=closed_by_admin，不能再一般核准 |
| CAN-04；FR-011／015／018、NFR-002～004 | 已出貨／完成／取消各一單；未出貨單可注入失敗 | 各嘗試一般／特殊取消；在退還與結束 pending 間、Audit／Commit 前注入錯誤 | 禁止狀態 409；未授權 403；注入失敗安全錯誤 | 不部分取消、不部分 RETURN／加庫存，pending／狀態回原值，失敗診斷可追查且無完整個資 |
| CAN-05；FR-010～012／018、NFR-002～004 | 舊混合單、缺 ledger／證據單、原商品缺漏單 | Seller 查舊混合；走一般取消；Admin 特殊取消證據不足 | Seller 無他人品項／全總額／收件；一般 409；特殊 409 STOCK_EVIDENCE_REQUIRED | 原明細價量／Seller／庫存／狀態不改，不補造 DEDUCT，不自行拆單 |
| AUD-01；FR-010／015／020、NFR-002／004／007 | Seller 自有未終止單、其他 Seller 單、Admin | Seller 完整詳細；列表與他人詳細；Admin 讀會員與 Audit Log | 自有詳細 200、列表無 recipient、他人拒絕；Admin 成功 200 | 三類查閱一年，actor／target／time／action／result 齊全；無完整收件／Token／Cookie，Audit 查閱只一筆不遞迴 |
| AUD-02；FR-015／020、NFR-004／007 | 上例各敏感查詢可注入 flush／Commit 失敗 | 各失敗後檢查 Response、一般 Log、前端舊結果 | 503 AUDIT_UNAVAILABLE，不回受保護結果 | 不把未 Commit 當審計成功、不靠記憶體 Queue 放行；高風險／訂單異動仍三年，一般安全九十天 |
| PRIV-01；FR-010～012／015、NFR-004／007 | 可信 terminal_at 的取消／完成單、保全單；控制 now | 驗終止即時、90 天前一刻、正滿 90 天、清理未跑／失敗與成功 | 終止 Seller 即遮罩；逾期無保全回 expired 無三欄；完成清理回 cleared | GET 不清理寫入；維護清理三個收件欄位與標記同 Commit、保留帳號／商品／金額／庫存／Audit；重跑無副作用、保全不刪 |
| PRIV-02；FR-012、NFR-007／009 | 舊缺少可信 terminal_at／缺收件／缺 buyer_username 單 | 查詢並跑清理 dry-run、再改目前 Users | 缺資料未提供，不用目前 username／收件冒充歷史；異常可識別 | 不用 created_at／Migration 日猜終止時間，不自動補 Users，舊缺證據交人工處理 |
| IMG-01；FR-007／019、NFR-002～004／009 | Local 指定目錄、Seller A／B／Admin、既有被引用主圖 | 上傳各格式／超 5 MiB／假 Content-Type；替換時儲存或 DB 失敗，Seller 清理 dry-run | 合法上傳 200，其餘 413／415／403／安全錯誤 | 原引用不丟；無外部 URL／路徑穿越；新孤檔有意圖；Seller 無清理權 |
| IMG-02；FR-005／007／019、NFR-004／009 | 有候選、仍引用／下架引用／保全／不同環境資產 | Admin dry-run，測解除引用未滿／正滿 30 天、再次引用後解除重新起算，並在開關允許下受控清理；與關聯競爭 | 無授權／未啟用拒絕；合法 200 記結果 | 引用／保全／跨環境不刪；外部刪後 DB 失敗可重試；未登記舊 URL 不接管；重建容器新圖仍存在 |
| MIG-01；FR-012、NFR-004／006／009 | 一個空隔離 DB、一個舊版含缺漏／混合單副本 | 新安裝對比增量升級，重跑 Migration，核對型別／FK／索引／值 | 與 Schema 一致的新程式基本 API 可用；不在本次執行 | 原歷史資料不改，無假回填；pending UNIQUE／checkout UNIQUE 生效，新舊結構一致 |
| MIG-02；NFR-004／009 | 舊副本有重複 pending 或可注入 DDL 中斷 | 在新增欄後、中段約束前中斷，再核對與續跑 | 維護封鎖相關寫入，不能宣告全部升級成功 | DDL 已成功部分仍存在，未提前記版本；不靠 Rollback 宣稱全回退，不刪重複資料硬通過 |
| DR-01；FR-016、NFR-004／009 | 隔離備份／圖片目錄、到期收件與保全 fixture | 驗每日排程與失敗告警、30 天清理／例外；還原到隔離環境，故意讓到期清理失敗後重試 | 還原未完成必要檢查時受保護查詢封鎖；成功後才開放 | 舊 Session 撤銷、過期收件不復活、圖片引用一致；保留每月演練與實際 RTO／RPO 結果，不假定達標 |
| UI-01；FR-014、NFR-005～006／008 | 指定桌面／手機瀏覽器及多角色虛構 fixture | 執行登入→查商品與分頁→cart→建單→取消；Admin 基本管理；登出後返回頁面 | 角色頁面／API 對應正確，Loading／Error／Empty 可理解；手機可操作 | 不留舊帳號敏感快取；記實際資料量與條件，不要求固定 P95，無真機證據不得把模擬尺寸記通過 |

### 10.4 需求覆蓋與人工確認

上表已對應 SYS-FR-001～020。SYS-NFR-001～003 由帳號、DTO 與安全負向測試驗證；004 由 Transaction、Audit 與復原驗證；005 對應本機功能與並行測試；006 對應回歸測試、相依套件弱點與版本證據；007 對應追蹤、遮罩與清理；008 對應瀏覽器；009 對應環境隔離、持久化及備份。是否完成驗收，仍以 SRS Chapter 10 的證據規則判定，不能因文件已建立就視為通過。

以下事項不影響其他無關功能的開發，但在執行相關資料寫入或啟用破壞性程序前，須先經人工確認：

- 舊單要採用哪些既有事件作可信終止時間或扣減證據，以及沒有證據時的處置；不得自行回填、永久豁免清理或宣告取消成功。
- 舊 Audit Log 重分類／到期日調整清單與保全要求；不因改成一年就直接批次刪舊紀錄。
- REV-06 的解除引用／替換至少 30 天已確認；未曾引用／上傳失敗資產的處理、法規／保全核准依據及管理方式仍須確認，不擅自新增保存政策。
- RTO 工作時段、起終點依 REV-13～15；適用行事曆來源／版本、備份補試間隔、獨立裝置身分及環境設定仍待確認。RTO／RPO 維持候選，量測不等於已達標；host 路徑與憑證不寫死進程式。
- 商品及會員管理權限的 SRS 待核准澄清集中見 1.3；本次只整合 FRD，不修改 SRS，也不把 REV 當成已完成實作或驗收。


### 10.5 人工審查決策補充驗收與對照

以下案例同樣尚未執行。涉及 SRS 待核准澄清的權限預期，不能當成已核准的 SRS 變更或符合性結論。

| 案例／REV | 前置條件 | 步驟與故障注入 | 預期回應／介面 | 資料與失敗條件 |
|---|---|---|---|---|
| AUTH-04；REV-01 | 同一瀏覽器兩分頁、兩帳號 | 登入不同身分、重新查 me、登出再返回；檢查 Store 與 sessionStorage | 只有目前有效登入身分可操作；舊畫面不得續讀敏感結果 | 不建立第二套 Session；切身分／登出清不適用鍵與敏感快取 |
| MEMBER-01；REV-03～05 | Admin、會員本人及他人；可注入 Audit Commit 失敗 | 查列表、無理由查他人敏感詳情、Admin PUT 他人個資；注入查閱審計失敗 | 列表僅摘要；詳情合法 200，失敗 503 無敏感值；Admin 代改依 REV-04 目標 403，待 1.3 澄清 | 列表無 Email／電話／地址；詳情可靠記 actor／target／time／action／result；PUT 不改資料、不洩漏個資 |
| PRODUCT-01；REV-02／07／08 | Seller A／B、Admin、自有商品 | Seller 建立、偽造 owner_id、Admin 建立／改基本欄位／價庫存、合法上下架與圖片操作；另跑建單及取消 | 依 REV 目標僅 Seller 建立、自有 Seller 編輯；Admin 禁止欄位 403，核准管理動作仍可用；待 1.3 澄清 | 後端白名單拒絕繞過，不只隱藏按鈕；owner_id 可信；正常扣退庫存不受直接編輯限制 |
| IDEM-04；REV-09～10 | 有原鍵、可注入 Deadlock／Lock Timeout／Commit 結果不明 | 計數 checkout 呼叫；重整後查本人鍵、他人鍵及無結果鍵；模擬查證故障 | 503 TRANSACTION_RETRY 且後端／Axios 不重送；本人結果 200 摘要、他人 404、Admin 403；無結果 404／不可查證 503 不當成確定失敗 | sessionStorage 只有鍵，無 Token／收件；GET 不建單，重整不 POST；完整 Rollback，手動重試保持原鍵與內容，不以新鍵掩蓋不確定結果 |
| DR-02；REV-12 | 在途建單 Transaction 與圖片替換；隔離備份目的地 | 開維護模式，直接 API／排程嘗試業務寫入；模擬在途工作無法安全結束 | 新業務寫入 503 MAINTENANCE_MODE；安全結束後才備份，無法確認則備份失敗 | DB／圖片引用一致，無部分 Transaction 或未完成外部儲存被冒稱一致；必要安全審計不關閉 |
| DR-03；REV-16～19 | 獨立實體裝置與可驗證身分、排程主機 | 模擬裝置消失／換裝置／容量不足／不可寫、備份失敗與主機漏跑 | 失敗告警；初次後最多補試兩次，每次重新驗證；補試間隔依待確認設定 | 最多三次嘗試，不得無限重試或改存來源磁碟；不同分割區不算獨立裝置；失敗及未校驗不標成功，保留每日主機執行證據 |
| DR-04；REV-13～15 | 受控工作日行事曆與故障／檢查時間證據 | 測工作日 11:30～13:30、某工作日 17:00 至下一工作日 10:00；管理者較晚開始、計畫性關機、僅 health 成功 | 分別累計 1／2 工作小時；起點仍是最早可驗證故障，計畫正常關機排除；僅 health 成功不得記 RTO 結束 | 保存時區／行事曆版本及核心功能、安全、一致性證據；候選 RTO 8 工作小時、RPO 24 小時未因計算方法而視為達標 |
| LEGACY-01；REV-20～21 | 缺少可信終止時間／Seller／扣減證據的舊單、未確認分類的舊 Audit | dry-run 產清單；未核准時執行一般 Migration；核准後以獨立受控程序處理指定清單，模擬資料已改變 | 缺證據列異常，不宣稱取消退還／清理成功；未核准或清單不符不寫入 | 不猜時間／歸屬、不補造扣減；一般 Migration 不執行破壞性修正；未知 Audit 不刪／不縮期，核准程序重新驗證範圍、保全與結果 |

| REV | 主要設計位置 | 驗收對照／狀態 |
|---|---|---|
| REV-01 | 3.1、9 | AUTH-04；單一操作身分 |
| REV-02 | 1.3、3、4、8 | PRODUCT-01；SRS 待核准澄清 |
| REV-03 | 3、8：AdminUserSummary | MEMBER-01；摘要與敏感詳情分離 |
| REV-04 | 1.3、3、8：API-10 | MEMBER-01；SRS 待核准澄清 |
| REV-05 | 7.1、8：API-10 | MEMBER-01／AUD-02；無額外理由、可靠審計與 Fail Closed |
| REV-06 | 4.1、8：cleanup_after | IMG-02；解除引用／替換至少 30 天，非備份期限 |
| REV-07 | 1.3、3、4、8 | PRODUCT-01；SRS 待核准澄清，正常扣庫存與退庫存規則不變 |
| REV-08 | 1.3、3、4、8 | PRODUCT-01；SRS 待核准澄清 |
| REV-09 | 3.1、5.2～5.6、9 | TX-03／IDEM-03～04；無結帳自動重試 |
| REV-10 | 5.4、8：API-31、9 | IDEM-04；僅鍵保存、授權查詢、不自動重送 |
| REV-11 | 6.2、8：Review／API-24 | CAN-01；拒絕必填備註 |
| REV-12 | 7.3／7.5、9 | DR-02；維護模式及在途工作 |
| REV-13 | 7.6 | DR-04；8 個工作小時及指定時段 |
| REV-14 | 7.6 | DR-04；最早可驗證故障起點 |
| REV-15 | 7.5～7.6 | DR-04；安全恢復核心服務才結束 |
| REV-16 | 7.3、9 | DR-01／03；每日自動備份，主機可執行 |
| REV-17 | 7.3／7.5、9 | DR-03；告警、最多兩次補試，間隔待設定 |
| REV-18 | 7.3、9 | DR-03；獨立實體裝置 |
| REV-19 | 7.3／7.5、9 | DR-03；驗證裝置身分、失敗不 fallback |
| REV-20 | 6.3、7.2、8.3 | CAN-05／PRIV-02／LEGACY-01；異常交人工核對 |
| REV-21 | 7.1、8.3 | LEGACY-01；dry-run、人工核准、獨立受控程序 |

本文件為第一版整合式 FRD 草案，尚待使用者人工審查及確認。文件中的 API、DTO、Database 與 Transaction 設計均不代表已完成實作或驗收；在正式核准前，不得依此直接開始開發、執行 Migration、部署或資料清理。
