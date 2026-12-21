# LINE OA × AI 聊天機器人（本機 MVP）

Azure Functions（Python）版的 LINE webhook 伺服器，先在自己電腦上跑，之後可以直接部署到 Azure。

```
LINE ──► POST /api/callback  驗簽 → 丟進佇列 → 立刻回 200（LINE 要求快速回應）
                │
                ▼  佇列 line-events
           line_worker       Loading 動畫 → 讀對話紀錄 → 呼叫 AI → Reply（免費，不扣則數）
```

本機用 **Azurite** 模擬 Azure 的 Queue / Table Storage，不需要 Azure 訂閱。

---

## 專案內容

```
function_app.py           Functions 進入點：webhook、佇列處理、健康檢查
bot/
  config.py               讀取設定（local.settings.json / Azure App Settings）
  webhook.py              X-Line-Signature 驗簽、篩選事件
  worker.py               主要流程：去重、指令、AI、回覆
  ai.py                   AI 供應商（echo / anthropic / openai 相容）
  line_api.py             LINE API：reply、push、loading 動畫（含 DRY RUN 模式）
  safety.py               緊急關鍵字：不經 AI，直接回 119 / 1925 固定訊息
  store.py                Table Storage：對話記憶、事件去重
  textutil.py             去除 Markdown、切成 LINE 可接受的長度
prompts/
  system_prompt.txt       AI 的角色與規則（改這裡就能調整回答風格）
  knowledge.sample.txt    知識資料範例；改名為 knowledge.txt 才會生效
  safety_keywords.txt     緊急關鍵字清單（心理危機、醫療緊急）
  safety_messages.txt     關鍵字觸發時的固定回覆
tools/
  send_test_event.py      模擬 LINE 送 webhook（不需要 LINE 帳號）
  ask.py                  直接測試 AI 回答；可跑題庫並輸出 CSV
  questions_sample.txt    測試題庫範例
tests/                    自動化測試（pytest）
host.json                 Functions 設定（佇列輪詢間隔已調短為 2 秒）
local.settings.sample.json  設定範本，複製成 local.settings.json 使用
```

分三個階段進行，每一階段都能獨立驗證：

| 階段 | 需要什麼 | 驗證什麼 |
|---|---|---|
| A. 純本機 | 不需要 LINE、不需要 AI 金鑰 | 整條流程跑得通 |
| B. 接上 LINE | Channel secret、access token | 手機傳訊息能收到回覆 |
| C. 換成真的 AI | AI 的 API key | 回答品質、速度、成本 |

---

## 事前安裝（只要做一次）

1. **Python 3.12**：https://www.python.org/downloads/
   安裝時勾選「Add python.exe to PATH」。之後部署到 Azure 時也選 3.12，兩邊一致比較不會出問題。
2. **Azure Functions Core Tools v4**：
   ```powershell
   winget install Microsoft.Azure.FunctionsCoreTools
   ```
   重開 PowerShell 後確認：`func --version` 顯示 4.x。
3. **VS Code** 與擴充套件 Azurite、Azure Functions、Python。打開專案資料夾時 VS Code 會建議安裝。
   Azurite 擴充套件在 VS Code 裡執行，不需要另外安裝 Node.js。

> **電腦有開 Smart App Control（智慧型應用程式控制）時**：它會擋下沒有簽章的 `pip.exe`、`pytest.exe` 等檔案，
> 所以本文件的指令都透過 `python -m ...` 執行（`python.exe` 本身有簽章）。
> 被擋時可到「Windows 安全性 → 病毒與威脅防護 → 保護記錄」查看是哪個檔案。

---

## 階段 A：純本機跑起來

在專案資料夾開 PowerShell：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
copy local.settings.sample.json local.settings.json
```

> 如果 `Activate.ps1` 被擋（「已停用指令碼執行」），先執行一次：
> `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`
> 還是不行的話，改在每個新視窗執行 `$env:PATH = "$PWD\.venv\Scripts;$env:PATH"`，效果相同。

**先啟動 Azurite**：用 VS Code 打開專案資料夾，按 `Ctrl+Shift+P`，執行「Azurite: Start」。

接著開兩個 PowerShell 視窗（可用 VS Code 內建終端機），都要先執行 `.\.venv\Scripts\Activate.ps1`：

**視窗 1：啟動 Functions**
```powershell
func start
```
看到 `line_callback`、`line_worker`、`health` 三個函式就代表成功。

**視窗 2：送測試訊息**
```powershell
python tools/send_test_event.py "你好"
python tools/send_test_event.py "第二句"     # 回覆會顯示「記得的前文：1 輪」
python tools/send_test_event.py "/myid"
python tools/send_test_event.py "重新開始"
python tools/send_test_event.py --sticker     # 非文字訊息
python tools/send_test_event.py --verify      # 模擬 LINE 後台的 Verify 按鈕
python tools/send_test_event.py --bad-signature "x"   # 應該回 401
```

回覆內容會出現在**視窗 1** 的 log，例如：

```
[DRY RUN] reply (1 則):
（測試模式）你說：你好
目前記得的前文：0 輪
done event=01TEST... outcome=answered queue_delay=1.20s total_since_event=1.25s
```

瀏覽器打開 http://localhost:7071/api/health 可以看目前的模式和設定警告。

跑自動化測試：`python -m pytest`

---

## 階段 B：接上真的 LINE

### 1. 填入 LINE 的金鑰

到 [LINE Developers Console](https://developers.line.biz/console/) 打開你的 Messaging API channel：

- **Basic settings** 分頁 → Channel secret
- **Messaging API** 分頁最下方 → Channel access token (long-lived) → Issue

編輯 `local.settings.json`：

```json
"LINE_CHANNEL_SECRET": "（貼上 Channel secret）",
"LINE_CHANNEL_ACCESS_TOKEN": "（貼上 access token）",
"LINE_DRY_RUN": "false",
```

> `local.settings.json` 已列在 `.gitignore`，不會被 git 上傳。請不要把金鑰寫進其他檔案。

改完設定要**重新啟動 `func start`**（Ctrl+C 再執行一次），設定只在啟動時讀取。

### 2. 讓 LINE 連得到你的電腦

LINE 只能呼叫公開的 HTTPS 網址，用 Dev Tunnels 把本機的 7071 埠暴露出去（擇一）：

```powershell
# Dev Tunnels（用 Microsoft 或 GitHub 帳號登入）
winget install Microsoft.devtunnel
devtunnel user login
devtunnel host -p 7071 --allow-anonymous

# 或 ngrok
ngrok http 7071
```

複製畫面上的 `https://...` 網址，後面加上 `/api/callback`，例如：
`https://abcd1234-7071.asse.devtunnels.ms/api/callback`

> 上面的指令每次重開網址都會變。想固定網址可以改用：
> `devtunnel create linebot --allow-anonymous`、`devtunnel port create linebot -p 7071`、之後每次用 `devtunnel host linebot` 啟動。

### 3. 設定 LINE 後台

**LINE Developers Console → Messaging API 分頁**
1. Webhook URL 填入上面的網址 → Update
2. 按 **Verify**，應該顯示 Success（失敗請看最後的疑難排解）
3. 打開 **Use webhook**

**LINE Official Account Manager → 設定 → 回應設定**
- 關閉「自動回應訊息」，否則會跟 AI 同時回覆
- 確認 Webhook 是開啟的

### 4. 用手機測試

用手機加入官方帳號好友，傳一句話。目前還是 echo 模式，會收到「（測試模式）你說：…」。

建議先傳 `/myid` 取得自己的 userId，填進 `ALLOWED_USER_IDS`（多人用逗號分隔），限定只有測試者能使用：

```json
"ALLOWED_USER_IDS": "Uxxxxxxxx,Uyyyyyyyy",
```

---

## 階段 C：換成真正的 AI

在 `local.settings.json` 選一種：

**Anthropic（Claude）**
```json
"AI_PROVIDER": "anthropic",
"AI_API_KEY": "（你的 API key）",
"AI_MODEL": "",
```
`AI_MODEL` 留空會用 `claude-haiku-5-5`（速度最快、最便宜）。

**OpenAI 或其他 OpenAI 相容的服務**
```json
"AI_PROVIDER": "openai",
"AI_API_KEY": "（你的 API key）",
"AI_MODEL": "（必填，例如該服務的模型名稱）",
"AI_BASE_URL": "",
```
`AI_BASE_URL` 留空是 OpenAI；其他相容服務填它的網址（到 `/v1` 為止）。
如果服務回錯說不認得 `max_completion_tokens`，把 `AI_TOKEN_PARAM` 改成 `max_tokens`，或留空不送。

**OpenRouter**：`AI_BASE_URL` 填 `https://openrouter.ai/api/v1`，`AI_MODEL` 從 openrouter.ai/models 複製模型 ID。

> **推理型模型（reasoning model）要注意**：這類模型會先「思考」再回答，思考也會用掉 `AI_MAX_TOKENS` 的額度。
> 額度太小時，回覆會中途斷掉，甚至完全沒有內容。建議：
> - `AI_MAX_TOKENS` 設 `3000` 左右（回答長度由提示詞控制在 300 字內，不會因此變長）
> - `AI_REASONING_EFFORT` 設 `low`；還是不穩可以改 `none`（關閉推理，回得較快但可能較不周延）

> 測試時請先在 AI 供應商的後台設定**用量上限**，並且只用假資料測試，不要輸入真實個資。

### 調整回答內容

- `prompts/system_prompt.txt`：角色、語氣、規則
- `prompts/knowledge.txt`：診所審核過的衛教資料（格式見 `knowledge.sample.txt`）。問題相關時 AI 以這裡為準；沒涵蓋的主題仍提供一般衛教資訊。`#` 開頭的行是備註，不會傳給 AI

改完要重新啟動 `func start`。

### 不經過 LINE，直接測 AI

```powershell
python tools/ask.py                                   # 互動對話，/reset 清除前文
python tools/ask.py --file tools/questions_sample.txt # 跑整份題庫
```

題庫模式會輸出 `results_日期時間.csv`（Excel 可直接開），包含每題的回答、秒數、字數，以及：

- `source`：`ai`、`ai_truncated`（AI 回覆被截斷）、`safety_crisis` / `safety_emergency`（關鍵字固定回覆）、`error`
- `finish_reason`、`output_tokens`、`reasoning_tokens`：判斷回覆是否因額度不足而中斷

換模型或改 prompt 之後用同一份題庫比較。免費模型有每分鐘次數限制，可以加 `--delay 4` 讓每題間隔 4 秒。

---

## 設定一覽（local.settings.json）

| 設定 | 預設 | 說明 |
|---|---|---|
| `LINE_CHANNEL_SECRET` | 範例值 | 驗證 webhook 簽章用 |
| `LINE_CHANNEL_ACCESS_TOKEN` | 空 | 呼叫 LINE API 用 |
| `LINE_DRY_RUN` | `true` | `true` 時不呼叫 LINE，回覆只印在 log |
| `AI_PROVIDER` | `echo` | `echo` / `anthropic` / `openai` |
| `AI_API_KEY` | 空 | AI 的 API key |
| `AI_MODEL` | 空 | 模型名稱；anthropic 留空用預設 |
| `AI_BASE_URL` | 空 | 自訂 API 網址 |
| `AI_MAX_TOKENS` | `800` | AI 單次輸出上限（含推理）；推理型模型建議 `3000` |
| `AI_TOKEN_PARAM` | `max_completion_tokens` | 僅 openai：上限參數名稱 |
| `AI_REASONING_EFFORT` | 空 | 僅 openai：推理強度 `none` / `minimal` / `low` / `medium` / `high`；空白用模型預設 |
| `AI_TIMEOUT_SECONDS` | `40` | AI 逾時秒數，含重試的總時間（reply token 約 1 分鐘失效，別設太長） |
| `AI_RETRIES` | `1` | 空回覆、429、5xx 時重試幾次；剩餘時間不到 8 秒就不重試 |
| `SAFETY_KEYWORDS` | `true` | 緊急關鍵字固定回覆；建議保持開啟 |
| `HISTORY_TURNS` | `6` | 記住最近幾輪對話；`0` 為單輪、不儲存 |
| `HISTORY_TTL_HOURS` | `24` | 超過幾小時沒互動就視為新對話 |
| `MAX_INPUT_CHARS` | `1000` | 使用者訊息字數上限 |
| `ALLOWED_USER_IDS` | 空 | 允許使用的 userId；空白表示不限制 |
| `LOADING_SECONDS` | `30` | Loading 動畫秒數（5–60） |
| `PUSH_FALLBACK` | `false` | Reply 失敗時改用 Push（**會扣訊息則數**） |
| `STATE_STORAGE_CONNECTION` | 空 | 對話紀錄用的儲存體；空白時沿用 `AzureWebJobsStorage` |

### 內建指令

| 傳送 | 效果 |
|---|---|
| `/myid` | 回傳你的 userId（不在允許清單內也能用） |
| `重新開始` 或 `/reset` | 清除對話紀錄 |

### 緊急關鍵字保險

提示詞只能降低風險，AI 不一定每次都照做。所以訊息符合 `prompts/safety_keywords.txt` 的關鍵字時，程式**不呼叫 AI**，直接回 `prompts/safety_messages.txt` 裡的固定訊息：

| 類型 | 例子 | 回覆 |
|---|---|---|
| 心理危機 `[crisis]` | 想死、不想活、自殺、傷害自己 | 關心安全、安心專線 1925、119 |
| 醫療緊急 `[emergency]` | 胸口很痛、喘不過氣、一邊手沒力、講話不清楚 | 立即撥打 119 或就近急診 |

- 這項檢查在白名單和字數限制之前，所以任何人傳這類訊息都會收到固定回覆。
- 為了減少誤判，醫療緊急有「排除詞」：例如「胸痛的原因有哪些」有「原因」，會交給 AI 回答衛教內容。但出現「突然」「現在」「怎麼辦」等急迫詞時，仍然回 119 訊息。
- 醫療緊急的固定訊息會請使用者回覆「只是想了解」。因為有對話記憶，AI 會接著回答前一則的衛教問題。
- 心理危機一律優先，不受排除詞影響（例如「自殺防治」也會回 1925 訊息）。
- 關鍵字比對很粗略，一定會有誤判和漏判。請用題庫測試，並請醫師或衛教人員審核清單與固定訊息的內容。改完要重新啟動 `func start`。
- log 只記錄觸發的類型（`safety keyword matched: kind=crisis`），不記錄訊息內容。

---

## MVP 要觀察的數字

每則訊息處理完，log 會有一行：

```
AI openai answered in 3.42s (history 4 msgs, finish=stop, output=412 tokens, reasoning=180, attempts=1)
done event=... outcome=answered queue_delay=1.10s total_since_event=4.80s
```

- `answered in`：AI 回應時間
- `total_since_event`：從使用者送出到回覆的總時間。必須遠低於 60 秒，否則 reply token 會失效
- `outcome`：`answered`、`ai_error`、`duplicate`、`not_allowed` 等

隱私方面：log 不記錄使用者訊息內容（DRY RUN 模式才會印出回覆）。但最近幾輪對話會存在 Table Storage，本機是在 `.azurite` 資料夾，測試請用假資料。

---

## 目前刻意不做的事

- 只處理一對一聊天的文字訊息；群組不回應，貼圖、圖片回固定訊息
- 沒有轉真人客服的機制
- 沒有每位使用者的頻率限制
- 事件去重紀錄（ProcessedEvents）不會自動清除
- 對話紀錄過期後只是不再讀取，下次對話時覆蓋，不會主動刪除

---

## 之後部署到 Azure

1. 建立 Function App：**Flex Consumption**、Linux、Python 3.12，區域選 Japan East 或 East Asia（先確認該區域支援 Flex Consumption）
2. App Settings：把 `local.settings.json` 的 `Values` 搬過去，`AzureWebJobsStorage` 和 `FUNCTIONS_WORKER_RUNTIME` 除外（Azure 會自己設定）
3. 部署（擇一）：VS Code 的 Azure Functions「Deploy to Function App」，或
   ```powershell
   func azure functionapp publish <你的 Function App 名稱>
   ```
4. LINE Webhook URL 改成 Function App 的網址（入口網站「概觀」的預設網域）加上 `/api/callback`

注意：如果 Function App 的儲存體連線是用受控識別（設定名稱是 `AzureWebJobsStorage__accountName`，沒有連線字串），對話紀錄會讀不到儲存體。這時請另外設定 `STATE_STORAGE_CONNECTION` 為儲存體的連線字串。正式版再把所有金鑰移到 Key Vault。

---

## 疑難排解

| 狀況 | 檢查 |
|---|---|
| `func start` 報 Python 相關錯誤 | 是否已啟用 `.venv`；`python --version` 是否為 3.12 |
| log 一直出現 Storage 連線錯誤 | Azurite 有沒有啟動（VS Code 狀態列可看到 Azurite 服務） |
| 出現「An Application Control policy has blocked this file」 | 被 Smart App Control 擋下。到保護記錄查是哪個檔案；若是 `.venv` 裡套件的 `.pyd`，可改裝純 Python 版：`python -m pip install --force-reinstall --no-binary <套件名> <套件名>` |
| LINE 的 Verify 失敗 | tunnel 有沒有在跑、網址結尾是否為 `/api/callback`、`func start` 是否在跑；log 出現 `invalid signature` 表示 Channel secret 填錯 |
| 手機傳訊息沒回應 | Use webhook 有沒有開、`LINE_DRY_RUN` 是否已改為 `false` 並重啟、log 裡有沒有 `reply failed` |
| 同一則訊息收到兩個回覆 | OA 後台的「自動回應訊息」沒關 |
| 收到「系統暫時忙碌中」 | log 的 `AI failed` 那行會寫原因（金鑰錯誤、模型名稱錯誤、逾時等） |
| 回覆很慢 | 看 `answered in` 秒數；換更快的模型，或把 `AI_REASONING_EFFORT` 調低 |
| 回覆講到一半斷掉（`ai_truncated`，結尾出現「回覆被截斷了」） | 輸出額度不夠，通常是推理型模型的思考用掉了額度。調高 `AI_MAX_TOKENS`，或把 `AI_REASONING_EFFORT` 設為 `low` / `none` |
| 完全沒有回覆內容（`推理用光了輸出上限`） | 同上。CSV 的 `reasoning_tokens` 接近 `AI_MAX_TOKENS` 就是這個原因 |
| 出現 `AI API 429` | 免費模型的次數限制。題庫測試加 `--delay 4`，或改用付費模型 |
