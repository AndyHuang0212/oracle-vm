#!/usr/bin/env python3
"""
Minecraft ↔ Discord 通知機器人

支援版本
  - TPS（/tps、/status、告警）：Forge、NeoForge，以及 1.20.3 以上的原版與 Fabric
  - /stats、/top、/seen：26.x 與舊版的地圖資料夾結構

功能
  - 遊戲聊天、加入／離開、達成進度、死亡訊息 → Discord（進度和死亡訊息翻成繁體中文）
  - 開服完成、正常關服、崩潰 → Discord
  - Discord 頻道訊息 → 遊戲內（BRIDGE_TO_MC=1 時）
  - /online 查詢在線玩家；機器人狀態顯示在線人數
  - 所有人：/status 伺服器與 VM 狀態、/tps
  - 管理員（ADMIN_IDS）：/cmd 執行主控台指令、/start、/stop、/restart、/backup
  - 多台伺服器：/servers 列出所有伺服器；管理員 /switch 切換監測與排程的伺服器（可順便關舊的、開新的），
    /start 時別台在跑會問要不要先關掉它（同一時間只開一台）
  - 玩家與社群：/apply 申請白名單（管理員按鈕核准）、/stats、/top、/seen、/waypoint、/notify、/mods、
    每週摘要
  - 管理員：/crash、/logs、/backups、/restore、/kick、/ban、/pardon、/oracle
  - 主動告警：TPS 過低、磁碟／記憶體快滿、網站連不上或憑證快到期、Oracle 本月流量與費用
  - 沒人在線 AUTO_STOP_MINUTES 分鐘自動關服，任何人用 /wake 開回來（預設關閉）

運作方式
  - 讀 SERVER_DIR/logs/latest.log 取得聊天與開關服事件
  - 每 3 秒找一次在 SERVER_DIR 執行的 java 程序，程序消失時判斷是正常關服還是崩潰
  - 透過 RCON（只連 127.0.0.1）查玩家名單、把 Discord 訊息送進遊戲
  - 開服、關服沿用 vm 的慣例：screen 名稱 = 資料夾名稱、停止標記 /tmp/stop-<名稱>
  - 備份進行中（/tmp/mc-backup.lock 被鎖住）時不關服、不重啟，以免備份不完整
  - 開服前先用 vm.py --isolate 確認 Minecraft 會用沒有 sudo 權限的 vm-minecraft 帳號執行
  - 開服與備份用 systemd-run --scope 執行，讓伺服器不屬於機器人的服務，
    所以重開或停止機器人不會連帶關掉伺服器，也不受機器人 200 MB 記憶體上限影響
"""

import asyncio
import fcntl
import io
import json
import logging
import os
import pwd
import re
import shlex
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def oci_cost_main():
    """--oci-cost：用 VM 的身分（instance principal）查 Oracle 本月費用，結果以 JSON 印出。
    獨立的子程序：oci 套件很大，查完就結束，不佔機器人的記憶體。"""
    try:
        import oci
    except ImportError:
        print(json.dumps({"error": "nolib"}))
        return
    try:
        signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
        api = oci.usage_api.UsageapiClient(config={}, signer=signer)
        now = datetime.now(timezone.utc)
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = (start + timedelta(days=32)).replace(day=1)
        details = oci.usage_api.models.RequestSummarizedUsagesDetails(
            tenant_id=signer.tenancy_id, granularity="MONTHLY", query_type="COST",
            group_by=["service"], time_usage_started=start, time_usage_ended=end,
        )
        items = api.request_summarized_usages(details).data.items
        by, currency = {}, ""
        for it in items:
            amount = float(it.computed_amount or 0)
            currency = currency or (it.currency or "")
            by[it.service or "?"] = by.get(it.service or "?", 0.0) + amount
        print(json.dumps({"total": sum(by.values()), "currency": currency, "by": by}))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"error": f"{type(e).__name__}: {e}"[:300]}))


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--oci-cost":
    oci_cost_main()
    sys.exit(0)

import discord
from discord import app_commands

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("mcbot")


# ───────────────────────── 設定（來自 bot.env） ─────────────────────────

def env(name, default=None, required=False):
    value = os.environ.get(name, default)
    if required and not value:
        raise SystemExit(f"缺少設定：{name}（請檢查 bot.env）")
    return value


TOKEN = env("DISCORD_TOKEN", required=True)
CHANNEL_ID = int(env("DISCORD_CHANNEL_ID", required=True))
GUILD_ID = int(env("DISCORD_GUILD_ID", "0") or 0)
SERVER_DIR = Path(env("SERVER_DIR", required=True)).expanduser().resolve()
SERVER_NAME = env("SERVER_NAME", "伺服器")
RCON_HOST = env("RCON_HOST", "127.0.0.1")
RCON_PORT = int(env("RCON_PORT", "25575"))
RCON_PASSWORD = env("RCON_PASSWORD", required=True)
BRIDGE_TO_MC = env("BRIDGE_TO_MC", "1") == "1"

SCREEN_NAME = SERVER_DIR.name          # vm 的慣例：screen 名稱 = 資料夾名稱
BACKUP_DIR = Path(env("BACKUP_DIR", str(Path.home() / "backups"))).expanduser()
ADMIN_IDS = {int(x) for x in re.split(r"[,\s]+", env("ADMIN_IDS", "") or "") if x.isdigit()}

LOG_FILE = SERVER_DIR / "logs" / "latest.log"
CRASH_DIR = SERVER_DIR / "crash-reports"
STOP_MARKER = Path(f"/tmp/stop-{SCREEN_NAME}")
BACKUP_LOCK = "/tmp/mc-backup.lock"     # backup.sh 打包地圖時拿著這個鎖

# 以下都是選填；沒寫在 bot.env 就用預設值
ALERTS = env("ALERTS", "1") != "0"                                  # 主動告警總開關
ALERT_TPS = float(env("ALERT_TPS", "15") or 15)                     # TPS 連續 3 分鐘低於這個值就告警
ALERT_DISK_PCT = int(env("ALERT_DISK_PCT", "90") or 90)             # 磁碟用量百分比
ALERT_MEM_MB = int(env("ALERT_MEM_MB", "500") or 500)               # 可用記憶體低於這個 MB 數
WATCH_URLS = [u for u in re.split(r"[,\s]+", env("WATCH_URLS", "") or "") if u.startswith("http")]
AUTO_STOP_MINUTES = int(env("AUTO_STOP_MINUTES", "0") or 0)         # 0 = 不自動關服
WEEKLY_SUMMARY = env("WEEKLY_SUMMARY", "1") != "0"
OCI_EGRESS_LIMIT_GB = float(env("OCI_EGRESS_LIMIT_GB", "10240") or 10240)   # Oracle 免費流出流量每月 10 TB
OCI_COST_ALERT = env("OCI_COST_ALERT", "0") == "1"                  # 需要另外設定，見 bot.env 說明
OCI_COST_THRESHOLD = float(env("OCI_COST_THRESHOLD", "0.01") or 0.01)
OCI_COST_STEP = float(env("OCI_COST_STEP", "1") or 1)               # 超過後每多這麼多再提醒一次
DATA_FILE = Path(env("DATA_FILE", str(Path(__file__).resolve().parent / "botdata.json"))).expanduser()
TAIPEI = timezone(timedelta(hours=8))


# ───────────────────────── 日誌格式 ─────────────────────────
# Forge:  [04Nov2026 03:27:00.123] [Server thread/INFO] [net.minecraft.server.MinecraftServer/]: <Steve> hi
# 原版:   [03:27:00] [Server thread/INFO]: <Steve> hi

LINE_RE = re.compile(r"^\[[^\]]*\] \[([^\]/]+)/(\w+)\](?: \[[^\]]*\])?: (.*)$")
NAME = r"([A-Za-z0-9_]{1,16})"
CHAT_RE = re.compile(rf"^(?:\[Not Secure\] )?<{NAME}> (.*)$")
JOIN_RE = re.compile(rf"^{NAME} joined the game$")
LEFT_RE = re.compile(rf"^{NAME} left the game$")
ADV_RE = re.compile(
    rf"^{NAME} has (made the advancement|completed the challenge|reached the goal) \[(.+)\]$"
)
DONE_RE = re.compile(r"^Done \(([\d.,]+)s\)!")
LIST_RE = re.compile(r"There are (\d+) of a max(?: of)? (\d+) players online:?\s*(.*)", re.S)
COLOR_RE = re.compile(r"§.")


# ───────────────────────── 狀態 ─────────────────────────

UNKNOWN = object()


class State:
    def __init__(self):
        self.pid = UNKNOWN          # 伺服器 java 的 PID；None = 沒在跑
        self.started_at = time.time()
        self.stopping = False       # 看過 "Stopping server"
        self.crash_logged = False   # 日誌出現崩潰報告
        self.players = None         # set[str]；None = 不確定（啟動中）
        self.presence = None
        self.empty_since = None     # 伺服器開著但沒人的起始時間（自動關服用）
        self.cost_error_posted = False


state = State()
outbox: asyncio.Queue = asyncio.Queue(maxsize=500)   # Discord 連不上時不要無限累積


class Store:
    """小型 JSON 資料檔：白名單申請、玩家綁定、座標、流量累計等"""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.d = {}

    def get(self, key, default):
        return self.d.setdefault(key, default)

    def save(self):
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(self.d, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("資料檔寫入失敗：%s", e)


store = Store(DATA_FILE)
_bg_tasks: set = set()


def bg(coro):
    """背景執行，並留著參考，避免被垃圾回收"""
    task = asyncio.get_running_loop().create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


def post(text: str):
    try:
        outbox.put_nowait(text[:1900])
    except asyncio.QueueFull:
        log.warning("待送訊息太多，丟掉一則：%s", text[:80])


def md(text: str) -> str:
    return discord.utils.escape_markdown(text)


# ───────────────────────── RCON ─────────────────────────

RCON_MAX = 1446   # Minecraft 收 RCON 指令的上限（bytes），太長會被直接丟掉


async def rcon(command: str, timeout: float = 5, port: int = None, password: str = None) -> str:
    """送 RCON 指令；port、password 不填 = 監測中的伺服器（切換、關別台時才會指定）"""
    if len(command.encode("utf-8")) > RCON_MAX:
        raise ValueError(f"指令太長（超過 {RCON_MAX} bytes），伺服器收不到")
    password = RCON_PASSWORD if password is None else password
    if not (port or RCON_PORT):   # 切到沒開 RCON 的伺服器時 RCON_PORT=0：不要連到別台去
        raise ConnectionRefusedError("這台伺服器沒有開 RCON")
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(RCON_HOST, port or RCON_PORT), timeout
    )

    async def send(req_id, ptype, body):
        data = struct.pack("<ii", req_id, ptype) + body.encode("utf-8") + b"\x00\x00"
        writer.write(struct.pack("<i", len(data)) + data)
        await writer.drain()

    async def recv():
        (length,) = struct.unpack("<i", await reader.readexactly(4))
        data = await reader.readexactly(length)
        req_id, _ = struct.unpack("<ii", data[:8])
        return req_id, data[8:-2]

    try:
        await send(1, 3, password)
        req_id, _ = await asyncio.wait_for(recv(), timeout)
        if req_id == -1:
            raise PermissionError("RCON 密碼錯誤")
        await send(2, 2, command)
        _, body = await asyncio.wait_for(recv(), timeout)
        parts = [body]
        # 回應超過 4096 bytes 時伺服器會分成好幾個封包送，最後一包不滿 4096 bytes；
        # 先把 bytes 接起來再解碼，中文、§ 顏色碼被切在兩包之間也不會變成亂碼
        while len(parts[-1]) >= 4096:
            try:
                _, body = await asyncio.wait_for(recv(), 1)
            except asyncio.TimeoutError:
                break
            parts.append(body)
        return COLOR_RE.sub("", b"".join(parts).decode("utf-8", "replace"))
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def rcon_tps() -> str:
    """Forge 用 forge tps、NeoForge 1.20.2 以後是 neoforge tps、原版和 Fabric（1.20.3 以後）是 tick query"""
    for command in ("forge tps", "neoforge tps", "tick query"):
        body = await rcon(command)
        if body.strip() and "Unknown" not in body and "Incorrect" not in body:
            break
    return body


def parse_list(body: str):
    m = LIST_RE.search(body)
    if not m:
        return None
    names = [n.strip() for n in m.group(3).split(",") if n.strip()]
    return int(m.group(1)), int(m.group(2)), names


# ───────────────────────── 程序與崩潰報告 ─────────────────────────

def proc_where(pid):
    """回傳 (工作資料夾, 指令)。Minecraft 是別的帳號（vm-minecraft）在跑，看不到它的資料夾，
    就往上層程序找，直到自己帳號的 start.sh；start.sh 已經不在時才用 sudo 查。查不到丟 OSError"""
    with open(f"/proc/{pid}/cmdline", "rb") as f:
        cmd = [c for c in f.read().split(b"\0") if c]
    p = pid
    while True:
        try:
            d = os.path.realpath(os.readlink(f"/proc/{p}/cwd"))
            if p == pid or os.path.dirname(d) == str(SERVER_ROOT):
                return d, cmd
            break          # 上層已經不是 start.sh（例如 start.sh 結束後改由 systemd 接手）
        except PermissionError:
            if not cmd or not os.path.basename(cmd[0]).startswith(b"java"):
                raise
        with open(f"/proc/{p}/stat", encoding="utf-8", errors="replace") as f:
            st = f.read()
        p = int(st[st.rfind(")") + 2:].split()[1])
        if p <= 1:
            break
    r = subprocess.run(["sudo", "-n", "readlink", f"/proc/{pid}/cwd"], capture_output=True, text=True, timeout=5)
    if r.returncode != 0:
        raise OSError(r.stderr)
    return r.stdout.strip(), cmd


def scan_server_procs():
    """回傳 (java 的 PID, start.sh 的 PID)，找不到的是 None。"""
    target = str(SERVER_DIR)
    java = loop = None
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            cwd, cmd = proc_where(pid)
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            continue
        if cwd != target or not cmd:
            continue
        if os.path.basename(cmd[0]).startswith(b"java"):
            java = java or int(pid)
        elif any(os.path.basename(c) == b"start.sh" for c in cmd[:3]):
            loop = loop or int(pid)
    return java, loop


def find_server_pid():
    """找在 SERVER_DIR 裡執行的 java 程序。"""
    return scan_server_procs()[0]


def newest_crash_report(since: float):
    try:
        files = [p for p in CRASH_DIR.glob("crash-*.txt") if p.stat().st_mtime >= since]
    except OSError:
        return None
    return max(files, key=lambda p: p.stat().st_mtime, default=None)


def crash_summary(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[:80]
    except OSError:
        return ""
    desc, exc = "", ""
    for i, line in enumerate(lines):
        if line.startswith("Description:"):
            desc = line.split(":", 1)[1].strip()
            exc = next((l.strip() for l in lines[i + 1:] if l.strip()), "")
            break
    out = f"報告檔：`crash-reports/{path.name}`"
    if desc:
        out += f"\n原因：{md(desc[:300])}"
    if exc:
        out += "\n```\n" + exc[:300].replace("`", "'") + "\n```"
    return out


def announce_exit():
    report = newest_crash_report(state.started_at)
    if report or state.crash_logged:
        msg = f"💥 **{SERVER_NAME}崩潰了！**"
        if report:
            msg += "\n" + crash_summary(report)
        post(msg)
    elif not state.stopping:
        post(
            f"💥 **{SERVER_NAME}意外停止**（沒有正常關服紀錄，可能是記憶體不足被系統終止）\n"
            "可在 VM 上用 `sudo dmesg | grep -i oom` 檢查"
        )
    else:
        post(f"🔴 **{SERVER_NAME}已關閉**")


# ───────────────────────── 中文翻譯（進度、死亡訊息） ─────────────────────────
# 記錄檔只有英文。用官方語言檔（和模組 jar 內附的）把英文比對回去，換成玩家在遊戲裡看到的繁體中文

MANIFEST_URL = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
ASSET_URL = "https://resources.download.minecraft.net"
LANG_DIR = DATA_FILE.parent / "lang"
VERSION_RE = re.compile(r"Starting minecraft server version (\S+)")
MOD_LANG_RE = re.compile(r"^assets/[^/]+/lang/(en_us|zh_tw)\.json$")


class Lang:
    version = None
    titles = {}     # 進度標題：英文 → 中文
    names = {}      # 生物名稱等：英文 → 中文
    deaths = []     # [(比對英文死亡訊息的 regex, 中文句型)]
    verbs = {}      # task／challenge／goal → 中文句型


lang = Lang()


def server_version():
    try:
        with open(LOG_FILE, "rb") as f:
            head = f.read(200_000).decode("utf-8", "replace")
    except OSError:
        return None
    m = VERSION_RE.search(head)
    return m.group(1) if m else None


def get_json(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def vanilla_lang(version):
    """回傳 (英文, 繁中)；下載過就讀快取"""
    cache = LANG_DIR / f"{re.sub(r'[^0-9A-Za-z._-]', '_', version)}.json"
    try:
        d = json.loads(cache.read_text(encoding="utf-8"))
        return d["en"], d["zh"]
    except (OSError, ValueError, KeyError):
        pass
    url = next(v["url"] for v in get_json(MANIFEST_URL)["versions"] if v["id"] == version)
    meta = get_json(url)
    digest = get_json(meta["assetIndex"]["url"])["objects"]["minecraft/lang/zh_tw.json"]["hash"]
    zh = get_json(f"{ASSET_URL}/{digest[:2]}/{digest}")
    LANG_DIR.mkdir(parents=True, exist_ok=True)
    # 英文語言檔只在遊戲 jar 裡；先存到硬碟再解，不佔機器人的記憶體
    with tempfile.TemporaryFile(dir=LANG_DIR) as tmp:
        with urllib.request.urlopen(meta["downloads"]["client"]["url"], timeout=60) as r:
            shutil.copyfileobj(r, tmp)
        with zipfile.ZipFile(tmp) as z:
            en = json.loads(z.read("assets/minecraft/lang/en_us.json"))
    cache.write_text(json.dumps({"en": en, "zh": zh}, ensure_ascii=False), encoding="utf-8")
    return en, zh


def wanted_key(key):
    return key.startswith(("death.", "entity.", "chat.type.advancement.")) or \
        key.endswith(".title") or "advancement" in key or "achievement" in key


def mod_langs():
    """模組 jar 裡的 (英文, 繁中)"""
    found = {"en_us": {}, "zh_tw": {}}
    for jar in (SERVER_DIR / "mods").glob("*.jar"):
        try:
            with zipfile.ZipFile(jar) as z:
                for name in z.namelist():
                    if (m := MOD_LANG_RE.match(name)):
                        data = json.loads(z.read(name).decode("utf-8-sig"), strict=False)
                        found[m.group(1)].update(
                            (k, v) for k, v in data.items() if wanted_key(k) and isinstance(v, str))
        except (OSError, ValueError, AttributeError, zipfile.BadZipFile) as e:
            log.info("讀不到 %s 的語言檔：%s", jar.name, e)
    return found["en_us"], found["zh_tw"]


def death_pattern(en: str):
    """「%1$s was slain by %2$s」→ regex，群組 a1 是玩家名稱"""
    out, seq, seen = [], 0, set()
    for i, part in enumerate(re.split(r"(%(?:\d\$)?s)", en)):
        if i % 2 == 0:
            out.append(re.escape(part))
            continue
        if "$" in part:
            n = int(part[1])
        else:
            seq += 1
            n = seq
        if n in seen:
            out.append(f"(?P=a{n})")
        else:
            out.append(f"(?P<a{n}>{NAME[1:-1] if n == 1 else '.+?'})")
            seen.add(n)
    return re.compile("^" + "".join(out) + "$") if 1 in seen else None


def fill(template: str, args: dict) -> str:
    seq = iter(range(1, 10))
    return re.sub(r"%(?:(\d)\$)?s", lambda m: args.get(int(m.group(1) or next(seq)), ""), template)


def load_lang(version):
    en, zh = mod_langs()
    vanilla_en, vanilla_zh = vanilla_lang(version)
    en.update((k, v) for k, v in vanilla_en.items() if wanted_key(k))
    zh.update((k, v) for k, v in vanilla_zh.items() if wanted_key(k))
    titles, names, deaths = {}, {}, []
    for key, text in en.items():
        cn = zh.get(key, text)
        if key.startswith("death."):
            if (rx := death_pattern(text)):
                # 固定文字越長的越先比，「…using %3$s」才不會被較短的句型搶走
                deaths.append((len(re.sub(r"%(?:\d\$)?s", "", text)), rx, cn))
            else:
                names[text] = cn
        elif key.startswith("entity."):
            names[text] = cn
        else:
            titles[text] = cn
    deaths.sort(key=lambda d: d[0], reverse=True)
    lang.titles, lang.names = titles, names
    lang.deaths = [(rx, cn) for _, rx, cn in deaths]
    lang.verbs = {k: zh[f"chat.type.advancement.{k}"] for k in ("task", "challenge", "goal")
                  if f"chat.type.advancement.{k}" in zh}
    lang.version = version


async def watch_lang():
    while True:
        version = await asyncio.to_thread(server_version)
        if version and version != lang.version:
            await asyncio.to_thread(load_lang, version)
            log.info("已載入 %s 的中文翻譯", version)
        await asyncio.sleep(60)


def advancement_text(name: str, verb: str, title: str) -> str:
    kind = {"made the advancement": "task", "completed the challenge": "challenge"}.get(verb, "goal")
    template = lang.verbs.get(kind, "%s 達成了進度 %s")
    return fill(template, {1: md(name), 2: f"**[{md(lang.titles.get(title, title))}]**"})


def death_text(msg: str):
    """不是死亡訊息就回傳 None"""
    for rx, template in lang.deaths:
        if not (m := rx.match(msg)):
            continue
        args = {int(k[1:]): v for k, v in m.groupdict().items()}
        if state.players is not None and args[1] not in state.players:
            continue
        for n, value in args.items():
            if n == 1 or value in (state.players or ()):
                continue
            if value.startswith("[") and value.endswith("]"):
                args[n] = f"[{lang.names.get(value[1:-1], value[1:-1])}]"
            else:
                args[n] = lang.names.get(value, value)
        return md(fill(template, args))
    return None


# ───────────────────────── 日誌處理 ─────────────────────────

def handle_line(line: str):
    m = LINE_RE.match(line)
    if not m:
        return
    thread, level, msg = m.groups()

    if "crash report has been saved to" in msg or msg.startswith("Preparing crash report"):
        state.crash_logged = True
        return

    # 只看主執行緒的 INFO，避免模組輸出被誤判成聊天
    if thread != "Server thread" or level != "INFO":
        return
    msg = msg.removeprefix("System chat: ")     # 有些版本的系統訊息（加入、離開、進度）會多這個前綴

    if (c := CHAT_RE.match(msg)):
        post(f"💬 **{md(c.group(1))}**：{md(c.group(2))}")
    elif (j := JOIN_RE.match(msg)):
        first = state.players is not None and not state.players
        if state.players is not None:
            state.players.add(j.group(1))
        on_join(j.group(1), first)
        post(f"➕ {md(j.group(1))} 加入了遊戲")
    elif (l := LEFT_RE.match(msg)):
        if state.players is not None:
            state.players.discard(l.group(1))
        mark_seen(l.group(1))
        post(f"➖ {md(l.group(1))} 離開了遊戲")
    elif (a := ADV_RE.match(msg)):
        week = store.get("week", {})
        week["advs"] = week.get("advs", 0) + 1
        post(f"🏆 {advancement_text(a.group(1), a.group(2), a.group(3))}")
    elif (d := DONE_RE.match(msg)):
        state.stopping = False
        store.get("flags", {}).pop("auto_stopped", None)
        state.players = set()
        post(f"🟢 **{SERVER_NAME}已開啟**（啟動花了 {d.group(1)} 秒），可以進來玩了！")
    elif msg.startswith("Stopping server"):
        state.stopping = True
    elif (death := death_text(msg)):
        post(f"💀 {death}")


async def tail_log():
    # 機器人啟動時記錄檔已經存在：只看新內容；還不存在（伺服器之後才開）就從頭讀，才不會漏掉第一次的「Done」
    f, inode, buf, first = None, None, b"", LOG_FILE.exists()

    def drain():
        nonlocal buf
        chunk = f.read()
        if chunk:
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for raw in lines:
                handle_line(raw.decode("utf-8", "replace").rstrip("\r"))

    while True:
        try:
            st = LOG_FILE.stat()
        except FileNotFoundError:
            first = False
            await asyncio.sleep(1)
            continue

        if f is None or st.st_ino != inode or st.st_size < f.tell():
            if f is not None:
                drain()          # 把舊檔最後幾行讀完（例如關服訊息）
                f.close()
            f = open(LOG_FILE, "rb")
            inode, buf = st.st_ino, b""
            if first:            # 機器人剛啟動：只看新內容
                f.seek(0, os.SEEK_END)
            first = False

        drain()
        await asyncio.sleep(0.5)


# ───────────────────────── 程序監看 ─────────────────────────

def desired_presence():
    if state.pid in (None, UNKNOWN):
        return "伺服器未開啟"
    if state.players is None:
        return "伺服器啟動中…"
    return f"{len(state.players)} 人在線"


async def watch_process():
    await client.wait_until_ready()
    while True:
        pid = await asyncio.to_thread(find_server_pid)

        if state.pid is UNKNOWN:
            state.pid = pid
            if pid is not None:
                try:
                    parsed = parse_list(await rcon("list"))
                    if parsed:
                        state.players = set(parsed[2])
                except Exception:
                    log.info("伺服器在跑，但 RCON 還連不上（可能啟動中）")
        elif pid != state.pid:
            if state.pid is not None:
                await asyncio.sleep(1.5)   # 等日誌最後幾行讀進來
                announce_exit()
            state.players = None
            if pid is not None:
                state.started_at = time.time()
                state.stopping = False
                state.crash_logged = False
            state.pid = pid

        if state.pid not in (None, UNKNOWN) and state.players is None and not state.stopping:
            try:        # 機器人在伺服器開著時重開：RCON 一通就補上玩家名單
                parsed = parse_list(await rcon("list", timeout=2))
                if parsed:
                    state.players = set(parsed[2])
            except Exception:
                pass

        text = desired_presence()
        if text != state.presence:
            try:
                await client.change_presence(activity=discord.CustomActivity(name=text))
                state.presence = text
            except discord.HTTPException:
                pass

        await asyncio.sleep(3)


# ───────────────────────── 系統資訊 ─────────────────────────

def hb(n):
    for u in "BKMGT":
        if abs(n) < 1024 or u == "T":
            return f"{n:.0f}{u}" if u in "BK" else f"{n:.1f}{u}"
        n /= 1024


def dur(sec):
    sec = int(sec)
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    if d:
        return f"{d}天{h}時"
    if h:
        return f"{h}時{m}分"
    return f"{m}分"


def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def meminfo():
    m = {}
    for line in read_text("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        if v.split():
            m[k] = int(v.split()[0]) * 1024
    return m


def proc_rss_age(pid):
    rss = age = None
    for line in read_text(f"/proc/{pid}/status").splitlines():
        if line.startswith("VmRSS:"):
            rss = int(line.split()[1]) * 1024
    st = read_text(f"/proc/{pid}/stat")
    try:
        up = float(read_text("/proc/uptime").split()[0])
        fields = st[st.rfind(")") + 2:].split()
        age = up - int(fields[19]) / os.sysconf("SC_CLK_TCK")
    except (IndexError, ValueError):
        pass
    return rss, age


def parse_tps(text):
    if (m := re.search(r"Average time per tick:\s*([\d.]+)\s*ms", text)):     # tick query 只給每 tick 時間
        ms = float(m.group(1))
        target = re.search(r"Target tick rate:\s*([\d.]+)", text)
        rate = float(target.group(1)) if target else 20.0
        return (min(rate, 1000 / ms) if ms else rate), ms
    for line in text.splitlines():
        if "Overall" in line:
            m = re.search(r"TPS:?\s*([\d.]+)", line) or re.search(r"([\d.]+)\s*TPS", line)
            ms = re.search(r"([\d.]+)\s*ms", line)
            return (float(m.group(1)) if m else None), (float(ms.group(1)) if ms else None)
    return None, None


# ───────────────────────── 伺服器控制 ─────────────────────────

op_lock = asyncio.Lock()   # 開服、關服、重啟、備份同一時間只做一件
switching = {"on": False}  # /switch 成功、等重新啟動：設定已經是舊的，不再接任何操作


async def run(cmd, timeout=30):
    p = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env=dict(os.environ, TERM=os.environ.get("TERM", "xterm")),
    )
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        return 124, "逾時"
    return p.returncode, out.decode("utf-8", "replace")


async def run_outside(shell_cmd, timeout=60):
    """在機器人的服務之外執行指令（systemd-run --scope），以目前使用者身分。"""
    user = pwd.getpwuid(os.getuid())
    return await run([
        "sudo", "-n", "systemd-run", "--scope", "--quiet",
        f"--uid={user.pw_name}", f"--unit=mcbot-{int(time.time() * 1000)}", "--",
        "env", f"HOME={user.pw_dir}", f"USER={user.pw_name}", f"LOGNAME={user.pw_name}",
        "SHELL=/bin/bash", "TERM=xterm", "LANG=C.UTF-8",
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "bash", "-c", shell_cmd,
    ], timeout)


async def list_screens(name=None):
    _, out = await run(["screen", "-ls"], 10)
    return [m.group(1) for m in re.finditer(rf"^\s+(\d+\.{re.escape(name or SCREEN_NAME)})\s+(.*)$", out, re.M)
            if "Dead" not in m.group(2)]


async def rcon_quiet(command):
    """送出 stop 這類指令：伺服器可能直接斷線，不算錯誤。"""
    try:
        await rcon(command)
        return True
    except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
        return True
    except Exception:
        return False


async def countdown(text, secs=10):
    try:
        parsed = parse_list(await rcon("list"))
    except Exception:
        return
    if parsed and parsed[0] > 0:
        await rcon_quiet(f"say {text}")
        await asyncio.sleep(secs)


# ───────── 多台伺服器：~/server 底下每個資料夾一台（vm 的慣例） ─────────

SERVER_ROOT = SERVER_DIR.parent
BOT_ENV = Path(__file__).resolve().parent / "bot.env"      # systemd 的 EnvironmentFile
ACTIVE_FILE = Path.home() / ".mc-active"                   # 排程作用的伺服器（vm 按 a 也是改這個）


def read_props(d: Path):
    p = {}
    for line in read_text(d / "server.properties").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            p[k.strip()] = re.sub(r"\\(.)", r"\1", v.strip())   # Java properties 的跳脫：\= \: \\
    return p


def rcon_of(d: Path):
    """某台伺服器的 (RCON 連接埠, 密碼)；沒開 RCON 或設定不對回傳 None"""
    p = read_props(d)
    port = p.get("rcon.port", "25575") or "25575"
    if p.get("enable-rcon", "").lower() == "true" and p.get("rcon.password") and port.isdigit():
        return int(port), p["rcon.password"]
    return None


def list_servers():
    """~/server 底下的伺服器資料夾（有 start.sh 或 run.sh），已解析成真正的路徑"""
    try:
        return sorted(d.resolve() for d in SERVER_ROOT.iterdir()
                      if d.is_dir() and not d.name.startswith(".")
                      and ((d / "start.sh").exists() or (d / "run.sh").exists()))
    except OSError:
        return []


def scan_all_procs():
    """{資料夾路徑: (java 的 PID, start.sh 的 PID)}，只看 ~/server 底下的"""
    root, res = str(SERVER_ROOT), {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            cwd, cmd = proc_where(pid)
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            continue
        if os.path.dirname(cwd) != root or not cmd:
            continue
        java, loop = res.get(cwd, (None, None))
        if os.path.basename(cmd[0]).startswith(b"java"):
            java = java or int(pid)
        elif any(os.path.basename(c) == b"start.sh" for c in cmd[:3]):
            loop = loop or int(pid)
        res[cwd] = (java, loop)
    return res


def other_running_servers():
    """其他正在跑（java 或 start.sh 迴圈）的伺服器資料夾"""
    return [Path(d) for d, (java, loop) in sorted(scan_all_procs().items())
            if d != str(SERVER_DIR) and (java or loop)]


async def stop_dir(d: Path, warn=True):
    """關掉某一台：放停止標記 → 有人在線先倒數 → RCON 送 stop，連不上改用 screen。回傳有沒有送出"""
    Path(f"/tmp/stop-{d.name}").touch()
    rc_info = rcon_of(d)
    if rc_info:
        kw = {"port": rc_info[0], "password": rc_info[1]}
        try:
            parsed = parse_list(await rcon("list", **kw))
            if warn and parsed and parsed[0] > 0:
                await rcon("say 伺服器將在 10 秒後關閉（切換到另一台），請找安全的地方", **kw)
                await asyncio.sleep(10)
        except Exception:
            pass          # 查不到人數就不倒數，照樣送 stop
        try:
            await rcon("stop", **kw)
            return True
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            return True       # 只有 stop 之後伺服器直接斷線才算送出
        except Exception:
            pass
    screens = await list_screens(d.name)
    if screens:
        rc, _ = await run(["screen", "-S", screens[0], "-p", "0", "-X", "stuff", "stop\r"])
        return rc == 0
    return False


async def wait_dirs_gone(dirs, timeout=180):
    """等這些伺服器的 java 都結束"""
    want = {str(d) for d in dirs}
    t0 = time.time()
    while time.time() - t0 < timeout:
        procs = await asyncio.to_thread(scan_all_procs)
        if not any(procs.get(d, (None, None))[0] for d in want):
            return True
        await asyncio.sleep(2)
    return False


async def start_dir(d: Path):
    """開某一台（screen 名稱 = 資料夾名稱；用 systemd-run 開在機器人的服務之外）"""
    rc, out = await run(["python3", str(Path.home() / "vm.py"), "--isolate", d.name], 120)
    if rc != 0:
        return f"⚠️ 沒有開服：{md(out.strip()[-300:])}"
    Path(f"/tmp/stop-{d.name}").unlink(missing_ok=True)
    q = shlex.quote(str(d))
    screens = await list_screens(d.name)
    if screens:
        rc, out = await run(["screen", "-S", screens[0], "-p", "0", "-X", "stuff", f"cd {q} && ./start.sh\r"])
        where = f"現有的 screen「{d.name}」"
    else:
        rc, out = await run_outside(f"cd {q} && exec screen -dmS {shlex.quote(d.name)} ./start.sh")
        where = f"新的 screen「{d.name}」"
    if rc != 0:
        return f"⚠️ 開服失敗：{md(out.strip()[-300:])}"
    return f"已在{where}執行 start.sh，開好時頻道會通知（模組包約需數分鐘）"


async def stop_others(others):
    """關掉別台並等它們存檔關好；回傳錯誤訊息，成功回傳 None"""
    failed = [d.name for d in others if not await stop_dir(d)]
    if failed:
        return f"⚠️ {'、'.join(failed)} 送不出 stop（RCON、screen 都不行），請在 vm 處理"
    if not await wait_dirs_gone(others):
        return f"⚠️ {'、'.join(d.name for d in others)} 3 分鐘內沒有關閉"
    return None


async def server_start():
    java, loop = await asyncio.to_thread(scan_server_procs)
    if java:
        return "伺服器已經在運行中"
    if loop:
        return "start.sh 正在執行（可能在 10 秒自動重開中），稍等一下"
    others = await asyncio.to_thread(other_running_servers)
    if others:
        return (f"⚠️ {'、'.join(d.name for d in others)} 正在運行，同一時間只開一台，所以沒有開服。"
                f"管理員可以用 /start（會先關掉它）或 /switch。")
    return await start_dir(SERVER_DIR)


async def server_start_after_stopping(others):
    """/start 時別台在跑：先關掉它們，存檔關好再開這台"""
    if backup_running():
        return BUSY_BACKUP
    err = await stop_others(others)
    return err + f"，沒有開啟 {SERVER_NAME}" if err else await server_start()


async def wait_java_gone(timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if (await asyncio.to_thread(scan_server_procs))[0] is None:
            return True
        await asyncio.sleep(2)
    return False


def backup_running():
    """backup.sh 正在打包地圖時回傳 True"""
    try:
        with open(BACKUP_LOCK, "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(f, fcntl.LOCK_UN)
    except OSError:
        pass
    return False


BUSY_BACKUP = "⏳ 正在備份地圖（約 1 分鐘），完成後再試一次，不然備份會不完整"


async def server_stop(warn):
    java, loop = await asyncio.to_thread(scan_server_procs)
    if not java and not loop:
        return "伺服器沒有在運行"
    if java and backup_running():
        return BUSY_BACKUP
    STOP_MARKER.touch()
    if not java:
        return "已放停止標記，start.sh 等待結束後就不會再開服"
    if warn:
        await countdown("伺服器將在 10 秒後關閉，請找安全的地方")
    if not await rcon_quiet("stop"):
        return "⚠️ 已放停止標記，但 RCON 連不上，沒有送出 stop"
    return "已放停止標記並送出 stop，存檔後會關閉，不會自動重開"


async def server_restart(warn):
    java, loop = await asyncio.to_thread(scan_server_procs)
    if not java:
        return "伺服器沒有在運行，要開服請用 /start"
    if backup_running():
        return BUSY_BACKUP
    if warn:
        await countdown("伺服器將在 10 秒後重啟，請找安全的地方")
    if loop:
        STOP_MARKER.unlink(missing_ok=True)   # 有標記會變成真的關掉
        if not await rcon_quiet("stop"):
            return "⚠️ RCON 連不上，沒有送出 stop"
        return "已送出 stop，start.sh 會在存檔後 10 秒自動重開"
    # 沒有 start.sh 迴圈（例如手動執行 run.sh）：先關，等它結束再開
    STOP_MARKER.touch()
    if not await rcon_quiet("stop"):
        return "⚠️ RCON 連不上，沒有送出 stop"
    if not await wait_java_gone():
        return "⚠️ 3 分鐘內沒有關閉，沒有重新開服"
    return await server_start()


async def server_backup():
    script = SERVER_DIR / "backup.sh"
    if not script.exists():
        return f"⚠️ {SERVER_DIR} 沒有 backup.sh"
    t0 = time.time() - 5
    rc, out = await run_outside(f"cd {shlex.quote(str(SERVER_DIR))} && ./backup.sh", timeout=840)
    if rc == 124:
        return "⏳ 備份超過 14 分鐘還沒結束，可能還在背景進行；稍後用 /status 或在 vm 按 b 看備份清單"
    files = sorted((p for p in BACKUP_DIR.glob("*.tar.gz") if p.stat().st_mtime >= t0), key=lambda p: p.stat().st_mtime)
    if rc == 0 and files:
        f = files[-1]
        return f"✅ 備份完成：`{f.name}`（{hb(f.stat().st_size)}）"
    tail = "\n".join(out.strip().splitlines()[-8:])[-800:].replace("`", "'")
    return f"⚠️ 備份失敗（代碼 {rc}）\n```\n{tail or '（沒有輸出）'}\n```"


# ───────────────────────── Discord 傳送 ─────────────────────────

async def sender():
    await client.wait_until_ready()
    channel = client.get_channel(CHANNEL_ID) or await client.fetch_channel(CHANNEL_ID)
    pending = None
    while True:
        text = pending or await outbox.get()
        pending = None
        batch, size = [text], len(text)
        await asyncio.sleep(0.3)            # 把短時間內的多則合併成一則，減少被限速
        while not outbox.empty():
            nxt = outbox.get_nowait()
            if size + len(nxt) + 1 > 1900:
                pending = nxt
                break
            batch.append(nxt)
            size += len(nxt) + 1
        try:
            await channel.send("\n".join(batch))
        except discord.HTTPException as e:
            log.warning("送出 Discord 訊息失敗：%s", e)
            await asyncio.sleep(5)


async def forever(name, fn):
    while True:
        try:
            await fn()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s 發生錯誤，5 秒後重新開始", name)
            await asyncio.sleep(5)


# ───────────────────────── Discord 機器人 ─────────────────────────

class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = BRIDGE_TO_MC
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.tree = app_commands.CommandTree(self)
        self.bg_tasks = []

    async def setup_hook(self):
        # 斜線指令同步失敗（例如邀請時沒勾 applications.commands）也照常發通知，不要整個機器人起不來
        try:
            if GUILD_ID:
                guild = discord.Object(id=GUILD_ID)
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
            else:
                await self.tree.sync()
        except discord.HTTPException as e:
            log.error("斜線指令同步失敗（%s）：確認邀請機器人時有勾 applications.commands、DISCORD_GUILD_ID 正確", e)
        for name, fn in (("讀日誌", tail_log), ("監看程序", watch_process), ("傳送訊息", sender), ("監控告警", monitor),
                         ("中文翻譯", watch_lang)):
            self.bg_tasks.append(asyncio.create_task(forever(name, fn)))

    async def on_ready(self):
        log.info("已登入 Discord：%s；監看資料夾 %s", self.user, SERVER_DIR)


client = Bot()


@client.tree.command(name="online", description="查看 Minecraft 伺服器目前誰在線上")
async def online(interaction: discord.Interaction):
    await interaction.response.defer()
    if await asyncio.to_thread(find_server_pid) is None:
        await interaction.followup.send("🔴 伺服器目前沒有開。")
        return
    try:
        body = await rcon("list")
    except Exception:
        await interaction.followup.send("⚠️ 連不到伺服器（可能還在啟動中，或 RCON 沒設定好）。")
        return
    parsed = parse_list(body)
    if not parsed:
        await interaction.followup.send(md(body) or "（伺服器沒有回應內容）")
        return
    count, maximum, names = parsed
    state.players = set(names)
    if count == 0:
        await interaction.followup.send(f"🟢 伺服器開著，目前沒有人在線上（0/{maximum}）。")
    else:
        await interaction.followup.send(
            f"🟢 目前 **{count}/{maximum}** 人在線：" + "、".join(md(n) for n in names)
        )


@client.tree.command(name="status", description="查看伺服器與 VM 的狀態")
async def status_cmd(interaction: discord.Interaction):
    await interaction.response.defer()
    java, loop = await asyncio.to_thread(scan_server_procs)
    lines = []
    if java:
        rss, age = proc_rss_age(java)
        head = f"🟢 **{SERVER_NAME}運行中**"
        if age:
            head += f" · 已運行 {dur(age)}"
        if rss:
            head += f" · 記憶體 {hb(rss)}"
        lines.append(head)
        try:
            parsed = parse_list(await rcon("list"))
            if parsed:
                n, mx, names = parsed
                lines.append(f"👥 {n}/{mx} 人在線" + ("：" + "、".join(md(x) for x in names) if names else ""))
            tps, ms = parse_tps(COLOR_RE.sub("", await rcon_tps()))
            if tps is not None:
                lines.append(f"⏱️ TPS {tps:.1f}" + (f"（{ms:.1f} ms/tick）" if ms is not None else ""))
        except Exception:
            lines.append("⚠️ RCON 連不上（可能還在啟動中）")
    elif loop:
        lines.append(f"🟡 **{SERVER_NAME}啟動中**（start.sh 正在執行）")
    else:
        lines.append(f"🔴 **{SERVER_NAME}沒有開**")
    m = meminfo()
    mt, ma = m.get("MemTotal", 0), m.get("MemAvailable", 0)
    st = os.statvfs("/")
    du, dt = (st.f_blocks - st.f_bavail) * st.f_frsize, st.f_blocks * st.f_frsize
    la = os.getloadavg()
    up = float(read_text("/proc/uptime").split()[0] or 0)
    lines.append(
        f"🖥️ VM：負載 {la[0]:.2f}（{os.cpu_count()} 核）· 記憶體 {hb(mt - ma)}/{hb(mt)}"
        f" · 磁碟 {hb(du)}/{hb(dt)} · 開機 {dur(up)}"
    )
    used = store.get("net", {}).get("total")
    if used is not None:
        lines.append(f"🌐 本月流出 {hb(used)} / {OCI_EGRESS_LIMIT_GB / 1024:.0f}T（{used / (OCI_EGRESS_LIMIT_GB * 1024 ** 3):.1%}）")
    await interaction.followup.send("\n".join(lines))


@client.tree.command(name="tps", description="查看 TPS（20 為滿分）")
async def tps_cmd(interaction: discord.Interaction):
    await interaction.response.defer()
    try:
        body = COLOR_RE.sub("", await rcon_tps())
    except Exception:
        await interaction.followup.send("⚠️ 連不到伺服器（可能沒開或還在啟動中）。")
        return
    if "Average time per tick" in body:
        tps, ms = parse_tps(body)
        await interaction.followup.send(f"⏱️ TPS {tps:.1f}（{ms:.1f} ms/tick）")
        return
    await interaction.followup.send("```\n" + (body.strip() or "（沒有回應）")[:1800].replace("`", "'") + "\n```")


# ───────── 管理員指令 ─────────

async def require_admin(interaction: discord.Interaction) -> bool:
    if interaction.user.id in ADMIN_IDS:
        return True
    msg = "⛔ 這個指令只有管理員能用。" if ADMIN_IDS else "⛔ 還沒設定管理員（bot.env 的 ADMIN_IDS），管理指令目前停用。"
    await interaction.response.send_message(msg, ephemeral=True)
    return False


class Confirm(discord.ui.View):
    def __init__(self, user_id):
        super().__init__(timeout=30)
        self.user_id = user_id
        self.value = False

    async def interaction_check(self, interaction):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("這不是你的按鈕。", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="確認", style=discord.ButtonStyle.danger)
    async def yes(self, interaction, button):
        self.value = True
        await interaction.response.edit_message(content="⏳ 執行中…", view=None)
        self.stop()

    @discord.ui.button(label="取消", style=discord.ButtonStyle.secondary)
    async def no(self, interaction, button):
        await interaction.response.edit_message(content="已取消。", view=None)
        self.stop()


async def guarded(interaction, question, action, announce):
    """確認 → 上鎖執行 → 回覆結果並在頻道留下紀錄"""
    if not await require_admin(interaction):
        return
    if switching["on"]:
        await interaction.response.send_message("🔄 機器人正在切換伺服器、重新連線，請 15 秒後再試。", ephemeral=True)
        return
    if op_lock.locked():
        await interaction.response.send_message("⏳ 另一個操作還在進行中，請稍等。", ephemeral=True)
        return
    if question:
        view = Confirm(interaction.user.id)
        await interaction.response.send_message(question, view=view, ephemeral=True)
        timed_out = await view.wait()
        if timed_out:
            try:
                await interaction.edit_original_response(content="逾時，已取消。", view=None)
            except discord.HTTPException:
                pass
        if not view.value:
            return
        if op_lock.locked() or switching["on"]:    # 等確認的這段時間，別人可能已經開始另一個操作
            await interaction.edit_original_response(content="⏳ 另一個操作還在進行中，已取消，請稍後再試。", view=None)
            return
    else:
        await interaction.response.defer(ephemeral=True)
    async with op_lock:
        try:
            result = await action()
        except Exception as e:      # 不要讓使用者一直卡在「執行中」
            log.exception("%s 失敗", announce)
            result = f"⚠️ {announce}時發生錯誤：{md(str(e))[:300]}"
    post(f"🛠️ {md(interaction.user.display_name)} {announce}：{result}")
    try:
        await interaction.followup.send(result, ephemeral=True)
    except discord.HTTPException:
        pass        # 互動已逾時（例如備份很久），結果已經發在頻道


@client.tree.command(name="cmd", description="（管理員）執行 Minecraft 主控台指令，例如 whitelist add 名稱")
@app_commands.describe(command="主控台指令，不用加 /")
async def cmd_cmd(interaction: discord.Interaction, command: str):
    if not await require_admin(interaction):
        return
    command = command.strip().lstrip("/").strip()
    if not command:
        await interaction.response.send_message("請輸入指令。", ephemeral=True)
        return
    if command.split()[0].lower().rsplit(":", 1)[-1] == "stop":   # minecraft:stop 也算
        await interaction.response.send_message("要關服請用 /stop，要重啟請用 /restart。", ephemeral=True)
        return
    await interaction.response.defer()
    try:
        body = COLOR_RE.sub("", await rcon(command, timeout=15)).strip()
    except ValueError as e:
        await interaction.followup.send(f"⚠️ {e}")
        return
    except Exception:
        await interaction.followup.send("⚠️ 連不到伺服器（可能沒開或還在啟動中）。")
        return
    post(f"🛠️ {md(interaction.user.display_name)} 執行指令：`{command[:150].replace('`', chr(39))}`")
    shown = command[:150].replace("`", "'") + ("…" if len(command) > 150 else "")
    reply = f"`> {shown}`\n" + ("```\n" + body[:1700].replace("`", "'") + "\n```" if body else "（指令已執行，沒有回傳文字）")
    await interaction.followup.send(reply)


@client.tree.command(name="start", description="（管理員）開啟伺服器（別台在跑時會問要不要先關掉它）")
async def start_cmd(interaction: discord.Interaction):
    me_running = any(await asyncio.to_thread(scan_server_procs))
    others = [] if me_running else await asyncio.to_thread(other_running_servers)   # 自己在跑就不要關別台
    if not others:
        await guarded(interaction, None, server_start, "開服")
        return
    names = "、".join(d.name for d in others)
    await guarded(interaction,
                  f"⚠️ **{md(names)}** 正在運行。同一時間只開一台（遊戲連接埠可能相同、記憶體也可能不夠）。\n"
                  f"確認後會先關閉 {md(names)}（有人在線先倒數 10 秒、存檔後關閉、不會自動重開），再開啟 {SERVER_NAME}。",
                  lambda: server_start_after_stopping(others), f"關閉 {names} 並開服")


@client.tree.command(name="stop", description="（管理員）關閉伺服器，不會自動重開")
@app_commands.describe(warn="先在遊戲內廣播並倒數 10 秒（有人在線時）")
async def stop_cmd(interaction: discord.Interaction, warn: bool = True):
    await guarded(interaction, f"確定要**關閉** {SERVER_NAME}嗎？關掉後要用 /start 才會開回來。",
                  lambda: server_stop(warn), "關服")


@client.tree.command(name="restart", description="（管理員）重啟伺服器")
@app_commands.describe(warn="先在遊戲內廣播並倒數 10 秒（有人在線時）")
async def restart_cmd(interaction: discord.Interaction, warn: bool = True):
    await guarded(interaction, f"確定要**重啟** {SERVER_NAME}嗎？玩家會斷線約數分鐘。",
                  lambda: server_restart(warn), "重啟")


@client.tree.command(name="backup", description="（管理員）立即備份世界（約 1 分鐘）")
async def backup_cmd(interaction: discord.Interaction):
    await guarded(interaction, "要現在備份嗎？過程中伺服器會暫停寫入存檔，約 1 分鐘。",
                  server_backup, "備份")


# ───────── 多台伺服器：列出、切換 ─────────

@client.tree.command(name="servers", description="列出 VM 上所有伺服器與狀態")
async def servers_cmd(interaction: discord.Interaction):
    dirs = await asyncio.to_thread(list_servers)
    if not dirs:
        await interaction.response.send_message(f"在 {SERVER_ROOT} 底下找不到伺服器。", ephemeral=True)
        return
    procs = await asyncio.to_thread(scan_all_procs)
    active = read_text(ACTIVE_FILE).strip().split("\n")[0].strip()
    lines = ["🗂️ **伺服器**（👁️ 機器人監測中 · ⏰ 排程作用中）"]
    for d in dirs:
        java, loop = procs.get(str(d), (None, None))
        st = "🟢 運行中" if java else "🟡 啟動中" if loop else "🔴 已停止"
        mark = ("👁️" if d == SERVER_DIR else "") + ("⏰" if d.name == active else "")
        port = read_props(d).get("server-port", "25565")
        lines.append(f"{st}　**{md(d.name)}** {mark}　連接埠 {port}")
    lines.append("管理員可以用 /switch 切換監測的伺服器（可順便關舊的、開新的）")
    await interaction.response.send_message("\n".join(lines))


async def server_autocomplete(interaction: discord.Interaction, current: str):
    dirs = await asyncio.to_thread(list_servers)
    return [app_commands.Choice(name=d.name + ("（目前監測中）" if d == SERVER_DIR else ""), value=d.name)
            for d in dirs if current.lower() in d.name.lower()][:25]


def env_update(path: Path, updates: dict):
    """改寫 bot.env 的幾個值（保留註解和其他設定），權限維持 600"""
    def esc(v):   # systemd 的 EnvironmentFile：沒加引號時 \ 是跳脫字元
        return str(v).replace("\\", "\\\\")

    lines, done = [], set()
    for line in read_text(path).splitlines():
        key = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and key in updates:
            lines.append(f"{key}={esc(updates[key])}")
            done.add(key)
        else:
            lines.append(line)
    lines += [f"{k}={esc(v)}" for k, v in updates.items() if k not in done]
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    tmp.replace(path)


def load_env_file(path: Path):
    """讀 bot.env 到 os.environ（重新啟動自己時用，解析方式和 systemd 的 EnvironmentFile 一樣）"""
    for line in read_text(path).splitlines():
        if "=" in line and not line.lstrip().startswith(("#", ";")):
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if not k:
                continue
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            else:
                v = re.sub(r"\\(.)", r"\1", v)
            os.environ[k] = v


async def restart_self():
    """切換後用新的 bot.env 重新啟動自己：execv 直接換掉目前的程序（連線會自動關閉），
    不經過 client.close()，免得 asyncio 收尾時把這個工作取消掉；execv 失敗就結束，讓 systemd 重開"""
    await op_lock.acquire()           # 不再放開：重新啟動前不要再接開關服、切換等操作（設定已經是舊的）
    for _ in range(20):               # 先讓頻道訊息送完
        if outbox.empty():
            break
        await asyncio.sleep(0.5)
    await asyncio.sleep(1.5)
    store.save()
    logging.shutdown()
    try:
        load_env_file(BOT_ENV)
        os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve())])
    except BaseException:
        os._exit(1)       # 不管哪裡出錯都結束，讓 systemd 用新的 bot.env 重開，不要停在一半


async def server_switch(d: Path, start: bool, name: str):
    if not BOT_ENV.exists():
        return f"⚠️ 找不到 {BOT_ENV}，沒辦法改設定（請在 vm 按 d 切換）", False
    if backup_running():
        return BUSY_BACKUP, False
    others = [x for x in await asyncio.to_thread(other_running_servers) if x != d]
    if d == SERVER_DIR:
        others = []
    elif start:
        others += [SERVER_DIR] if (await asyncio.to_thread(scan_server_procs)) != (None, None) else []
    if start and others:
        err = await stop_others(others)
        if err:
            return err + "，沒有切換", False
    names = store.get("names", {})            # 每台伺服器在通知裡的名稱，切回來時沿用
    names[str(SERVER_DIR)] = SERVER_NAME
    disp = re.sub(r"[\s\"'\\#=]", "", name)[:32] or names.get(str(d)) or d.name
    names[str(d)] = disp
    updates = {"SERVER_DIR": str(d), "SERVER_NAME": disp}
    rcon_ok = rcon_of(d)
    if rcon_ok:
        updates.update(RCON_PORT=str(rcon_ok[0]), RCON_PASSWORD=rcon_ok[1])
    else:
        updates["RCON_PORT"] = "0"            # 沒開 RCON：不要沿用舊伺服器的，免得指令送到別台
    await asyncio.to_thread(env_update, BOT_ENV, updates)
    ACTIVE_FILE.write_text(d.name + "\n", encoding="utf-8")
    if d != SERVER_DIR:
        store.get("flags", {}).pop("auto_stopped", None)
        store.d["week"] = {}                  # 每週摘要的統計是每台各自的，換台就重新算
    store.save()
    lines = [f"✅ 已切換到 **{md(disp)}**（{d.name}）：機器人改監測它，排程（備份、重啟）也改作用在它。"]
    if start:
        java, loop = (await asyncio.to_thread(scan_all_procs)).get(str(d), (None, None))
        lines.append("它已經在運行中" if java or loop else await start_dir(d))
    if not rcon_ok:
        lines.append("⚠️ 這台沒開 RCON：/online、/cmd、/tps 和 Discord→遊戲 不能用（在 vm 選它按 e 編輯 server.properties）")
    lines.append("🔄 機器人用新設定重新連線中（約 10 秒）…")
    return "\n".join(lines), True


@client.tree.command(name="switch", description="（管理員）切換機器人監測、排程作用的伺服器（可順便關舊的、開新的）")
@app_commands.describe(server="要切換到哪一台", start="切換後開啟它（會先關掉正在運行的其他伺服器）",
                       name="通知裡顯示的名稱（不填就沿用這台上次的名稱）")
@app_commands.autocomplete(server=server_autocomplete)
async def switch_cmd(interaction: discord.Interaction, server: str, start: bool = True, name: str = ""):
    if not await require_admin(interaction):
        return
    d = next((x for x in await asyncio.to_thread(list_servers) if x.name == server), None)
    if not d:
        await interaction.response.send_message("找不到這台伺服器，請從選單選。", ephemeral=True)
        return
    if d == SERVER_DIR and not name:
        await interaction.response.send_message(f"已經在監測 {d.name}；要開服請用 /start。", ephemeral=True)
        return
    if d == SERVER_DIR:           # 同一台只改顯示名稱，不開關服
        start = False
    running = [x.name for x in await asyncio.to_thread(other_running_servers) if x != d]
    if d != SERVER_DIR and (await asyncio.to_thread(scan_server_procs)) != (None, None):
        running.append(SERVER_DIR.name)
    q = [f"要切換到 **{md(d.name)}** 嗎？", "・機器人改監測它，排程（04:50 備份、05:00 重啟、開機自動開服）也改作用在它"]
    if start and running:
        q.append(f"・會先關閉 **{md('、'.join(running))}**（有人在線先倒數 10 秒、存檔後關閉），再開啟 {md(d.name)}")
    elif start:
        q.append(f"・切換後開啟 {md(d.name)}")
    elif running:
        q.append(f"・{md('、'.join(running))} 會繼續運行（只切換，不開關服）")
    q.append("・機器人會重新連線約 10 秒")

    async def action():
        msg, ok = await server_switch(d, start, name)
        if ok:
            # 還拿著 op_lock 時就排進去：guarded 放開鎖後一定是它先拿到
            switching["on"] = True
            bg(restart_self())
        return msg

    await guarded(interaction, "\n".join(q), action, f"切換到 {d.name}")


# ───────────────────────── 玩家資料（stats、usercache、白名單） ─────────────────────────

PLAYER_NAME = re.compile(r"[A-Za-z0-9_]{1,16}")
APPLY_NAME = re.compile(r"[A-Za-z0-9_]{3,16}")
IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def level_name():
    for line in read_text(SERVER_DIR / "server.properties").splitlines():
        if line.startswith("level-name="):
            v = line.split("=", 1)[1].strip()
            # 這個檔案模組也能改：有 / 或 .. 的名稱會指到伺服器資料夾外面
            return v if v and not re.search(r"[/\\]", v) and not v.startswith((".", "-")) else "world"
    return "world"


def usercache():
    """[(名稱, uuid)]；伺服器看過的玩家"""
    data = read_json(SERVER_DIR / "usercache.json", []) or []
    return [(p["name"], p["uuid"]) for p in data if isinstance(p, dict) and p.get("name") and p.get("uuid")]


def uuid_of(name):
    return next((u for n, u in usercache() if n.lower() == name.lower()), None)


def name_of(uuid):
    return next((n for n, u in usercache() if u == uuid), None)


def whitelist_names():
    data = read_json(SERVER_DIR / "whitelist.json", []) or []
    return {p.get("name", "").lower() for p in data if isinstance(p, dict)}


def player_dir(kind):
    """玩家資料夾：stats、advancements、data。26.x 在 world/players/ 底下，舊版直接在 world/"""
    world = SERVER_DIR / level_name()
    new = world / "players" / kind
    return new if new.is_dir() else world / ("playerdata" if kind == "data" else kind)


def stat_file(uuid):
    return player_dir("stats") / f"{uuid}.json"


def player_stats(uuid):
    """整理成 {playtime（tick）, deaths, mob_kills, distance（cm）, mined}；沒有檔案回傳 None"""
    data = read_json(stat_file(uuid))
    if not isinstance(data, dict):
        return None
    s = data.get("stats", {})
    custom = s.get("minecraft:custom", {})
    return {
        "playtime": custom.get("minecraft:play_time", custom.get("minecraft:play_one_minute", 0)),
        "deaths": custom.get("minecraft:deaths", 0),
        "mob_kills": custom.get("minecraft:mob_kills", 0),
        "distance": sum(v for k, v in custom.items() if k.endswith("_one_cm")),
        "mined": sum(s.get("minecraft:mined", {}).values()),
    }


def advancement_count(uuid):
    data = read_json(player_dir("advancements") / f"{uuid}.json")
    if not isinstance(data, dict):
        return 0
    return sum(1 for k, v in data.items()
               if isinstance(v, dict) and v.get("done") and not k.startswith("minecraft:recipes/"))


def fmt_hours(ticks):
    return f"{ticks / 72000:.1f} 小時"


def fmt_km(cm):
    return f"{cm / 100000:.1f} km"


def ts_rel(ts):
    return f"<t:{int(ts)}:R>"


def mark_seen(name):
    store.get("seen", {})[name.lower()] = time.time()
    store.save()


def on_join(name, first):
    mark_seen(name)
    week = store.get("week", {})
    week["joins"] = week.get("joins", 0) + 1
    if state.players is not None:
        week["peak"] = max(week.get("peak", 0), len(state.players))
    if first:
        bg(notify_subscribers(name))


_notify_last: dict = {}


async def notify_subscribers(who):
    """伺服器原本沒人、有人進來時，私訊有訂閱的人（每人 30 分鐘最多一次，本人不通知）"""
    links = store.get("links", {})
    now = time.time()
    for uid in list(store.get("notify", [])):
        if links.get(str(uid), "").lower() == who.lower() or now - _notify_last.get(uid, 0) < 1800:
            continue
        _notify_last[uid] = now
        try:
            user = client.get_user(uid) or await client.fetch_user(uid)
            await user.send(f"🎮 {md(who)} 上線了，{SERVER_NAME}現在有人在玩！（/notify enable:False 可以取消通知）")
        except discord.HTTPException:
            log.info("私訊 %s 失敗（可能關閉了私訊）", uid)


def mojang_lookup(name):
    """回傳 ("ok", 正確大小寫的名稱) / ("none", None) / ("error", None)"""
    try:
        req = urllib.request.Request(f"https://api.mojang.com/users/profiles/minecraft/{name}",
                                     headers={"User-Agent": "mc-discord-bot"})
        with urllib.request.urlopen(req, timeout=8) as r:
            if r.status == 200:
                return "ok", json.loads(r.read()).get("name", name)
            return "none", None
    except urllib.error.HTTPError as e:
        return ("none", None) if e.code in (204, 404) else ("error", None)
    except Exception:  # noqa: BLE001
        return "error", None


# ───────── 玩家與社群指令 ─────────

APPLY_PREFIX = "wl"


def apply_view(uid, name):
    view = discord.ui.View(timeout=None)   # 按鈕由 on_interaction 處理，機器人重開後舊訊息的按鈕也還能按
    view.add_item(discord.ui.Button(label="核准", style=discord.ButtonStyle.success,
                                    custom_id=f"{APPLY_PREFIX}|ok|{uid}|{name}"))
    view.add_item(discord.ui.Button(label="拒絕", style=discord.ButtonStyle.danger,
                                    custom_id=f"{APPLY_PREFIX}|no|{uid}|{name}"))
    return view


@client.tree.command(name="apply", description="申請加入白名單（管理員按鈕核准後自動加入）")
@app_commands.describe(name="你的 Minecraft 正版遊戲名稱")
async def apply_cmd(interaction: discord.Interaction, name: str):
    name = name.strip()
    if not APPLY_NAME.fullmatch(name):
        await interaction.response.send_message("名稱只能是英文、數字、底線，3～16 個字。", ephemeral=True)
        return
    if not ADMIN_IDS:
        await interaction.response.send_message("⛔ 還沒設定管理員（bot.env 的 ADMIN_IDS），沒人能核准申請。", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    pending = store.get("pending", {})
    for k in [k for k, p in pending.items() if time.time() - p.get("ts", 0) > 7 * 86400]:
        pending.pop(k)      # 管理員 7 天都沒處理的申請作廢，申請人才能重新申請
    if name.lower() in whitelist_names():
        await interaction.followup.send(f"`{name}` 已經在白名單裡了。", ephemeral=True)
        return
    if any(p["uid"] == interaction.user.id for p in pending.values()):
        await interaction.followup.send("你已經有一筆申請在等管理員核准了。", ephemeral=True)
        return
    if name.lower() in pending:
        await interaction.followup.send("這個名稱已經有人申請了。", ephemeral=True)
        return
    status, canon = await asyncio.to_thread(mojang_lookup, name)
    if status == "none":
        await interaction.followup.send("找不到這個正版帳號，請確認拼字（只接受正版帳號）。", ephemeral=True)
        return
    name = canon or name
    note = "（Mojang 驗證通過）" if status == "ok" else "（⚠️ 連不到 Mojang，沒有驗證名稱）"
    channel = client.get_channel(CHANNEL_ID) or await client.fetch_channel(CHANNEL_ID)
    mentions = " ".join(f"<@{i}>" for i in sorted(ADMIN_IDS))
    await channel.send(
        f"📝 {mentions}\n<@{interaction.user.id}> 申請加入白名單：`{name}` {note}",
        view=apply_view(interaction.user.id, name),
        allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=i) for i in ADMIN_IDS]),
    )
    pending[name.lower()] = {"uid": interaction.user.id, "name": name, "ts": time.time()}
    store.save()
    await interaction.followup.send("✅ 已送出申請，管理員核准後會通知你。", ephemeral=True)


async def handle_apply_click(interaction: discord.Interaction, custom_id: str):
    parts = custom_id.split("|")
    if len(parts) != 4:
        return
    _, action, uid, name = parts
    if interaction.user.id not in ADMIN_IDS:
        await interaction.response.send_message("⛔ 只有管理員能核准或拒絕。", ephemeral=True)
        return
    pending = store.get("pending", {})
    # 先拿走再處理：兩位管理員同時按，第二位會看到「已經處理過了」，不會重複加入、重複通知
    entry = pending.pop(name.lower(), None)
    if entry is None:
        await interaction.response.edit_message(content=f"（`{name}` 的申請已經處理過了）", view=None)
        return
    who = md(interaction.user.display_name)
    await interaction.response.defer()
    if action == "ok":
        try:
            await rcon(f"whitelist add {name}", timeout=10)
        except Exception:
            pending[name.lower()] = entry          # 沒加成功：放回去，之後可以再按
            await interaction.followup.send("⚠️ 連不到伺服器（沒開或還在啟動中），先開服再按一次。", ephemeral=True)
            return
        store.get("links", {})[uid] = name
        text, outcome = f"✅ {who} 核准了 `{name}` 的白名單申請", f"<@{uid}> 你的白名單申請通過了，可以進 {SERVER_NAME}了（遊戲名稱 `{name}`）！"
    else:
        text, outcome = f"❌ {who} 拒絕了 `{name}` 的白名單申請", f"<@{uid}> 你的白名單申請（`{name}`）沒有通過，有問題請找管理員。"
    store.save()
    await interaction.edit_original_response(content=text, view=None)
    channel = interaction.channel or client.get_channel(CHANNEL_ID)
    await channel.send(outcome, allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=int(uid))]))


@client.event
async def on_interaction(interaction: discord.Interaction):
    if interaction.type != discord.InteractionType.component:
        return
    custom_id = (interaction.data or {}).get("custom_id", "")
    if custom_id.startswith(APPLY_PREFIX + "|"):
        try:
            await handle_apply_click(interaction, custom_id)
        except Exception:
            log.exception("處理白名單按鈕失敗")


def resolve_player(interaction, player):
    """傳回 (名稱, uuid) 或 (None, 錯誤訊息)；沒填名稱就用 /apply 綁定的帳號"""
    if not player:
        player = store.get("links", {}).get(str(interaction.user.id))
        if not player:
            return None, "請輸入玩家名稱（或先用 /apply 綁定自己的帳號）。"
    if not PLAYER_NAME.fullmatch(player):
        return None, "玩家名稱格式不對。"
    uuid = uuid_of(player)
    if not uuid:
        return None, f"伺服器還沒看過 `{player}`（要進過遊戲才有資料）。"
    return name_of(uuid) or player, uuid


@client.tree.command(name="stats", description="查看玩家的遊玩統計（時數、死亡、擊殺、移動、進度）")
@app_commands.describe(player="玩家名稱；不填就用 /apply 綁定的帳號")
async def stats_cmd(interaction: discord.Interaction, player: str = ""):
    name, uuid = resolve_player(interaction, player.strip())
    if not name:
        await interaction.response.send_message(uuid, ephemeral=True)
        return
    await interaction.response.defer()
    st = await asyncio.to_thread(player_stats, uuid)
    if not st:
        await interaction.followup.send(f"還沒有 `{name}` 的統計資料（伺服器存檔時才會更新）。")
        return
    advs = await asyncio.to_thread(advancement_count, uuid)
    await interaction.followup.send(
        f"📈 **{md(name)}** 的統計\n"
        f"⏱️ 遊玩 {fmt_hours(st['playtime'])} · 💀 死亡 {st['deaths']} 次 · ⚔️ 擊殺生物 {st['mob_kills']}\n"
        f"🚶 移動 {fmt_km(st['distance'])} · ⛏️ 挖掘方塊 {st['mined']:,} · 🏆 進度 {advs}"
    )


TOP_METRICS = {
    "playtime": ("遊玩時數", lambda v: fmt_hours(v)),
    "deaths": ("死亡次數", lambda v: f"{v} 次"),
    "mob_kills": ("擊殺生物", lambda v: f"{v}"),
    "distance": ("移動距離", lambda v: fmt_km(v)),
    "mined": ("挖掘方塊", lambda v: f"{v:,}"),
}


@client.tree.command(name="top", description="玩家排行榜")
@app_commands.describe(metric="排行項目")
@app_commands.choices(metric=[app_commands.Choice(name=v[0], value=k) for k, v in TOP_METRICS.items()])
async def top_cmd(interaction: discord.Interaction, metric: str = "playtime"):
    await interaction.response.defer()

    def collect():
        rows = []
        for name, uuid in usercache():
            st = player_stats(uuid)
            if st and st[metric] > 0:
                rows.append((name, st[metric]))
        return sorted(rows, key=lambda r: r[1], reverse=True)[:10]

    rows = await asyncio.to_thread(collect)
    title, fmt = TOP_METRICS[metric]
    if not rows:
        await interaction.followup.send("還沒有統計資料。")
        return
    medals = ["🥇", "🥈", "🥉"] + [f"{i}." for i in range(4, 11)]
    await interaction.followup.send(f"🏅 **{title}排行**\n" + "\n".join(
        f"{medals[i]} {md(n)} — {fmt(v)}" for i, (n, v) in enumerate(rows)))


@client.tree.command(name="seen", description="查玩家上次上線的時間")
@app_commands.describe(player="玩家名稱")
async def seen_cmd(interaction: discord.Interaction, player: str):
    player = player.strip()
    if not PLAYER_NAME.fullmatch(player):
        await interaction.response.send_message("玩家名稱格式不對。", ephemeral=True)
        return
    if state.players and any(p.lower() == player.lower() for p in state.players):
        await interaction.response.send_message(f"🟢 {md(player)} 現在就在線上。")
        return
    ts = store.get("seen", {}).get(player.lower())
    if ts is None:
        uuid = uuid_of(player)
        try:
            ts = (player_dir("data") / f"{uuid}.dat").stat().st_mtime if uuid else None
        except OSError:
            ts = None
    if ts is None:
        await interaction.response.send_message(f"沒有 `{player}` 的上線紀錄。")
    else:
        await interaction.response.send_message(f"🕒 {md(player)} 上次在線：{ts_rel(ts)}（<t:{int(ts)}:f>）")


@client.tree.command(name="notify", description="有人上線時私訊通知我（伺服器原本沒人時才通知）")
@app_commands.describe(enable="開啟或關閉")
async def notify_cmd(interaction: discord.Interaction, enable: bool = True):
    subs = store.get("notify", [])
    uid = interaction.user.id
    if enable and uid not in subs:
        subs.append(uid)
    elif not enable and uid in subs:
        subs.remove(uid)
    store.save()
    await interaction.response.send_message(
        "🔔 已開啟：伺服器原本沒人、有人進來時會私訊你（請確認允許伺服器成員傳私訊）。" if enable else "🔕 已關閉通知。",
        ephemeral=True)


waypoint = app_commands.Group(name="waypoint", description="大家共用的座標本")
DIMENSIONS = [app_commands.Choice(name="主世界", value="overworld"),
              app_commands.Choice(name="地獄", value="nether"),
              app_commands.Choice(name="終界", value="end")]
DIM_LABEL = {"overworld": "主世界", "nether": "地獄", "end": "終界"}


def waypoints():
    return store.get("waypoints", {}).setdefault(SCREEN_NAME, {})


@waypoint.command(name="add", description="新增或更新座標")
@app_commands.describe(name="座標名稱（例如 基地）", x="X", y="Y", z="Z", dimension="維度")
@app_commands.choices(dimension=DIMENSIONS)
async def wp_add(interaction: discord.Interaction, name: str, x: int, y: int, z: int, dimension: str = "overworld"):
    name = re.sub(r"\s+", " ", name).strip()[:24]
    wps = waypoints()
    old = wps.get(name.lower())
    if not name:
        await interaction.response.send_message("請輸入名稱。", ephemeral=True)
        return
    if old and old["uid"] != interaction.user.id and interaction.user.id not in ADMIN_IDS:
        await interaction.response.send_message(f"「{md(old['name'])}」是 {md(old['by'])} 建立的，只有他或管理員能改。", ephemeral=True)
        return
    if not old and len(wps) >= 50:
        await interaction.response.send_message("座標本滿了（最多 50 個），請先刪掉不用的。", ephemeral=True)
        return
    wps[name.lower()] = {"name": name, "x": x, "y": y, "z": z, "dim": dimension,
                         "by": interaction.user.display_name, "uid": interaction.user.id}
    store.save()
    await interaction.response.send_message(f"📍 已記下「{md(name)}」：{DIM_LABEL[dimension]} {x} {y} {z}")


@waypoint.command(name="list", description="列出所有座標")
async def wp_list(interaction: discord.Interaction):
    wps = waypoints()
    if not wps:
        await interaction.response.send_message("座標本是空的，用 /waypoint add 新增。")
        return
    lines = []
    for w in sorted(wps.values(), key=lambda w: w["name"].lower()):
        line = f"📍 **{md(w['name'])}**　{DIM_LABEL[w['dim']]} `{w['x']} {w['y']} {w['z']}`"
        if w["dim"] == "overworld":
            line += f"　（地獄 `{w['x'] // 8} {w['z'] // 8}`）"
        lines.append(line + f"　— {md(w['by'])}")
    await interaction.response.send_message("\n".join(lines)[:1900])


@waypoint.command(name="remove", description="刪除座標（建立者或管理員）")
@app_commands.describe(name="座標名稱")
async def wp_remove(interaction: discord.Interaction, name: str):
    wps = waypoints()
    w = wps.get(name.strip().lower())
    if not w:
        await interaction.response.send_message("找不到這個座標。", ephemeral=True)
        return
    if w["uid"] != interaction.user.id and interaction.user.id not in ADMIN_IDS:
        await interaction.response.send_message("只有建立的人或管理員能刪。", ephemeral=True)
        return
    del wps[name.strip().lower()]
    store.save()
    await interaction.response.send_message(f"🗑️ 已刪除「{md(w['name'])}」。")


client.tree.add_command(waypoint)


@client.tree.command(name="mods", description="列出伺服器安裝的模組")
async def mods_cmd(interaction: discord.Interaction):
    def names():
        on = sorted(p.name for p in (SERVER_DIR / "mods").glob("*.jar"))
        off = len(list((SERVER_DIR / "mods-disabled").glob("*.jar"))) if (SERVER_DIR / "mods-disabled").is_dir() else 0
        return on, off

    on, off = await asyncio.to_thread(names)
    if not on:
        await interaction.response.send_message("沒有找到模組（mods/ 是空的）。")
        return
    head = f"🧩 共 **{len(on)}** 個模組" + (f"（另有 {off} 個用戶端專用模組已停用）" if off else "")
    body = "\n".join(n.removesuffix(".jar") for n in on)
    if len(body) < 1500:
        await interaction.response.send_message(head + "\n```\n" + body.replace("`", "'") + "\n```")
    else:
        await interaction.response.send_message(head, file=discord.File(io.BytesIO(body.encode()), "mods.txt"))


# ───────── 管理員指令（記錄、崩潰、備份、玩家） ─────────

def tail_bytes(path, n=65536):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - n))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


@client.tree.command(name="logs", description="（管理員）看伺服器記錄的最後幾行（只有你看得到）")
@app_commands.describe(lines="行數，1～200")
async def logs_cmd(interaction: discord.Interaction, lines: app_commands.Range[int, 1, 200] = 50):
    if not await require_admin(interaction):
        return
    text = tail_bytes(LOG_FILE).splitlines()[-lines:]
    if not text:
        await interaction.response.send_message("沒有記錄（latest.log 不存在或是空的）。", ephemeral=True)
        return
    body = IP_RE.sub("[ip]", "\n".join(text))     # 登入那行有玩家的 IP，先遮掉
    if len(body) < 1800:
        await interaction.response.send_message("```\n" + body.replace("`", "'") + "\n```", ephemeral=True)
    else:
        await interaction.response.send_message(file=discord.File(io.BytesIO(body.encode()), "latest.log.txt"), ephemeral=True)


@client.tree.command(name="crash", description="（管理員）取得最新的崩潰報告（只有你看得到）")
async def crash_cmd(interaction: discord.Interaction):
    if not await require_admin(interaction):
        return
    reports = sorted(CRASH_DIR.glob("crash-*.txt"), key=lambda p: p.stat().st_mtime) if CRASH_DIR.is_dir() else []
    if not reports:
        await interaction.response.send_message("沒有崩潰報告，很好 👍", ephemeral=True)
        return
    p = reports[-1]
    await interaction.response.send_message(
        f"💥 最新的崩潰報告（{ts_rel(p.stat().st_mtime)}）\n" + crash_summary(p),
        file=discord.File(p, f"{p.stem}.txt"), ephemeral=True)


BACKUP_NAME = re.compile(rf"^{re.escape(SCREEN_NAME)}-\d{{4}}-\d{{2}}-\d{{2}}_\d{{4}}\.tar\.gz$")


def list_backups():
    try:
        files = [p for p in BACKUP_DIR.iterdir() if BACKUP_NAME.match(p.name)]
    except OSError:
        return []
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


@client.tree.command(name="backups", description="（管理員）列出這台伺服器的備份")
async def backups_cmd(interaction: discord.Interaction):
    if not await require_admin(interaction):
        return
    files = list_backups()
    if not files:
        await interaction.response.send_message("沒有找到備份。", ephemeral=True)
        return
    total = sum(p.stat().st_size for p in files)
    lines = [f"💾 共 {len(files)} 份、{hb(total)}（最新的在最上面）"]
    for p in files[:10]:
        st = p.stat()
        lines.append(f"`{p.name}`　{hb(st.st_size)}　{ts_rel(st.st_mtime)}")
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


async def backup_autocomplete(interaction: discord.Interaction, current: str):
    return [app_commands.Choice(name=p.name, value=p.name) for p in list_backups()
            if current.lower() in p.name.lower()][:25]


async def wait_loop_gone(timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if (await asyncio.to_thread(scan_server_procs))[1] is None:
            return True
        await asyncio.sleep(2)
    return False


async def server_restore(path: Path):
    if backup_running():
        return BUSY_BACKUP
    level = await asyncio.to_thread(level_name)
    java, loop = await asyncio.to_thread(scan_server_procs)
    was_running = bool(java or loop)
    if was_running:
        STOP_MARKER.touch()
        if java:
            await countdown("伺服器將在 10 秒後關閉並還原地圖，請找安全的地方")
            if not await rcon_quiet("stop"):
                STOP_MARKER.unlink(missing_ok=True)
                return "⚠️ RCON 連不上，沒有送出 stop，地圖沒有動"
            if not await wait_java_gone():
                STOP_MARKER.unlink(missing_ok=True)
                return "⚠️ 3 分鐘內沒有關閉，地圖沒有動"
        if not await wait_loop_gone():
            return "⚠️ start.sh 還沒結束，地圖沒有動，稍後再試"
    q = shlex.quote
    script = (
        f"cd {q(str(SERVER_DIR))} || exit 1\n"
        f"LEVEL={q(level)}; F={q(str(path))}\n"
        # 先確認壓縮檔裡全部都在 $LEVEL/ 底下、沒有 ..，才動現有的地圖
        "tar -tzf \"$F\" | LEVEL=\"$LEVEL\" awk 'BEGIN{L=ENVIRON[\"LEVEL\"]} "
        "{n++; if (index($0, L \"/\") != 1 || index($0, \"..\") > 0) bad=1} END{exit (bad || n == 0)}' "
        "|| { echo \"備份內容不是 $LEVEL/ 資料夾，已中止，地圖沒有動\"; exit 3; }\n"
        "OLD=\"$LEVEL-old\"; [ -e \"$OLD\" ] && OLD=\"$LEVEL-old-$(date +%Y%m%d-%H%M)\"\n"
        "[ -e \"$LEVEL\" ] && mv \"$LEVEL\" \"$OLD\"\n"
        "if tar -xzf \"$F\"; then echo \"舊地圖保留在 $OLD\"; "
        "else rm -rf \"$LEVEL\"; [ -e \"$OLD\" ] && mv \"$OLD\" \"$LEVEL\"; echo \"解壓縮失敗，已換回原本的地圖\"; exit 4; fi\n"
    )
    rc, out = await run_outside(script, timeout=840)
    tail = "\n".join(out.strip().splitlines()[-3:])[-400:].replace("`", "'")
    if rc == 124:
        return "⏳ 還原超過 14 分鐘還沒結束，請在 VM 上確認，不要開服"
    result = f"✅ 已還原 `{path.name}`。{tail}" if rc == 0 else f"⚠️ 還原失敗（代碼 {rc}）：{tail}"
    if was_running:
        result += "\n" + await server_start()
    return result


@client.tree.command(name="restore", description="（管理員）把地圖還原成某份備份（舊地圖會保留）")
@app_commands.describe(backup="備份檔名")
@app_commands.autocomplete(backup=backup_autocomplete)
async def restore_cmd(interaction: discord.Interaction, backup: str):
    if not await require_admin(interaction):
        return
    path = next((p for p in list_backups() if p.name == backup), None)
    if not path:
        await interaction.response.send_message("找不到這份備份，請從選單選。", ephemeral=True)
        return
    await guarded(interaction,
                  f"⚠️ 要把 {SERVER_NAME}的地圖還原成 `{path.name}` 嗎？\n"
                  "伺服器會關機、現在的地圖改名成 `…-old` 保留，還原後自動開服。",
                  lambda: server_restore(path), f"還原備份 {path.name}")


async def rcon_text(command):
    try:
        body = COLOR_RE.sub("", await rcon(command, timeout=10)).strip()
    except Exception:
        return "⚠️ 連不到伺服器（沒開或還在啟動中）"
    return body[:500] or "已執行"


def clean_reason(text):
    return re.sub(r"\s+", " ", text).strip()[:100]


@client.tree.command(name="kick", description="（管理員）踢出玩家")
@app_commands.describe(player="玩家名稱", reason="原因（會顯示給玩家）")
async def kick_cmd(interaction: discord.Interaction, player: str, reason: str = ""):
    if not await require_admin(interaction):
        return
    if not PLAYER_NAME.fullmatch(player):
        await interaction.response.send_message("玩家名稱格式不對。", ephemeral=True)
        return
    await guarded(interaction, None, lambda: rcon_text(f"kick {player} {clean_reason(reason)}".strip()), f"踢出 {player}")


@client.tree.command(name="ban", description="（管理員）封鎖玩家")
@app_commands.describe(player="玩家名稱", reason="原因")
async def ban_cmd(interaction: discord.Interaction, player: str, reason: str = ""):
    if not await require_admin(interaction):
        return
    if not PLAYER_NAME.fullmatch(player):
        await interaction.response.send_message("玩家名稱格式不對。", ephemeral=True)
        return
    await guarded(interaction, f"確定要**封鎖** `{player}` 嗎？（用 /pardon 可以解除）",
                  lambda: rcon_text(f"ban {player} {clean_reason(reason)}".strip()), f"封鎖 {player}")


@client.tree.command(name="pardon", description="（管理員）解除封鎖")
@app_commands.describe(player="玩家名稱")
async def pardon_cmd(interaction: discord.Interaction, player: str):
    if not await require_admin(interaction):
        return
    if not PLAYER_NAME.fullmatch(player):
        await interaction.response.send_message("玩家名稱格式不對。", ephemeral=True)
        return
    await guarded(interaction, None, lambda: rcon_text(f"pardon {player}"), f"解除封鎖 {player}")


_wake_last = {"t": 0.0}


@client.tree.command(name="wake", description="伺服器因為沒人而自動關閉時，用這個把它開回來")
async def wake_cmd(interaction: discord.Interaction):
    if not store.get("flags", {}).get("auto_stopped"):
        await interaction.response.send_message("只有伺服器「沒人自動關閉」後才能用 /wake；其他情況請找管理員。", ephemeral=True)
        return
    if time.time() - _wake_last["t"] < 300 or op_lock.locked() or switching["on"]:
        await interaction.response.send_message("⏳ 剛剛才有人開過，請稍等一下。", ephemeral=True)
        return
    _wake_last["t"] = time.time()
    await interaction.response.defer()
    async with op_lock:
        result = await server_start()
    await interaction.followup.send(f"🌅 {md(interaction.user.display_name)} 叫醒了伺服器：{result}")


# ───────────────────────── 主動告警與監控 ─────────────────────────

class Alarm:
    """狀態改變才通知：連續 need 次異常 → 告警；恢復 → 通知；一直異常就每隔 repeat 秒再提醒"""

    def __init__(self):
        self.count, self.active, self.last = {}, {}, {}

    def check(self, key, bad, bad_msg, ok_msg, need=1, repeat=12 * 3600):
        if bad:
            self.count[key] = self.count.get(key, 0) + 1
            if self.count[key] >= need:
                if not self.active.get(key) or time.time() - self.last.get(key, 0) >= repeat:
                    post(bad_msg)
                    self.last[key] = time.time()
                self.active[key] = True
        else:
            self.count[key] = 0
            if self.active.pop(key, False):
                post(ok_msg)


def probe(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "mc-discord-bot-uptime"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status < 500, f"HTTP {r.status}"
    except urllib.error.HTTPError as e:
        return e.code < 500, f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:80]


def cert_days(host):
    ctx = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=8) as s, ctx.wrap_socket(s, server_hostname=host) as t:
        exp = ssl.cert_time_to_seconds(t.getpeercert()["notAfter"])
    return (exp - time.time()) / 86400


async def check_system(alarms: Alarm):
    st = os.statvfs("/")
    pct = (st.f_blocks - st.f_bfree) / st.f_blocks * 100 if st.f_blocks else 0
    alarms.check("disk", pct >= ALERT_DISK_PCT,
                 f"💽 **VM 磁碟用量 {pct:.0f}%**（剩 {hb(st.f_bavail * st.f_frsize)}），備份會失敗、伺服器可能寫不了存檔。"
                 "在 vm 按 c 清理，或用 /backups 看備份佔多少。",
                 f"💽 磁碟用量回到 {pct:.0f}%，恢復正常。")
    avail = meminfo().get("MemAvailable", 1 << 60)
    alarms.check("mem", avail < ALERT_MEM_MB * 1024 * 1024,
                 f"🧠 **VM 可用記憶體只剩 {hb(avail)}**，系統可能開始殺程序（OOM）。可以調低 -Xmx 或 simulation-distance。",
                 f"🧠 可用記憶體回到 {hb(avail)}，恢復正常。", need=3)
    if state.pid not in (None, UNKNOWN) and state.players is not None and not state.stopping:
        try:
            tps, _ = parse_tps(COLOR_RE.sub("", await rcon_tps()))
        except Exception:
            tps = None
        if tps is not None:
            alarms.check("tps", tps < ALERT_TPS,
                         f"🐌 **TPS 連續 3 分鐘低於 {ALERT_TPS:g}**（目前 {tps:.1f}）：伺服器卡頓中。"
                         "可降低 simulation-distance，或用 /tps 看哪個維度最慢。",
                         f"⏱️ TPS 回到 {tps:.1f}，恢復正常。", need=3)
    else:
        alarms.count["tps"] = 0


async def check_urls(alarms: Alarm):
    for url in WATCH_URLS:
        ok, why = await asyncio.to_thread(probe, url)
        alarms.check(f"url:{url}", not ok, f"🌐 **網站連不上**：{url}（{why}）", f"🌐 網站恢復了：{url}", need=2)
        host = url.split("//", 1)[1].split("/", 1)[0].split(":")[0]
        if url.startswith("https://") and ok:
            try:
                days = await asyncio.to_thread(cert_days, host)
            except Exception:  # noqa: BLE001
                continue
            alarms.check(f"cert:{host}", days < 14,
                         f"🔐 **{host} 的 HTTPS 憑證只剩 {days:.0f} 天**，Caddy 應該要自動續期，請在 vm → w 看網站狀態。",
                         f"🔐 {host} 的憑證已更新。", repeat=24 * 3600)


# ───────── Oracle：流量與費用 ─────────

def net_iface():
    for line in read_text("/proc/net/route").splitlines()[1:]:
        f = line.split()
        if len(f) > 2 and f[1] == "00000000":
            return f[0]
    for line in read_text("/proc/net/dev").splitlines()[2:]:
        name = line.split(":")[0].strip()
        if name and name != "lo":
            return name
    return None


def read_tx(iface):
    for line in read_text("/proc/net/dev").splitlines()[2:]:
        name, _, rest = line.partition(":")
        if name.strip() == iface and len(rest.split()) > 8:
            return int(rest.split()[8])
    return None


def egress_update():
    """累計本月送出的流量：開機後的計數器歸零就從頭加；包含 VM 內網的流量，所以是偏高的估計"""
    n = store.get("net", {})
    iface = net_iface()
    raw = read_tx(iface) if iface else None
    if raw is None:
        return n
    last = n.get("last")
    delta = 0 if last is None else (raw - last if raw >= last else raw)
    n["last"] = raw
    month = datetime.now(timezone.utc).strftime("%Y-%m")     # Oracle 以 UTC 計月
    if n.get("month") != month:
        n.update(month=month, total=0, alerted=[])
    n["total"] = n.get("total", 0) + delta
    return n


def check_egress():
    n = egress_update()
    limit = OCI_EGRESS_LIMIT_GB * 1024 ** 3
    used = n.get("total", 0)
    for pct in (50, 80, 95, 100):
        if used >= limit * pct / 100 and pct not in n.setdefault("alerted", []):
            n["alerted"].append(pct)
            post(f"📡 **本月流出流量已用 {hb(used)}，達免費額度 {OCI_EGRESS_LIMIT_GB / 1024:.0f} TB 的 {pct}%**"
                 + ("，超過的部分會收費！" if pct >= 100 else "。") + "（以 VM 網卡計算，略偏高）")


async def oci_cost():
    script = f"{shlex.quote(sys.executable)} {shlex.quote(str(Path(__file__).resolve()))} --oci-cost"
    rc, out = await run_outside(script, timeout=90)
    lines = out.strip().splitlines()
    try:
        return json.loads(lines[-1])
    except (IndexError, ValueError):
        return {"error": out.strip()[-200:] or f"代碼 {rc}"}


OCI_COST_HELP = (
    "要啟用 Oracle 費用查詢：\n"
    "1. 在 VM 上執行 `~/discord-bots/mc-discord-bot/venv/bin/pip install oci`\n"
    "2. Oracle 主控台 → 身分 → 動態群組：規則 `instance.id = '這台 VM 的 OCID'`\n"
    "3. 身分 → 原則（根區間）新增：`Allow dynamic-group 群組名 to read usage-report in tenancy`\n"
    "4. bot.env 設 `OCI_COST_ALERT=1`，到 vm → d 重開機器人"
)


def fmt_cost(r):
    lines = [f"💰 Oracle 本月費用：**{r['total']:.2f} {r.get('currency', '')}**"]
    for svc, amt in sorted(r.get("by", {}).items(), key=lambda kv: kv[1], reverse=True):
        if amt > 0:
            lines.append(f"　• {svc}：{amt:.2f}")
    return "\n".join(lines)


async def check_cost():
    r = await oci_cost()
    if "error" in r:
        if not state.cost_error_posted:
            state.cost_error_posted = True
            msg = OCI_COST_HELP if r["error"] == "nolib" else (
                f"Oracle 回應：`{r['error'][:200]}`\n（如果是權限錯誤，檢查動態群組與原則是否正確）")
            post(f"⚠️ **Oracle 費用查詢無法使用**，不會再重複提醒（可用 /oracle 查看）。\n{msg}")
        return
    state.cost_error_posted = False
    c = store.get("cost", {})
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    if c.get("month") != month:
        c.clear()
        c.update(month=month, alerted=0.0)
    total = r["total"]
    if total >= OCI_COST_THRESHOLD and (not c["alerted"] or total >= c["alerted"] + OCI_COST_STEP):
        c["alerted"] = total
        store.save()
        post(f"🚨 **Oracle 開始收費了！**\n{fmt_cost(r)}\n請到主控台 → 成本分析 確認是哪個資源超出免費額度。")


@client.tree.command(name="oracle", description="（管理員）Oracle 免費額度使用狀況：本月流量與費用")
async def oracle_cmd(interaction: discord.Interaction):
    if not await require_admin(interaction):
        return
    await interaction.response.defer(ephemeral=True)
    n = await asyncio.to_thread(egress_update)
    used, limit = n.get("total", 0), OCI_EGRESS_LIMIT_GB * 1024 ** 3
    lines = [f"📡 本月流出 **{hb(used)}** / {OCI_EGRESS_LIMIT_GB / 1024:.0f}T（{used / limit:.2%}）"
             f"　網卡 {net_iface() or '?'}，每月 1 日（UTC）歸零"]
    st = os.statvfs("/")
    lines.append(f"💽 開機磁碟 {hb((st.f_blocks - st.f_bfree) * st.f_frsize)} / {hb(st.f_blocks * st.f_frsize)}（免費總額 200G）")
    if OCI_COST_ALERT:
        r = await oci_cost()
        lines.append(fmt_cost(r) if "error" not in r else f"⚠️ 費用查詢失敗：{r['error'][:300]}")
        if r.get("error") == "nolib":
            lines.append(OCI_COST_HELP)
    else:
        lines.append("💰 費用查詢沒有啟用。\n" + OCI_COST_HELP)
    await interaction.followup.send("\n".join(lines), ephemeral=True)


# ───────── 每週摘要與自動關服 ─────────

def stat_snapshot():
    snap = {}
    for _, uuid in usercache():
        st = player_stats(uuid)
        if st:
            snap[uuid] = st["playtime"]
    return snap


async def weekly_tick(now_tp: datetime):
    week = store.get("week", {})
    if "start" not in week:
        week.update(start=time.time(), play=await asyncio.to_thread(stat_snapshot), peak=0, joins=0, advs=0, posted="")
        store.save()
        return
    key = now_tp.strftime("%G-W%V")
    if now_tp.weekday() != 6 or now_tp.hour < 21 or week.get("posted") == key or time.time() - week["start"] < 3 * 86400:
        return
    snap = await asyncio.to_thread(stat_snapshot)
    gains = sorted(((u, t - week.get("play", {}).get(u, 0)) for u, t in snap.items()), key=lambda r: r[1], reverse=True)
    top = [(name_of(u) or u[:8], d) for u, d in gains[:3] if d > 0]
    if week.get("joins", 0) or top:
        lines = [f"📊 **本週摘要**：最高同時在線 {week.get('peak', 0)} 人 · 上線 {week.get('joins', 0)} 次 · "
                 f"新進度 {week.get('advs', 0)} 個"]
        medals = ["🥇", "🥈", "🥉"]
        lines += [f"{medals[i]} {md(n)} 玩了 {fmt_hours(d)}" for i, (n, d) in enumerate(top)]
        post("\n".join(lines))
    week.clear()
    week.update(start=time.time(), play=snap, peak=len(state.players or ()), joins=0, advs=0, posted=key)
    store.save()


async def auto_stop_tick():
    if state.pid in (None, UNKNOWN) or state.players is None or state.stopping or state.players:
        state.empty_since = None
        return
    now = time.time()
    if state.empty_since is None:
        state.empty_since = now
        return
    wait = AUTO_STOP_MINUTES * 60
    if now - state.empty_since < wait or now - state.started_at < wait or op_lock.locked() or switching["on"] \
            or backup_running():
        return
    try:                                # 確認真的沒人，不要只相信日誌
        parsed = parse_list(await rcon("list"))
    except Exception:
        return
    if not parsed or parsed[0] > 0:
        state.players = set(parsed[2]) if parsed else state.players
        return
    state.empty_since = None
    async with op_lock:
        result = await server_stop(False)
    if result.startswith("⚠️") or result == BUSY_BACKUP:
        log.warning("自動關服沒有成功：%s", result)
        return
    store.get("flags", {})["auto_stopped"] = True
    store.save()
    post(f"😴 **{SERVER_NAME}已經 {AUTO_STOP_MINUTES} 分鐘沒人了，自動關服省資源**（{result}）\n想玩的人用 /wake 就能開回來。")


async def monitor():
    await client.wait_until_ready()
    alarms = Alarm()
    due = {"system": 0.0, "urls": 0.0, "cost": 0.0, "save": 0.0, "weekly": 0.0}
    interval = {"system": 60, "urls": 300, "cost": 6 * 3600, "save": 300, "weekly": 300}
    while True:
        now = time.time()

        def is_due(name):
            if now - due[name] >= interval[name]:
                due[name] = now
                return True
            return False

        if is_due("system"):
            check_egress() if ALERTS else egress_update()
            if ALERTS:
                await check_system(alarms)
        if ALERTS and WATCH_URLS and is_due("urls"):
            await check_urls(alarms)
        if ALERTS and OCI_COST_ALERT and is_due("cost"):
            await check_cost()
        if WEEKLY_SUMMARY and is_due("weekly"):
            await weekly_tick(datetime.now(TAIPEI))
        if AUTO_STOP_MINUTES > 0:
            await auto_stop_tick()
        if is_due("save"):
            store.save()
        await asyncio.sleep(10)


@client.event
async def on_message(message: discord.Message):
    if not BRIDGE_TO_MC or message.author.bot or message.channel.id != CHANNEL_ID:
        return
    if state.pid in (None, UNKNOWN):
        return
    text = message.clean_content.replace("\n", " ").strip()
    if message.attachments:
        text = (text + " [附件]").strip()
    if not text:
        return
    payload = json.dumps(
        [
            "",
            {"text": "[Discord] ", "color": "blue"},
            {"text": f"<{message.author.display_name[:32]}> ", "color": "white"},
            {"text": text[:200]},
        ],
        ensure_ascii=False,
    )
    try:
        await rcon(f"tellraw @a {payload}")
    except Exception:
        await message.add_reaction("⚠️")   # 讓發訊息的人知道沒送進遊戲


if __name__ == "__main__":
    client.run(TOKEN, log_handler=None)
