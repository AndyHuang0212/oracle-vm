# Oracle VM 管理工具

繁體中文 | [English](README.en.md)

在 Windows 上點兩下 `vm.bat`，就能管理 Oracle Cloud 的 Ubuntu VM：

- 架設 Minecraft 伺服器（整合包匯入、自動重啟與備份）
- 架設 Discord 通知機器人
- 上傳並架設有 HTTPS 的網站
- 安裝自己的 VPN

> 文件中的 `203.0.113.10`、`my-site.example.com` 都是範例，請換成你自己的 IP 和網域。`xxx` 代表伺服器資料夾名稱。

## 目錄

- [包含的檔案](#包含的檔案)
- [快速開始](#快速開始)
- [vm 管理終端](#vm-管理終端)
- [Minecraft 伺服器](#minecraft-伺服器)
- [Discord 機器人](#discord-機器人)
- [架設網站](#架設網站)
- [架設 VPN](#架設-vpn)
- [疑難排解](#疑難排解)
- [安全注意事項](#安全注意事項)
- [授權](#授權)
- [第三方軟體](#第三方軟體)

## 包含的檔案

| 檔案 | 用途 |
|---|---|
| `vm.bat` | Windows 控制面板：連線、上傳檔案、初始化與更新 VM |
| `vm.py` | VM 上的管理終端，只用 Python 標準函式庫 |
| `bot.py` | Minecraft ↔ Discord 機器人 |
| `WinSCP/` | WinSCP 可攜版，用來瀏覽 VM 上的檔案 |

## 快速開始

### 1. 在 Oracle Cloud 建立 VM

1. 到 cloud.oracle.com → 運算 → 執行個體 → 建立執行個體。
2. 映像檔選 Canonical Ubuntu 24.04（不要選 Minimal）。
3. 規格選 Ampere `VM.Standard.A1.Flex`，例如 2 OCPU、12 GB。免費額度請以 Oracle 官網為準。
4. 網路選公用子網路，勾「自動指派公用 IPv4 位址」。
5. 貼上 SSH 公開金鑰。已有私密金鑰時，可以這樣印出公開金鑰：

   ```powershell
   ssh-keygen -y -f ssh-key.key
   ```

6. 建立完成後，記下公用 IP。

出現 `Out of capacity` 代表暫時沒有機器，晚點再試。

### 2. 開放連接埠

到 網路 → 虛擬雲端網路 → VCN → 安全清單 → Default Security List，新增輸入規則。來源 CIDR 填 `0.0.0.0/0`，來源連接埠留空：

| 目的地連接埠 | 協定 | 用途 |
|---|---|---|
| 25565 | TCP | Minecraft |
| 80、443 | TCP | 網站（有架站才需要） |
| 51820 | **UDP** | VPN（有裝 VPN 才需要） |

- 安全清單和 VM 內的防火牆都要開，後者由 `vm` 協助設定。
- 不要刪除 22（SSH）的規則。
- 不要對外開放 25575（RCON）。

### 3. 初始化

1. 下載這個專案，把 SSH 私密金鑰命名為 `ssh-key.key`，放在 `vm.bat` 旁邊。
2. 點兩下 `vm.bat`，輸入 VM 的 IP、帳號（預設 `ubuntu`）和金鑰檔。設定會存到 `vm.conf`，不用再輸入。
3. 選 `3` 初始化新 VM，依畫面回答 Java 版本、連接埠、白名單和 Discord 設定。

中途斷線或填錯，再選一次 `3` 即可，做過的步驟會跳過。電腦需要有 Windows 內建的 OpenSSH 用戶端。

### vm.bat 選單

| 選項 | 功能 |
|---|---|
| 1 | 開啟 vm 管理終端（直接按 Enter 也可以） |
| 2 | 上傳整合包、地圖、模組、網站；也可以把檔案拖到 `vm.bat` 上 |
| 3 | 初始化新 VM |
| 4 | 更新 VM 上的 `vm.py`、`bot.py` 和 `web` 裡的網站程式與 VPN，並讓伺服器改用專用帳號執行 |
| 5 | 變更連線設定 |
| 6 | SSH 命令列 |

## vm 管理終端

在 `vm.bat` 選 `1`，或在 VM 上輸入 `vm`。離開後伺服器會繼續運作。

| 按鍵 | 功能 |
|---|---|
| ↑↓ · Enter | 選伺服器 · 進入主控台（Ctrl+A 放開再按 D 離開） |
| `s` · `x` · `r` | 開服 · 關服 · 重啟 |
| `t` · `l` | TPS 與線上玩家 · 伺服器記錄 |
| `m` · `b` | 模組 · 立即備份 |
| `a` · `e` | 設為使用中 · 管理（連接埠、記憶體、刪除） |
| `n` · `u` | 新增伺服器 · 上傳／匯入 |
| `d` · `w` · `v` | Discord 機器人 · 網站 · VPN |
| `p` · `V` · `c` | 效能監測 · VM 記錄（Shift+V） · 維護與清理 |
| `!` · `R` · `q` | 命令列 · 安全關服後重開 VM · 離開 |

**主控台裡不要按 Ctrl+C**，伺服器會關閉，而且不會自動重開。

### VM 上的資料夾

```text
~/
├─ server/xxx/       一台 Minecraft 伺服器
├─ backups/          地圖備份
├─ *-inbox/          上傳的檔案
├─ discord-bots/     Discord 機器人
├─ web/<名稱>/       網站、VPN 的安裝檔
├─ vm.py  mc-cron.sh
└─ .mc-active        使用中的伺服器
```

## Minecraft 伺服器

### 新增伺服器

1. `u` → 從電腦上傳整合包，或把整合包拖到 `vm.bat` 上。
2. `n` → 選整合包，輸入名稱、連接埠和記憶體。
3. 同意 EULA 後會自動下載模組、安裝載入器並產生腳本。
4. 選新伺服器按 `a`，設為使用中並開服。
5. 記錄出現 `Done` 後，進主控台輸入 `whitelist add 玩家名稱`。

支援 CurseForge、Modrinth（`.mrpack`）和常見啟動器匯出的整合包，載入器支援 Forge、NeoForge、Fabric、Quilt。壓縮檔不能有密碼。

同一個連接埠同時只能開一台伺服器。記憶體在 `user_jvm_args.txt` 調整，`-Xmx` 約設為 VM 記憶體的 75%。

### 專用帳號

Minecraft、模組和整合包的安裝程式都用 `vm-minecraft` 帳號執行。它沒有 sudo 權限，只能讀寫自己的伺服器資料夾，讀不到 Discord Token、網站資料和備份。帳號由 `vm` 自動建立。

- `start.sh`、`backup.sh` 由 `vm` 產生，改過會被換回，原本的留成 `.old`。要改啟動方式請改 `run.sh`。
- 從舊版更新：在 `vm.bat` 按 `4`，再把伺服器**完全關服後重新開服**（`x` 再 `s`），只按重啟不會生效。
- 所有伺服器共用這個帳號，彼此之間沒有隔離。

### 自動排程

在 `vm` 按 `c` → `8` 安裝，只作用在使用中的伺服器：

| 台灣時間 | 動作 |
|---|---|
| VM 開機 | 自動開服 |
| 每天 04:50 | 備份 |
| 每天 04:55 | 廣播即將重啟 |
| 週二～日 05:00 | 重啟伺服器 |
| 週一 05:00 | 關服、清理、重開 VM |
| 每天 06:00 | 刪除 7 天前的記錄 |

### 備份與還原

- **位置與保留**：`~/backups`，每台保留 7 天，至少留 3 份。
- **立即備份**：按 `b`。
- **還原或換地圖**：`u` → 匯入地圖。
- 重要的地圖建議另外下載一份到電腦。

## Discord 機器人

- **轉發通知**：聊天、進出、進度、死亡、開關服、崩潰（進度和死亡訊息翻成繁體中文）。
- **自動告警**：TPS 過低、磁碟或記憶體快滿、網站異常、流量過高。
- **TPS 支援**（`/tps`、`/status`、告警）：Forge、NeoForge，以及 1.20.3 以上的原版與 Fabric。
- **玩家紀錄**（`/stats`、`/top`、`/seen`）：支援 26.x 與舊版的地圖資料夾結構。

### 建立 Discord 機器人

1. 到 [Discord Developer Portal](https://discord.com/developers/applications) 建立應用程式。
2. 機器人 → 重設 Token，複製 Token（只顯示一次）。
3. 在同一頁打開 Message Content Intent。
4. OAuth2 → URL 產生器：選公會安裝，勾 `bot`、`applications.commands`；權限勾檢視頻道、傳送訊息、讀取訊息歷史、新增反應、附加檔案。用產生的網址邀請機器人。
5. 在 Discord 開啟開發者模式，複製頻道、群組和自己的 ID。
6. 執行 `vm.bat` 選 `3` 填入，之後要修改用 `vm` → `d` → `6`。

### 設定（bot.env）

| 名稱 | 說明 |
|---|---|
| `DISCORD_TOKEN` | 機器人的 Token |
| `DISCORD_CHANNEL_ID` | 發通知的頻道 ID |
| `DISCORD_GUILD_ID` | 群組 ID，讓斜線指令立刻出現 |
| `ADMIN_IDS` | 管理員的使用者 ID，用逗號隔開；留空會停用管理指令 |
| `BRIDGE_TO_MC` | `1` 把頻道訊息轉進遊戲，`0` 不轉 |
| `AUTO_STOP_MINUTES` | 沒人在線幾分鐘後自動關服，`0` 為關閉 |
| `WATCH_URLS` | 要監控的網站網址 |

伺服器資料夾和 RCON 設定會由 `vm` 同步，其他選填項目在產生的 `bot.env` 裡都有說明。

### 指令

| 對象 | 指令 |
|---|---|
| 所有人 | `/online` `/tps` `/servers` `/status` `/apply` `/stats` `/top` `/seen` `/mods` `/waypoint` `/notify` `/wake` |
| 管理員 | `/cmd` `/start` `/stop` `/restart` `/switch` `/backup` `/backups` `/restore` `/logs` `/crash` `/kick` `/ban` `/pardon` `/oracle` |

## 架設網站

1. 準備一個網域，例如到 [DuckDNS](https://www.duckdns.org) 免費申請子網域，並指向 VM 的公用 IP。
2. 在 Oracle 安全清單開放 TCP 80、443。
3. 用 `vm.bat` 上傳網站，再到 `vm` 按 `w` 新增。

Caddy 會自動申請並續期 HTTPS 憑證。支援三種網站：

| 類型 | 說明 |
|---|---|
| 靜態網頁 | 資料夾裡有 `index.html`，自動發布 |
| 本機程式 | 你自己裝好、只聽 `127.0.0.1` 某個埠的程式 |
| 網站程式 | 資料夾裡有 `install.sh`，由 `vm` 執行安裝和更新 |

網站程式的 `install.sh` 規格寫在 `vm.py` 開頭的說明。

本專案不內建任何網站。要部署附 `install.sh` 的網站程式，任選一種方式上傳：

- 把資料夾放進 `vm.bat` 旁邊的 `web/`（`web/<網站名稱>/install.sh`），在 `vm.bat` 選 `4`。
- 在 `vm.bat` 選 `2`，上傳資料夾或 zip。

`web/` 已列在 `.gitignore`，不會提交。

## 架設 VPN

用自己的 VM 當 VPN（WireGuard），電腦和手機一鍵開關。不需要網域。

1. 到 [vpn](https://github.com/AndyHuang0212/vpn) 專案，把它的 `web/vpn` 資料夾放到 `vm.bat` 旁邊的 `web/vpn`。
2. 在 Oracle 安全清單新增輸入規則：來源 `0.0.0.0/0`、協定 **UDP**、目的地連接埠 51820。
3. 用 `vm.bat` 選 `4` 上傳，再到 `vm` 按 `v`，照畫面安裝。
4. 手機掃描畫面上的 QR code；電腦的設定檔由 `vm.bat` 下載，再匯入 VPN 程式。

之後按 `v` 可以新增、停用、刪除裝置，重新產生設定，看狀態和流量，更新或移除 VPN。Windows 和 Android 程式在 vpn 專案裡。

VPN 裝置連不到 VM 的其他服務，也不影響 Minecraft 和網站。

## 疑難排解

| 狀況 | 處理 |
|---|---|
| 玩家連不上 | 檢查安全清單和 VM 防火牆；在 VM 上執行 `ss -tlnp \| grep 25565`；確認整合包版本相同 |
| 被白名單擋住 | 主控台輸入 `whitelist add 玩家名稱` |
| 開服就崩潰 | 看 `crash-reports` 裡最新的檔案，或用 Discord 的 `/crash` |
| 記憶體不足 | 調整 `user_jvm_args.txt` 的 `-Xmx`，或降低 `simulation-distance` |
| 伺服器卡頓 | 先降低 `server.properties` 的 `simulation-distance` |
| 硬碟滿了 | `vm` 按 `c` → `1` 一鍵清理，不夠再用 `c` → `5` 清舊備份 |
| 斜線指令沒出現 | 檢查 `DISCORD_GUILD_ID`，在 Discord 按 Ctrl+R |
| Discord 訊息沒進遊戲 | 確認 Message Content Intent 已開啟 |
| 網站打不開 | 確認網域指向 VM 的公用 IP、安全清單開了 80、443，再到 `vm` 按 `w` 看狀態 |
| VPN 連不上 | 安全清單要開 **UDP** 51820，再到 `vm` 按 `v` 看狀態和記錄 |

## 安全注意事項

- `ssh-key.key` 等於 VM 的鑰匙。請妥善備份，放在隨身碟時建議加密。
- 不要公開 Discord Token、網站的密鑰或 DuckDNS token；外流就立刻重設。
- VPN 的設定檔和 QR code 含私密金鑰，匯入後就刪除；外流時在 `vm` 按 `v` 重新產生設定。
- `.gitignore` 已排除金鑰、`vm.conf`、`*.env`、`secret*.txt`、`WinSCP.ini`、`vpn-signing/` 和 `web/`。提交前仍請檢查 `git status`。
- RCON 只供 VM 內部使用，不要對外開放。
- 只安裝來源可信的模組與整合包。專用帳號能保護 VM 的其他部分，但保護不了伺服器自己的地圖和設定。

## 授權

本專案的程式以 [MIT License](LICENSE) 授權；下列第三方軟體依各自的授權條款。

## 第三方軟體

- [WinSCP](https://winscp.net)：GNU GPL v3，授權全文在 `WinSCP/license.txt`，原始碼可從 [WinSCP 下載頁](https://winscp.net/eng/downloads.php) 或 [GitHub](https://github.com/winscp/winscp) 取得。

本專案與 Mojang、Microsoft、Oracle、Discord 無關。
