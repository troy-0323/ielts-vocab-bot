# IELTS 語塊推播 Bot（Telegram）

每天 09:00–16:00（台北時間）每小時推一個寫作／口說用語塊，21:00 推複習，週日晚上推週報。
每則先給語塊＋中文意思，再給一題例句填空（答案藏在遮罩裡）；晚上複習是打亂順序的填空。
直接「回覆」單字訊息造句，bot 會先只標出問題讓你自己改，第二次才給參考版本。

**全部免費**：GitHub Actions（私人 repo 每月含 $12 額度，約 2,000 分鐘；這個 bot 一個月用不到一半）＋ Gemini API 免費方案。

## 你要做的設定（約 10 分鐘）

### 1. 用 BotFather 建立 bot（手機 Telegram）
1. 搜尋 **@BotFather**（認明藍色勾勾），按 Start。
2. 傳 `/newbot`。
3. 取名字（顯示名稱，隨便取，例如 `Troy IELTS Coach`）。
4. 取 username，必須以 `bot` 結尾，例如 `troy_ielts_chunk_bot`。
5. BotFather 會回一串 **token**（長得像 `123456789:AAH...`）。**這串等於密碼，不要貼給任何人，也不要貼在聊天裡**，下一步直接貼進 GitHub。
6. 打開你剛建的 bot，按 **Start**（不按的話 bot 沒辦法主動傳訊息給你）。

### 2. 拿 Gemini API key（造句回饋用，可之後再做）
1. 到 <https://aistudio.google.com/apikey> 用 Google 帳號登入 → Create API key。
2. 注意：免費方案的內容會被 Google 用來改善產品（官方定價頁寫明）。你傳的只是練習句子，我覺得可以接受，但你要知道。
3. 不設也能用：bot 照樣推播，只是造句會先記錄起來，週報時再看。

### 3. 把三個 secret 放進 GitHub repo
repo 頁面 → **Settings → Secrets and variables → Actions → New repository secret**：

| Name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | 第 1 步的 token |
| `GEMINI_API_KEY` | 第 2 步的 key（可先略過） |
| `TELEGRAM_CHAT_ID` | 第 4 步拿到的數字 |

### 4. 取得 chat id
1. 先只放 `TELEGRAM_BOT_TOKEN`。
2. 在 Telegram 對你的 bot 傳 `/start`。
3. repo → **Actions → vocab-tick → Run workflow**。
4. bot 會回你「你的 chat id 是 123456789」，把它存成 `TELEGRAM_CHAT_ID`。
5. 再按一次 Run workflow，就會收到第一個語塊（如果現在在 09–16 點之間）。

之後就全自動了。

## 使用方式
- **回覆**單字訊息造句 → 先標錯（不給答案）→ 你改好再回覆 → 給參考版本
- `/ans` 直接看上一句的參考版本
- `/quiz` 隨機抽一個「學過但還沒用出來」的語塊
- `/next` 多推一個新的
- `/stats` 看「學過 vs 真的用出來」

## 已知限制（照實說）
- **不是即時**：bot 每 30 分鐘醒來一次，所以造句回饋最慢要等 30 分鐘左右；GitHub 排程在尖峰時段還可能再晚幾分鐘。想要秒回，之後可以搬到 Cloudflare Workers（也免費，但要多註冊一個帳號）。
- 題庫目前 121 個語塊，每天 8 個約 15 天推完。推完會改推複習，題庫要再擴充。
- 「造句對不對」是 AI 判斷，不是考官評分。它只負責抓文法、搭配、用法，不給 band 分數。

## 調整
- 推播時段／數量：改 `config.json` 的 `push_hours`（例如開學後改成 `[12, 18, 20]`）
- 複習時間：`review_hour`
- 題庫：`data/chunks.json`

## 資料（給桌面練習 App 同步用）
`data/state.json` 的 `items`：每個語塊 id → `status`
- `sent`：學過但還沒用出來
- `tried`：造過句但還沒完全正確
- `used`：至少一次正確用出來
- `attempts`：每次造句原文、時間、批改結果
