# 每日市場摘要(自動更新網站)

台股 + 美股的每日收盤摘要,用 GitHub 免費託管、每天自動更新。

## 檔案說明

| 檔案 | 用途 |
|---|---|
| `index.html` | 網頁本體(讀取 `data.js` 顯示) |
| `data.js` | 資料檔,由排程自動覆寫 |
| `watchlist.json` | 你的自選股清單,可自行修改 |
| `scripts/update.py` | 抓資料的程式(只用 Python 內建功能) |
| `.github/workflows/update.yml` | 自動排程設定 |

## 「科技研究」分頁

三個族群各 4 檔(工業電腦、半導體與先進製程、載板),每檔有最近財報、市場預期、觀察與風險,以及資料來源連結。

- **每天自動更新的部分(官方資料):** 收盤價與漲跌、最新月營收年增率、證交所公告的最新單季 EPS。
- **定期更新的部分(`research.js`):** 財報重點、法人目標價與預期等文字分析。這些來自新聞與法說會整理,沒有免費官方介面,所以需要重新搜尋後更換 `research.js` 檔案,建議每週或每季財報公布後更新一次。更新方式:把新版 `research.js` 在 GitHub 網頁上覆蓋上傳即可。
- 想換標的:修改 `watchlist.json` 的 `research` 清單(代號),並請 Claude 重新整理對應的 `research.js` 內容。
- 月營收與 EPS 使用證交所 OpenAPI(t187ap05_L、t187ap14_L)。這兩個欄位名稱在第一次實際執行前未經過測試;若頁面上沒有顯示,到 Actions 執行紀錄或網頁底部的警告看錯誤訊息,貼給 Claude 修正。

## 架設步驟(在電腦上操作)

1. 到 https://github.com 註冊帳號並登入(免費)。
2. 右上角「+」→「New repository」。名稱填 `market-daily`,選 **Public**(免費版的 GitHub Pages 需要公開),按「Create repository」。
3. 在新 repo 頁面點「uploading an existing file」,把這個資料夾裡**所有檔案和資料夾**拖進去(包含 `.github` 資料夾;Mac 看不到點開頭的資料夾時,按 Cmd+Shift+. 顯示隱藏檔),按「Commit changes」。
4. 開啟自動寫入權限:Settings → Actions → General → 最下方 Workflow permissions → 選 **Read and write permissions** → Save。
5. 開啟網站:Settings → Pages → Source 選「Deploy from a branch」→ Branch 選 `main`、資料夾 `/ (root)` → Save。
6. 先手動跑一次:上方「Actions」分頁 → 左側「Update market data」→ 右邊「Run workflow」。約 1 分鐘後完成,`data.js` 會被更新成真實資料。
7. 網址:`https://你的帳號.github.io/market-daily/`(Pages 第一次部署需等 1–3 分鐘)。

之後每個平日會自動更新三次(台灣時間約 15:30、18:30、隔天 06:30)。

## 在自己電腦上先試跑(選用)

需要已安裝 Python 3:

```
python scripts/update.py
python -m http.server 8000
```

然後用瀏覽器開 http://localhost:8000 。(直接雙擊 index.html 也能開,只是看不到最新資料以外的差別。)

## 修改自選股

編輯 `watchlist.json`:台股用 4 碼代號,美股用英文代號。在 GitHub 網頁上點檔案再按鉛筆圖示即可編輯,存檔後下一次排程就會生效。

## 注意事項

- 資料是收盤後或延遲資料,不是即時行情。
- 美股來源 Yahoo 為非官方介面,偶爾會失敗;程式會改用 Stooq,仍失敗時網頁會保留上次數字並顯示警告。
- 如果 repo 超過 60 天沒有任何活動,GitHub 會暫停排程;網站有自動提交資料時通常不會發生,若被暫停,到 Actions 頁面按一下啟用即可。
- 國定假日休市時,資料會維持前一個交易日。
- 本站不構成投資建議。
