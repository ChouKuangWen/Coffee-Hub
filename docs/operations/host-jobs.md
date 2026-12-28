# Host 維護任務

此入口沿用既有 Service，不會安裝 Windows 工作排程，也不會開啟刪除或備份開關。
正式啟用前須確認帳號、每日／每月時間、異裝置目的地、金鑰供應、補試間隔、通知及睡眠／關機處置。

## 一次性呼叫

```powershell
& backend/scripts/host_job.ps1 -JobId daily-backup -ScheduledAt '<核准的含時區時間>' -Python '<venv/python.exe>'
```

預設預覽；核准後才加 `-Apply`。以 `-CheckMissed` 檢查指定時段是否漏跑。
排程帳號透過受控環境提供既有備份／清理設定，不將金鑰、Cookie 或連線密碼放入參數或任務 XML。
`COFFEEHUB_HOST_JOBS_APPROVED_SCOPE` 是 Host 受控 JSON，其範例如下；時間僅為格式範例，不是正式排程政策：

```json
{
  "approval_ref": "<人工核准編號>",
  "environment": "test",
  "compose_project": "<核准專案>",
  "record_root": "<已建立且限制權限的絕對目錄>",
  "jobs": {
    "daily-backup": {
      "type": "backup",
      "apply_approved": false,
      "slots": {"2026-12-22T01:00:00+00:00": "2026-12-22T02:00:00+00:00"}
    }
  }
}
```

`slots` 必須由核准的 Host 設定提供。逾期時標記 MISSED，不補記當日成功。
可用類型：`backup`、`restore-drill`、`backup-retention`、`recipients`、`audit`、`images`。
每次均先核對既有備份來源及 Compose／MySQL／圖片身分；不合格目的地不替換成其他磁碟。
重試交由既有備份 Service 管理，最多三次，每次重新驗證；`retry_delay` 必須明確設定。

收件任務另需 `database`、`through_id`，可指定 `cursor`、`limit`、`scan_limit`。
游標與環境、範圍及預覽／實際模式綁定。若仍有下一批，結果為 FAILED 並要求受控續跑，不假稱清理完成。
Audit／圖片任務透過既有 HTTPS Admin API，環境提供 `COFFEEHUB_HOST_ADMIN_ORIGIN`、
`COFFEEHUB_HOST_ADMIN_COOKIE`、`COFFEEHUB_HOST_CSRF_TOKEN`。Session 失效即拒絕，不建立排程專用身分。
Host 核准設定還須以 `admin_origin` 明列相同的 HTTPS 來源；不一致時不傳送憑證。
收件任務的獨立連線、資料庫與核准身分必須等於 Host 已驗證的來源，不得混用另一環境的清理設定。
目前沒有無人值守取得 Admin 授權的方案。這兩類任務僅供操作人員在場、提供既有短效合法 Session／CSRF 時手動執行，
並須明確加入 `-ManualAdminSession`（Python 為 `--manual-admin-session`）；此參數不會賦予權限，也不會跳過後端驗證。
不得將瀏覽器 Cookie 匯出檔、長期 Admin Token 或密碼保存為排程憑證；環境中的短效憑證用完即清除。
缺少手動確認時直接 BLOCKED。正式無人值守 Audit／圖片清理仍是 NOT RUN，不能將手動預覽能力當作自動排程已完成。
開關未啟用不會刪除資料；未確認自動授權時維持手動受控操作。

還原演練另需 `artifact`、`confirm_database`，並保留既有隔離目標、隱私保全及驗證帳號設定。
預覽不是還原成功。實際還原僅在既有 Schema、圖片、庫存、個資、Session 及核心 API 檢查成功後才可解除封鎖。
尚需核准的還原預覽回 BLOCKED 與非零退出碼，不記為 SUCCESS。
是否能安全對外恢復仍需人工結論；本工具不宣稱候選 RTO／RPO 已達標。

## Windows 工作排程設定範例

在工作排程器選「建立工作」，以核准的最小權限帳號執行，動作使用 `powershell.exe`：

```text
-NoProfile -NonInteractive -File "<repo>\backend\scripts\host_job.ps1" -JobId "daily-backup" -ScheduledAt "<核准時段>" -Python "<venv>\Scripts\python.exe" -Apply
```

每日備份及每月演練的觸發時間另行核准；每次呼叫須對應正確的時段，不可永久重用同一時間。
正式重複任務省略 `-ScheduledAt` 時，入口只選取目前唯一有效的核准時段；沒有時段或時段重疊即拒絕。
核准設定最多保留 400 個時段，須由 Host 管理程序定期更新，不能由程式自行猜測每日時間。
`-CheckMissed` 省略時間時，每次記錄最早一筆尚未記錄的逾期時段；可受控重跑檢查其餘時段。
任務設定禁止重疊，關閉排程器額外的自動重試，避免與 Service 的兩次補試疊加。
另外安排獨立漏跑檢查；主機關機期間無法即時告警，開機後必須檢查原時段，不能將補跑當成原時段成功。
本次不執行 Register-ScheduledTask，也未安裝正式工作。

## 結果與故障處理

退出碼：SUCCESS=0、FAILED=1、BLOCKED=2、UNKNOWN=3、MISSED=4。
每次建立安全 JSON 紀錄，包含時段、run_id、嘗試數、狀態、資料點及告警；不包含 SQL、路徑或憑證。
沒有正式通知通道時，紀錄 `notification_delivery: NOT RUN`。寫入告警不代表已送達管理者。
預覽成功的紀錄有 `dry_run: true`，不可作為每日備份或每月還原完成證據。

全域 `active.lock` 保護不同任務競爭。時段先持久化為 UNKNOWN，再執行作業，避免崩潰後自動重送。
程序中斷留下的鎖與 UNKNOWN 時段須先核對程序、維護狀態及原備份結果，經人工確認才可處理。
不得只因鎖很舊就刪除；不能用新時段掩蓋原失敗。維護恢復沿用 `backup_restore.py recover` 的核准與存活檢查。
保留原紀錄，以新核准時段執行後續作業。正式異裝置、通知送達及正式排程仍待實際驗收。
