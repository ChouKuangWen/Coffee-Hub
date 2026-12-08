# Coffee Hub — API Specification

| 項目 | 內容 |
|---|---|
| 文件版本 | v0.1，依 FRD 目標契約整理，待人工 Review |
| 整理日期 | 2026-12-07 |
| 主要依據 | [整合式 FRD](CoffeeHub-Functional-Design.md) Chapter 8；業務流程引用 Chapters 1～7、9～10 |
| 需求基準 | [SRS v0.3](CoffeeHub-System-SRS-v0.2-修訂正式版.md) 現行 SYS-FR／SYS-NFR 與 DEC-056 有效範圍 |
| 性質 | 目標 API 契約說明，不代表目前 Router 已實作、服務已啟動或測試已通過 |
| 範例 | 全部為虛構測試資料；Cookie、CSRF 值由實際伺服器產生，範例不得作為可用憑證 |

## 1. 文件目的與適用範圍

本文件將 FRD 的 API-01～API-31 拆成 44 個獨立的 Endpoint／HTTP Method，供前端串接、後端 Schema 與測試設計使用。每個操作都列出權限、參數、驗證、成功結果與主要錯誤。相同契約編號可能對應多個操作，不以編號數量代替 HTTP 操作數量。

本文件只具體化已有契約，不增加 Endpoint、權限或狀態操作。FRD 1.3 的 SRS 待核准澄清維持原狀：REV-02、07、08 限制 Admin 建立／直接修改商品；REV-04 限制 Admin 代改會員個資，與 SRS 較廣的管理描述仍待澄清。以下相關操作按 FRD 的目標方向描述，不代表衝突已消除，也不修改 SRS。

現有程式僅作既有欄位與相容行為的參考，不能用現況取代目標契約。FRD 未定義的型別或字串集合會明確標示，集中見 13.3；不因提供範例而核准新規格。6 個既有相容操作另列 13.2，與 44 個主要目標操作分開計數。

## 2. API 共用規範

### 2.1 身分驗證、Cookie 與 CSRF

API 路徑相對於同源 HTTPS 服務根目錄，不包含 Vue Hash Router 的 `/#/`。本文保留 FRD 的斜線形式，例如 `/products` 與 `/products/`，不假設重新導向可代替正確呼叫。

| 項目 | 呼叫規則 |
|---|---|
| 身分 | Admin role_id=1、Seller=2、Customer=3；訪客不是資料庫角色。Seller 可作買家，但禁止自購。Admin 不作買家。 |
| 登入 Cookie | 瀏覽器管理 access_token／refresh_token；HttpOnly、Secure、SameSite=Lax、Path=/。不放在 JSON、URL、localStorage 或 sessionStorage。 |
| 前端呼叫 | Axios 使用 withCredentials；原生 fetch 使用 credentials: include。請求與回應不得把完整 Cookie 或 Token 寫入日誌。 |
| CSRF | 先 GET /auth/csrf，再將回傳 csrf_token 放入 X-CSRF-Token Header；對應 Cookie 由瀏覽器自動帶入。所有 Cookie 寫入操作都要驗，包括註冊、登入、Refresh、Logout；GET 不要求 CSRF。 |
| 帳號驗證 | 後端檢查簽章、期限、Session、撤銷版本、目前資料庫角色、啟用與資料歸屬，不依 JWT 舊角色或前端模式直接放行。 |
| 管理入口 | Customer／Seller 使用 /auth/login；Admin 使用 /auth/admin/login。錯入口不建立 Session 或簽發新 Cookie。 |
| 撤銷 | 一般登出只撤銷目前 Session；角色變更／停用全裝置撤銷，重新啟用不恢復舊憑證。 |
| 更新憑證 | 多個 401 共用同一次 Refresh。一般適用請求最多重送一次；POST /orders/ 不得自動重送。結果不明用原 checkout_key 查詢，人工重送須保持原鍵與內容。 |
| 防快取 | 受保護敏感回應加 Cache-Control: no-store，登出／換身分清 Pinia 及敏感快取；Router Guard／Nginx 不能代替後端授權。 |

寫入請求的 Header 示意如下；不含實際憑證。multipart 的 boundary 由瀏覽器或客戶端產生，不手動覆寫。

```http
Accept: application/json
Content-Type: application/json
X-CSRF-Token: <GET /auth/csrf 回傳的值>
Cookie: <由瀏覽器依伺服器設定自動傳送>
```

### 2.2 Request／Response 格式

- JSON API 的 Content-Type 為 application/json；登入使用 application/x-www-form-urlencoded；圖片上傳使用 multipart/form-data。
- GET 與本文件標示「無 Request Body」的操作不送 JSON 物件，也不將 Cookie 或 CSRF 放進 Body。
- 新增／修改的寫入 Schema 使用 extra=forbid。未知欄位不得靜默影響身分、價格、歸屬或狀態；個別欄位拒絕碼依各操作。
- Path ID 為正整數；checkout_key 為 UUID。Boolean 使用 true／false，不用 0／1。
- 後端決定 user_id／buyer_username、owner_id／seller_id、單價、小計、總額及允許的狀態變更，除各操作明列可寫欄位外不接受前端指定。
- HTTP 204 沒有 Response Body，不回 null、空物件或 message。
- 成功 DTO 只列允許欄位，不直接序列化完整 ORM 關聯；欄位省略與 null 的差異依 2.5。
- 範例中的 message／detail 是安全文案示例，不新增錯誤分類；Error Code 才是 FRD 已定義的分類。範例日期、帳號與金額不是驗收結果。
- 單一 Seller 訂單總額只含商品金額，TWD，不含運費、稅額、折扣、付款或物流功能。

### 2.3 分頁、日期與金額

| 欄位／型別 | 規則 |
|---|---|
| page | Query 正整數，目標預設 1。 |
| limit | Query 1～100，目標預設 25；除清理操作另有上限。 |
| 分頁回應 | {items,total,page,limit}；total 為符合篩選條件的總筆數，items 是本頁資料，created_at DESC、主鍵 DESC 穩定排序。sort_by_sales 的優先順序未完全定義，見 13.3。 |
| 非分頁集合 | Seller 申請回 {items}；cart 與依訂單明細回 {items,total}；取消歷史與 Admin 既有全域明細回陣列。不能自行套用分頁包裝。 |
| 日期 | UTC ISO 8601，帶 Z，例如 2026-12-07T02:00:00Z；nullable 日期用 null。畫面可轉 Asia/Taipei。 |
| 金額 money | 兩位小數字串，例如 "250.00"；以 Decimal 計算，不能傳 JSON 浮點數當成交價依據。 |
| 整數數量 | quantity 為正整數；stock 為非負整數，既有範圍至 2147483647。 |
| 時間規則 | 取消／完成即遮罩 Seller 電話地址；實際終止起滿 90 天清理收件三欄。保全例外沿用既有核准。審計期限不取代訂單歷史保存。 |

### 2.4 共用錯誤格式與錯誤碼

一般錯誤格式為 {detail,code,request_id}。request_id 為安全追蹤碼，不包含 SQL、路徑、完整收件、原始 Cookie／JWT、密碼或任意 payload。此章提供完整錯誤樣本，個別 API 的錯誤表直接引用 E-錯誤碼，即表示使用該 JSON 格式；業務特例另在個別操作展示。

401／403／404 的回應不得洩漏無權查閱的資源是否存在。422 的 detail 可以是欄位錯誤陣列，不回傳原始 input。500／502 只回安全訊息，但 FRD 沒有定義所有操作的對應 code；不能自行取名。429 沿用既有限流，其統一 code、各新 Endpoint 的限流值仍未定義；不在此假造完整契約。維護期間業務寫入可回 503 MAINTENANCE_MODE，並保留必要安全紀錄。

| Error Code | HTTP | 使用情境與訊息示例 |
|---|---:|---|
| INVALID_INPUT | 422 | 輸入欄位格式或內容不符合要求 |
| ACCOUNT_CONFLICT | 409 | Email 或帳號名稱已被使用 |
| LOGIN_FAILED | 401 | 帳號或密碼錯誤，或帳號無法登入 |
| LOGIN_ENTRY_FORBIDDEN | 403 | 此角色不能使用這個登入入口 |
| AUTH_INVALID | 401 | 登入憑證無效、到期或已撤銷，請重新登入 |
| CSRF_REJECTED | 403 | CSRF 驗證失敗，請重新整理後再試 |
| ROLE_FORBIDDEN | 403 | 目前角色無權執行此操作 |
| RESOURCE_NOT_FOUND | 404 | 資料不存在或無法存取 |
| AUDIT_UNAVAILABLE | 503 | 無法可靠保存必要紀錄，請稍後再試 |
| SERVICE_UNAVAILABLE | 503 | 服務暫時無法使用，請稍後再試 |
| APPLICATION_PENDING | 409 | 已有待審申請，請勿重複送出 |
| APPLICATION_DECIDED | 409 | 此申請已處理，請重新查詢 |
| MEMBER_UPDATE_FORBIDDEN | 403 | 不能修改其他會員的個人資料 |
| FIELD_FORBIDDEN | 422 | 請求包含不允許修改的欄位 |
| PRODUCT_FIELD_FORBIDDEN | 403 | 目前身分不能修改這些商品欄位 |
| IMAGE_REFERENCE_INVALID | 409 | 圖片尚未就緒或無法關聯到此商品 |
| IMAGE_TOO_LARGE | 413 | 圖片超過允許的大小或尺寸 |
| IMAGE_FORMAT_INVALID | 415 | 圖片內容或格式不符合要求 |
| STORAGE_UNAVAILABLE | 503 | 圖片儲存暫時無法使用 |
| CLEANUP_NOT_ENABLED | 403 | 實際清理尚未啟用或未符合受控條件 |
| SELF_PURCHASE_FORBIDDEN | 403 | Seller 不得購買自己的商品 |
| INSUFFICIENT_STOCK | 409 | 商品庫存不足，本次操作未完成 |
| MIXED_SELLER_CHECKOUT | 409 | 每次只能結帳同一 Seller 的商品 |
| CART_CHANGED | 409 | 購物車內容已變更，請重新確認 |
| IDEMPOTENCY_CONFLICT | 409 | 此請求鍵已用於其他結帳內容，請查詢原訂單 |
| TRANSACTION_RETRY | 503 | 本次交易已 Rollback，請使用相同請求鍵及內容再次操作 |
| CHECKOUT_RESULT_NOT_FOUND | 404 | 目前沒有可確認的結帳結果 |
| CHECKOUT_RESULT_UNKNOWN | 503 | 目前無法確認結帳結果，請稍後查詢原請求鍵 |
| CANCELLATION_PENDING | 409 | 訂單已有待審取消申請 |
| LEGACY_ORDER_RESTRICTED | 409 | 此舊訂單不適用一般取消流程 |
| ORDER_STATE_CONFLICT | 409 | 目前訂單狀態不允許此操作 |
| SELF_REVIEW_FORBIDDEN | 403 | 申請人不能審核自己的取消申請 |
| REVIEW_CONFLICT | 409 | 取消申請已被處理，請重新查詢 |
| STOCK_EVIDENCE_REQUIRED | 409 | 無法確認安全退庫存所需的扣減證據 |
| CHECKOUT_FAILED | 500 | 模擬建單未完成，請保留請求鍵及追蹤碼 |
| HISTORY_IMMUTABLE | 409 | 歷史訂單與明細不允許直接修改或刪除 |
| MAINTENANCE_MODE | 503 | 系統維護中，暫時無法執行業務寫入 |

#### E-INVALID_INPUT

422：輸入欄位格式或內容不符合要求。

```json
{
  "detail": "輸入欄位格式或內容不符合要求",
  "code": "INVALID_INPUT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-ACCOUNT_CONFLICT

409：Email 或帳號名稱已被使用。

```json
{
  "detail": "Email 或帳號名稱已被使用",
  "code": "ACCOUNT_CONFLICT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-LOGIN_FAILED

401：帳號或密碼錯誤，或帳號無法登入。

```json
{
  "detail": "帳號或密碼錯誤，或帳號無法登入",
  "code": "LOGIN_FAILED",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-LOGIN_ENTRY_FORBIDDEN

403：此角色不能使用這個登入入口。

```json
{
  "detail": "此角色不能使用這個登入入口",
  "code": "LOGIN_ENTRY_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-AUTH_INVALID

401：登入憑證無效、到期或已撤銷，請重新登入。

```json
{
  "detail": "登入憑證無效、到期或已撤銷，請重新登入",
  "code": "AUTH_INVALID",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-CSRF_REJECTED

403：CSRF 驗證失敗，請重新整理後再試。

```json
{
  "detail": "CSRF 驗證失敗，請重新整理後再試",
  "code": "CSRF_REJECTED",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-ROLE_FORBIDDEN

403：目前角色無權執行此操作。

```json
{
  "detail": "目前角色無權執行此操作",
  "code": "ROLE_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-RESOURCE_NOT_FOUND

404：資料不存在或無法存取。

```json
{
  "detail": "資料不存在或無法存取",
  "code": "RESOURCE_NOT_FOUND",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-AUDIT_UNAVAILABLE

503：無法可靠保存必要紀錄，請稍後再試。

```json
{
  "detail": "無法可靠保存必要紀錄，請稍後再試",
  "code": "AUDIT_UNAVAILABLE",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-SERVICE_UNAVAILABLE

503：服務暫時無法使用，請稍後再試。

```json
{
  "detail": "服務暫時無法使用，請稍後再試",
  "code": "SERVICE_UNAVAILABLE",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-APPLICATION_PENDING

409：已有待審申請，請勿重複送出。

```json
{
  "detail": "已有待審申請，請勿重複送出",
  "code": "APPLICATION_PENDING",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-APPLICATION_DECIDED

409：此申請已處理，請重新查詢。

```json
{
  "detail": "此申請已處理，請重新查詢",
  "code": "APPLICATION_DECIDED",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-MEMBER_UPDATE_FORBIDDEN

403：不能修改其他會員的個人資料。

```json
{
  "detail": "不能修改其他會員的個人資料",
  "code": "MEMBER_UPDATE_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-FIELD_FORBIDDEN

422：請求包含不允許修改的欄位。

```json
{
  "detail": "請求包含不允許修改的欄位",
  "code": "FIELD_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-PRODUCT_FIELD_FORBIDDEN

403：目前身分不能修改這些商品欄位。

```json
{
  "detail": "目前身分不能修改這些商品欄位",
  "code": "PRODUCT_FIELD_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-IMAGE_REFERENCE_INVALID

409：圖片尚未就緒或無法關聯到此商品。

```json
{
  "detail": "圖片尚未就緒或無法關聯到此商品",
  "code": "IMAGE_REFERENCE_INVALID",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-IMAGE_TOO_LARGE

413：圖片超過允許的大小或尺寸。

```json
{
  "detail": "圖片超過允許的大小或尺寸",
  "code": "IMAGE_TOO_LARGE",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-IMAGE_FORMAT_INVALID

415：圖片內容或格式不符合要求。

```json
{
  "detail": "圖片內容或格式不符合要求",
  "code": "IMAGE_FORMAT_INVALID",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-STORAGE_UNAVAILABLE

503：圖片儲存暫時無法使用。

```json
{
  "detail": "圖片儲存暫時無法使用",
  "code": "STORAGE_UNAVAILABLE",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-CLEANUP_NOT_ENABLED

403：實際清理尚未啟用或未符合受控條件。

```json
{
  "detail": "實際清理尚未啟用或未符合受控條件",
  "code": "CLEANUP_NOT_ENABLED",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-SELF_PURCHASE_FORBIDDEN

403：Seller 不得購買自己的商品。

```json
{
  "detail": "Seller 不得購買自己的商品",
  "code": "SELF_PURCHASE_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-INSUFFICIENT_STOCK

409：商品庫存不足，本次操作未完成。

```json
{
  "detail": "商品庫存不足，本次操作未完成",
  "code": "INSUFFICIENT_STOCK",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-MIXED_SELLER_CHECKOUT

409：每次只能結帳同一 Seller 的商品。

```json
{
  "detail": "每次只能結帳同一 Seller 的商品",
  "code": "MIXED_SELLER_CHECKOUT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-CART_CHANGED

409：購物車內容已變更，請重新確認。

```json
{
  "detail": "購物車內容已變更，請重新確認",
  "code": "CART_CHANGED",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-IDEMPOTENCY_CONFLICT

409：此請求鍵已用於其他結帳內容，請查詢原訂單。

```json
{
  "detail": "此請求鍵已用於其他結帳內容，請查詢原訂單",
  "code": "IDEMPOTENCY_CONFLICT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-TRANSACTION_RETRY

503：本次交易已 Rollback，請使用相同請求鍵及內容再次操作。

```json
{
  "detail": "本次交易已 Rollback，請使用相同請求鍵及內容再次操作",
  "code": "TRANSACTION_RETRY",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-CHECKOUT_RESULT_NOT_FOUND

404：目前沒有可確認的結帳結果。

```json
{
  "detail": "目前沒有可確認的結帳結果",
  "code": "CHECKOUT_RESULT_NOT_FOUND",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-CHECKOUT_RESULT_UNKNOWN

503：目前無法確認結帳結果，請稍後查詢原請求鍵。

```json
{
  "detail": "目前無法確認結帳結果，請稍後查詢原請求鍵",
  "code": "CHECKOUT_RESULT_UNKNOWN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-CANCELLATION_PENDING

409：訂單已有待審取消申請。

```json
{
  "detail": "訂單已有待審取消申請",
  "code": "CANCELLATION_PENDING",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-LEGACY_ORDER_RESTRICTED

409：此舊訂單不適用一般取消流程。

```json
{
  "detail": "此舊訂單不適用一般取消流程",
  "code": "LEGACY_ORDER_RESTRICTED",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-ORDER_STATE_CONFLICT

409：目前訂單狀態不允許此操作。

```json
{
  "detail": "目前訂單狀態不允許此操作",
  "code": "ORDER_STATE_CONFLICT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-SELF_REVIEW_FORBIDDEN

403：申請人不能審核自己的取消申請。

```json
{
  "detail": "申請人不能審核自己的取消申請",
  "code": "SELF_REVIEW_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-REVIEW_CONFLICT

409：取消申請已被處理，請重新查詢。

```json
{
  "detail": "取消申請已被處理，請重新查詢",
  "code": "REVIEW_CONFLICT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-STOCK_EVIDENCE_REQUIRED

409：無法確認安全退庫存所需的扣減證據。

```json
{
  "detail": "無法確認安全退庫存所需的扣減證據",
  "code": "STOCK_EVIDENCE_REQUIRED",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-CHECKOUT_FAILED

500：模擬建單未完成，請保留請求鍵及追蹤碼。

```json
{
  "detail": "模擬建單未完成，請保留請求鍵及追蹤碼",
  "code": "CHECKOUT_FAILED",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-HISTORY_IMMUTABLE

409：歷史訂單與明細不允許直接修改或刪除。

```json
{
  "detail": "歷史訂單與明細不允許直接修改或刪除",
  "code": "HISTORY_IMMUTABLE",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-MAINTENANCE_MODE

503：系統維護中，暫時無法執行業務寫入。

```json
{
  "detail": "系統維護中，暫時無法執行業務寫入",
  "code": "MAINTENANCE_MODE",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### E-422：安全欄位驗證

以下以缺收件欄位為例。loc 只描述欄位位置，msg／type 使用安全驗證訊息，不附帶原始輸入或任意例外。UserUpdate 的禁止欄位可依 API-10 使用 FIELD_FORBIDDEN，其他一般欄位錯誤使用 INVALID_INPUT。

```json
{
  "detail": [
    {
      "loc": [
        "body",
        "recipient",
        "name"
      ],
      "msg": "此欄位為必填",
      "type": "missing"
    }
  ],
  "code": "INVALID_INPUT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

### 2.5 共用 DTO 與欄位驗證

下表沿用 FRD 8.1.1。int 為整數，string 為字串，datetime 為 UTC 字串，money 為兩位小數字串，[] 表示陣列，? 表示可 null／依契約選填。只有明列可省略的欄位才可省略。集合包裝的 total 是筆數，不是訂單金額。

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

#### 輸入 Schema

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

#### 補充 DTO：欄位、缺漏與來源

| 名稱 | 完整結構／語意 |
|---|---|
| SellerApplication | application_id:int、user_id:int、status:pending/approved/rejected、created_at:datetime、reviewed_by:int?、reviewed_at:datetime?；未審時後兩欄 null。 |
| MessageResponse | message:string；不包含完整憑證、會員關聯或除錯內容。 |
| UploadResponse | image_id:string（伺服器 UUID）、image_url:string、filename:string、message:string。只代表上傳 ready，商品關聯另以既有商品 PATCH。 |
| ImageCleanupResult | dry_run:bool、candidates:int、deleted:int、skipped:int、failed:int；現有 process_image_cleanup 為計數，沿用 FRD 命名，不自行改陣列。 |
| AuditCleanupResult | dry_run:bool、candidates:int、deleted:int；計數沿用現有 cleanup_audit，dry-run deleted=0。 |
| SpecialCancelResult | order:OrderSummary、cancellation:CancellationView或null；沒有原 pending 時可 null。 |
| Health／Ready | 成功 {status:"ok"}／{status:"ready"}；ready 失敗為 {status:"not_ready",request_id}，不是一般錯誤 envelope，見 API-30。 |
| Cart 的 product | 商品摘要至少含 owner_id、name、price、stock、is_active、允許圖片；例沿用既有摘要 product_id／main_image。FRD 未完整列出全部摘要欄位與 invalid 商品 null 規格，不以完整 PublicProduct 或 ORM 取代。 |
| AuditView before_data／after_data／reason | 白名單的受控資料；無前後值或不適用原因時，例使用 null。已核准特殊取消原因仍須可靠保存。完整 reason 型別與邊界由 FRD 8.2.4 參照，不將任意 payload 放入。 |
| allowed_actions | string[]，只反映已核准可操作能力，不授予新權限。FRD 範例有 request_cancellation；完整字串集合未定義，不在此新增 ship／complete 等代碼。 |

RecipientView 的 phone／address 在 Seller 查取消／完成單且未到期時為 "***"，姓名保留。資料到期尚未清理時為 expired，不回三欄原值；已清理為 cleared，例 recipient=null；舊單原本未提供為 missing，例 recipient=null。三者不是同一狀態，也不能從 Users 回填。舊 buyer_username 缺漏用 null，畫面顯示「未提供」，清理不刪買家帳號或成交歷史。非收件列表一律省略 recipient，不用 recipient=null 假裝有詳細資料。

#### 商品既有咖啡欄位

FRD 的 PublicProduct／ProductCreate 指向「既有咖啡規格」。下表依 schemas/products.py 與 models/products.py 展開現有欄位，不能藉此把現有 owner_email、前端 owner_id 指派或缺少的 extra=forbid 帶進目標契約。資料庫長度是既有儲存限制；未在 FRD 指定的語意驗證、可選欄位序列化細節標示於 13.3。

| 欄位 | 型別／建立時必填與既有預設 | 範圍／說明 |
|---|---|---|
| name | string，必填 | 1～100 字；Seller 基本欄位。 |
| price | money，必填 | 正數、最多兩位小數，Decimal(10,2)；不能由一般買家寫入。 |
| stock | int，選填，既有預設 0 | 0～2147483647；正常結帳／取消由 Service 扣退。 |
| product_category | string，選填，既有預設 roasted_bean | green_bean／roasted_bean。Query 名稱是 category，不與 Body 欄位混用。 |
| main_image | string或null，選填 | 既有 String(512)；只能關聯本商品 ready 資產的受控 URL。不是任意外部 URL。 |
| sub_images | string[]，選填，預設 [] | 至多 3 張，null 輸入沿用細節未完全確定；範例採陣列。 |
| is_active | bool，選填，既有預設 true | 上下架，不能繞過停用 Seller 的禁上架限制。 |
| continent | string或null，選填 | 現有儲存長度 20。 |
| country／region／variety | string或null，選填 | 各現有長度 100。 |
| process_method／roast_level／grade_size／altitude | string或null，選填 | 各現有長度 50。 |
| harvest_year | string或null，選填 | 現有長度 20，不新增年份驗證。 |
| moisture_content | Decimal或null，選填 | 現有 DECIMAL(4,2)；JSON 非 null 的呈現未明定，範例 null 不代決定。 |
| density | int或null，選填 | 既有整數，未另核准正負範圍。 |
| flavor_tags | string或null，選填 | 現有長度 255。 |
| description | string或null，選填 | 現有 Text。 |
| product_id／owner_id | 回應 int，由後端決定 | 不接受建立或更新 owner_id；商品讀取不含 owner_email 或完整 Users。 |

#### 本次查核來源與實作差異

已靜態查閱 auth／users／products／upload／cart／orders／order_items／audit_logs Router，users／products／orders／cart／upload／order_items Schema，auth／account／user／order／image／audit Service，以及 Users、Orders、Products、OrderCancellation 等 Model。現有測試包含 test_account_permissions、test_audit_security、test_image_security，及 MySQL 的 account_lifecycle、checkout、order_lifecycle、images、audit_security 案例。

本次沒有啟動 FastAPI、連線 MySQL／GCS、執行測試或 Migration。程式仍有共用登入及 Token JSON 回應、會員列表舊格式、缺收件的建單、舊版 Admin 一般取消審核、敏感查閱三年分類等差異；舊測試也有跨 Seller 共單及 Admin 一般審核預期。因此以下一律是目標設計，不能直接將既有測試 PASS 當作符合本規格。

## 3. Authentication API

### 3.1 API-01｜POST /auth/register — 註冊 Customer

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-01 |
| HTTP Method／Endpoint | POST /auth/register |
| 用途 | 註冊 Customer。 |
| 角色／歸屬 | 訪客 |
| 登入 | 不要求既有 Access Session；登入操作另驗證表單帳密。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-01；SYS-FR-001。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** Register。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| username | string | 是 | 1～50 字；不可自行寫入權限。 |
| email | string | 是 | EmailStr，最多 100；與 username 不得重複既有帳號。 |
| password | string | 是 | 沿用既有密碼雜湊與驗證，不新增長度政策。 |
| phone | string | 是 | 最多 20。 |
| address | string | 是 | 最多 255。 |
| role_id | int | 否，預設 3 | 只允許 3，其他角色拒絕。 |


```json
{
  "username": "demo_buyer",
  "email": "buyer@example.com",
  "password": "demo-only-password",
  "phone": "0900000000",
  "address": "虛構會員地址"
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；MessageResponse。**


```json
{
  "message": "註冊成功"
}
```

**欄位意義與缺漏：** MessageResponse 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |
| 409 | [E-ACCOUNT_CONFLICT](#e-account_conflict) | Email 或帳號名稱已被使用。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |

**注意事項／一致性：** 只能建立 Customer；role_id 可省略或為 3，不得註冊 Admin／Seller。

### 3.2 API-02｜POST /auth/login — Customer／Seller 登入

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-02 |
| HTTP Method／Endpoint | POST /auth/login |
| 用途 | Customer／Seller 登入。 |
| 角色／歸屬 | 啟用的 Customer／Seller；入口允許未登入者送出表單 |
| 登入 | 不要求既有 Access Session；登入操作另驗證表單帳密。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/x-www-form-urlencoded |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-02；SYS-FR-002。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/x-www-form-urlencoded。

**Request Body：** LoginForm。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| username | string | 是 | 登入 Email，與歷史 buyer_username 不同。 |
| password | string | 是 | 密碼；不得寫入日誌。 |

```http
username=buyer%40example.com&password=demo-only-password
```

Admin 入口使用相同欄位，username 範例可改為 admin%40example.com。不是 JSON，也不將 username 當作訂單保存的 buyer_username。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；LoginResult。**


```json
{
  "user_id": 10,
  "role_id": 3,
  "role": "Customer",
  "redirect_to": "/home"
}
```

**200 — Seller 登入；LoginResult。**


```json
{
  "user_id": 20,
  "role_id": 2,
  "role": "Seller",
  "redirect_to": "/home"
}
```

**欄位意義與缺漏：** LoginResult 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 401 | [E-LOGIN_FAILED](#e-login_failed) | 帳號或密碼錯誤，或帳號無法登入。 |
| 403 | [E-LOGIN_ENTRY_FORBIDDEN](#e-login_entry_forbidden) | 此角色不能使用這個登入入口。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 以 Email 驗證；入口與目前角色檢查完成後，才建立 Session 並設定 access_token／refresh_token Cookie。錯入口不簽發新憑證。

### 3.3 API-03｜POST /auth/admin/login — Admin 登入

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-03 |
| HTTP Method／Endpoint | POST /auth/admin/login |
| 用途 | Admin 登入。 |
| 角色／歸屬 | 啟用且授權的 Admin；入口允許未登入者送出表單 |
| 登入 | 不要求既有 Access Session；登入操作另驗證表單帳密。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/x-www-form-urlencoded |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-03；SYS-FR-002／013～014。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/x-www-form-urlencoded。

**Request Body：** LoginForm。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| username | string | 是 | 登入 Email，與歷史 buyer_username 不同。 |
| password | string | 是 | 密碼；不得寫入日誌。 |

```http
username=admin%40example.com&password=demo-only-password
```

Admin 入口使用相同欄位，username 範例可改為 admin%40example.com。不是 JSON，也不將 username 當作訂單保存的 buyer_username。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；LoginResult。**


```json
{
  "user_id": 1,
  "role_id": 1,
  "role": "Admin",
  "redirect_to": "/admin"
}
```

**欄位意義與缺漏：** LoginResult 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 401 | [E-LOGIN_FAILED](#e-login_failed) | 帳號或密碼錯誤，或帳號無法登入。 |
| 403 | [E-LOGIN_ENTRY_FORBIDDEN](#e-login_entry_forbidden) | 此角色不能使用這個登入入口。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** Customer／Seller 使用此入口一律拒絕；Admin 一般入口不能取得買家權限。登入成功後進管理首頁。

### 3.4 API-04｜GET /auth/me — 取得本人資料

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-04 |
| HTTP Method／Endpoint | GET /auth/me |
| 用途 | 取得本人資料。 |
| 角色／歸屬 | 有效登入的 Customer／Seller／Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-04；SYS-FR-002。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；SelfUser。**


```json
{
  "user_id": 10,
  "username": "demo_buyer",
  "email": "buyer@example.com",
  "phone": "0900000000",
  "address": "虛構會員地址",
  "role_id": 3,
  "is_active": true,
  "created_at": "2026-12-07T02:00:00Z"
}
```

**欄位意義與缺漏：** SelfUser 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |

**注意事項／一致性：** 只回本人資料；不能以 Query 指定他人。

### 3.5 API-05｜GET /auth/csrf — 取得 CSRF 值

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-05 |
| HTTP Method／Endpoint | GET /auth/csrf |
| 用途 | 取得 CSRF 值。 |
| 角色／歸屬 | 訪客或已登入者 |
| 登入 | 不要求既有 Access Session；登入操作另驗證表單帳密。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-05；SYS-FR-002／013。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；CSRF Response。**


```json
{
  "csrf_token": "示意值：請實際使用伺服器回傳的簽章CSRF值"
}
```

**欄位意義與缺漏：** CSRF Response 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 503 | [E-SERVICE_UNAVAILABLE](#e-service_unavailable) | 服務暫時無法使用，請稍後再試。 |

**注意事項／一致性：** 設定 csrf_token Cookie，回應加 Cache-Control: no-store。範例值只示意型別，不能用來通過驗證。

### 3.6 API-06｜POST /auth/refresh-token — 更新登入憑證

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-06 |
| HTTP Method／Endpoint | POST /auth/refresh-token |
| 用途 | 更新登入憑證。 |
| 角色／歸屬 | 具有有效 Refresh Session 的本人 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-06；SYS-FR-003。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；LoginResult。**


```json
{
  "user_id": 10,
  "role_id": 3,
  "role": "Customer",
  "redirect_to": "/home"
}
```

**200 — Admin Refresh；LoginResult。**


```json
{
  "user_id": 1,
  "role_id": 1,
  "role": "Admin",
  "redirect_to": "/admin"
}
```

**欄位意義與缺漏：** LoginResult 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |

**注意事項／一致性：** 從 refresh_token Cookie 取得憑證；檢查 Session、版本、啟用與目前角色，更新 Access Cookie。其他角色依 LoginResult 映射。Axios 共用同次更新程序，一般請求最多重送一次；不得自動重送結帳。

### 3.7 API-07｜POST /auth/logout — 登出目前 Session

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-07 |
| HTTP Method／Endpoint | POST /auth/logout |
| 用途 | 登出目前 Session。 |
| 角色／歸屬 | 有效登入本人 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-07；SYS-FR-003。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；MessageResponse。**


```json
{
  "message": "登出成功"
}
```

**欄位意義與缺漏：** MessageResponse 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 503 | [E-AUDIT_UNAVAILABLE](#e-audit_unavailable) | 無法可靠保存必要紀錄，請稍後再試。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |

**注意事項／一致性：** 只撤銷目前 sid 及配對 Refresh，該 Session 更新前後的 Access 都失效，其他裝置仍可用；清除 access_token、refresh_token、csrf_token Cookie。必要 Audit 失敗不得宣告成功。

## 4. Users API

### 4.1 API-08｜POST /users/seller-applications — 提出 Seller 申請

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-08 |
| HTTP Method／Endpoint | POST /users/seller-applications |
| 用途 | 提出 Seller 申請。 |
| 角色／歸屬 | 啟用的 Customer，且沒有待審申請 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-08；SYS-FR-001／017。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**201 — 成功；SellerApplication。**


```json
{
  "application_id": 5,
  "user_id": 10,
  "status": "pending",
  "created_at": "2026-12-07T02:00:00Z",
  "reviewed_by": null,
  "reviewed_at": null
}
```

**欄位意義與缺漏：** SellerApplication 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 409 | [E-APPLICATION_PENDING](#e-application_pending) | 已有待審申請，請勿重複送出。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |

**注意事項／一致性：** 申請期間仍是 Customer，可購物；角色與帳號保持不變。

### 4.2 API-08｜GET /users/seller-applications — 查詢 Seller 申請

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-08 |
| HTTP Method／Endpoint | GET /users/seller-applications |
| 用途 | 查詢 Seller 申請。 |
| 角色／歸屬 | 登入者查本人；Admin 查授權範圍 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-08；SYS-FR-001／017。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；SellerApplication 集合。**


```json
{
  "items": [
    {
      "application_id": 5,
      "user_id": 10,
      "status": "pending",
      "created_at": "2026-12-07T02:00:00Z",
      "reviewed_by": null,
      "reviewed_at": null
    }
  ]
}
```

**欄位意義與缺漏：** SellerApplication 集合 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |

**注意事項／一致性：** 回應依 FRD 為 items 包裝，不是現有程式的裸陣列；未定義 page／limit，不自行新增。其他會員申請不得透過 ID 或參數取得。

### 4.3 API-09｜PATCH /users/seller-applications/{application_id} — 審核 Seller 申請

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-09 |
| HTTP Method／Endpoint | PATCH /users/seller-applications/{application_id} |
| 用途 | 審核 Seller 申請。 |
| 角色／歸屬 | 授權且啟用 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-09；SYS-FR-001／017。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| application_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** SellerApplicationReview。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| decision | string | 是 | approved／rejected；不接受 reviewed_by 或任意 role_id。 |


```json
{
  "decision": "approved"
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；SellerApplication。**


```json
{
  "application_id": 5,
  "user_id": 10,
  "status": "approved",
  "created_at": "2026-12-07T02:00:00Z",
  "reviewed_by": 1,
  "reviewed_at": "2026-12-07T02:00:00Z"
}
```

**200 — 拒絕申請；Request decision=rejected；SellerApplication。**


```json
{
  "application_id": 5,
  "user_id": 10,
  "status": "rejected",
  "created_at": "2026-12-07T02:00:00Z",
  "reviewed_by": 1,
  "reviewed_at": "2026-12-07T02:00:00Z"
}
```

**欄位意義與缺漏：** SellerApplication 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 409 | [E-APPLICATION_DECIDED](#e-application_decided) | 此申請已處理，請重新查詢。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** decision 必填，只允許 approved／rejected。核准只處理啟用 Customer，同帳號升 Seller；角色、全裝置撤銷及必要 Audit 同 Transaction。拒絕維持 Customer。

### 4.4 API-10｜GET /users/{user_id} — 取得會員詳細

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-10 |
| HTTP Method／Endpoint | GET /users/{user_id} |
| 用途 | 取得會員詳細。 |
| 角色／歸屬 | 本人或授權 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-10；SYS-FR-004／013。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| user_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；SelfUser。**


```json
{
  "user_id": 10,
  "username": "demo_buyer",
  "email": "buyer@example.com",
  "phone": "0900000000",
  "address": "虛構會員地址",
  "role_id": 3,
  "is_active": true,
  "created_at": "2026-12-07T02:00:00Z"
}
```

**200 — Admin 查他人；AdminMemberDetail。**


```json
{
  "user_id": 10,
  "username": "demo_buyer",
  "email": "buyer@example.com",
  "phone": "0900000000",
  "address": "虛構會員地址",
  "role_id": 3,
  "is_active": true,
  "created_at": "2026-12-07T02:00:00Z"
}
```

**欄位意義與缺漏：** SelfUser／AdminMemberDetail 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 503 | [E-AUDIT_UNAVAILABLE](#e-audit_unavailable) | 無法可靠保存必要紀錄，請稍後再試。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** Admin 查他人完整敏感資料不需另填理由，可靠保存查閱 Audit 後才可回傳；紀錄不複製完整個資。Seller 知道買家 username 不代表能查此 API。

### 4.5 API-10｜PUT /users/{user_id} — 更新本人個資

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-10 |
| HTTP Method／Endpoint | PUT /users/{user_id} |
| 用途 | 更新本人個資。 |
| 角色／歸屬 | 僅本人；Admin 不得代改他人（FRD 1.3 待澄清） |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-10；SYS-FR-004／013。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| user_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** UserUpdate。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| username | string | 否 | 1～50，提供時不可 null／空白；不得與其他帳號衝突。 |
| email | string | 否 | EmailStr，受 String(100) 限制，不能 null。 |
| phone | string | 否 | 受 String(20) 限制，不能 null。 |
| address | string | 否 | 受 String(255) 限制，不能 null。 |


```json
{
  "username": "demo_buyer_updated",
  "email": "buyer-updated@example.com",
  "phone": "0900000001",
  "address": "虛構新會員地址"
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；SelfUser。**


```json
{
  "user_id": 10,
  "username": "demo_buyer_updated",
  "email": "buyer-updated@example.com",
  "phone": "0900000001",
  "address": "虛構新會員地址",
  "role_id": 3,
  "is_active": true,
  "created_at": "2026-12-07T02:00:00Z"
}
```

**欄位意義與缺漏：** SelfUser 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-MEMBER_UPDATE_FORBIDDEN](#e-member_update_forbidden) | 不能修改其他會員的個人資料。 |
| 422 | [E-FIELD_FORBIDDEN](#e-field_forbidden) | 請求包含不允許修改的欄位。 |
| 409 | [E-ACCOUNT_CONFLICT](#e-account_conflict) | Email 或帳號名稱已被使用。 |
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 省略欄位不修改；提供時不得 null。不接受 role_id、is_active、token_version、password_hash。會員資料更新不回填或改寫歷史訂單。

### 4.6 API-11｜PATCH /users/{user_id}/activation — 停用／重新啟用會員

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-11 |
| HTTP Method／Endpoint | PATCH /users/{user_id}/activation |
| 用途 | 停用／重新啟用會員。 |
| 角色／歸屬 | 授權啟用 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-11；SYS-FR-004／017。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| user_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** UserActivationUpdate。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| is_active | bool | 是 | true／false，不用整數；不可夾帶 role_id。 |


```json
{
  "is_active": false
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；MessageResponse。**


```json
{
  "message": "會員已停用，所有 Session 已撤銷"
}
```

**200 — 重新啟用；Request is_active=true；MessageResponse。**


```json
{
  "message": "會員已重新啟用，請重新登入"
}
```

**欄位意義與缺漏：** MessageResponse 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** is_active 是 Boolean。停用與全裝置撤銷、所屬商品下架及必要 Audit 同 Transaction；重新啟用不恢復舊憑證或自動上架。已是相同狀態可回 message 表示未變更。

### 4.7 API-12｜GET /users/ — 取得會員摘要列表

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-12 |
| HTTP Method／Endpoint | GET /users/ |
| 用途 | 取得會員摘要列表。 |
| 角色／歸屬 | Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-12；SYS-FR-004／013。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

| 欄位 | 型別 | 必填／預設 | 驗證與用途 |
|---|---|---|---|
| page | int | 否，預設 1 | 正整數 |
| limit | int | 否，預設 25 | 1～100 |

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；AdminUserSummary 分頁。**


```json
{
  "items": [
    {
      "user_id": 10,
      "username": "demo_buyer",
      "role_id": 3,
      "is_active": true,
      "created_at": "2026-12-07T02:00:00Z"
    }
  ],
  "total": 1,
  "page": 1,
  "limit": 25
}
```

**欄位意義與缺漏：** AdminUserSummary 分頁 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 不得回 Email、電話、地址，也不得預載隱藏在前端。此摘要不自動當成完整敏感查閱；若另屬既有必要事件仍依 Audit 政策。

## 5. Products API

### 5.1 API-13｜GET /products — 公開商品列表

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-13 |
| HTTP Method／Endpoint | GET /products |
| 用途 | 公開商品列表。 |
| 角色／歸屬 | 訪客或任何角色 |
| 登入 | 不要求既有 Access Session；登入操作另驗證表單帳密。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-13；SYS-FR-005。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

| 欄位 | 型別 | 必填／預設 | 驗證與用途 |
|---|---|---|---|
| page | int | 否，預設 1 | 正整數 |
| limit | int | 否，預設 25 | 1～100 |
| category | string | 否 | 既有 green_bean／roasted_bean 篩選；空白字串依既有流程視為未指定。 |
| country | string | 否 | 產地篩選，使用參數化查詢。 |
| roast_level | string | 否 | 烘焙度篩選，使用參數化查詢。 |
| sort_by_sales | bool | 否，既有預設 false | 是否依銷量排序；與穩定排序的優先次序仍待 FRD 釐清。 |

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；PublicProduct 分頁。**


```json
{
  "items": [
    {
      "product_id": 40,
      "owner_id": 20,
      "name": "測試咖啡",
      "price": "250.00",
      "stock": 8,
      "is_active": true,
      "main_image": "/media/test/bean.webp",
      "sub_images": [],
      "product_category": "roasted_bean",
      "continent": null,
      "country": "測試產地",
      "region": null,
      "process_method": null,
      "roast_level": "測試烘焙度",
      "variety": null,
      "grade_size": null,
      "harvest_year": null,
      "altitude": null,
      "moisture_content": null,
      "density": null,
      "flavor_tags": null,
      "description": "虛構展示商品"
    }
  ],
  "total": 1,
  "page": 1,
  "limit": 25
}
```

**欄位意義與缺漏：** PublicProduct 分頁 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 只提供上架且可公開展示商品及圖片；下架後不提供商品與圖片 URL，既有圖片直連不保證立即失效。

### 5.2 API-13｜GET /products/{product_id} — 公開商品詳情

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-13 |
| HTTP Method／Endpoint | GET /products/{product_id} |
| 用途 | 公開商品詳情。 |
| 角色／歸屬 | 訪客或任何角色 |
| 登入 | 不要求既有 Access Session；登入操作另驗證表單帳密。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-13；SYS-FR-005。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| product_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；PublicProduct。**


```json
{
  "product_id": 40,
  "owner_id": 20,
  "name": "測試咖啡",
  "price": "250.00",
  "stock": 8,
  "is_active": true,
  "main_image": "/media/test/bean.webp",
  "sub_images": [],
  "product_category": "roasted_bean",
  "continent": null,
  "country": "測試產地",
  "region": null,
  "process_method": null,
  "roast_level": "測試烘焙度",
  "variety": null,
  "grade_size": null,
  "harvest_year": null,
  "altitude": null,
  "moisture_content": null,
  "density": null,
  "flavor_tags": null,
  "description": "虛構展示商品"
}
```

**欄位意義與缺漏：** PublicProduct 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 此目標契約限公開上架商品；下架管理資料由管理查詢取得，不因現有程式允許本人／Admin 讀下架詳情就放寬公開契約。

### 5.3 API-14｜GET /products/dashboard — 商品管理列表

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-14 |
| HTTP Method／Endpoint | GET /products/dashboard |
| 用途 | 商品管理列表。 |
| 角色／歸屬 | Seller 只自有；Admin 授權全域 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-14；SYS-FR-006。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

| 欄位 | 型別 | 必填／預設 | 驗證與用途 |
|---|---|---|---|
| page | int | 否，預設 1 | 正整數 |
| limit | int | 否，預設 25 | 1～100 |

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；PublicProduct 分頁。**


```json
{
  "items": [
    {
      "product_id": 40,
      "owner_id": 20,
      "name": "測試咖啡",
      "price": "250.00",
      "stock": 8,
      "is_active": false,
      "main_image": "/media/test/bean.webp",
      "sub_images": [],
      "product_category": "roasted_bean",
      "continent": null,
      "country": "測試產地",
      "region": null,
      "process_method": null,
      "roast_level": "測試烘焙度",
      "variety": null,
      "grade_size": null,
      "harvest_year": null,
      "altitude": null,
      "moisture_content": null,
      "density": null,
      "flavor_tags": null,
      "description": "虛構展示商品"
    }
  ],
  "total": 1,
  "page": 1,
  "limit": 25
}
```

**欄位意義與缺漏：** PublicProduct 分頁 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 管理可含下架商品；以明列欄位的商品 DTO 回應，不輸出 owner_email 或完整 Users 關聯。FRD 未明定管理圖片欄位與公開圖片抑制間的細節，見 13.3。

### 5.4 API-15｜POST /products/ — 建立商品

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-15 |
| HTTP Method／Endpoint | POST /products/ |
| 用途 | 建立商品。 |
| 角色／歸屬 | 僅啟用 Seller；FRD 1.3 商品權限待澄清 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-15；SYS-FR-006～007。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** ProductCreate。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| name | string | 是 | 1～100 字。 |
| price | money | 是 | 正數、最多兩位小數，DECIMAL(10,2)。 |
| stock | int | 否，既有預設 0 | 0～2147483647。 |
| product_category | string | 否，既有預設 roasted_bean | green_bean／roasted_bean。 |
| 其他咖啡／圖片欄位 | 見 2.5 | 依欄位 | 沿用 2.5 商品欄位表；owner_id 由後端取得，禁止指定。 |


```json
{
  "name": "測試咖啡",
  "price": "250.00",
  "stock": 8,
  "product_category": "roasted_bean",
  "country": "測試產地",
  "roast_level": "測試烘焙度",
  "description": "虛構展示商品",
  "is_active": true
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**201 — 成功；PublicProduct。**


```json
{
  "product_id": 40,
  "owner_id": 20,
  "name": "測試咖啡",
  "price": "250.00",
  "stock": 8,
  "is_active": true,
  "main_image": null,
  "sub_images": [],
  "product_category": "roasted_bean",
  "continent": null,
  "country": "測試產地",
  "region": null,
  "process_method": null,
  "roast_level": "測試烘焙度",
  "variety": null,
  "grade_size": null,
  "harvest_year": null,
  "altitude": null,
  "moisture_content": null,
  "density": null,
  "flavor_tags": null,
  "description": "虛構展示商品"
}
```

**欄位意義與缺漏：** PublicProduct 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-PRODUCT_FIELD_FORBIDDEN](#e-product_field_forbidden) | 目前身分不能修改這些商品欄位。 |
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |
| 409 | [E-IMAGE_REFERENCE_INVALID](#e-image_reference_invalid) | 圖片尚未就緒或無法關聯到此商品。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |

**注意事項／一致性：** owner_id 由後端取登入 Seller；禁止前端指定。先建立商品再上傳並關聯圖片，不以任意外部 URL 綁圖。

### 5.5 API-15｜PATCH /products/{product_id} — 更新商品／管理上下架與圖片

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-15 |
| HTTP Method／Endpoint | PATCH /products/{product_id} |
| 用途 | 更新商品／管理上下架與圖片。 |
| 角色／歸屬 | 所屬 Seller；Admin 僅核准管理欄位，差異依 FRD 1.3 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-15；SYS-FR-006～007。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| product_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** SellerProductUpdate／AdminProductModeration。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| name／price／stock／product_category／is_active | 同建立欄位 | 否 | Seller 自有可寫；提供的核心欄不可 null。Admin 只可寫 is_active。 |
| 咖啡基本欄位 | 見 2.5 | 否 | 僅所屬 Seller；Admin 禁止。 |
| main_image／sub_images | string或null／string[] | 否 | 既有必要圖片管理權，須受控資產驗證；不允許 owner_id 變更。 |


```json
{
  "name": "測試咖啡新版",
  "price": "260.00",
  "stock": 9
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；PublicProduct。**


```json
{
  "product_id": 40,
  "owner_id": 20,
  "name": "測試咖啡新版",
  "price": "260.00",
  "stock": 9,
  "is_active": true,
  "main_image": "/media/test/bean.webp",
  "sub_images": [],
  "product_category": "roasted_bean",
  "continent": null,
  "country": "測試產地",
  "region": null,
  "process_method": null,
  "roast_level": "測試烘焙度",
  "variety": null,
  "grade_size": null,
  "harvest_year": null,
  "altitude": null,
  "moisture_content": null,
  "density": null,
  "flavor_tags": null,
  "description": "虛構展示商品"
}
```

**200 — Admin 下架；Request is_active=false；PublicProduct。**


```json
{
  "product_id": 40,
  "owner_id": 20,
  "name": "測試咖啡",
  "price": "250.00",
  "stock": 8,
  "is_active": false,
  "main_image": "/media/test/bean.webp",
  "sub_images": [],
  "product_category": "roasted_bean",
  "continent": null,
  "country": "測試產地",
  "region": null,
  "process_method": null,
  "roast_level": "測試烘焙度",
  "variety": null,
  "grade_size": null,
  "harvest_year": null,
  "altitude": null,
  "moisture_content": null,
  "density": null,
  "flavor_tags": null,
  "description": "虛構展示商品"
}
```

**欄位意義與缺漏：** PublicProduct 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-PRODUCT_FIELD_FORBIDDEN](#e-product_field_forbidden) | 目前身分不能修改這些商品欄位。 |
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |
| 409 | [E-IMAGE_REFERENCE_INVALID](#e-image_reference_invalid) | 圖片尚未就緒或無法關聯到此商品。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |

**注意事項／一致性：** Seller 可改基本欄位、價格、庫存及本人管理欄位；Admin 僅 is_active、main_image／sub_images 必要圖片白名單，不得改基本欄位、price／stock。省略不改，核心欄不得 null；禁止 owner_id 轉移。圖片須已 ready 且屬本商品，新關聯成功才開始舊圖等待。

### 5.6 API-15｜DELETE /products/{product_id} — 下架商品

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-15 |
| HTTP Method／Endpoint | DELETE /products/{product_id} |
| 用途 | 下架商品。 |
| 角色／歸屬 | Seller 自有或授權 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | 無 Body |
| 需求追蹤 | FRD 8.1.2 API-15；SYS-FR-006～007。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| product_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**204 — 成功；無 Response Body。**

無 Response Body。前端不能嘗試解析 JSON。

**欄位意義與缺漏：** 無 Response Body 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。204 不套用 DTO。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 只改 is_active=false，保留商品、圖片及歷史，不是硬刪。


#### 商品與圖片的角色差異範例

**所屬 Seller 修改基本資料與售價：** PATCH /products/40，需登入及 CSRF，成功 DTO 見該操作。

```json
{
  "name": "測試咖啡新版",
  "description": "虛構新版說明",
  "price": "260.00",
  "stock": 9
}
```

**Admin 上下架／必要圖片關聯：** PATCH /products/40，只使用已核准管理白名單；圖片 URL 必須是本商品 ready 資產，不能自行填入外部網址。

```json
{
  "is_active": false,
  "main_image": "/media/test/bean.webp",
  "sub_images": []
}
```

**Admin 直接修改 price／stock／基本欄位，或禁止欄位：** 依 REV 目標拒絕，FRD 1.3 的 SRS 差異仍未消除。

```json
{
  "detail": "目前身分不能修改這些商品欄位",
  "code": "PRODUCT_FIELD_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**Seller 上傳或關聯他人商品：**

```json
{
  "detail": "目前角色無權執行此操作",
  "code": "ROLE_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**圖片尚未 ready 或不屬本商品：**

```json
{
  "detail": "圖片尚未就緒或無法關聯到此商品",
  "code": "IMAGE_REFERENCE_INVALID",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

## 6. Upload API

### 6.1 API-16｜POST /upload/ — 上傳商品圖片

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-16 |
| HTTP Method／Endpoint | POST /upload/ |
| 用途 | 上傳商品圖片。 |
| 角色／歸屬 | 啟用 Seller 只自有；Admin 授權管理範圍 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | multipart/form-data |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-16；SYS-FR-007。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 使用 multipart/form-data 及客戶端產生的 boundary。

**Request Body：** multipart/form-data，不是 JSON。

| 欄位 | 型別 | 必填 | 規則 |
|---|---|---|---|
| product_id | 文字表單欄位，解析為 int | 是 | 正整數，授權自有商品／Admin 管理範圍。 |
| file | binary 圖片檔 | 是 | JPEG／PNG／WebP，最多 5 MiB，驗實際內容；原檔名不能決定儲存路徑。 |

```http
POST /upload/
Content-Type: multipart/form-data; boundary=CoffeeHubExampleBoundary
X-CSRF-Token: <實際取得的CSRF值>

--CoffeeHubExampleBoundary
Content-Disposition: form-data; name="product_id"

40
--CoffeeHubExampleBoundary
Content-Disposition: form-data; name="file"; filename="bean.webp"
Content-Type: image/webp

<此處是實際WebP二進位內容，並非文字>
--CoffeeHubExampleBoundary--
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；UploadResponse。**


```json
{
  "image_id": "00000000-0000-4000-8000-000000000040",
  "image_url": "/media/test/bean.webp",
  "filename": "bean.webp",
  "message": "圖片上傳成功"
}
```

**欄位意義與缺漏：** UploadResponse 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 413 | [E-IMAGE_TOO_LARGE](#e-image_too_large) | 圖片超過允許的大小或尺寸。 |
| 415 | [E-IMAGE_FORMAT_INVALID](#e-image_format_invalid) | 圖片內容或格式不符合要求。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 503 | [E-STORAGE_UNAVAILABLE](#e-storage_unavailable) | 圖片儲存暫時無法使用。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 上傳與關聯都重驗身分及商品歸屬。JPEG／PNG／WebP，每張最多 5 MiB，檢查實際內容、宣告格式與 EXIF；最多 1 主圖＋3 副圖。上傳成功不代表已關聯商品。路徑、名稱與儲存範圍由伺服器控制；本機 local 不依賴 GCS。

### 6.2 API-17｜POST /upload/cleanup — 受控圖片清理

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-17 |
| HTTP Method／Endpoint | POST /upload/cleanup |
| 用途 | 受控圖片清理。 |
| 角色／歸屬 | 僅啟用且授權 Admin；Seller／Customer 含 dry-run 均禁止 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-17；SYS-FR-019。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** ImageCleanup。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| dry_run | bool | 否，預設 true | true 只預覽；false 須伺服器刪除開關與受控授權。 |
| limit | int | 否，預設 10 | 1～20，每批上限。 |


```json
{
  "dry_run": true,
  "limit": 10
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；ImageCleanupResult。**


```json
{
  "dry_run": true,
  "candidates": 2,
  "deleted": 0,
  "skipped": 0,
  "failed": 0
}
```

**200 — 實際清理；Request dry_run=false, limit=10；ImageCleanupResult。**


```json
{
  "dry_run": false,
  "candidates": 2,
  "deleted": 1,
  "skipped": 1,
  "failed": 0
}
```

**欄位意義與缺漏：** ImageCleanupResult 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-CLEANUP_NOT_ENABLED](#e-cleanup_not_enabled) | 實際清理尚未啟用或未符合受控條件。 |
| 503 | [E-STORAGE_UNAVAILABLE](#e-storage_unavailable) | 圖片儲存暫時無法使用。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 實刪須明確啟用 IMAGE_DELETE_ENABLED 且符合受控範圍。解除引用／替換至少 30 天才可成候選，重新引用取消資格；逐筆檢查環境、物件、引用（含下架）、權限、保全。failed／skipped 不是全部刪除成功；失敗重試不得誤刪引用。未曾引用／上傳失敗資產的條件不得自行套用。

## 7. Cart API

### 7.1 API-18｜GET /cart — 取得本人購物車

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-18 |
| HTTP Method／Endpoint | GET /cart |
| 用途 | 取得本人購物車。 |
| 角色／歸屬 | 啟用 Customer／Seller；Admin 禁止 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-18；SYS-FR-008。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；CartResponse。**


```json
{
  "items": [
    {
      "cart_item_id": 12,
      "product_id": 40,
      "quantity": 2,
      "product": {
        "product_id": 40,
        "owner_id": 20,
        "name": "測試咖啡",
        "price": "250.00",
        "stock": 8,
        "is_active": true,
        "main_image": "/media/test/bean.webp"
      },
      "checkout_eligible": true,
      "ineligible_code": null
    }
  ],
  "total": 1
}
```

**欄位意義與缺漏：** CartResponse 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |

**注意事項／一致性：** GET 的一般成功可包含 invalid／self 舊品項但不可結帳，不因存在而刪除；第 13.3 節列出 ineligible_code 未定義的字串契約。total 為品項筆數，參照既有 CartResponse，不是金額。下架品項不提供公開圖片 URL。

### 7.2 API-18｜POST /cart — 加入購物車

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-18 |
| HTTP Method／Endpoint | POST /cart |
| 用途 | 加入購物車。 |
| 角色／歸屬 | Customer／Seller 僅本人；Admin 禁止 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-18；SYS-FR-008。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** CartAdd。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| product_id | int | 是 | 正整數、上架且可購買。 |
| quantity | int | 是／既有 Schema 可預設 1 | 1～2147483647；FRD 未另明定省略時預設，呼叫端應明確提供，見 13.3。 |


```json
{
  "product_id": 40,
  "quantity": 2
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**201 — 成功；CartItemView。**


```json
{
  "cart_item_id": 12,
  "product_id": 40,
  "quantity": 2,
  "product": {
    "product_id": 40,
    "owner_id": 20,
    "name": "測試咖啡",
    "price": "250.00",
    "stock": 8,
    "is_active": true,
    "main_image": "/media/test/bean.webp"
  },
  "checkout_eligible": true,
  "ineligible_code": null
}
```

**欄位意義與缺漏：** CartItemView 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-SELF_PURCHASE_FORBIDDEN](#e-self_purchase_forbidden) | Seller 不得購買自己的商品。 |
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 409 | [E-INSUFFICIENT_STOCK](#e-insufficient_stock) | 商品庫存不足，本次操作未完成。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 同商品累加數量，累加後也須在範圍內且庫存足夠。加入不扣／不預留庫存，建單仍須再驗。Seller 不得加入自己商品。

### 7.3 API-19｜PATCH /cart/{cart_item_id} — 修改本人品項數量

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-19 |
| HTTP Method／Endpoint | PATCH /cart/{cart_item_id} |
| 用途 | 修改本人品項數量。 |
| 角色／歸屬 | Customer／Seller 僅本人 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-19；SYS-FR-008。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| cart_item_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** CartUpdate。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| quantity | int | 是 | 1～2147483647；是最終數量，與目前庫存重驗。 |


```json
{
  "quantity": 3
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；CartItemView。**


```json
{
  "cart_item_id": 12,
  "product_id": 40,
  "quantity": 3,
  "product": {
    "product_id": 40,
    "owner_id": 20,
    "name": "測試咖啡",
    "price": "250.00",
    "stock": 8,
    "is_active": true,
    "main_image": "/media/test/bean.webp"
  },
  "checkout_eligible": true,
  "ineligible_code": null
}
```

**欄位意義與缺漏：** CartItemView 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 409 | [E-INSUFFICIENT_STOCK](#e-insufficient_stock) | 商品庫存不足，本次操作未完成。 |
| 403 | [E-SELF_PURCHASE_FORBIDDEN](#e-self_purchase_forbidden) | Seller 不得購買自己的商品。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** quantity 是最終數量，不是增減量；更新重驗商品與歸屬。

### 7.4 API-19｜DELETE /cart/{cart_item_id} — 移除本人購物車品項

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-19 |
| HTTP Method／Endpoint | DELETE /cart/{cart_item_id} |
| 用途 | 移除本人購物車品項。 |
| 角色／歸屬 | Customer／Seller 僅本人 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | 無 Body |
| 需求追蹤 | FRD 8.1.2 API-19；SYS-FR-008。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| cart_item_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**204 — 成功；無 Response Body。**

無 Response Body。前端不能嘗試解析 JSON。

**欄位意義與缺漏：** 無 Response Body 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。204 不套用 DTO。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 可移除本人下架、失效或舊自有品項，不要求它先變有效；不移除其他品項。此操作不扣退庫存。

## 8. Orders API

### 8.1 API-20｜POST /orders/ — 建立單一 Seller 模擬訂單

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-20 |
| HTTP Method／Endpoint | POST /orders/ |
| 用途 | 建立單一 Seller 模擬訂單。 |
| 角色／歸屬 | 啟用 Customer／Seller 本人；Admin 禁止 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-20；SYS-FR-009／012／018。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** Checkout。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| checkout_key | UUID string | 是 | 本人每次結帳嘗試的 Idempotency Key；同鍵同內容回原結果。 |
| items | object[] | 是 | 1～100，cart_item_id 不得重複。 |
| items[].cart_item_id | int | 是 | 正整數，本人購物車所選品項。 |
| items[].quantity | int | 是 | 正整數且與鎖定後購物車數量相符；沿用上限 2147483647。 |
| recipient | object | 是 | 獨立虛構收件資料，不從 Users 自動帶入。 |
| recipient.name | string | 是 | trim 後非空，最多 50。 |
| recipient.phone | string | 是 | trim 後非空，最多 20；不限定台灣手機。 |
| recipient.address | string | 是 | trim 後非空，最多 255；無真實地址驗證。 |


```json
{
  "checkout_key": "00000000-0000-4000-8000-000000000001",
  "items": [
    {
      "cart_item_id": 12,
      "quantity": 2
    }
  ],
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  }
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。尤其禁止 user_id、username、seller_id、price、subtotal、total、status。

#### 成功 Response

**201 — 首次建單成功；OrderDetail＋replayed。**


```json
{
  "order_id": 301,
  "status": "待出貨",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [
    "request_cancellation"
  ],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "provided",
  "recipient_masked": false,
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  },
  "pending_cancellation": null,
  "replayed": false
}
```

**200 — 相同鍵與相同內容成功重送；OrderDetail＋replayed。**


```json
{
  "order_id": 301,
  "status": "待出貨",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [
    "request_cancellation"
  ],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "provided",
  "recipient_masked": false,
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  },
  "pending_cancellation": null,
  "replayed": true
}
```

**欄位意義與缺漏：** OrderDetail＋replayed 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 409 | [E-MIXED_SELLER_CHECKOUT](#e-mixed_seller_checkout) | 每次只能結帳同一 Seller 的商品。 |
| 403 | [E-SELF_PURCHASE_FORBIDDEN](#e-self_purchase_forbidden) | Seller 不得購買自己的商品。 |
| 409 | [E-CART_CHANGED](#e-cart_changed) | 購物車內容已變更，請重新確認。 |
| 409 | [E-INSUFFICIENT_STOCK](#e-insufficient_stock) | 商品庫存不足，本次操作未完成。 |
| 409 | [E-IDEMPOTENCY_CONFLICT](#e-idempotency_conflict) | 此請求鍵已用於其他結帳內容，請查詢原訂單。 |
| 503 | [E-TRANSACTION_RETRY](#e-transaction_retry) | 本次交易已 Rollback，請使用相同請求鍵及內容再次操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 僅隔離測試環境、APP_ENV=test 與 ENABLE_SIMULATED_CHECKOUT 的受控模擬。訂單、明細、可信價量、買家 username、獨立收件、扣庫存紀錄及本次清車在同一 MySQL Transaction 全成功或全 Rollback。其他 Seller／未選品項保留。收件內容不從 Users 帶入。詳見本節情境。

### 8.2 API-21｜GET /orders/user/{user_id} — 查本人購買訂單

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-21 |
| HTTP Method／Endpoint | GET /orders/user/{user_id} |
| 用途 | 查本人購買訂單。 |
| 角色／歸屬 | Customer／Seller 本人；Admin 全域查詢使用 /orders/all |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-21；SYS-FR-010。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| user_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

| 欄位 | 型別 | 必填／預設 | 驗證與用途 |
|---|---|---|---|
| page | int | 否，預設 1 | 正整數 |
| limit | int | 否，預設 25 | 1～100 |

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；OrderSummary 分頁。**


```json
{
  "items": [
    {
      "order_id": 301,
      "status": "待出貨",
      "created_at": "2026-12-07T02:00:00Z",
      "buyer_username": "demo_buyer",
      "total": "500.00",
      "currency": "TWD",
      "legacy": false,
      "allowed_actions": [
        "request_cancellation"
      ]
    }
  ],
  "total": 1,
  "page": 1,
  "limit": 25
}
```

**欄位意義與缺漏：** OrderSummary 分頁 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。訂單列表與 CheckoutResult 不含 recipient；OrderDetail 的角色與生命週期變體見本章後方。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** user_id 必須與已驗證買家一致；Seller 買家身分可查本人完整買單，列表仍不預載 recipient。

### 8.3 API-21｜GET /orders/seller — 查本人銷售訂單

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-21 |
| HTTP Method／Endpoint | GET /orders/seller |
| 用途 | 查本人銷售訂單。 |
| 角色／歸屬 | 啟用 Seller 僅本人銷售單 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-21；SYS-FR-010。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

| 欄位 | 型別 | 必填／預設 | 驗證與用途 |
|---|---|---|---|
| page | int | 否，預設 1 | 正整數 |
| limit | int | 否，預設 25 | 1～100 |

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；OrderSummary 分頁。**


```json
{
  "items": [
    {
      "order_id": 301,
      "status": "待出貨",
      "created_at": "2026-12-07T02:00:00Z",
      "buyer_username": "demo_buyer",
      "total": "500.00",
      "currency": "TWD",
      "legacy": false,
      "allowed_actions": [
        "request_cancellation"
      ]
    }
  ],
  "total": 1,
  "page": 1,
  "limit": 25
}
```

**欄位意義與缺漏：** OrderSummary 分頁 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。訂單列表與 CheckoutResult 不含 recipient；OrderDetail 的角色與生命週期變體見本章後方。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 只查成交明細屬本人的銷售單；單一 Seller 訂單可回商品總額。舊跨 Seller 單改用 LegacySalesView，見本章安全範例。列表完全不回 recipient。allowed_actions 的完整字串集合未定義，範例非新增權限。

### 8.4 API-21｜GET /orders/all — Admin 全域訂單列表

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-21 |
| HTTP Method／Endpoint | GET /orders/all |
| 用途 | Admin 全域訂單列表。 |
| 角色／歸屬 | 授權啟用 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-21；SYS-FR-010。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

| 欄位 | 型別 | 必填／預設 | 驗證與用途 |
|---|---|---|---|
| page | int | 否，預設 1 | 正整數 |
| limit | int | 否，預設 25 | 1～100 |

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；OrderSummary 分頁。**


```json
{
  "items": [
    {
      "order_id": 301,
      "status": "待出貨",
      "created_at": "2026-12-07T02:00:00Z",
      "buyer_username": "demo_buyer",
      "total": "500.00",
      "currency": "TWD",
      "legacy": false,
      "allowed_actions": []
    }
  ],
  "total": 1,
  "page": 1,
  "limit": 25
}
```

**欄位意義與缺漏：** OrderSummary 分頁 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。訂單列表與 CheckoutResult 不含 recipient；OrderDetail 的角色與生命週期變體見本章後方。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 授權管理查詢，不因全域權限預載完整收件或買家會員個資。適用敏感結果仍先可靠保存查閱 Audit。

### 8.5 API-22｜GET /orders/{order_id} — 取得授權訂單詳細

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-22 |
| HTTP Method／Endpoint | GET /orders/{order_id} |
| 用途 | 取得授權訂單詳細。 |
| 角色／歸屬 | 本人買家、本人銷售 Seller 或授權 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-22；SYS-FR-010／012／015。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| order_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

sales: bool，選填，預設 false；true 僅本人銷售 Seller。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；OrderDetail。**


```json
{
  "order_id": 301,
  "status": "待出貨",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [
    "request_cancellation"
  ],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "provided",
  "recipient_masked": false,
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  },
  "pending_cancellation": null
}
```

**200 — Seller 銷售詳細；Query sales=true；OrderDetail。**


```json
{
  "order_id": 301,
  "status": "待出貨",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [
    "request_cancellation"
  ],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "provided",
  "recipient_masked": false,
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  },
  "pending_cancellation": null
}
```

**欄位意義與缺漏：** OrderDetail 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。訂單列表與 CheckoutResult 不含 recipient；OrderDetail 的角色與生命週期變體見本章後方。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 503 | [E-AUDIT_UNAVAILABLE](#e-audit_unavailable) | 無法可靠保存必要紀錄，請稍後再試。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** sales=true 只是查詢模式，不是授權。Seller 完整收件須成功保存必要 Audit；買家本人完整資料依既有授權。完成／取消即遮罩 Seller 電話地址，滿 90 天且無保全所有角色都不回原收件；各變體見本章。

### 8.6 API-31｜GET /orders/checkout-result/{checkout_key} — 查詢結帳成功結果

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-31 |
| HTTP Method／Endpoint | GET /orders/checkout-result/{checkout_key} |
| 用途 | 查詢結帳成功結果。 |
| 角色／歸屬 | 有效 Customer／Seller 僅本人鍵；Admin 禁止 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-31；SYS-FR-009～010／013。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| checkout_key | UUID string | 是 | 合法 UUID；必須與目前登入者已提交結果一併查詢，鍵本身不授權。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；CheckoutResult。**


```json
{
  "checkout_key": "00000000-0000-4000-8000-000000000001",
  "order": {
    "order_id": 301,
    "status": "待出貨",
    "created_at": "2026-12-07T02:00:00Z",
    "buyer_username": "demo_buyer",
    "total": "500.00",
    "currency": "TWD",
    "legacy": false,
    "allowed_actions": [
      "request_cancellation"
    ]
  }
}
```

**欄位意義與缺漏：** CheckoutResult 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。訂單列表與 CheckoutResult 不含 recipient；OrderDetail 的角色與生命週期變體見本章後方。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 404 | [E-CHECKOUT_RESULT_NOT_FOUND](#e-checkout_result_not_found) | 目前沒有可確認的結帳結果。 |
| 503 | [E-CHECKOUT_RESULT_UNKNOWN](#e-checkout_result_unknown) | 目前無法確認結帳結果，請稍後查詢原請求鍵。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 不含 recipient；不建單、不清車、不扣庫存、不觸發清理。同一瀏覽器分頁只在 sessionStorage 保存非敏感鍵，不存 Token／收件／完整 payload。重新整理後只查結果，不自動 POST。404 只代表此刻無可確認結果，不能認定在途原請求必定失敗。


#### API-20：結帳的業務情境與完整失敗範例

以下不新增 Endpoint。呼叫仍為 POST /orders/，每個情境均先通過本人登入、CSRF、啟用與測試環境檢查。結帳內容驗證碼由後端計算，含排序後的 cart_item_id／quantity 與規範化收件三欄，不含目前商品價格或之後變動的 username。既有欄位 checkout_fingerprint／checkout_fingerprint_version 名稱不變；不透過 API 回傳驗證碼或金鑰。

- 第一次成功：前述 201、replayed=false，只有一張單一 Seller 訂單。
- 原鍵及原內容重送：前述 200、replayed=true，即使成功後購物車已清除，也只回同一 order_id。舊單或收件已到期／清理時，使用目前可顯示的結果，不補回舊個資。
- 任一步驟失敗時，不得留下部分表頭、明細、收件、庫存紀錄、扣庫存或清車。其他 Seller 及未選取品項保留。
- UNIQUE(user_id,checkout_key) 競爭先完整 Rollback，再以新 Transaction 查本人已 Commit 結果。同內容回原單、不同內容 409，無法確認回安全失敗，不能把任何 IntegrityError 都視為冪等成功。
- Deadlock／Lock Timeout 確認後完整 Rollback，回 503 TRANSACTION_RETRY，後端與 Axios 不自動重試；使用者主動以原鍵及原內容重試。
- Commit 已送出而結果不明，不得保證沒有建單；新 Transaction 安全查證。不能確認時回 CHECKOUT_RESULT_UNKNOWN，並使用 GET /orders/checkout-result/{checkout_key}，不換新鍵自動重送。

**相同鍵、收件內容不同：409 IDEMPOTENCY_CONFLICT。** 原鍵已成功時，以下改收件內容不得覆寫原單。

```json
{
  "checkout_key": "00000000-0000-4000-8000-000000000001",
  "items": [
    {
      "cart_item_id": 12,
      "quantity": 2
    }
  ],
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "另一個虛構測試地址"
  }
}
```

```json
{
  "detail": "此請求鍵已用於其他結帳內容，請查詢原訂單",
  "code": "IDEMPOTENCY_CONFLICT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**相同鍵、品項內容不同：409 IDEMPOTENCY_CONFLICT。** 原鍵已成功且內容改變時，不新增訂單或重複扣庫存。

```json
{
  "checkout_key": "00000000-0000-4000-8000-000000000001",
  "items": [
    {
      "cart_item_id": 12,
      "quantity": 3
    }
  ],
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  }
}
```

```json
{
  "detail": "此請求鍵已用於其他結帳內容，請查詢原訂單",
  "code": "IDEMPOTENCY_CONFLICT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**購物車內容改變：409 CART_CHANGED。** 請求為下列內容，但鎖定後品項已移除，或目前數量不再等於 2。沒有成功鍵可恢復時，不部分建單。

```json
{
  "checkout_key": "00000000-0000-4000-8000-000000000001",
  "items": [
    {
      "cart_item_id": 12,
      "quantity": 2
    }
  ],
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  }
}
```

```json
{
  "detail": "購物車內容已變更，請重新確認",
  "code": "CART_CHANGED",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**庫存不足：409 INSUFFICIENT_STOCK。** 品項本人且仍有效，但鎖後 stock=1，請求 quantity=2，整次失敗，購物車保留。

```json
{
  "checkout_key": "00000000-0000-4000-8000-000000000001",
  "items": [
    {
      "cart_item_id": 12,
      "quantity": 2
    }
  ],
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  }
}
```

```json
{
  "detail": "商品庫存不足，本次操作未完成",
  "code": "INSUFFICIENT_STOCK",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**跨 Seller：409 MIXED_SELLER_CHECKOUT。** 下例 cart_item_id=12 屬 Seller 20，13 屬 Seller 21；即使兩者都有庫存也整次拒絕，不自動拆單。

```json
{
  "checkout_key": "00000000-0000-4000-8000-000000000001",
  "items": [
    {
      "cart_item_id": 12,
      "quantity": 2
    },
    {
      "cart_item_id": 13,
      "quantity": 1
    }
  ],
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  }
}
```

```json
{
  "detail": "每次只能結帳同一 Seller 的商品",
  "code": "MIXED_SELLER_CHECKOUT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**Deadlock／Lock Timeout：503 TRANSACTION_RETRY。** 以下同一請求在 Transaction 鎖競爭時失敗；完整 Rollback，不能宣告成功。

```json
{
  "checkout_key": "00000000-0000-4000-8000-000000000001",
  "items": [
    {
      "cart_item_id": 12,
      "quantity": 2
    }
  ],
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  }
}
```

```json
{
  "detail": "本次交易已 Rollback，請使用相同請求鍵及內容再次操作",
  "code": "TRANSACTION_RETRY",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**無法查明 Commit 結果：503 CHECKOUT_RESULT_UNKNOWN。**

```json
{
  "detail": "目前無法確認結帳結果，請稍後查詢原請求鍵",
  "code": "CHECKOUT_RESULT_UNKNOWN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### API-21／22：角色、收件生命週期與舊單範例

列表只回 OrderSummary（舊混合 Seller 用 LegacySalesView），不含 recipient。買家、Seller、Admin 的分頁範例已在各 GET 操作列出；Admin 列表不因角色而回完整收件或會員關聯。詳細查詢的差異如下，各例仍須通過當前授權。Seller 使用 sales=true 並成功保存查閱 Audit 才可取得未終止訂單的完整收件。

**買家本人詳細（GET /orders/301）：** 只包含訂單保存的 buyer_username、成交明細與收件，不包含完整 Users。

```json
{
  "order_id": 301,
  "status": "待出貨",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [
    "request_cancellation"
  ],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "provided",
  "recipient_masked": false,
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  },
  "pending_cancellation": null
}
```

**Seller 本人銷售詳細（GET /orders/301?sales=true）：** 這是單一 Seller 訂單；電話地址允許回傳的前提是尚未終止、尚未逾期且必要 Audit 已 Commit。

```json
{
  "order_id": 301,
  "status": "待出貨",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [
    "request_cancellation"
  ],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "provided",
  "recipient_masked": false,
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  },
  "pending_cancellation": null
}
```

**Seller 查已取消單，終止未滿 90 天：** 姓名暫存，電話與地址由後端遮罩；取消不刪訂單或成交明細。

```json
{
  "order_id": 301,
  "status": "已取消",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "provided",
  "recipient_masked": true,
  "recipient": {
    "name": "測試收件人",
    "phone": "***",
    "address": "***"
  },
  "pending_cancellation": null
}
```

**Seller 查已完成單，終止未滿 90 天：**

```json
{
  "order_id": 301,
  "status": "已完成",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "provided",
  "recipient_masked": true,
  "recipient": {
    "name": "測試收件人",
    "phone": "***",
    "address": "***"
  },
  "pending_cancellation": null
}
```

**Admin 查終止未滿 90 天的訂單詳細：** 依管理授權與可靠敏感查閱 Audit，可讀尚未到期收件，不能因 Seller 遮罩規則就誤刪或改寫原值。

```json
{
  "order_id": 301,
  "status": "已完成",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "provided",
  "recipient_masked": false,
  "recipient": {
    "name": "測試收件人",
    "phone": "0900000000",
    "address": "虛構測試地址"
  },
  "pending_cancellation": null
}
```

**已滿 90 天且無核准暫緩，背景尚未完成清理：** 任一角色都不得取得三欄原值。expired 表示禁止回傳，不代表 DB 已經清掉；GET 不先寫入清理。

```json
{
  "order_id": 301,
  "status": "已完成",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "expired",
  "recipient_masked": false,
  "recipient": null,
  "pending_cancellation": null
}
```

**獨立清理已成功：** cleared 與 recipient=null。清理只處理姓名、電話、地址，保留 buyer_username、訂單、明細、成交價量、Seller、狀態、必要庫存與取消紀錄及 Audit Log。

```json
{
  "order_id": 301,
  "status": "已完成",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": [],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "cleared",
  "recipient_masked": false,
  "recipient": null,
  "pending_cancellation": null
}
```

**舊單原未提供歷史帳號／收件：** missing 與 buyer_username=null，顯示「未提供」，不能從 Users 回填。缺可信 terminal_at 時列異常人工確認，不用 created_at／Migration 日期猜到期時間。

```json
{
  "order_id": 301,
  "status": "待出貨",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": null,
  "total": "500.00",
  "currency": "TWD",
  "legacy": true,
  "allowed_actions": [
    "request_cancellation"
  ],
  "seller_id": 20,
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "missing",
  "recipient_masked": false,
  "recipient": null,
  "pending_cancellation": null
}
```

**舊跨 Seller 單，Seller 20 查本人銷售部分：** 不回全單 total、不回買家會員或收件，不包含 Seller 21 的品項。商品名稱與價格仍來自成交資料。

```json
{
  "order_id": 250,
  "status": "待出貨",
  "created_at": "2026-11-01T02:00:00Z",
  "legacy": true,
  "items": [
    {
      "order_item_id": 600,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "seller_total": "500.00",
  "allowed_actions": []
}
```

**舊跨 Seller 單出現在 Seller 列表：** 分頁 items 中使用 LegacySalesView，不改成具有全單 total 的 OrderSummary。

```json
{
  "items": [
    {
      "order_id": 250,
      "status": "待出貨",
      "created_at": "2026-11-01T02:00:00Z",
      "legacy": true,
      "items": [
        {
          "order_item_id": 600,
          "product_id": 40,
          "product_name": "測試咖啡",
          "seller_id": 20,
          "price": "250.00",
          "quantity": 2,
          "subtotal": "500.00",
          "shipped_at": null
        }
      ],
      "seller_total": "500.00",
      "allowed_actions": []
    }
  ],
  "total": 1,
  "page": 1,
  "limit": 25
}
```

**舊跨 Seller 單，買家／Admin 授權詳細：** 保留原全單資料，示例的 Seller 21 明細只有本人買家或授權 Admin 可讀；缺收件及歷史帳號不補造。

```json
{
  "order_id": 250,
  "status": "待出貨",
  "created_at": "2026-11-01T02:00:00Z",
  "buyer_username": null,
  "total": "750.00",
  "currency": "TWD",
  "legacy": true,
  "allowed_actions": [],
  "seller_id": null,
  "items": [
    {
      "order_item_id": 600,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    },
    {
      "order_item_id": 601,
      "product_id": 41,
      "product_name": "另一賣家的測試咖啡",
      "seller_id": 21,
      "price": "250.00",
      "quantity": 1,
      "subtotal": "250.00",
      "shipped_at": null
    }
  ],
  "recipient_state": "missing",
  "recipient_masked": false,
  "recipient": null,
  "pending_cancellation": null
}
```

**Seller 越權或必要 Audit 失敗：** 先拒絕，不回完整個資，也不在錯誤／日誌中放入原內容。

```json
{
  "detail": "資料不存在或無法存取",
  "code": "RESOURCE_NOT_FOUND",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

```json
{
  "detail": "無法可靠保存必要紀錄，請稍後再試",
  "code": "AUDIT_UNAVAILABLE",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

#### API-31：結帳結果恢復的三種狀態

200 範例見該操作，只回 CheckoutResult，不含 recipient。以下兩種失敗不應驅動前端自動重新 POST。404 不等於已確認原請求沒有 Commit；503 不等於已確認扣庫存失敗。

```json
{
  "detail": "目前沒有可確認的結帳結果",
  "code": "CHECKOUT_RESULT_NOT_FOUND",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

```json
{
  "detail": "目前無法確認結帳結果，請稍後查詢原請求鍵",
  "code": "CHECKOUT_RESULT_UNKNOWN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

## 9. Cancellation／Order Status API

### 9.1 API-23｜POST /orders/{order_id}/cancellation-requests — 提出一般取消申請

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-23 |
| HTTP Method／Endpoint | POST /orders/{order_id}/cancellation-requests |
| 用途 | 提出一般取消申請。 |
| 角色／歸屬 | 本人買家或該單 Seller；Admin 不作一般流程 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-23；SYS-FR-011。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| order_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** CancellationCreate。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| reason | string | 是 | trim 後 1～500 字；不接受 requested_by／狀態／退還量。 |


```json
{
  "reason": "虛構測試：調整訂購內容"
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**201 — 買家提出；CancellationView。**


```json
{
  "cancellation_id": 81,
  "order_id": 301,
  "requested_by": 10,
  "reason": "虛構測試：調整訂購內容",
  "status": "pending",
  "created_at": "2026-12-07T02:00:00Z",
  "reviewed_by": null,
  "reviewed_at": null,
  "review_note": null,
  "closed_by": null,
  "closed_at": null,
  "closure_reason": null
}
```

**201 — Seller 提出；Request reason=虛構測試：賣家需取消；CancellationView。**


```json
{
  "cancellation_id": 81,
  "order_id": 301,
  "requested_by": 20,
  "reason": "虛構測試：賣家需取消",
  "status": "pending",
  "created_at": "2026-12-07T02:00:00Z",
  "reviewed_by": null,
  "reviewed_at": null,
  "review_note": null,
  "closed_by": null,
  "closed_at": null,
  "closure_reason": null
}
```

**欄位意義與缺漏：** CancellationView 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 409 | [E-CANCELLATION_PENDING](#e-cancellation_pending) | 訂單已有待審取消申請。 |
| 409 | [E-LEGACY_ORDER_RESTRICTED](#e-legacy_order_restricted) | 此舊訂單不適用一般取消流程。 |
| 409 | [E-ORDER_STATE_CONFLICT](#e-order_state_conflict) | 目前訂單狀態不允許此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 只允許待付款／已付款／待出貨，原因 trim 後 1～500。同單僅一筆 pending；申請不取消也不退庫存，待審禁止出貨。舊混合單不適用一般取消，不自動拆轉。

### 9.2 API-23｜GET /orders/{order_id}/cancellation-requests — 查取消申請與歷史

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-23 |
| HTTP Method／Endpoint | GET /orders/{order_id}/cancellation-requests |
| 用途 | 查取消申請與歷史。 |
| 角色／歸屬 | 交易雙方或授權 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-23；SYS-FR-011。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| order_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；CancellationView[]。**


```json
[
  {
    "cancellation_id": 81,
    "order_id": 301,
    "requested_by": 10,
    "reason": "虛構測試：調整訂購內容",
    "status": "pending",
    "created_at": "2026-12-07T02:00:00Z",
    "reviewed_by": null,
    "reviewed_at": null,
    "review_note": null,
    "closed_by": null,
    "closed_at": null,
    "closure_reason": null
  },
  {
    "cancellation_id": 80,
    "order_id": 301,
    "requested_by": 10,
    "reason": "虛構測試：調整訂購內容",
    "status": "rejected",
    "created_at": "2026-12-07T02:00:00Z",
    "reviewed_by": 20,
    "reviewed_at": "2026-12-07T02:00:00Z",
    "review_note": "虛構測試：仍可依原安排處理",
    "closed_by": null,
    "closed_at": null,
    "closure_reason": null
  }
]
```

**欄位意義與缺漏：** CancellationView[] 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 按授權查必要歷史，不開放第三方或完整會員資料。FRD 定義裸陣列，無 page／limit。舊混合單的 Admin／既有查閱不因一般取消被禁而自動全禁；細部 GET 錯誤適用見 13.3。

### 9.3 API-24｜PATCH /orders/cancellation-requests/{cancellation_id} — 同意／拒絕一般取消

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-24 |
| HTTP Method／Endpoint | PATCH /orders/cancellation-requests/{cancellation_id} |
| 用途 | 同意／拒絕一般取消。 |
| 角色／歸屬 | 僅交易另一方；申請人、第三方、Admin 一般代審均禁止 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-24；SYS-FR-011／018。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| cancellation_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** CancellationReview。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| decision | string | 是 | approved／rejected。 |
| review_note | string或null | rejected 必填 | rejected trim 後 1～500；approved 可省略／null，文字最多 500；不改原申請原因。 |


```json
{
  "decision": "approved"
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；CancellationView。**


```json
{
  "cancellation_id": 81,
  "order_id": 301,
  "requested_by": 10,
  "reason": "虛構測試：調整訂購內容",
  "status": "approved",
  "created_at": "2026-12-07T02:00:00Z",
  "reviewed_by": 20,
  "reviewed_at": "2026-12-07T02:00:00Z",
  "review_note": null,
  "closed_by": null,
  "closed_at": null,
  "closure_reason": null
}
```

**200 — 拒絕；Request 見下方；CancellationView。**


```json
{
  "cancellation_id": 81,
  "order_id": 301,
  "requested_by": 10,
  "reason": "虛構測試：調整訂購內容",
  "status": "rejected",
  "created_at": "2026-12-07T02:00:00Z",
  "reviewed_by": 20,
  "reviewed_at": "2026-12-07T02:00:00Z",
  "review_note": "虛構測試：仍可依原安排處理",
  "closed_by": null,
  "closed_at": null,
  "closure_reason": null
}
```

**欄位意義與缺漏：** CancellationView 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |
| 403 | [E-SELF_REVIEW_FORBIDDEN](#e-self_review_forbidden) | 申請人不能審核自己的取消申請。 |
| 409 | [E-REVIEW_CONFLICT](#e-review_conflict) | 取消申請已被處理，請重新查詢。 |
| 409 | [E-STOCK_EVIDENCE_REQUIRED](#e-stock_evidence_required) | 無法確認安全退庫存所需的扣減證據。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |

**注意事項／一致性：** rejected 的 review_note trim 後 1～500 必填；approved 可省略或 null，提供文字最多 500。拒絕不改訂單／庫存，不覆寫原原因。同意須未出貨、可信扣減且未退還，取消與只退一次同 Transaction；與特殊取消／出貨競爭不得雙重成功。

### 9.4 API-25｜POST /orders/{order_id}/special-cancel — Admin 特殊取消

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-25 |
| HTTP Method／Endpoint | POST /orders/{order_id}/special-cancel |
| 用途 | Admin 特殊取消。 |
| 角色／歸屬 | 授權且啟用 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-25；SYS-FR-011／018。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| order_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** Special。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| reason | string | 是 | trim 後 1～500；不接受自行指定取消範圍、庫存退還量或狀態。 |


```json
{
  "reason": "虛構測試：必要管理取消"
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；SpecialCancelResult。**


```json
{
  "order": {
    "order_id": 301,
    "status": "已取消",
    "created_at": "2026-12-07T02:00:00Z",
    "buyer_username": "demo_buyer",
    "total": "500.00",
    "currency": "TWD",
    "legacy": false,
    "allowed_actions": []
  },
  "cancellation": {
    "cancellation_id": 81,
    "order_id": 301,
    "requested_by": 10,
    "reason": "虛構測試：調整訂購內容",
    "status": "closed_by_admin",
    "created_at": "2026-12-07T02:00:00Z",
    "reviewed_by": null,
    "reviewed_at": null,
    "review_note": null,
    "closed_by": 1,
    "closed_at": "2026-12-07T02:00:00Z",
    "closure_reason": "虛構測試：必要管理取消"
  }
}
```

**200 — 沒有原待審申請；SpecialCancelResult。**


```json
{
  "order": {
    "order_id": 301,
    "status": "已取消",
    "created_at": "2026-12-07T02:00:00Z",
    "buyer_username": "demo_buyer",
    "total": "500.00",
    "currency": "TWD",
    "legacy": false,
    "allowed_actions": []
  },
  "cancellation": null
}
```

**欄位意義與缺漏：** SpecialCancelResult 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 409 | [E-ORDER_STATE_CONFLICT](#e-order_state_conflict) | 目前訂單狀態不允許此操作。 |
| 409 | [E-STOCK_EVIDENCE_REQUIRED](#e-stock_evidence_required) | 無法確認安全退庫存所需的扣減證據。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 只允許待付款／已付款／待出貨，不需雙方同意。原因 trim 後 1～500。取消、退還一次、結束原 pending 同 Transaction；保留原原因與歷史，不改成交價、明細、收件資料。無可信扣減證據不能推測、補造、增加庫存或回成功。舊混合單只能依整單可信證據評估，不部分取消。

### 9.5 API-26｜PATCH /orders/{order_id}/status — Seller 出貨／Admin 完成

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-26 |
| HTTP Method／Endpoint | PATCH /orders/{order_id}/status |
| 用途 | Seller 出貨／Admin 完成。 |
| 角色／歸屬 | Seller 僅本人待出貨；Admin 僅已出貨→已完成 |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-26；SYS-FR-011。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| order_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** OrderUpdateStatus。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| status | string | 是 | 已出貨或已完成；仍依操作者與目前狀態矩陣，不開放其他狀態。 |


```json
{
  "status": "已出貨"
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；OrderSummary。**


```json
{
  "order_id": 301,
  "status": "已出貨",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": []
}
```

**200 — Admin 完成；Request status=已完成；OrderSummary。**


```json
{
  "order_id": 301,
  "status": "已完成",
  "created_at": "2026-12-07T02:00:00Z",
  "buyer_username": "demo_buyer",
  "total": "500.00",
  "currency": "TWD",
  "legacy": false,
  "allowed_actions": []
}
```

**欄位意義與缺漏：** OrderSummary 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 409 | [E-CANCELLATION_PENDING](#e-cancellation_pending) | 訂單已有待審取消申請。 |
| 409 | [E-ORDER_STATE_CONFLICT](#e-order_state_conflict) | 目前訂單狀態不允許此操作。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** Seller 待出貨→已出貨且無 pending；Admin 已出貨→已完成。不提供任意狀態 PATCH，不接受已付款或已取消藉此繞過。回摘要不順便附敏感資訊。完成記可信 terminal_at，Seller 即遮罩電話地址。皆為模擬事件。


#### API-24／25／26：審核與狀態的補充情境

**同意 Request：** review_note 可省略，申請人不能自行核准。

```json
{
  "decision": "approved"
}
```

**拒絕 Request：** review_note trim 後 1～500 必填，不得改原 reason。

```json
{
  "decision": "rejected",
  "review_note": "虛構測試：仍可依原安排處理"
}
```

同意與拒絕的完整 CancellationView 已在 PATCH 操作列出。未填拒絕備註、只填空白或超過 500 時回 422，且不修改申請結果、訂單或庫存：

```json
{
  "detail": [
    {
      "loc": [
        "body",
        "review_note"
      ],
      "msg": "拒絕時須填寫非空白備註，長度為1～500字",
      "type": "value_error"
    }
  ],
  "code": "INVALID_INPUT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**同一單已有 pending，又提出取消：**

```json
{
  "detail": "訂單已有待審取消申請",
  "code": "CANCELLATION_PENDING",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**申請人嘗試自行審核：**

```json
{
  "detail": "申請人不能審核自己的取消申請",
  "code": "SELF_REVIEW_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**另一方決定與特殊取消競爭後，申請已終結：**

```json
{
  "detail": "取消申請已被處理，請重新查詢",
  "code": "REVIEW_CONFLICT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**無可信扣庫存證據：** 一般核准、Admin 特殊取消及舊混合單取消都保持原訂單與庫存，不補造 DEDUCT／RETURN、不推測庫存。

```json
{
  "detail": "無法確認安全退庫存所需的扣減證據",
  "code": "STOCK_EVIDENCE_REQUIRED",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**已出貨／已完成／已取消後要求一般或特殊取消：**

```json
{
  "detail": "目前訂單狀態不允許此操作",
  "code": "ORDER_STATE_CONFLICT",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**非 Admin 特殊取消，或非所屬 Seller 出貨／非 Admin 完成：**

```json
{
  "detail": "目前角色無權執行此操作",
  "code": "ROLE_FORBIDDEN",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

同單 pending 以 Orders 行鎖及唯一約束限制。一般核准、特殊取消與出貨競爭不能同時成功；Admin 特殊取消須將原 pending 結束為 closed_by_admin，保留原原因。所有必要取消、退庫存及待審結束皆同一 Transaction；重送只可回已完成的相同結果，不產生第二筆退還。

## 10. Order Items API

### 10.1 API-27｜GET /order_items/{order_item_id} — 取得單筆成交明細

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-27 |
| HTTP Method／Endpoint | GET /order_items/{order_item_id} |
| 用途 | 取得單筆成交明細。 |
| 角色／歸屬 | 本人買家、可信自有品項 Seller、授權 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-27；SYS-FR-010／012～013。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| order_item_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；OrderLine。**


```json
{
  "order_item_id": 700,
  "product_id": 40,
  "product_name": "測試咖啡",
  "seller_id": 20,
  "price": "250.00",
  "quantity": 2,
  "subtotal": "500.00",
  "shipped_at": null
}
```

**欄位意義與缺漏：** OrderLine 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 按訂單與品項雙重授權，不回嵌套 Order／Product／Users；不得利用此 API 得知其他 Seller 品項或整單金額。

### 10.2 API-27｜GET /order_items/by_order/{order_id} — 取得訂單成交明細

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-27 |
| HTTP Method／Endpoint | GET /order_items/by_order/{order_id} |
| 用途 | 取得訂單成交明細。 |
| 角色／歸屬 | 本人買家／本人銷售 Seller／授權 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-27；SYS-FR-010／012～013。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 如下表。

| 欄位 | 型別 | 必填 | 驗證 |
|---|---|---|---|
| order_id | int | 是 | 正整數；仍須做資料歸屬與狀態檢查。 |

**Query Parameters：**

sales: bool，選填；既有 Router 預設 false。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；OrderLine 集合。**


```json
{
  "items": [
    {
      "order_item_id": 700,
      "product_id": 40,
      "product_name": "測試咖啡",
      "seller_id": 20,
      "price": "250.00",
      "quantity": 2,
      "subtotal": "500.00",
      "shipped_at": null
    }
  ],
  "total": 1
}
```

**欄位意義與缺漏：** OrderLine 集合 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** sales=true 限 Seller 銷售模式；舊混合單 Seller 只得本人可信明細，不回表頭 total 或收件；此處 total 為明細筆數。

### 10.3 API-27｜GET /order_items/ — Admin 全域明細

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-27 |
| HTTP Method／Endpoint | GET /order_items/ |
| 用途 | Admin 全域明細。 |
| 角色／歸屬 | 僅授權 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-27；SYS-FR-010／012～013。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；OrderLine[]。**


```json
[
  {
    "order_item_id": 700,
    "product_id": 40,
    "product_name": "測試咖啡",
    "seller_id": 20,
    "price": "250.00",
    "quantity": 2,
    "subtotal": "500.00",
    "shipped_at": null
  }
]
```

**欄位意義與缺漏：** OrderLine[] 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 404 | [E-RESOURCE_NOT_FOUND](#e-resource_not_found) | 資料不存在或無法存取。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |

**注意事項／一致性：** FRD 指定沿用 Admin 既有列表，現有 response_model 為陣列，故保留裸陣列；不自行加入 page／limit。只回 OrderLine，敏感查閱仍依既有 Audit 要求。

## 11. Audit Logs API

### 11.1 API-28｜GET /audit-logs — 查詢 Audit Log

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-28 |
| HTTP Method／Endpoint | GET /audit-logs |
| 用途 | 查詢 Audit Log。 |
| 角色／歸屬 | 僅授權啟用 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-28；SYS-FR-015／020。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

| 欄位 | 型別 | 必填／預設 | 驗證與用途 |
|---|---|---|---|
| page | int | 否，預設 1 | 正整數 |
| limit | int | 否，預設 25 | 1～100 |
| category／target_type | string | 否 | 各最多 50，沿用既有 Router。 |
| action／target_id／request_id | string | 否 | 各最多 100；只作安全篩選，不回顯敏感值。 |
| status | string | 否 | 最多 20，既有 Router。 |
| user_id | int | 否 | 正整數操作者 ID。 |
| since／until | datetime | 否 | UTC ISO 8601 帶 Z；起始不得晚於結束。既有服務使用 created_at >= since、<= until。 |

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；AuditView 分頁。**


```json
{
  "items": [
    {
      "id": 901,
      "user_id": 1,
      "category": "SENSITIVE_READ",
      "action": "ADMIN_MEMBER_READ",
      "target_type": "USER",
      "target_id": "10",
      "status": "SUCCESS",
      "created_at": "2026-12-07T02:00:00Z",
      "request_id": "00000000-0000-4000-8000-000000000009",
      "retention_class": "SENSITIVE_READ",
      "expires_at": "2027-12-07T02:00:00Z",
      "is_held": false,
      "before_data": null,
      "after_data": null,
      "reason": null
    }
  ],
  "total": 1,
  "page": 1,
  "limit": 25
}
```

**欄位意義與缺漏：** AuditView 分頁 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 503 | [E-AUDIT_UNAVAILABLE](#e-audit_unavailable) | 無法可靠保存必要紀錄，請稍後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |

**注意事項／一致性：** 可靠保存本次查閱事件後才回結果；不得因記錄查閱而無限遞迴。篩選不得回顯原始敏感內容，不新增匯出。

### 11.2 API-29｜POST /audit-logs/cleanup — 受控 Audit Log 清理

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-29 |
| HTTP Method／Endpoint | POST /audit-logs/cleanup |
| 用途 | 受控 Audit Log 清理。 |
| 角色／歸屬 | 僅受控授權啟用 Admin |
| 登入 | 需要；角色、啟用、撤銷與歸屬仍由後端驗證。 |
| CSRF | 需要。Cookie 與 X-CSRF-Token 分開傳送，不放 JSON。 |
| Request Content-Type | application/json |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-29；SYS-FR-015／020。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。X-CSRF-Token 必填；Cookie 由瀏覽器管理。 Content-Type: application/json。

**Request Body：** AuditCleanup。以下表格與 2.5 定義共同適用。

| 欄位 | 型別 | 必填／預設 | 驗證 |
|---|---|---|---|
| dry_run | bool | 否，預設 true | false 僅開關與核准範圍允許時可用。 |
| limit | int | 否，預設 100 | 1～100。 |


```json
{
  "dry_run": true,
  "limit": 100
}
```

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；AuditCleanupResult。**


```json
{
  "dry_run": true,
  "candidates": 2,
  "deleted": 0
}
```

**200 — 實際清理；Request dry_run=false, limit=100；AuditCleanupResult。**


```json
{
  "dry_run": false,
  "candidates": 2,
  "deleted": 2
}
```

**欄位意義與缺漏：** AuditCleanupResult 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 403 | [E-CLEANUP_NOT_ENABLED](#e-cleanup_not_enabled) | 實際清理尚未啟用或未符合受控條件。 |
| 503 | [E-AUDIT_UNAVAILABLE](#e-audit_unavailable) | 無法可靠保存必要紀錄，請稍後再試。 |
| 401 | [E-AUTH_INVALID](#e-auth_invalid) | 登入憑證無效、到期或已撤銷，請重新登入。 |
| 403 | [E-ROLE_FORBIDDEN](#e-role_forbidden) | 目前角色無權執行此操作。 |
| 403 | [E-CSRF_REJECTED](#e-csrf_rejected) | CSRF 驗證失敗，請重新整理後再試。 |
| 422 | [E-INVALID_INPUT](#e-invalid_input) | 輸入欄位格式或內容不符合要求。 |

**注意事項／一致性：** 實刪需 AUDIT_DELETE_ENABLED，只有已分類、到期且未保全資料可清理。敏感查閱 1 年、高風險／訂單 3 年、一般業務 1 年、安全 90 天；未知分類或時間不猜值。舊 Audit 先 dry-run 列清單，人工核准後獨立受控程序調整，不能一般 Migration 自動縮期刪除。


#### API-28：分頁與篩選呼叫範例

GET，不接受 Body；登入有效 Admin，先可靠保存查閱 Audit 再回結果。Query 範例（URL 編碼由客戶端處理）：

```http
GET /audit-logs?page=1&limit=25&category=SENSITIVE_READ&action=ADMIN_MEMBER_READ&user_id=1&target_type=USER&target_id=10&status=SUCCESS&request_id=00000000-0000-4000-8000-000000000009&since=2026-12-07T00%3A00%3A00Z&until=2026-12-07T23%3A59%3A59Z
Accept: application/json
```

完整分頁 AuditView 成功範例見 API-28。查不到資料時仍保留包裝，不回 404：

```json
{
  "items": [],
  "total": 0,
  "page": 1,
  "limit": 25
}
```

必要審計保存失敗時，不提供原查詢結果：

```json
{
  "detail": "無法可靠保存必要紀錄，請稍後再試",
  "code": "AUDIT_UNAVAILABLE",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

## 12. Health API

### 12.1 API-30｜GET /health — HTTP 存活檢查

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-30 |
| HTTP Method／Endpoint | GET /health |
| 用途 | HTTP 存活檢查。 |
| 角色／歸屬 | 公開 |
| 登入 | 不要求既有 Access Session；登入操作另驗證表單帳密。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-30；SYS-FR-016。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；Health。**


```json
{
  "status": "ok"
}
```

**欄位意義與缺漏：** Health 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 503 | [E-SERVICE_UNAVAILABLE](#e-service_unavailable) | 服務暫時無法使用，請稍後再試。 |

**注意事項／一致性：** 只確認 HTTP 存活，不保證 MySQL、圖片儲存或核心 Transaction 可用；不洩漏設定。

### 12.2 API-30｜GET /health/ready — 必要相依服務可用性

#### 基本資訊

| 項目 | 規格 |
|---|---|
| API ID | API-30 |
| HTTP Method／Endpoint | GET /health/ready |
| 用途 | 必要相依服務可用性。 |
| 角色／歸屬 | 公開最小資訊 |
| 登入 | 不要求既有 Access Session；登入操作另驗證表單帳密。 |
| CSRF | 不需要。 |
| Request Content-Type | 不需 Content-Type；無 Body |
| Response Content-Type | application/json；受保護敏感回應 no-store |
| 需求追蹤 | FRD 8.1.2 API-30；SYS-FR-016。業務條件依下列注意事項。 |

#### Request

**Path Parameters：** 無。

**Query Parameters：**

無。不接受 Query 指派身分、價格或授權。

**Headers：** Accept: application/json。已登入查詢由瀏覽器帶 Cookie；不使用 Query Token。

**Request Body：** 無 Request Body。不要送 {} 或包含控制欄位的 JSON。

**禁止指定／驗證邊界：** 只接受本操作明列的輸入；不得夾帶未定義欄位、Token、操作者、他人身分或任意資料庫欄位。

#### 成功 Response

**200 — 成功；Ready。**


```json
{
  "status": "ready"
}
```

**欄位意義與缺漏：** Ready 的型別與完整欄位依 2.5；以上範例展開所有適用欄位。 nullable 用 null，不以假值補歷史。message／安全說明文字可表達同一業務結果，不增加欄位或權限。

#### 錯誤 Response

| HTTP | Error Code／完整 JSON 範例 | 觸發條件／安全訊息 |
|---|---|---|
| 503 | [E-SERVICE_UNAVAILABLE](#e-service_unavailable) | 服務暫時無法使用，請稍後再試。 |

**503 不可用的 FRD 特例：** 不套一般 detail／code envelope。8.1.2 同列 SERVICE_UNAVAILABLE，但沒有定義如何與此 Body 並存；以下保留明定形狀，不自行加 code，見 13.3。

```json
{
  "status": "not_ready",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

**注意事項／一致性：** 檢查 MySQL 與當前圖片儲存，local 查指定目錄，不因未連 GCS 失敗；GCP 查 GCS。核心交易以受控測試單驗證，健康檢查不持續建單。失敗體依 FRD 特例，見本節。

## 13. API 完整性對照表

### 13.1 API-01～31 的 44 個主要操作

此表逐一列出 Method，不將同一路徑不同 Method 合併成一支。下列章節編號可直接對照各操作的 Request、完整成功 JSON 與主要錯誤表。

| API ID | Method | Endpoint | 本文件章節 | 主要對應需求 |
|---|---|---|---|---|
| API-01 | POST | /auth/register | 3.1 | SYS-FR-001 |
| API-02 | POST | /auth/login | 3.2 | SYS-FR-002 |
| API-03 | POST | /auth/admin/login | 3.3 | SYS-FR-002／013～014 |
| API-04 | GET | /auth/me | 3.4 | SYS-FR-002 |
| API-05 | GET | /auth/csrf | 3.5 | SYS-FR-002／013 |
| API-06 | POST | /auth/refresh-token | 3.6 | SYS-FR-003 |
| API-07 | POST | /auth/logout | 3.7 | SYS-FR-003 |
| API-08 | POST | /users/seller-applications | 4.1 | SYS-FR-001／017 |
| API-08 | GET | /users/seller-applications | 4.2 | SYS-FR-001／017 |
| API-09 | PATCH | /users/seller-applications/{application_id} | 4.3 | SYS-FR-001／017 |
| API-10 | GET | /users/{user_id} | 4.4 | SYS-FR-004／013 |
| API-10 | PUT | /users/{user_id} | 4.5 | SYS-FR-004／013 |
| API-11 | PATCH | /users/{user_id}/activation | 4.6 | SYS-FR-004／017 |
| API-12 | GET | /users/ | 4.7 | SYS-FR-004／013 |
| API-13 | GET | /products | 5.1 | SYS-FR-005 |
| API-13 | GET | /products/{product_id} | 5.2 | SYS-FR-005 |
| API-14 | GET | /products/dashboard | 5.3 | SYS-FR-006 |
| API-15 | POST | /products/ | 5.4 | SYS-FR-006～007 |
| API-15 | PATCH | /products/{product_id} | 5.5 | SYS-FR-006～007 |
| API-15 | DELETE | /products/{product_id} | 5.6 | SYS-FR-006～007 |
| API-16 | POST | /upload/ | 6.1 | SYS-FR-007 |
| API-17 | POST | /upload/cleanup | 6.2 | SYS-FR-019 |
| API-18 | GET | /cart | 7.1 | SYS-FR-008 |
| API-18 | POST | /cart | 7.2 | SYS-FR-008 |
| API-19 | PATCH | /cart/{cart_item_id} | 7.3 | SYS-FR-008 |
| API-19 | DELETE | /cart/{cart_item_id} | 7.4 | SYS-FR-008 |
| API-20 | POST | /orders/ | 8.1 | SYS-FR-009／012／018 |
| API-21 | GET | /orders/user/{user_id} | 8.2 | SYS-FR-010 |
| API-21 | GET | /orders/seller | 8.3 | SYS-FR-010 |
| API-21 | GET | /orders/all | 8.4 | SYS-FR-010 |
| API-22 | GET | /orders/{order_id} | 8.5 | SYS-FR-010／012／015 |
| API-31 | GET | /orders/checkout-result/{checkout_key} | 8.6 | SYS-FR-009～010／013 |
| API-23 | POST | /orders/{order_id}/cancellation-requests | 9.1 | SYS-FR-011 |
| API-23 | GET | /orders/{order_id}/cancellation-requests | 9.2 | SYS-FR-011 |
| API-24 | PATCH | /orders/cancellation-requests/{cancellation_id} | 9.3 | SYS-FR-011／018 |
| API-25 | POST | /orders/{order_id}/special-cancel | 9.4 | SYS-FR-011／018 |
| API-26 | PATCH | /orders/{order_id}/status | 9.5 | SYS-FR-011 |
| API-27 | GET | /order_items/{order_item_id} | 10.1 | SYS-FR-010／012～013 |
| API-27 | GET | /order_items/by_order/{order_id} | 10.2 | SYS-FR-010／012～013 |
| API-27 | GET | /order_items/ | 10.3 | SYS-FR-010／012～013 |
| API-28 | GET | /audit-logs | 11.1 | SYS-FR-015／020 |
| API-29 | POST | /audit-logs/cleanup | 11.2 | SYS-FR-015／020 |
| API-30 | GET | /health | 12.1 | SYS-FR-016 |
| API-30 | GET | /health/ready | 12.2 | SYS-FR-016 |

### 13.2 FRD 條件式保留的 6 個舊相容操作

以下不是新增 Endpoint，也不混入 API-01～31 的 44 個操作。FRD 8.1.2 表後文字允許「若保留」的現有入口，故列出以防遺漏。直接寫明細／刪訂單的成功結果是拒絕異動，不能為了填滿文件而製造成功刪除範例。相容建立會員的目標成功 DTO 未完整定義，保留現況參考並註明未確定，不視為開發可直接定稿的新增契約。

| 現有 Method／Endpoint | 角色／登入／CSRF | Request | 回應與限制 |
|---|---|---|---|
| POST /users/ | Admin，需登入及 CSRF | application/json，沿用 Register／UserCreate；不能建立 Admin／Seller | 沿用 Admin 建 Customer 的業務效果；FRD 未明定此相容入口的目標成功 Status／DTO。既有 Router 是 200 UserRead，不能據此恢復含敏感資料的列表或放寬授權。 |
| DELETE /users/{user_id} | Admin，需登入及 CSRF；user_id 正整數 | 無 Request Body | 既有 200 MessageResponse，效果只停用，等同 activation=false 的安全與審計要求；不硬刪會員。 |
| DELETE /orders/{order_id} | 先驗登入與角色，需 CSRF；order_id 正整數 | 無 Request Body | 409 HISTORY_IMMUTABLE；不刪訂單，不取消，也不退庫存。 |
| POST /order_items/ | 先驗登入與角色，需 CSRF | application/json；既有 OrderItemCreate 見下例；不可藉此正常建單 | 409 HISTORY_IMMUTABLE；不新增成交明細。 |
| PATCH /order_items/{order_item_id} | 先驗登入與角色，需 CSRF；ID 正整數 | application/json；既有 OrderItemCreate 見下例 | 409 HISTORY_IMMUTABLE；不改價量、歸屬或訂單。 |
| DELETE /order_items/{order_item_id} | 先驗登入與角色，需 CSRF；ID 正整數 | 無 Request Body | 409 HISTORY_IMMUTABLE；不刪明細、庫存證據或歷史。 |

四個 HISTORY_IMMUTABLE 相容操作不能回 2xx 成功異動；未登入／無權角色先依 AUTH_INVALID／ROLE_FORBIDDEN 拒絕，輸入不合法依安全 422 處理。FRD 未列各舊寫入入口的完整角色矩陣及錯誤優先順序，不能假設任意有效角色都會走到 409。

POST /users/ 的既有輸入範例（只作保留入口參考，與 API-01 同樣固定 Customer）：

```json
{
  "username": "demo_created_customer",
  "email": "created@example.com",
  "password": "demo-only-password",
  "phone": "0900000000",
  "address": "虛構會員地址",
  "role_id": 3
}
```

既有 200 UserRead 的安全欄位形狀如下，**只是目前程式參考，FRD 尚未指定此入口的目標成功 DTO**，不可與已定義的 API-12 摘要列表混用：

```json
{
  "user_id": 11,
  "username": "demo_created_customer",
  "email": "created@example.com",
  "phone": "0900000000",
  "address": "虛構會員地址",
  "role_id": 3,
  "is_active": true,
  "created_at": "2026-12-07T02:00:00Z"
}
```

DELETE /users/11 的既有成功範例：

```json
{
  "message": "會員已停用，所有 Session 已撤銷"
}
```

既有 POST／PATCH 明細輸入為 OrderItemCreate：order_id:int、product_id:int或null、quantity 正數、price 非負 Decimal。目標禁止此入口寫入，所以範例不構成允許直接指定成交價：

```json
{
  "order_id": 301,
  "product_id": 40,
  "quantity": 2,
  "price": "250.00"
}
```

DELETE /orders/301、POST /order_items/、PATCH /order_items/700、DELETE /order_items/700 通過前置檢查後的拒絕範例相同：

```json
{
  "detail": "歷史訂單與明細不允許直接修改或刪除",
  "code": "HISTORY_IMMUTABLE",
  "request_id": "00000000-0000-4000-8000-000000000009"
}
```

相容 API 的主要其他錯誤引用 2.4：AUTH_INVALID、ROLE_FORBIDDEN、CSRF_REJECTED、INVALID_INPUT；會員相容操作另有 ACCOUNT_CONFLICT／RESOURCE_NOT_FOUND／AUDIT_UNAVAILABLE 的適用前提，但 FRD 未逐入口指定完整映射，不自行固定。

### 13.3 原規格缺口與適用邊界

以下只記錄來源未完全定義或並存的差異，不新增決策、Endpoint、Error Code 或技術機制。既定業務安全規則仍有效，未確定的線路格式不能用範例自行取代核准。

| 來源位置 | 具體問題與本文件處理 | 開發／測試影響 |
|---|---|---|
| FRD 1.3；SRS Chapter 3、FR-004／006 | REV-02／04／07／08 的 Admin 商品／會員修改範圍，與 SRS 較廣描述仍待核准澄清。本文件保留原標示。 | 相關角色預期是 FRD 目標方向，不能宣稱 SRS 已完全一致。 |
| FRD 8.1.1 PublicProduct／ProductCreate、4.1 | 「既有咖啡規格」並未逐欄定義目標 Response；2.5 展開既有 Schema／Model 欄位並標示來源。moisture_content 非 null 序列化、sub_images=null 的目標處理、sales_count 是否保留，尚無完整目標契約。 | 範例不帶 owner_email，也不自行增加 sales_count；可選值採 null。不能將現有 DTO 全部欄位直接放入目標。 |
| FRD 8.1.1／API-15 | 成功寫「商品 DTO」，未明列 POST／PATCH 的專用 DTO。4.1 要求公開與管理 DTO 分開，8.1.2 管理列表卻列 PublicProduct；下架管理圖片欄位與公開 URL 隱藏範圍需區分。 | 本文件只展示已列必要欄位的商品形狀，不增加管理個資。公開列表／詳情不得回下架商品；管理範例不能拿來放寬公開讀取。 |
| FRD 4.1／8.1.1 圖片資產 | 上傳回 image_id／image_url；商品欄位沿用 main_image／sub_images URL，但未完整說明客戶端是否另送資產 ID。 | 範例只使用既有圖片欄位及受控 URL，不新增 image_ids Body；後端仍必須驗證本商品 ready 資產。 |
| FRD 8.1.1 CartItemView | product 摘要是「至少」必要欄位，ineligible_code 的完整字串集合、失效商品摘要是否可 null 未明定。 | 只示範合法品項及 ineligible_code=null，不能自行新增 self／invalid 等協定值。 |
| FRD 8.1.1 CartAdd | Schema 表僅列數量範圍，既有程式可省略 quantity 預設 1。 | 本文件範例明確傳 quantity，未將既有預設冒充新核准政策。 |
| FRD 8.1.1 OrderSummary／9 | allowed_actions:string[] 未有完整字串集合；範例只明示 request_cancellation。 | 本文件保留空集合或該既有字串，不自行新增其他 action 代碼。 |
| FRD 8.1.1 LoginResult、9 | redirect_to 必須固定映射；管理是 /admin，前台路由表有 /home，但逐入口完整映射未以 enum 定義。 | 前台範例使用既有 /home，Admin 用 /admin，不接受任意外部 URL；不得用範例新增開放導向。 |
| FRD 8.1.1 分頁、API-13、現有 products Router | 通則預設 limit=25，現有 products Router 是 20；sort_by_sales 與 created_at／主鍵排序的優先順序未明定。 | 目標範例採 25 並列現況差異，不自行選定銷量排序 tie-break 細節。 |
| FRD 8.1.2 API-18／19／23／27 | 複合列未逐 Method 分配所有主要錯誤；如加車自購／庫存錯誤不代表 GET cart 遇舊品項就失敗。API-23 GET 的舊混合單查閱與取消禁用要分開。API-27 既有 Admin 全域明細是裸陣列。 | 本文件保留各操作本意，不將寫入錯誤機械套用 GET；既有全域明細沿用陣列，不能臆造新分頁。 |
| FRD 8.1.2 API-30、8.1.3 | Ready 不可用明列 {status:not_ready,request_id}，同列又有 SERVICE_UNAVAILABLE，與一般 {detail,code,request_id} 並存。 | 保留明定的 Ready Body 並明示例外，不自行補 code 或改成一般 envelope。 |
| FRD 8.1.2／8.1.3 | 429、通用 500／502、部分儲存／環境／非法價格分支未定義逐 Endpoint 的 Error Code；CHECKOUT_FAILED 只適用已確認未提交的結帳失敗。 | 只使用 FRD 已命名的錯誤碼，不能自行指定新 code，也不能將 Commit 不明寫成肯定 Rollback。 |
| FRD 8.1.2 表後相容說明 | 保留舊入口為條件式，POST /users/ 沒有完整目標成功 Status／DTO；直接寫明細的角色矩陣與錯誤優先序也未逐項定義。 | 13.2 保留現況參考，不新增 API ID 或宣稱相容契約已完全定稿。 |
| FRD 4.1／10.4 | 已解除引用／替換的圖片至少等待 30 天；未曾引用或上傳失敗資產的清理條件、部分工程尺寸設定仍未完整定義。 | 不將程式現有 7 天等待或像素預設當成核准政策；實刪仍受權限、引用、環境、保全及開關限制。 |

### 13.4 安全與一致性檢查清單

- API-01～31 共 31 個 ID、44 個主要 HTTP 操作均分開撰寫；相容操作 6 個另列。
- 每個主要操作有角色、登入／CSRF、Content-Type、Path／Query／Body、欄位表或明確「無 Request Body」、完整成功範例及錯誤引用。
- 所有例子為虛構資料；不含完整 Token、Cookie、密碼雜湊、SQL、實際憑證或未授權 ORM 關聯。註冊／登入的示意密碼僅存在輸入，不能進日誌／回應。
- Seller 列表無 recipient，詳細完整讀取先 Audit；終止即遮罩，逾期或 cleared 不回三欄原值，舊缺漏不從 Users 補回。
- 金額、數量、小計／總額一致；新的成功建單只含一個 Seller，舊混合資料只在授權歷史查詢出現。
- 取消申請／拒絕不退庫存；同意或特殊取消依可信扣減證據只退一次。待審禁出貨、Admin 非一般對方、已出貨不適用取消。
- 原始 FRD／SRS 不修改；本文件只展開目標 API，不表示已執行功能、安全、效能或資料庫測試。
