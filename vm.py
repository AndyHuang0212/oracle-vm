#!/usr/bin/env python3
"""
vm — Oracle VM 管理終端（在 VM 上執行）：Minecraft 伺服器、Discord 機器人、網站、VPN

用法：python3 ~/vm.py            （安裝 alias 後直接打 vm）
      python3 ~/vm.py --setup    初始化全新的 VM（套件、Discord 機器人、排程、網站），可重複執行
      python3 ~/vm.py --bat      由 vm.bat 開啟：按 u 可直接從電腦上傳檔案

自動找出 ~/server/ 底下每個有 start.sh 或 run.sh 的資料夾當作一台伺服器，
screen 名稱與停止標記的慣例：
    screen 名稱 = 資料夾名稱       停止標記 = /tmp/stop-<資料夾名稱>
Minecraft（含模組、整合包的安裝程式）用沒有 sudo 權限的 vm-minecraft 帳號執行，只能讀寫自己的伺服器資料夾；
    start.sh、backup.sh 由 vm 產生並保護，要改啟動方式請改 run.sh
Discord 機器人：~/discord-bots/ 底下每個有 .service 檔的資料夾當作一個機器人，
    systemd 服務名稱 = 那個 .service 檔的檔名（按 d 管理）
網站（按 w）：每個網站一個資料夾 ~/web/<名稱>，設定在 /etc/caddy/<名稱>.caddy，Caddy 依網域提供 HTTPS。
    上傳的檔案先放 ~/web-inbox，再放進 ~/web/<名稱>。三種網站：
    靜態網頁   ~/web/<名稱> 發布到 /var/www/<名稱>（Caddy 讀不到家目錄）
    本機程式   Caddy 轉給 127.0.0.1 的一個埠（程式自己裝好）
    網站程式   ~/web/<名稱>/install.sh 是安裝檔，規格：
        sudo bash install.sh            安裝（可以問問題），寫好 /etc/caddy/<名稱>.caddy 並加進 Caddyfile
        sudo bash install.sh --update   更新程式，沿用設定，不問問題
        vm.bat 更新時，電腦上刪掉的檔案在 ~/web/<名稱> 也會刪掉；VM 上自己產生的檔案不會動
        <名稱>.caddy 可以有「# service: 服務名稱」（記錄、重啟用）和「# manage: 指令完整路徑」：
        sudo 指令 vm-menu 印出 tab 分隔的管理選單，vm 照著顯示（格式見 app_menu）
VPN（按 V）：安裝檔和網站程式一樣放在 ~/web/<名稱>，install.sh 開頭的註解有「# vm-kind: vpn」就算 VPN：
    不需要網域和 Caddy，裝好後寫 /etc/vm-apps/<名稱>.conf，內容同樣是「# service:」和「# manage:」兩行
    管理指令要交給電腦的檔案（裝置設定檔）放在 ~/.vm-download，vm 會請 vm.bat 下載，下載後刪除
只用 Python 標準函式庫，不需要安裝任何套件。
"""
import argparse
import curses
import fcntl
import concurrent.futures
import getpass
import hashlib
import json
import pwd
import stat
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import glob
import locale
import os
import re
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
import secrets
import unicodedata
import zipfile

HOME = os.path.expanduser('~')
SERVER_ROOT = os.environ.get('VM_ROOT', os.path.join(HOME, 'server'))
BACKUP_DIR = os.path.join(HOME, 'backups')
INBOX = os.path.join(HOME, 'mods-inbox')
SERVER_INBOX = os.path.join(HOME, 'server-inbox')      # 放新伺服器的 zip
WORLD_INBOX = os.path.join(HOME, 'world-inbox')        # 放要匯入的地圖（zip、tar.gz 或資料夾）
DEFAULTS_FILE = os.path.join(HOME, '.mc-defaults.json')  # 初始化時填的白名單、管理員等預設值
BOT_ROOT = os.environ.get('VM_BOTS', os.path.join(HOME, 'discord-bots'))
MC_BOT_DIR = os.path.join(BOT_ROOT, 'mc-discord-bot')
MC_BOT_UNIT = 'mc-discord-bot.service'
# 由 vm.bat 開啟時，vm 用這些結束代碼請 vm.bat 開檔案視窗上傳，上傳完再開回 vm
WEB_DIR = os.path.join(HOME, 'web')                     # 每個網站一個資料夾 ~/web/<名稱>
SITE_INBOX = os.path.join(HOME, 'web-inbox')            # 上傳的網頁檔案（資料夾或 zip），放進 ~/web/<名稱> 前先放這裡
CADDY_DIR = '/etc/caddy'
SERVICE_DIR = '/etc/vm-apps'                             # 不是網站的程式（VPN）裝好後的紀錄 <名稱>.conf
DOWNLOAD_DIR = os.path.join(HOME, '.vm-download')        # 要交給電腦的檔案，vm.bat 下載後刪除
DOWNLOAD_CODE = 45                                       # 請 vm.bat 下載 DOWNLOAD_DIR 的結束代碼
WWW_ROOT = '/var/www'                                    # 靜態網站的檔案（Caddy 讀不到家目錄）
UPLOAD_CODES = {'pack': 41, 'world': 42, 'mods': 43, 'web': 44}
UPLOAD_DIRS = {'pack': SERVER_INBOX, 'world': WORLD_INBOX, 'mods': INBOX, 'web': SITE_INBOX}
UPLOAD_TARGET = os.path.join(HOME, '.vm-upload-target')   # 上傳前選的伺服器或網站，傳完開回 vm 時用（網站程式一行一個）
APP_STATE = os.path.join(HOME, '.vm-web-installed')        # 每個網站程式最後一次裝好時 ~/web/<名稱> 的雜湊
APP_FILES = os.path.join(HOME, '.vm-web-files')            # 每個網站程式從電腦傳來的檔案清單（VM 上自己產生的檔案不算）
UPLOAD_LABELS = {'pack': '整合包', 'world': '地圖', 'mods': '模組 .jar', 'web': '網站檔案'}
ACTIVE_FILE = os.path.join(HOME, '.mc-active')          # 使用中的伺服器（排程只作用在它）
CRON_SCRIPT = os.path.join(HOME, 'mc-cron.sh')
MC_USER = 'vm-minecraft'                                # 執行 Minecraft 的帳號：沒有 sudo，讀不到家目錄裡的其他東西
MC_HOME = '/var/lib/vm-minecraft'
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$')
CLK = os.sysconf('SC_CLK_TCK')
REFRESH = 2.0  # 主畫面資料更新間隔（秒）

# ───────────────────────── 文字與格式 ─────────────────────────

ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
CTRL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')


def clean(s):
    return CTRL.sub('', ANSI.sub('', s.replace('\t', '    ')))


def cw(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in 'WF' else 1


def dwidth(s):
    return sum(cw(c) for c in s)


def clip(s, w):
    out, n = [], 0
    for c in s:
        k = cw(c)
        if n + k > w:
            break
        out.append(c)
        n += k
    return ''.join(out)


def fit(s, w):
    s = clip(s, w)
    return s + ' ' * (w - dwidth(s))


def hb(n):
    if n is None:
        return '-'
    for u in 'BKMGT':
        if abs(n) < 1024 or u == 'T':
            return f'{n:.0f}{u}' if u in 'BK' else f'{n:.1f}{u}'
        n /= 1024


def dur(sec):
    if sec is None:
        return '-'
    sec = int(sec)
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    if d:
        return f'{d}天{h}時'
    if h:
        return f'{h}時{m}分'
    return f'{m}分'


def cols(widths, *vals):
    """依顯示寬度排版（中文字算 2 格）"""
    return ''.join(fit(str(v), w) for v, w in zip(vals, widths))


def bar(frac, w):
    frac = max(0.0, min(1.0, frac or 0.0))
    n = int(round(frac * w))
    return '█' * n + '░' * (w - n)


def read(path, default=''):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except OSError:
        return default


def sh(cmd, cwd=None, timeout=20):
    try:
        p = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str),
                           capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
        return p.returncode, p.stdout + p.stderr
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


_tail_cache = {}


def tail_lines(path, n=5000, maxbytes=3_000_000):
    """檔案最後 n 行；檔案沒變就用上次的結果（主畫面、記錄畫面每秒都會呼叫）"""
    try:
        st = os.stat(path)
        key = (path, n, maxbytes)
        sig = (st.st_ino, st.st_size, st.st_mtime_ns)
        hit = _tail_cache.get(key)
        if hit and hit[0] == sig:
            return list(hit[1])
        with open(path, 'rb') as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - maxbytes))
            data = f.read()
    except OSError:
        return []
    lines = data.decode('utf-8', 'replace').splitlines()
    if size > maxbytes and lines:
        lines = lines[1:]
    res = [clean(l) for l in lines[-n:]]
    if len(_tail_cache) > 20:
        _tail_cache.clear()
    _tail_cache[key] = (sig, res)
    return list(res)


# Forge 記錄格式：[04Nov2026 07:49:01.123] [Server thread/INFO] [minecraft/MinecraftServer]: msg
LOG_FORGE = re.compile(r'^\[[^\]]*?(\d\d:\d\d:\d\d)(?:\.\d+)?\] \[[^\]]*/(\w+)\] (?:\[[^\]]*\])?: ?(.*)$')
# 原版格式：[07:49:01] [Server thread/INFO]: msg
LOG_VANILLA = re.compile(r'^\[(\d\d:\d\d:\d\d)\] \[[^\]]*/(\w+)\]: ?(.*)$')


def compact(line):
    m = LOG_FORGE.match(line) or LOG_VANILLA.match(line)
    if not m:
        return line
    t, lvl, msg = m.groups()
    return f'{t} {lvl[:5]:<5} {msg}'


def level_of(line):
    u = line[:160]
    if ('/ERROR]' in u or '/FATAL]' in u or ' ERROR ' in u or '[ERROR]' in u or 'Traceback' in u
            or 'Exception' in line[:300]):
        return 'err'
    if '/WARN]' in u or ' WARN ' in u or '[WARNING]' in u:
        return 'warn'
    return ''


JOIN = re.compile(r'\]: (?:System chat: )?(\w{2,16}) joined the game$')
LEFT = re.compile(r'\]: (?:System chat: )?(\w{2,16}) left the game$')
DONE = re.compile(r'\]: Done \(\d')


def players_from_log(lines, online=None):
    online = [] if online is None else online
    for l in lines:
        if DONE.search(l):
            online = []
            continue
        m = JOIN.search(l)
        if m and m.group(1) not in online:
            online.append(m.group(1))
            continue
        m = LEFT.search(l)
        if m and m.group(1) in online:
            online.remove(m.group(1))
    return online


# ───────────────────────── 系統資訊 ─────────────────────────

def uptime():
    try:
        return float(read('/proc/uptime').split()[0])
    except (IndexError, ValueError):
        return None


def meminfo():
    m = {}
    for l in read('/proc/meminfo').splitlines():
        if ':' in l:
            k, v = l.split(':', 1)
            try:
                m[k] = int(v.split()[0]) * 1024
            except (IndexError, ValueError):
                pass
    return m


def disk(path='/'):
    try:
        st = os.statvfs(path)
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        return total - free, total
    except OSError:
        return None, None


class Meter:
    """記錄上一次的計數，用來算 CPU 使用率、網路速度"""

    def __init__(self):
        self.prev_cpu = None
        self.prev_net = None
        self.prev_proc = {}
        self.last_cpu = {}
        self.last_proc = {}

    def cpu(self):
        if self.prev_cpu and time.time() - self.prev_cpu.get('_t', 0) < 1.0:
            return self.last_cpu      # 間隔太短算出來會亂跳，沿用上一次
        now = {'_t': time.time()}
        for l in read('/proc/stat').splitlines():
            if l.startswith('cpu'):
                f = l.split()
                now[f[0]] = list(map(int, f[1:]))
        res = {}
        if self.prev_cpu:
            for k, v in now.items():
                p = self.prev_cpu.get(k)
                if not p or k == '_t':
                    continue
                idle = (v[3] + v[4]) - (p[3] + p[4])
                tot = sum(v) - sum(p)
                res[k] = 1 - idle / tot if tot > 0 else 0.0
        self.prev_cpu = now
        self.last_cpu = res
        return res

    def net(self):
        rx = tx = 0
        for l in read('/proc/net/dev').splitlines()[2:]:
            if ':' not in l:
                continue
            name, data = l.split(':', 1)
            if name.strip() == 'lo':
                continue
            f = data.split()
            rx += int(f[0])
            tx += int(f[8])
        t = time.time()
        r = None
        if self.prev_net and t > self.prev_net[0]:
            dt = t - self.prev_net[0]
            r = ((rx - self.prev_net[1]) / dt, (tx - self.prev_net[2]) / dt)
        self.prev_net = (t, rx, tx)
        return r

    def proc_cpu(self, pid):
        st = read(f'/proc/{pid}/stat')
        if not st:
            return None
        f = st[st.rfind(')') + 2:].split()
        ticks = int(f[11]) + int(f[12])
        t = time.time()
        p = self.prev_proc.get(pid)
        if p and t - p[0] < 1.0:
            return self.last_proc.get(pid)
        self.prev_proc[pid] = (t, ticks)
        if p and t > p[0]:
            self.last_proc[pid] = (ticks - p[1]) / CLK / (t - p[0])
            return self.last_proc[pid]
        return None


def proc_info(pid):
    """回傳 (RSS, 執行緒數, 已執行秒數)"""
    rss = threads = None
    for l in read(f'/proc/{pid}/status').splitlines():
        if l.startswith('VmRSS:'):
            rss = int(l.split()[1]) * 1024
        elif l.startswith('Threads:'):
            threads = int(l.split()[1])
    age = None
    st = read(f'/proc/{pid}/stat')
    up = uptime()
    if st and up is not None:
        f = st[st.rfind(')') + 2:].split()
        age = up - int(f[19]) / CLK
    return rss, threads, age


def proc_cwd(pid, other_user=False):
    """程序的工作資料夾。other_user=True：Minecraft 是別的帳號（MC_USER）在跑，看不到它的資料夾，
    就往上層程序找，直到自己帳號的 start.sh；start.sh 已經不在時才用 sudo 查"""
    p = pid
    while True:
        try:
            d = os.path.realpath(os.readlink(f'/proc/{p}/cwd'))
            if p == pid or os.path.dirname(d) == os.path.realpath(SERVER_ROOT):
                return d
            break          # 上層已經不是 start.sh（例如 start.sh 結束後改由 systemd 接手）
        except PermissionError:
            if not other_user:
                raise
        st = read(f'/proc/{p}/stat')
        p = int(st[st.rfind(')') + 2:].split()[1])
        if p <= 1:
            break
    rc, out = sh(['sudo', '-n', 'readlink', f'/proc/{pid}/cwd'], timeout=5)
    if rc != 0:
        raise OSError(out)
    return out.strip()


def scan_procs():
    out = []
    for d in os.listdir('/proc'):
        if not d.isdigit():
            continue
        try:
            with open(f'/proc/{d}/cmdline', 'rb') as f:
                raw = f.read()
            cmd = [c.decode('utf-8', 'replace') for c in raw.split(b'\0') if c]
            if not cmd:
                continue
            cwd = proc_cwd(d, is_java(cmd))
        except (OSError, IndexError, ValueError):
            continue
        out.append((int(d), cmd, cwd))
    return out


def is_java(cmd):
    return os.path.basename(cmd[0]) == 'java'


def is_start_loop(cmd):
    names = [os.path.basename(c) for c in cmd[:3]]
    if names and names[0] == 'start.sh':
        return True
    return bool(names) and names[0] in ('bash', 'sh', 'dash') and 'start.sh' in names[1:]


def list_screens():
    _, out = sh(['screen', '-ls'])
    res = []
    for l in out.splitlines():
        m = re.match(r'\s+(\d+)\.(\S+)\s.*\((Attached|Detached|Dead[^)]*)\)', l)
        if m:
            res.append((int(m.group(1)), m.group(2), m.group(3)))
    return res


# ───────────────────────── 伺服器 ─────────────────────────

class Server:
    def __init__(self, path):
        self.path = os.path.realpath(path)
        self.name = os.path.basename(self.path)
        self.props = {}
        self.java = None      # java 的 PID
        self.loop = None      # start.sh 的 PID
        self.screens = []
        self.players = []     # 由記錄推算
        self.query = None     # (時間, tps, ms, 線上人數, 上限, 名單)
        self._log_key = None

    @property
    def marker(self):
        return f'/tmp/stop-{self.name}'

    @property
    def logfile(self):
        return os.path.join(self.path, 'logs', 'latest.log')

    def status(self):
        if self.java:
            return 'run'
        if self.loop:
            return 'starting'
        return 'stopped'

    def load_props(self):
        p = {}
        for l in read(os.path.join(self.path, 'server.properties')).splitlines():
            if '=' in l and not l.lstrip().startswith('#'):
                k, v = l.split('=', 1)
                p[k.strip()] = v.strip()
        self.props = p

    def xmx(self):
        m = None
        for l in read(os.path.join(self.path, 'user_jvm_args.txt')).splitlines():
            if l.lstrip().startswith('#'):
                continue   # 略過註解行（註解裡的範例 -Xmx3G 不算）
            mm = re.search(r'-Xmx(\S+)', l)
            if mm:
                m = mm     # 取最後一個，跟 java 的行為一致
        return m.group(1) if m else '-'

    def update_players(self):
        try:
            st = os.stat(self.logfile)
            key = (st.st_size, st.st_mtime)
        except OSError:
            self.players = []
            return
        if key == self._log_key:
            return
        off = getattr(self, '_log_off', None)
        self._log_key = key
        if off is not None and getattr(self, '_log_ino', None) == st.st_ino and st.st_size >= off:
            try:      # 記錄檔只會往後長：只讀新增的部分
                with open(self.logfile, 'rb') as f:
                    f.seek(off)
                    chunk = f.read()
                cut = chunk.rfind(b'\n') + 1
                self._log_off = off + cut
                lines = chunk[:cut].decode('utf-8', 'replace').splitlines()
                self.players = players_from_log([clean(l) for l in lines], list(self.players))
                return
            except OSError:
                pass
        self.players = players_from_log(tail_lines(self.logfile, 20000))
        off = 0
        try:      # 記到最後一個完整行的位置，下次從那裡接著讀
            with open(self.logfile, 'rb') as f:
                start = max(0, st.st_size - 65536)
                f.seek(start)
                off = start + f.read(st.st_size - start).rfind(b'\n') + 1
        except OSError:
            pass
        self._log_off, self._log_ino = off, st.st_ino


def discover(old):
    keep = {s.path: s for s in old}
    res = []
    for d in sorted(glob.glob(os.path.join(SERVER_ROOT, '*'))):
        if not os.path.isdir(d):
            continue
        if not (os.path.exists(os.path.join(d, 'start.sh')) or os.path.exists(os.path.join(d, 'run.sh'))):
            continue
        rp = os.path.realpath(d)
        res.append(keep.get(rp) or Server(rp))
    return res


def refresh_servers(servers):
    procs = scan_procs()
    scr = list_screens()
    for s in servers:
        s.java = next((p for p, c, w in procs if w == s.path and is_java(c)), None)
        s.loop = next((p for p, c, w in procs if w == s.path and is_start_loop(c)), None)
        s.screens = [x for x in scr if x[1] == s.name and not x[2].startswith('Dead')]
        s.load_props()
        s.update_players()


def java_alive(server):
    for p, c, w in scan_procs():
        if w == server.path and is_java(c):
            return True
    return False


BACKUP_LOCK = '/tmp/mc-backup.lock'   # backup.sh 打包時拿著這個鎖


def backup_running():
    """有 backup.sh 正在打包地圖時回傳 True（這時關服會讓備份不完整）"""
    try:
        with open(BACKUP_LOCK, 'a') as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(f, fcntl.LOCK_UN)
    except OSError:
        pass
    return False


BUSY_BACKUP = '正在備份地圖（約 1 分鐘），完成後再試，不然備份會不完整'


def stuff(s, text):
    """把一行指令送進伺服器主控台（screen 的分頁 0），等於在主控台打字再按 Enter"""
    if not s.screens:
        return False
    pid, name, _ = s.screens[0]
    # screen 的 stuff 會把 ^X、\ 當成跳脫字元（例如 tp @p ^ ^ ^5 會變掉），先跳脫成原本的字
    text = text.replace('\\', '\\\\').replace('^', '\\^')
    rc, _ = sh(['screen', '-S', f'{pid}.{name}', '-p', '0', '-X', 'stuff', text + '\r'])
    return rc == 0


def rcon_command(s, command, timeout=5):
    """透過 RCON（只連 127.0.0.1）送一行指令；成功回傳回應文字，沒開 RCON、連不上或密碼錯回傳 None"""
    if s.props.get('enable-rcon', 'false').lower() != 'true' or not s.props.get('rcon.password'):
        return None

    def pack(rid, kind, body):
        data = struct.pack('<ii', rid, kind) + body.encode('utf-8') + b'\0\0'
        return struct.pack('<i', len(data)) + data

    def recv_exact(sock, n):
        buf = b''
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise OSError('closed')
            buf += chunk
        return buf

    def read_packet(sock):
        size = struct.unpack('<i', recv_exact(sock, 4))[0]
        data = recv_exact(sock, size)
        rid, kind = struct.unpack('<ii', data[:8])
        return rid, kind, data[8:-2].decode('utf-8', 'replace')

    try:
        port = int(s.props.get('rcon.port') or 25575)
        with socket.create_connection(('127.0.0.1', port), timeout) as sock:
            sock.sendall(pack(1, 3, s.props['rcon.password']))
            rid, _, _ = read_packet(sock)
            if rid == -1:
                return None
            sock.sendall(pack(2, 2, command))
            try:
                return read_packet(sock)[2]
            except OSError:       # stop 之後伺服器可能還沒回應就斷線
                return ''
    except (OSError, ValueError, struct.error):
        return None


def send_command(s, text, timeout=120):
    """送一行指令。RCON 優先（有回應才算送達，save-all flush 會等存完），沒開 RCON 或連不上才退回 screen。
    回傳 'rcon'、'screen'，都失敗回傳 None"""
    if rcon_command(s, text, timeout) is not None:
        return 'rcon'
    return 'screen' if stuff(s, text) else None


def stopping_logged(s, offset):
    try:
        with open(s.logfile, 'rb') as f:
            f.seek(offset)
            return re.search(rb'Stopping (the )?server', f.read()) is not None
    except OSError:
        return False


def send_stop(s, wait=6):
    """送出 stop。先走 screen 主控台；幾秒內記錄沒出現關閉訊息（主控台沒收到），就改用 RCON。
    回傳 'screen'、'rcon'，兩種都失敗回傳 None"""
    try:
        offset = os.path.getsize(s.logfile)
    except OSError:
        offset = 0
    if stuff(s, 'stop'):
        end = time.time() + wait
        while time.time() < end:
            if stopping_logged(s, offset) or not java_alive(s):
                return 'screen'
            time.sleep(0.5)
    return 'rcon' if rcon_command(s, 'stop') is not None else None


# ───────────────────────── Discord 機器人（systemd 服務） ─────────────────────────

class Bot:
    def __init__(self, path, unit_file):
        self.path = os.path.realpath(path)
        self.name = os.path.basename(self.path)
        self.unit_file = unit_file
        self.unit = os.path.basename(unit_file)   # 例如 mc-discord-bot.service
        self.load = ''        # loaded / not-found
        self.active = ''      # active / inactive / failed / activating …
        self.enabled = ''     # enabled / disabled …
        self.pid = None

    @property
    def envfile(self):
        return os.path.join(self.path, 'bot.env')

    def is_mc(self):
        """是不是 Minecraft 通知機器人（設定裡有 SERVER_DIR）；其他機器人不顯示監測與切換"""
        for f in (self.envfile, os.path.join(self.path, 'bot.env.example')):
            if os.path.exists(f):
                return 'SERVER_DIR' in env_read(f)
        return False

    def target(self):
        """bot.env 裡 SERVER_DIR 指向的伺服器資料夾名稱"""
        d = env_read(self.envfile).get('SERVER_DIR')
        return os.path.basename(os.path.realpath(os.path.expanduser(d))) if d else None

    def installed(self):
        return self.load == 'loaded'

    def status(self):
        """回傳 (文字, 顏色種類)"""
        if not self.installed():
            return '○ 未安裝服務', 'warn'
        if self.active == 'active':
            return '● 執行中', 'ok'
        if self.active in ('activating', 'reloading'):
            return '◐ 啟動中', 'warn'
        if self.active == 'failed':
            return '✕ 失敗', 'err'
        return '○ 已停止', 'err'


def env_read(path):
    res = {}
    for l in read(path).splitlines():
        l = l.strip()
        if l and not l.startswith('#') and '=' in l:
            k, v = l.split('=', 1)
            v = v.strip()
            if len(v) > 1 and v[0] == v[-1] and v[0] in '"\'':   # systemd 也會去掉引號
                v = v[1:-1]
            res[k.strip()] = v
    return res


def discover_bots(old):
    keep = {b.path: b for b in old}
    res = []
    for d in sorted(glob.glob(os.path.join(BOT_ROOT, '*'))):
        if not os.path.isdir(d):
            continue
        units = sorted(glob.glob(os.path.join(d, '*.service')))
        if not units:
            continue
        rp = os.path.realpath(d)
        b = keep.get(rp) or Bot(rp, units[0])
        b.unit_file, b.unit = units[0], os.path.basename(units[0])
        res.append(b)
    return res


def refresh_bots(bots):
    for b in bots:
        _, out = sh(['systemctl', 'show', b.unit, '-p', 'LoadState', '-p', 'ActiveState',
                     '-p', 'UnitFileState', '-p', 'MainPID'], timeout=5)
        kv = dict(l.split('=', 1) for l in out.splitlines() if '=' in l)
        b.load = kv.get('LoadState', '')
        b.active = kv.get('ActiveState', '')
        b.enabled = kv.get('UnitFileState', '')
        try:
            pid = int(kv.get('MainPID', '0'))
        except ValueError:
            pid = 0
        b.pid = pid or None


def bot_ctl(b, action):
    rc, out = sh(['sudo', '-n', 'systemctl', action, b.unit], timeout=30)
    if rc == 0:
        return True, ''
    return False, (out.strip().splitlines() or ['（沒有錯誤訊息）'])[-1][:100]


# ───────────────────────── 使用中的伺服器與排程 ─────────────────────────

def level_name(path):
    """server.properties 的 level-name（地圖資料夾名稱），沒設定就是 world"""
    for l in read(os.path.join(path, 'server.properties')).splitlines():
        if l.startswith('level-name='):
            v = l.split('=', 1)[1].strip()
            # 這個檔案模組也能改：有 / 或 .. 的名稱會指到伺服器資料夾外面
            return v if v and not re.search(r'[/\\]', v) and not v.startswith(('.', '-')) else 'world'
    return 'world'


def get_active():
    return read(ACTIVE_FILE).strip().split('\n')[0].strip()


def set_active(name):
    with open(ACTIVE_FILE, 'w', encoding='utf-8') as f:
        f.write(name + '\n')


MC_CRON_SH = r'''#!/usr/bin/env bash
# 由 vm 產生：排程只作用在「使用中的伺服器」（~/.mc-active，在 vm 選伺服器按 a 切換）
# 用法：mc-cron.sh boot|backup|warn|restart|weekly|clean|status
ROOT="${VM_ROOT:-$HOME/server}"
ACTIVE=$(head -n 1 "$HOME/.mc-active" 2>/dev/null | tr -d '[:space:]')
DIR="$ROOT/$ACTIVE"
need_active() {
  if [ -z "$ACTIVE" ] || [ ! -d "$DIR" ]; then
    echo "找不到使用中的伺服器（~/.mc-active = '$ACTIVE'），請在 vm 選一台按 a"
    exit 1
  fi
}
send() { python3 "$HOME/vm.py" --send "$1" "$2" > /dev/null 2>&1 || /usr/bin/screen -S "$1" -p 0 -X stuff "$2^M"; }
# stop 先走 screen、沒反應就改用 RCON（vm.py --stop）；vm.py 執行不了時才退回單純的 screen
stop_server() { python3 "$HOME/vm.py" --stop "$1" > /dev/null 2>&1 || send "$1" "stop"; }
case "$1" in
  boot)    need_active; python3 "$HOME/vm.py" --isolate "$ACTIVE" || exit 1; rm -f "/tmp/stop-$ACTIVE"; cd "$DIR" && /usr/bin/screen -dmS "$ACTIVE" ./start.sh ;;
  backup)  need_active; "$DIR/backup.sh" ;;
  warn)    need_active; send "$ACTIVE" "say Server will restart in 5 minutes" ;;
  restart) need_active; flock /tmp/mc-backup.lock true; stop_server "$ACTIVE" ;;
  weekly)
    # 安全關閉所有正在跑的伺服器（放停止標記），等存檔完成再重開 VM
    flock /tmp/mc-backup.lock true   # 備份還在打包就等它做完
    for d in "$ROOT"/*/; do
      n=$(basename "$d")
      if /usr/bin/screen -ls | grep -q "[0-9]\.${n//./\\.}[[:space:]]"; then
        touch "/tmp/stop-$n"
        stop_server "$n"
      fi
    done
    for i in $(seq 1 120); do     # 最多等 10 分鐘讓大型整合包存完檔
      pgrep -x java > /dev/null || break
      sleep 5
    done
    # 每週維護（伺服器都關好之後）：所有伺服器 7 天前的記錄、套件快取、系統日誌只留 7 天
    for d in "$ROOT"/*/; do
      find "$d/logs" "$d/crash-reports" "$d/debug" -type f -mtime +7 -delete 2>/dev/null
    done
    sudo apt-get clean
    sudo journalctl --vacuum-time=7d > /dev/null 2>&1
    sudo /sbin/reboot ;;
  clean)   need_active; find "$DIR/logs" "$DIR/crash-reports" "$DIR/debug" -type f -mtime +7 -delete 2>/dev/null ;;
  status)  echo "使用中的伺服器：${ACTIVE:-（未設定）}" ;;
  *)       echo "用法：$0 boot|backup|warn|restart|weekly|clean|status"; exit 1 ;;
esac
'''

CRON_BEGIN = '# >>> vm 排程：只作用在使用中的伺服器（vm 按 a 切換；c → 安裝／更新自動排程）'
CRON_END = '# <<< vm 排程'
CRON_BLOCK = [
    CRON_BEGIN,
    '# 時間是 UTC（台灣 -8 小時）',
    '@reboot $HOME/mc-cron.sh boot',
    '50 20 * * * $HOME/mc-cron.sh backup',
    '55 20 * * * $HOME/mc-cron.sh warn',
    '0 21 * * 1-6 $HOME/mc-cron.sh restart',
    '0 21 * * 0 $HOME/mc-cron.sh weekly',
    '0 22 * * * $HOME/mc-cron.sh clean',
    CRON_END,
]


def cron_read():
    """目前的排程；讀取失敗（不是「沒有排程」）回傳 None，免得寫回時把別的排程洗掉"""
    rc, out = sh(['crontab', '-l'], timeout=10)
    if rc == 0:
        return out.splitlines()
    return [] if 'no crontab' in out else None


def cron_installed(lines=None):
    return CRON_BEGIN in ((cron_read() if lines is None else lines) or [])


def cron_plan(lines):
    """回傳 vm 排程區塊以外的排程（之後換上新的區塊）"""
    kept, inside = [], False
    for l in lines:
        if l.strip() == CRON_BEGIN.strip():
            inside = True
            continue
        if inside:
            if l.startswith(CRON_END):
                inside = False
            continue
        kept.append(l)
    while kept and not kept[-1].strip():
        kept.pop()
    return kept


def cron_write(lines):
    try:
        p = subprocess.run(['crontab', '-'], input='\n'.join(lines) + '\n', text=True,
                           capture_output=True, timeout=10)
        return p.returncode == 0, (p.stdout + p.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return False, str(e)


# ───────────────────────── 網站（Caddy） ─────────────────────────

DOMAIN_RE = re.compile(r'^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$')
CADDYFILE = os.path.join(CADDY_DIR, 'Caddyfile')

SITE_STATIC = '''# vm 網站：{name}（靜態網頁，檔案在 {root}）
{domain} {{
	encode zstd gzip
	root * {root}
	file_server {{
		hide .*
	}}
}}
'''
SITE_PROXY = '''# vm 網站：{name}（轉給本機的程式）
{service_line}{domain} {{
	encode zstd gzip
	reverse_proxy 127.0.0.1:{port}
}}
'''


class Site:
    """/etc/caddy/<名稱>.caddy 描述的一個網站"""

    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)[:-len('.caddy')]
        t = read(path)
        # 第一個站台區塊：「網域 {」（跳過註解和 (片段) {）；有好幾個網域時取第一個
        m = re.search(r'^[ \t]*([^\s#{(][^{\n]*?)[ \t]*\{[ \t]*$', t, re.M)
        self.addr_line = m.group(0) if m else ''
        first = re.split(r'[\s,]+', m.group(1))[0] if m else ''
        self.domain = re.sub(r'^https?://', '', first).split('/')[0]
        m = re.search(r'reverse_proxy\s+(?:127\.0\.0\.1|localhost):(\d+)', t)
        self.port = m.group(1) if m else ''
        m = re.search(r'^\s*root\s+\*\s+(\S+)', t, re.M)
        self.root = m.group(1) if m else ''
        m = re.search(r'^#\s*service:\s*(\S+)', t, re.M)
        self.service = m.group(1) if m else ''
        m = re.search(r'^#\s*manage:\s*(/\S+)', t, re.M)
        self.manage = os.path.realpath(m.group(1)) if m and root_only(m.group(1)) else ''
        if self.root and not self.port:
            self.kind = 'static'
        elif self.manage or os.path.isfile(pkg_install(self.name)):
            self.kind = 'app'
        else:
            self.kind = 'proxy'
        self.state = ''           # 程式的 systemctl is-active（沒有程式的網站看 Caddy）
        self.status = ''          # 網站程式自己的狀態摘要（vm-menu 的 status 行）

    def target(self):
        if self.kind == 'static':
            return f'靜態網頁 ~/web/{self.name}'
        if self.kind == 'app':
            return '網站程式' + (f'（{self.status}）' if self.status else '')
        return f'本機 {self.port or "?"} 埠' + (f'（{self.service}）' if self.service else '')


def pkg_install(name):
    return os.path.join(WEB_DIR, name, 'install.sh')


def install_cmd(name, mode=''):
    return f'sudo bash {shlex.quote(pkg_install(name))} {mode}'.strip()


def app_packages():
    """~/web 底下附 install.sh 的資料夾 = 網站程式的安裝檔"""
    try:
        return sorted(n for n in os.listdir(WEB_DIR) if NAME_RE.match(n) and os.path.isfile(pkg_install(n)))
    except OSError:
        return []


def pkg_kind(name):
    """install.sh 開頭註解的「# vm-kind: 種類」；沒有就是網站程式，回傳 ''"""
    m = re.search(r'^#\s*vm-kind:\s*(\w+)', '\n'.join(read(pkg_install(name)).splitlines()[:30]), re.M)
    return m.group(1) if m else ''


def pending_apps(kind=''):
    """有安裝檔、還沒裝好的程式：kind 空白 = 網站程式，vpn = VPN"""
    return [n for n in app_packages() if pkg_kind(n) == kind and not app_installed(n)]


def service_file(name):
    return os.path.join(SERVICE_DIR, f'{name}.conf')


class Service:
    """/etc/vm-apps/<名稱>.conf 描述的程式（VPN）；選單和網站程式共用 app_menu、app_action"""

    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)[:-len('.conf')]
        t = read(path)
        m = re.search(r'^#\s*service:\s*(\S+)', t, re.M)
        self.service = m.group(1) if m else self.name
        m = re.search(r'^#\s*manage:\s*(/\S+)', t, re.M)
        self.manage = os.path.realpath(m.group(1)) if m and root_only(m.group(1)) else ''
        self.state = sh(['systemctl', 'is-active', self.service], timeout=5)[1].strip()
        self.status = ''


def discover_services():
    return [Service(p) for p in sorted(glob.glob(os.path.join(SERVICE_DIR, '*.conf')))]


def root_only(path):
    """檔案和上層資料夾都是 root 擁有、只有 root 能改（用 sudo 自動執行前先確認）"""
    try:
        p = os.path.realpath(path)
        if not os.path.isfile(p):
            return False
        while True:
            st = os.stat(p)
            if st.st_uid != 0 or st.st_mode & 0o022:
                return False
            if p == '/':
                return True
            p = os.path.dirname(p)
    except OSError:
        return False


def app_menu(x):
    """網站程式提供的管理選單：sudo <manage> vm-menu 每行一項，用 tab 分隔
         status  摘要文字                         顯示在主畫面和選單標題
         item    名稱  動作  參數  [說明]  [清單參數]
       動作：show 顯示輸出　run 在終端機執行　confirm 確認後執行　input 輸入後執行（空白分隔，取代參數裡的 {}，沒有 {} 就接在後面）
             ask 和 input 一樣，但在終端機執行（要看完整輸出，例如 QR code）
             pick 從「清單參數」印出的每一行選一個（取代 {}），大寫 Y 確認後在終端機執行　install 執行 install.sh 加上參數
       說明裡的 | 是換行，{} 換成選到的項目；回傳 (摘要, [項目])"""
    if not x.manage:
        return '', []
    rc, out = sh(['sudo', '-n', x.manage, 'vm-menu'], timeout=5)
    status, items = '', []
    if rc != 0:
        return '', []
    for l in out.splitlines():
        f = [clean(c) for c in l.split('\t')]
        if f[0] == 'status' and len(f) > 1:
            status = f[1].strip()
        elif f[0] == 'item' and len(f) >= 4 and f[2] in ('show', 'run', 'confirm', 'input', 'ask', 'pick', 'install'):
            items.append({'label': f[1], 'act': f[2], 'args': f[3], 'msg': f[4] if len(f) > 4 else '',
                          'list': f[5] if len(f) > 5 else ''})
    return status, items


def pkg_files(name):
    """從電腦傳來的檔案（vm.bat 的清單）；沒有清單時是 ~/web/<名稱> 裡全部的檔案"""
    base = os.path.join(WEB_DIR, name)
    listed = [l for l in read(os.path.join(APP_FILES, name)).splitlines() if l]
    if listed:
        return sorted(listed)
    res = []
    for root, dirs, files in os.walk(base):
        res += [os.path.relpath(os.path.join(root, f), base).replace(os.sep, '/') for f in files]
    return sorted(res)


def pkg_hash(name):
    """網站程式安裝檔的雜湊（判斷新版有沒有套用過）"""
    h = hashlib.sha256()
    base = os.path.join(WEB_DIR, name)
    for rel in pkg_files(name):
        h.update(rel.encode() + b'\0')
        try:
            with open(os.path.join(base, rel), 'rb') as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b''):
                    h.update(chunk)
        except OSError:
            pass
    return h.hexdigest()


def app_installed(name):
    return os.path.exists(service_file(name) if pkg_kind(name) else site_file(name))


def app_key(name):
    """在 vm 哪個按鍵管理"""
    return 'V' if pkg_kind(name) == 'vpn' else 'w'


def app_record(name):
    return read(os.path.join(APP_STATE, name)).strip()


def app_outdated(name):
    """裝好了，但安裝檔和上次裝好時不一樣（新版還沒套用）；沒有紀錄時不算"""
    rec = app_record(name)
    return bool(rec) and os.path.isfile(pkg_install(name)) and app_installed(name) and rec != pkg_hash(name)


def app_mark(name):
    os.makedirs(APP_STATE, exist_ok=True)
    with open(os.path.join(APP_STATE, name), 'w', encoding='utf-8') as f:
        f.write(pkg_hash(name) + '\n')


def app_done(name, rc):
    """install.sh 執行完：成功就記下這個版本"""
    if rc == 0 and app_installed(name):
        app_mark(name)
    return rc


def fill_args(args, vals):
    """參數裡的 {} 換成 vals（單獨一個 {} 換成多個參數，夾在文字裡就用空白接起來）；沒有 {} 就接在後面"""
    a = shlex.split(args)
    if not any('{}' in x for x in a):
        return a + vals
    res = []
    for x in a:
        if x == '{}':
            res += vals
        else:
            res.append(x.replace('{}', ' '.join(vals)))
    return res


def archive_names(path):
    """壓縮檔裡的檔名（只看 zip、tar.gz；其他格式回傳 []）"""
    low = path.lower()
    try:
        if low.endswith('.zip'):
            with zipfile.ZipFile(path) as z:
                return [n.replace('\\', '/') for n in z.namelist()]   # Windows 做的 zip 可能用 \
        if low.endswith(('.tar.gz', '.tgz')):
            with tarfile.open(path) as t:
                return t.getnames()
    except Exception:  # noqa: BLE001  傳到一半的檔案會丟 EOFError、zlib.error
        pass
    return []


def app_archive(path):
    """壓縮檔裡只有一個資料夾、它裡面有 install.sh = 網站程式；回傳資料夾名稱，不是就回傳 ''"""
    names = [n.removeprefix('./') for n in archive_names(path) if n.strip('./')]
    tops = {n.split('/')[0] for n in names}
    top = next(iter(tops)) if len(tops) == 1 else ''
    return top if top and f'{top}/install.sh' in names else ''


def is_app_item(p):
    return os.path.isfile(os.path.join(p, 'install.sh')) if os.path.isdir(p) else bool(app_archive(p))


def sync_manifest(name):
    """vm.bat 附的 .vm-files 是電腦上資料夾的完整檔案清單。上次清單有、這次沒有的檔案刪掉
    （電腦上刪掉或改名的）；VM 上自己產生的檔案不在清單裡，不會動"""
    dest = os.path.join(WEB_DIR, name)
    mf = os.path.join(dest, '.vm-files')
    if not os.path.isfile(mf):
        return
    new = {l for l in read(mf).splitlines() if l}
    os.remove(mf)
    old = {l for l in read(os.path.join(APP_FILES, name)).splitlines() if l}
    for rel in sorted(old - new):
        p = os.path.normpath(os.path.join(dest, rel))
        if p.startswith(dest + os.sep) and os.path.isfile(p):
            rm(p)
            d = os.path.dirname(p)
            while d != dest and not listdir(d):
                try:
                    os.rmdir(d)
                except OSError:
                    break
                d = os.path.dirname(d)
    os.makedirs(APP_FILES, exist_ok=True)
    with open(os.path.join(APP_FILES, name), 'w', encoding='utf-8') as f:
        f.write('\n'.join(sorted(new)) + '\n')


def merge_packages():
    """把 ~/web-inbox 裡的網站程式（附 install.sh 的資料夾，或只包一個這種資料夾的 zip、tar.gz）
    放進 ~/web/<名稱>；資料夾和 ~/web/<名稱> 合併（vm.bat 只傳有變動的檔案）。回傳 (放好的名稱, 錯誤訊息)"""
    done, errs = [], []
    static = {x.name for x in discover_sites() if x.kind == 'static'}
    for d in inbox_items(SITE_INBOX, None):
        n = os.path.basename(d)
        if not os.path.isfile(os.path.join(d, 'install.sh')) and (n in static or not os.path.isfile(pkg_install(n))):
            continue        # 一般網頁檔案（例如靜態網站的新版），交給網站選單處理
        if n in static:
            errs.append(f'{n}：已經是靜態網站，網站程式要換一個資料夾名稱')
            continue
        if not NAME_RE.match(n):
            errs.append(f'{n}：資料夾名稱就是網站名稱，只能用英文、數字、- 和 _；改名後再上傳')
            continue
        try:
            dest = os.path.join(WEB_DIR, n)
            shutil.copytree(d, dest, dirs_exist_ok=True)
            sync_manifest(n)
            shutil.rmtree(d, ignore_errors=True)
            done.append(n)
        except OSError as e:
            errs.append(f'{n}：{str(e)[:120]}')
    for z in inbox_items(SITE_INBOX, ('.zip', '.tar.gz', '.tgz')):
        n = app_archive(z)
        if not n:
            continue
        if not NAME_RE.match(n):
            errs.append(f'{os.path.basename(z)}：裡面的資料夾名稱 {n} 就是網站名稱，只能用英文、數字、- 和 _')
            continue
        if n in static:
            errs.append(f'{os.path.basename(z)}：{n} 已經是靜態網站，網站程式要換一個資料夾名稱')
            continue
        stage = os.path.join(SITE_INBOX, '.pkg-extract')
        shutil.rmtree(stage, ignore_errors=True)
        try:
            extract_archive(z, stage)
            shutil.copytree(os.path.join(stage, n), os.path.join(WEB_DIR, n), dirs_exist_ok=True)
            rm(z)
            done.append(n)
        except Exception as e:  # noqa: BLE001
            errs.append(f'{os.path.basename(z)}：{str(e)[:120]}')
        finally:
            shutil.rmtree(stage, ignore_errors=True)
    return list(dict.fromkeys(done)), errs


def update_apps(done, out=print):
    """setup、--web-update 用：剛放進新檔案、或上次沒更新成功的網站程式直接更新；回傳失敗的數量"""
    bad = 0
    for n in app_packages():
        if not app_installed(n):
            if n in done:
                out(f'{n} 已放進 ~/web/{n}，還沒安裝：在 vm 按 {app_key(n)} 安裝')
            continue
        if n not in done and not app_record(n):
            app_mark(n)        # 沒有紀錄（例如手動裝的）：記下現在的版本，不自動更新
            continue
        if n in done or app_outdated(n):
            if app_done(n, run_cmd(install_cmd(n, '--update'))) != 0:
                bad += 1
                out(f'{n} 更新失敗；修正後在 vm 按 {app_key(n)} → {n} → 更新程式')
    return bad


def discover_sites():
    sites = [Site(p) for p in sorted(glob.glob(os.path.join(CADDY_DIR, '*.caddy')))]
    units = sorted({x.service for x in sites if x.service} | ({'caddy'} if sites else set()))
    if units:
        try:   # 只讀 stdout：一行對一個服務
            out = subprocess.run(['systemctl', 'is-active'] + units, capture_output=True, text=True,
                                 timeout=10).stdout.split()
        except (OSError, subprocess.SubprocessError):
            out = []
        st = dict(zip(units, out))
        for x in sites:
            x.state = st.get(x.service or 'caddy', '')
    return sites


def site_file(name):
    return os.path.join(CADDY_DIR, f'{name}.caddy')


def sudo_write(path, text, mode='644'):
    """用 sudo 寫入系統檔案（/etc/caddy、/var/www）；回傳 (成功, 錯誤訊息)"""
    p = subprocess.run(['sudo', '-n', 'tee', path], input=text, text=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if p.returncode != 0:
        return False, p.stderr.strip()
    sh(['sudo', '-n', 'chmod', mode, path])
    return True, ''


CADDY_DEFAULT = ':80{root*/usr/share/caddyfile_server}'   # Caddy 套件附的範例 Caddyfile（去掉註解與空白）


def caddy_is_default(text):
    body = ''.join(l for l in text.splitlines() if not l.lstrip().startswith('#'))
    return re.sub(r'\s+', '', body) in ('', CADDY_DEFAULT)


def caddy_import(name, add=True):
    """在 Caddyfile 加上（或拿掉）import <名稱>.caddy；Caddyfile 還是套件附的範例時整個換掉"""
    line = f'import {name}.caddy'
    cur = read(CADDYFILE)
    lines = cur.splitlines()
    if add:
        if line in (l.strip() for l in lines):
            return True, ''
        new = line + '\n' if caddy_is_default(cur) else cur.rstrip('\n') + '\n' + line + '\n'
    else:
        new = '\n'.join(l for l in lines if l.strip() != line).rstrip('\n') + '\n'
    return sudo_write(CADDYFILE, new)


def caddy_apply():
    """檢查 Caddy 設定並重新載入；回傳 (成功, 錯誤訊息)"""
    rc, out = sh(['sudo', '-n', 'caddy', 'validate', '--config', CADDYFILE, '--adapter', 'caddyfile'], timeout=30)
    if rc != 0:
        lines = [l for l in clean(out).splitlines() if l.strip()]
        return False, lines[-1] if lines else 'caddy validate 失敗'
    rc, out = sh('sudo -n systemctl reload caddy || sudo -n systemctl restart caddy', timeout=60)
    return rc == 0, out.strip()


def public_ip():
    try:
        with urllib.request.urlopen('https://api.ipify.org', timeout=8) as r:
            return r.read().decode().strip()
    except Exception:  # noqa: BLE001
        return ''


def resolve(domain):
    rc, out = sh(['getent', 'ahostsv4', domain], timeout=10)
    return out.split()[0] if rc == 0 and out.split() else ''


CADDY_INSTALL = ('command -v caddy >/dev/null || { '
                 'sudo apt-get update -q && sudo apt-get install -y -q debian-keyring debian-archive-keyring '
                 'apt-transport-https curl gnupg && '
                 'curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | '
                 'sudo gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg && '
                 'curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt | '
                 'sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null && '
                 'sudo apt-get update -q && sudo apt-get install -y -q caddy || '
                 '{ sudo rm -f /etc/apt/sources.list.d/caddy-stable.list; '
                 'sudo apt-get update -q && sudo apt-get install -y -q caddy; }; }')


def valid_port(v):
    return bool(re.fullmatch(r'[0-9]{4,5}', v)) and 1024 < int(v) < 65536


def www_dir(root):
    """靜態網站的資料夾一定要是 /var/www/<名稱>（避免刪到別的地方）"""
    return bool(root) and os.path.dirname(os.path.realpath(root)) == WWW_ROOT


def publish_site(src, root):
    """把 ~/web/<名稱> 的檔案發布到 /var/www/<名稱>（Caddy 讀不到家目錄）；成功回傳 ''"""
    if not www_dir(root):
        return f'網頁資料夾 {root} 不在 {WWW_ROOT}/ 底下，為了安全不自動發布'
    q, r = shlex.quote(src), shlex.quote(root)
    rc, out = sh(f'sudo -n mkdir -p {r} && sudo -n find {r} -mindepth 1 -delete && sudo -n cp -r {q}/. {r}/ && '
                 f'sudo -n chown -R root:root {r} && sudo -n chmod -R a+rX,go-w {r}', timeout=300)
    return '' if rc == 0 else (clean(out).strip()[-150:] or '發布失敗')


def port_listening(port):
    rc, out = sh(['ss', '-Hltn', f'sport = :{port}'], timeout=5)
    return rc == 0 and bool(out.strip())


# ───────────────────────── 新增伺服器 ─────────────────────────

# 新增伺服器時寫進 server.properties 的預設值（會蓋掉整合包原本的設定；之後在 e → 編輯 server.properties 自己改）
NEW_SERVER_PROPS = {
    'online-mode': 'true',      # 只允許正版帳號（白名單才不會被冒名）
    'difficulty': 'hard',
    'max-players': 10,          # 初始化時另外設定過人數上限的話，以那個為準（apply_defaults 會接著套用）
    'spawn-protection': 16,
    'view-distance': 8,
    'simulation-distance': 6,
    'max-tick-time': -1,        # 關掉卡頓看門狗：整合包第一次載入區塊很慢，不然會被強制關服、一直重開
}

START_SH = '''#!/usr/bin/env bash
# 由 vm 產生：反覆執行 run.sh；有停止標記 /tmp/stop-{name} 就不再重開
# run.sh 用沒有 sudo 權限的 {user} 帳號執行。這個檔案會由 vm 換回原樣，要改啟動方式請改 run.sh
cd {dir} || exit 1
while true; do
  if ! python3 "$HOME/vm.py" --share {name}; then
    echo "權限設定失敗，沒有開服（看上面的錯誤訊息）"
    sleep 20
    exit 1
  fi
  sudo -n -H -u {user} -- ./run.sh
  if [ -f /tmp/stop-{name} ]; then
    rm -f /tmp/stop-{name}
    echo "Auto-restart disabled. Server is now stopped."
    break
  fi
  echo "Server stopped. Restarting in 10 seconds... Press Ctrl+C to cancel."
  sleep 10
  if [ -f /tmp/stop-{name} ]; then
    rm -f /tmp/stop-{name}
    echo "Auto-restart disabled. Server is now stopped."
    break
  fi
done
'''

BACKUP_SH = '''#!/usr/bin/env bash
# 由 vm 產生：存檔暫停寫入 → 打包世界 → 恢復寫入；失敗時不刪舊備份
DIR={dir}
BK={backups}
mkdir -p -m 700 "$BK"
cd "$DIR" || exit 1
LEVEL=$(grep -m1 '^level-name=' server.properties 2>/dev/null | cut -d= -f2- | tr -d '\\r')
LEVEL=${{LEVEL:-world}}
case "$LEVEL" in */*|.*|-*) echo "level-name 不能用：$LEVEL"; exit 1 ;; esac
exec 9> /tmp/mc-backup.lock
flock 9   # 排程的重啟會等備份做完
# 指令優先走 RCON（有回應才算送達），RCON 沒開或連不上才退回 screen
send() {{ python3 "$HOME/vm.py" --send {name} "$1" > /dev/null 2>&1 || /usr/bin/screen -S {name} -p 0 -X stuff "$1^M"; }}
# 不管怎麼結束（失敗、Ctrl+C）都恢復存檔
trap 'send save-on' EXIT
send save-off
send "save-all flush"
sleep 30
OUT="$BK/{name}-$(TZ=Asia/Taipei date +%F_%H%M).tar.gz"
# Minecraft 建立的檔案有些只有 {user} 自己能讀，由它來讀；備份檔還是自己的帳號寫，它碰不到
AS=()
if find "$LEVEL" -user {user} -print -quit 2>/dev/null | grep -q .; then AS=(sudo -n -u {user} --); fi
if nice -n 10 "${{AS[@]}}" tar -czf - "$LEVEL" > "$OUT.part"; then   # 降低優先順序，壓縮時伺服器比較不會卡
  mv "$OUT.part" "$OUT"
  # 只刪這台伺服器 7 天前的備份，而且至少留 3 份（比對日期格式，不會算到名稱開頭相同的其他伺服器）
  ls -1t "$BK"/{name}-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_[0-9][0-9][0-9][0-9].tar.gz 2>/dev/null | tail -n +4 | while read -r f; do
    find "$f" -mtime +7 -delete
  done
  echo "備份完成：$OUT"
else
  rm -f "$OUT.part"
  echo "備份失敗（硬碟滿了？），舊的備份沒有刪"
  exit 1
fi
'''


def safe_write(path, text, mode=0o664):
    """先寫到新的暫存檔再換上：伺服器資料夾裡的東西模組也能改，直接開檔寫入會跟著符號連結寫到別的地方"""
    fd, tmp = tempfile.mkstemp(prefix='.vm-', dir=os.path.dirname(path))
    try:
        with open(fd, 'w', encoding='utf-8') as f:
            f.write(text)
            os.fchmod(f.fileno(), mode)
        os.replace(tmp, path)
    except BaseException:
        rm(tmp)
        raise


def no_link(path):
    """讀出來改完再寫回去之前先檢查：符號連結可能指到密碼檔，內容會被抄進伺服器資料夾"""
    if os.path.islink(path):
        raise OSError(f'{path} 是符號連結，為了安全不修改')


SCRIPTS = {'start.sh': START_SH, 'backup.sh': BACKUP_SH}


def script_text(dest, fn):
    dest = os.path.realpath(dest)
    return SCRIPTS[fn].format(dir=dest, name=os.path.basename(dest), backups=BACKUP_DIR, user=MC_USER)


def write_scripts(dest, which=tuple(SCRIPTS)):
    """寫入 vm 版的 start.sh、backup.sh（可以只寫缺少的那幾個）"""
    for fn in which:
        safe_write(os.path.join(dest, fn), script_text(dest, fn), 0o755)


def kv_update(path, updates, mode=None):
    """改寫 名稱=值 格式的檔案（bot.env、server.properties），保留註解和其他行；值為 None 代表刪掉那一行"""
    no_link(path)
    out, done = [], set()
    for l in read(path).splitlines():
        s = l.strip()
        k = s.split('=', 1)[0].strip() if '=' in s and not s.startswith('#') else None
        if k in updates:
            done.add(k)
            if updates[k] is not None:
                out.append(f'{k}={updates[k]}')
            continue
        out.append(l)
    out += [f'{k}={v}' for k, v in updates.items() if k not in done and v is not None]
    if mode is None:
        mode = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else 0o664
    safe_write(path, '\n'.join(out) + '\n', mode)


# ───────────────────────── Minecraft 專用帳號 ─────────────────────────
# 模組是別人寫的程式。用自己的帳號（可以 sudo）執行，一個惡意模組就能拿走整台 VM，所以改用 MC_USER：
#   ・伺服器資料夾的檔案屬於自己，另外用 ACL 讓 MC_USER 讀寫；它新建的檔案自己也能讀寫
#   ・資料夾最上層有 sticky 位元：MC_USER 換不掉、刪不掉 start.sh、backup.sh（這兩個由自己的帳號執行）

SRV_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
ACL_ACCESS, ACL_DEFAULT = 'system.posix_acl_access', 'system.posix_acl_default'
ACL_USER_OBJ, ACL_USER, ACL_GROUP_OBJ, ACL_MASK, ACL_OTHER = 1, 2, 4, 16, 32
NO_ID = 0xffffffff


def as_mc(script):
    """改用 MC_USER 執行一段 bash 指令"""
    return f'sudo -n -H -u {MC_USER} -- bash -c {shlex.quote(script)}'


def mc_uid():
    try:
        return pwd.getpwnam(MC_USER).pw_uid
    except KeyError:
        return None


def ensure_mc_user():
    """沒有 MC_USER 就建立，並擋住它不該碰的東西；回傳它的 uid"""
    if mc_uid() is None:
        rc, out = sh(['sudo', '-n', 'useradd', '--system', '--user-group', '--create-home', '--home-dir', MC_HOME,
                      '--shell', '/usr/sbin/nologin', MC_USER], timeout=120)
        if rc != 0:
            raise OSError(f'無法建立 {MC_USER} 帳號：{out.strip()[:150]}')
    # MC_USER 可以經過家目錄（但列不出內容），所以這些資料夾只留給自己
    for d in (BACKUP_DIR, BOT_ROOT, WEB_DIR, SERVER_INBOX, WORLD_INBOX, INBOX, SITE_INBOX, APP_STATE, APP_FILES):
        if os.path.isdir(d) and os.stat(d).st_uid == os.getuid():
            os.chmod(d, 0o700)
    return mc_uid()


def mc_firewall():
    """不讓 MC_USER 連 Caddy 的管理介面（可以改網站設定）和 Oracle 的執行個體資料；失敗回傳錯誤訊息"""
    for dst, port in (('127.0.0.1', 2019), ('169.254.169.254', 80)):
        rule = ['-d', dst, '-p', 'tcp', '--dport', str(port), '-m', 'owner', '--uid-owner', MC_USER, '-j', 'REJECT']
        if sh(['sudo', '-n', 'iptables', '-C', 'OUTPUT'] + rule)[0] == 0:
            continue
        rc, out = sh(['sudo', '-n', 'iptables', '-I', 'OUTPUT', '1'] + rule)
        if rc != 0:
            return out.strip()[:150]
        sh(['sudo', '-n', 'netfilter-persistent', 'save'], timeout=60)
    return ''


def acl_bytes(entries):
    return struct.pack('<I', 2) + b''.join(struct.pack('<HHI', *e) for e in entries)


def acl_shared(mc, mc_perm, ex):
    """自己和 MC_USER 都能用的 ACL；mc_perm = MC_USER 的權限，ex = 1 可執行（資料夾要能進入）"""
    users = sorted([(ACL_USER, 6 | ex, os.getuid()), (ACL_USER, mc_perm, mc)], key=lambda e: e[2])
    return acl_bytes([(ACL_USER_OBJ, 6 | ex, NO_ID), *users, (ACL_GROUP_OBJ, 4 | ex, NO_ID),
                      (ACL_MASK, 6 | ex, NO_ID), (ACL_OTHER, 0, NO_ID)])


def allow_enter(d, mc):
    """讓 MC_USER 可以經過資料夾 d（只有 x：不能列出、不能寫），保留 d 原本的 ACL"""
    st = os.stat(d)
    if st.st_mode & 0o001 or st.st_uid != os.getuid():
        return
    m = stat.S_IMODE(st.st_mode)
    try:
        raw = os.getxattr(d, ACL_ACCESS)
        cur = [struct.unpack_from('<HHI', raw, i) for i in range(4, len(raw), 8)]
    except OSError:
        cur = [(ACL_USER_OBJ, m >> 6 & 7, NO_ID), (ACL_GROUP_OBJ, m >> 3 & 7, NO_ID), (ACL_OTHER, m & 7, NO_ID)]
    mask = next((p for t, p, _ in cur if t == ACL_MASK), m >> 3 & 7)
    cur = [e for e in cur if e[0] != ACL_MASK and not (e[0] == ACL_USER and e[2] == mc)]
    cur += [(ACL_USER, 1, mc), (ACL_MASK, mask | 1, NO_ID)]
    os.setxattr(d, ACL_ACCESS, acl_bytes(sorted(cur, key=lambda e: (e[0], e[2]))))


def mc_share(path):
    """讓 MC_USER 可以讀寫這個伺服器資料夾。只能在伺服器沒在跑的時候執行。
    全程用檔案描述子、不跟著符號連結走，資料夾裡被放了連結也不會改到外面的檔案"""
    path = os.path.realpath(path)
    mc = ensure_mc_user()
    d = os.path.dirname(path)
    while d != '/':
        allow_enter(d, mc)
        d = os.path.dirname(d)
    me = os.getuid()
    rc, out = sh(['sudo', '-n', 'chown', '-hR', '-P', f'{me}:{os.getgid()}', path], timeout=1800)
    if rc != 0:
        raise OSError(f'無法變更擁有者：{out.strip()[:150]}')
    tree = acl_shared(mc, 7, 1)
    os.chmod(path, 0o1770)
    os.setxattr(path, ACL_ACCESS, tree)
    os.setxattr(path, ACL_DEFAULT, tree)
    for root, dirs, files, dfd in os.fwalk(path):
        for n in dirs + files:
            try:
                fd = os.open(n, os.O_PATH | os.O_NOFOLLOW, dir_fd=dfd)
            except FileNotFoundError:
                continue
            try:
                st = os.fstat(fd)
                p = f'/proc/self/fd/{fd}'
                if st.st_uid != me:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    os.setxattr(p, ACL_ACCESS, tree)
                    os.setxattr(p, ACL_DEFAULT, tree)
                elif stat.S_ISREG(st.st_mode):
                    ex = 1 if st.st_mode & 0o111 else 0
                    own = root == path and n in SCRIPTS
                    os.setxattr(p, ACL_ACCESS, acl_shared(mc, 5 if own else 6 | ex, ex))
            finally:
                os.close(fd)


def isolate_server(path):
    """開服、備份前呼叫：確認 start.sh、backup.sh 是 vm 的版本（它們用自己的帳號執行，不能是整合包附的），
    不是就換掉，原本的改名成 .old。有問題丟 OSError"""
    path = os.path.realpath(path)
    name = os.path.basename(path)
    if not SRV_RE.fullmatch(name):
        raise OSError(f'資料夾名稱「{name}」有空白或特殊符號，請改成英文、數字、- 或 _')
    if not os.path.isfile(os.path.join(path, 'run.sh')):
        raise OSError(f'{name} 沒有 run.sh（把啟動 java 的指令放在 run.sh，start.sh 由 vm 產生）')
    ensure_mc_user()
    for fn in SCRIPTS:
        p = os.path.join(path, fn)
        if os.path.lexists(p):
            st = os.lstat(p)
            if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_mode & 0o100 \
                    and read(p) == script_text(path, fn):
                continue
            os.replace(p, p + '.old')
        write_scripts(path, (fn,))


def isolate_all(ok=print, warn=print):
    """所有伺服器改用 MC_USER 執行（更新 vm.py、初始化時）；回傳沒有成功的數量"""
    if os.path.exists(CRON_SCRIPT):     # 舊版每週重開 VM 前只等自己帳號的 java，要先換掉
        safe_write(CRON_SCRIPT, MC_CRON_SH, 0o755)
    ensure_mc_user()
    err = mc_firewall()
    if err:
        warn(f'防火牆規則沒有加上：{err}')
    bad = 0
    servers = discover([])
    refresh_servers(servers)
    for s in servers:
        try:
            isolate_server(s.path)
        except OSError as e:
            bad += 1
            warn(f'{s.name} 沒有改成用 {MC_USER} 執行：{e}')
            continue
        ok(f'{s.name} 會用 {MC_USER} 帳號執行' +
           ('（正在運行：要完全關服再開服才會生效，只按重啟不行）' if s.java or s.loop else ''))
    return bad


def used_ports(servers, skip=None):
    """所有伺服器用掉的（遊戲連接埠, RCON 連接埠）；skip = 不算進去的那台（修改它自己的連接埠時）"""
    game, rcon = set(), set()
    for s in servers:
        if s is skip:
            continue
        s.load_props()
        for key, bag in (('server-port', game), ('rcon.port', rcon)):
            try:
                bag.add(int(s.props.get(key, '')))
            except ValueError:
                pass
    return game, rcon


def free_port(start, taken):
    p = start
    while p in taken:
        p += 1
    return p


def port_sharers(s, servers):
    """和 s 用同一個遊戲連接埠的其他伺服器（遊戲連接埠可以共用，但同時只能開其中一台）"""
    port = s.props.get('server-port', '25565')
    return [x for x in servers if x is not s and x.props.get('server-port', '25565') == port]


FW_RULE = '-m state --state NEW -p tcp --dport {} -j ACCEPT'   # vm 開連接埠用的 iptables 規則


def open_port_script(port):
    """開放 VM 防火牆（iptables）的 TCP 連接埠：插在第一條 REJECT 前面；已開放就不重複加"""
    rule = FW_RULE.format(int(port))
    return (f'if sudo iptables -C INPUT {rule} 2>/dev/null; then echo "{port} 已經開放過了"; else '
            f'N=$(sudo iptables -L INPUT --line-numbers -n | awk \'$2=="REJECT"{{print $1; exit}}\'); '
            f'if [ -n "$N" ]; then sudo iptables -I INPUT "$N" {rule}; else sudo iptables -A INPUT {rule}; fi && '
            f'sudo netfilter-persistent save >/dev/null && echo "已開放 {port}"; fi')


def close_port_script(port):
    """關閉 vm 開過的 TCP 連接埠（只拿掉 open_port_script 加的那條規則）"""
    rule = FW_RULE.format(int(port))
    return (f'if sudo iptables -C INPUT {rule} 2>/dev/null; then '
            f'while sudo iptables -C INPUT {rule} 2>/dev/null; do sudo iptables -D INPUT {rule}; done && '
            f'sudo netfilter-persistent save >/dev/null && echo "已關閉 {port}"; else echo "{port} 本來就沒有開放"; fi')


def load_defaults():
    try:
        with open(DEFAULTS_FILE, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_defaults(d):
    safe_write(DEFAULTS_FILE, json.dumps(d, ensure_ascii=False, indent=2), 0o600)   # 可能有 CurseForge API 金鑰


def http_json(url, headers=None, timeout=10):
    req = urllib.request.Request(url, headers=dict({'User-Agent': 'vm-manager/1.0'}, **(headers or {})))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode('utf-8', 'replace')
    return json.loads(body) if body.strip() else None


def mojang_uuid(name):
    """查正版帳號的 UUID；查不到回傳 None"""
    try:
        d = http_json(f'https://api.mojang.com/users/profiles/minecraft/{urllib.parse.quote(name)}')
    except Exception:  # noqa: BLE001
        return None
    if not d or 'id' not in d:
        return None
    h = d['id']
    return d.get('name', name), f'{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}'


def merge_player_file(path, players, op=False):
    """把 [{name, uuid}] 加進 whitelist.json / ops.json，保留原有的人"""
    no_link(path)
    try:
        with open(path, encoding='utf-8') as f:
            cur = json.load(f)
        if not isinstance(cur, list):
            cur = []
    except (OSError, ValueError):
        cur = []
    have = {str(e.get('uuid', '')).lower() for e in cur if isinstance(e, dict)}
    for p in players:
        if p['uuid'].lower() in have:
            continue
        have.add(p['uuid'].lower())
        e = {'uuid': p['uuid'], 'name': p['name']}
        if op:
            e.update({'level': 4, 'bypassesPlayerLimit': False})
        cur.append(e)
    safe_write(path, json.dumps(cur, ensure_ascii=False, indent=2))


def find_world_root(base):
    """在 base 底下找含 level.dat 的資料夾（最淺的那個）"""
    best = None
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in ('__MACOSX',)]
        depth = root[len(base):].count(os.sep)
        if depth > 4:
            dirs[:] = []
            continue
        if 'level.dat' in files and (best is None or depth < best[0]):
            best = (depth, root)
    return best[1] if best else None


# ───────────────────────── 壓縮檔與整合包 ─────────────────────────

PACK_EXTS = ('.zip', '.mrpack', '.7z', '.rar')
WORLD_EXTS = ('.zip', '.tar.gz', '.tgz', '.tar', '.7z', '.rar')
UA = 'vm-manager/1.0 (Minecraft server manager)'


def safe_join(base, name):
    name = name.replace('\\', '/').lstrip('/')
    p = os.path.normpath(os.path.join(base, name))
    base = os.path.normpath(base)
    return p if p == base or p.startswith(base + os.sep) else None


COMMON_CJK = set('的一是不了人我在有他這这中大來来上國国個个到說说們们為为子和你地出道也時时年得就那要下以生會会自著着去之過过家學学對对可裡里後后小麼么心多天而能好都然沒没日於于起還还發发成事只作當当想看文無无開开手十用主行方又如前所本見见經经頭头面公同三已老從从動动兩两長长知民樣样現现分將将外但身些與与高意進进把法此實实回二理美點点月明其種种聲声全工己話话兒儿者向情部正名定女問问力機机給给等幾几很業业最間间新什打便位因重被走電电四第門门相次東东政海口使教西再平真聽听世氣气信北少關关並并內内加化由卻却代軍军產产入先山五太水萬万市眼體体別别處处總总才場场師师書书比住員员九笑性通目華华報报立馬马命張张活難难神數数件安表原車车白應应路期叫死常提感金何更反合放做系計计或司利受光王果親亲界及今京務务制解各任至清物台象記记邊边共風风戰战干接它許许八特覺觉望直服毛林題题建南度統统色字請请交愛爱讓让認认算論论百吃義义科怎元社術术結结六功指思非流每青管夫連连遠远資资隊队跟帶带花快條条院變变聯联言權权往展該该領领傳传近留紅红治決决周保達达辦办運运武半候七必城父強强步完革深區区即求品士轉转量空甚眾众技輕轻程告江語语英基派滿满式李息寫写呢識识極极令黃黄德收臉脸錢钱倒未持取設设始版雙双歷历越史商千片容研像找友孩站廣广改議议形委早房音火際际則则首單单據据導导影失拿網网香似斯專专石若兵弟誰谁校讀读志飛飞觀观爭争究包組组造落視视濟济喜離离雖虽壞坏興兴苦病傷伤圖图伺器世界整合模配置檔档案料夾夹啟启材質质曲幕冒險险魔法科技村莊庄島岛城堡怪物礦矿石鐵铁銅铜金鑽钻寶宝箱')


def zip_name_encoding(infos):
    """Windows 中文系統壓的 zip 常用 GBK／Big5 存檔名、沒標 UTF-8；找出能解開所有檔名的編碼"""
    raw = []
    for i in infos:
        if i.flag_bits & 0x800 or i.filename.isascii():
            continue
        try:
            raw.append(i.filename.encode('cp437'))
        except UnicodeError:
            pass   # 檔名已經是 Unicode（例如 zip 的 Unicode 路徑欄位），cp437 轉不回去，原樣使用
    if not raw:
        return None
    try:
        for b in raw:
            b.decode('utf-8')
        return 'utf-8'
    except UnicodeError:
        pass
    # GBK 和 Big5 常常都「解得開」，所以比較哪一種解出來的常用字比較多
    best, score = None, -1
    for enc in ('gbk', 'cp950'):   # cp950 = Windows 的 Big5（比 big5 多了 碁、裏、恒、€ 等字）
        try:
            text = ''.join(b.decode(enc) for b in raw)
        except UnicodeError:
            continue
        sc = sum(ch in COMMON_CJK for ch in text)
        if sc > score:
            best, score = enc, sc
    return best


def extract_zip_smart(src, dest, progress=None):
    with zipfile.ZipFile(src) as z:
        infos = z.infolist()
        enc = zip_name_encoding(infos)
        for n, i in enumerate(infos):
            name = i.filename
            if enc and not i.flag_bits & 0x800:
                try:
                    name = name.encode('cp437').decode(enc)
                except UnicodeError:
                    pass
            p = safe_join(dest, name)
            if not p:
                continue
            if name.endswith(('/', '\\')):
                os.makedirs(p, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with z.open(i) as r, open(p, 'wb') as w:
                shutil.copyfileobj(r, w, 1 << 20)
            if progress and n % 300 == 0:
                progress(n, len(infos))
    return enc


def archive_tools():
    seven = next((shutil.which(x) for x in ('7z', '7zz', '7za') if shutil.which(x)), None)
    return seven, shutil.which('unar')


def drop_links(base):
    """刪掉解壓出來、指到資料夾外面的符號連結（之後複製檔案時會跟著它讀到 VM 上的其他檔案）"""
    top = os.path.realpath(base) + os.sep
    for root, dirs, files in os.walk(base):
        for n in dirs + files:
            p = os.path.join(root, n)
            if os.path.islink(p) and not os.path.realpath(p).startswith(top):
                rm(p)


def extract_external(src, dest, unar_first=False):
    """用 7z、unar 解壓：第一個失敗就換第二個（rar 先用 unar，其他先用 7z）"""
    seven, unar = archive_tools()
    cmds = []
    # 有密碼的壓縮檔：給一個假密碼讓 7z 直接失敗，不要停下來等人輸入（輸出被收走，畫面會卡住）
    if seven:
        cmds.append([seven, 'x', '-y', '-bso0', '-bsp0', '-pvm-no-password', f'-o{dest}', src])
    if unar:
        cmds.append([unar, '-q', '-f', '-D', '-p', 'vm-no-password', '-o', dest, src])
    if unar_first:
        cmds.reverse()
    if not cmds:
        raise ValueError(f'VM 上沒有解壓 {os.path.splitext(src)[1]} 的工具：執行 python3 ~/vm.py --setup 安裝')
    err = ''
    for cmd in cmds:
        # errors='replace'：輸出裡的檔名可能不是 UTF-8，不能因此當掉
        # stdin、新的 session：就算還是要問密碼也讀不到終端機，會直接失敗
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, errors='replace',
                               stdin=subprocess.DEVNULL, start_new_session=True, timeout=3600)
        except subprocess.TimeoutExpired:
            err = '超過 1 小時還沒解完'
            continue
        drop_links(dest)
        if p.returncode == 0:
            return
        err = (p.stderr or p.stdout).strip()[-150:]
    if 'password' in err.lower():
        err = '壓縮檔有密碼，vm 不能解有密碼的壓縮檔；請在電腦上解開後重新壓縮（不要設密碼）再上傳'
    raise ValueError(f'解壓失敗：{err}')


def extract_archive(src, dest, progress=None):
    """解壓 zip／mrpack／tar.gz／7z／rar 到 dest；回傳轉換過的檔名編碼（沒有就 None）"""
    os.makedirs(dest, exist_ok=True)
    fresh = not os.listdir(dest)
    low = src.lower()
    if low.endswith(('.zip', '.mrpack')):
        try:
            return extract_zip_smart(src, dest, progress)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, UnicodeError) as e:
            # Python 解不開（特殊壓縮法、有密碼、檔名編碼意外）：改用 7z／unar。
            # 先清掉解到一半的檔案，免得和 7z 解出來的（檔名轉碼方式不同）混在一起
            if fresh:
                shutil.rmtree(dest, ignore_errors=True)
                os.makedirs(dest, exist_ok=True)
            try:
                extract_external(src, dest)
            except ValueError as e2:
                raise ValueError(f'zip 解壓失敗（{type(e).__name__}: {e}）；改用 7z 也失敗：{e2}') from e
            return None
    if low.endswith(('.tar.gz', '.tgz', '.tar')):
        with tarfile.open(src) as t:
            t.extractall(dest, filter='data')
        return None
    if low.endswith(('.7z', '.rar')):
        extract_external(src, dest, unar_first=low.endswith('.rar'))
        return None
    raise ValueError('只支援 .zip、.mrpack、.7z、.rar、.tar.gz')


def extract_any(src, dest):
    """解壓地圖（資料夾就直接搬過去）"""
    if os.path.isdir(src):
        shutil.move(src, dest)
        return
    extract_archive(src, dest)


def listdir(d):
    try:
        return [e for e in os.listdir(d) if e not in ('__MACOSX',)]
    except OSError:
        return []


def unwrap(d):
    """只有一個最上層資料夾時往下走"""
    while True:
        e = listdir(d)
        if len(e) == 1 and os.path.isdir(os.path.join(d, e[0])):
            d = os.path.join(d, e[0])
        else:
            return d


def walk_dirs(base, maxdepth=5):
    """由淺到深列出資料夾"""
    queue = [(base, 0)]
    while queue:
        d, depth = queue.pop(0)
        yield d
        if depth >= maxdepth:
            continue
        for e in sorted(listdir(d)):
            p = os.path.join(d, e)
            if os.path.isdir(p) and not os.path.islink(p) and e not in ('libraries', 'assets', 'saves', 'node_modules'):
                queue.append((p, depth + 1))


def count_jars(d):
    return len(glob.glob(os.path.join(d, '*.jar')))


def is_cf_manifest(path):
    try:
        with open(path, encoding='utf-8-sig') as f:
            m = json.load(f)
        return isinstance(m, dict) and m.get('manifestType') == 'minecraftModpack'
    except (OSError, ValueError):
        return False


SERVER_HINTS = ('run.sh', 'user_jvm_args.txt', 'server.properties', 'startserver.sh', 'ServerStart.sh',
                'start-server.sh', 'variables.txt', 'server-setup-config.yaml', 'eula.txt')


def ftb_ids(d):
    """FTB 的伺服器包只有 install.sh（下載 FTB Server Installer 的腳本）；回傳 (pack_id, version_id)，不是就回傳 None"""
    t = read(os.path.join(d, 'install.sh'))
    if 'FTB-Server-Installer' not in t or count_jars(os.path.join(d, 'mods')):
        return None
    p = re.search(r'^\s*pack_id="(\d+)"', t, re.M)
    v = re.search(r'^\s*version_id="(\d+)"', t, re.M)
    return (p.group(1), v.group(1) if v else '') if p else None


def analyze_pack(base):
    """回傳 (種類, 資料夾)：mrpack、curseforge、client、ftb、server、unknown"""
    dirs = list(walk_dirs(base))
    for d in dirs:
        if os.path.isfile(os.path.join(d, 'modrinth.index.json')):
            return 'mrpack', d
    for d in dirs:
        if is_cf_manifest(os.path.join(d, 'manifest.json')) and count_jars(os.path.join(d, 'mods')) == 0:
            return 'curseforge', d
    for d in dirs:
        names = set(listdir(d))
        if 'mmc-pack.json' in names and ({'.minecraft', 'minecraft'} & names):
            return 'client', d
        if 'minecraftinstance.json' in names:          # CurseForge App 的實例資料夾
            return 'client', d
        if 'mods' in names and not (set(SERVER_HINTS) & names) and \
                {'options.txt', 'resourcepacks', 'shaderpacks', 'saves', 'screenshots'} & names:
            return 'client', d
        if 'versions' in names and os.path.isdir(os.path.join(d, 'versions')) and \
                not (set(SERVER_HINTS) & names):
            vers = os.path.join(d, 'versions')
            if os.path.isdir(os.path.join(d, 'mods')) or any(
                    os.path.isdir(os.path.join(vers, v, 'mods')) for v in listdir(vers)):
                return 'client', d
    for d in dirs:
        if ftb_ids(d):
            return 'ftb', d
    for d in dirs:
        names = set(listdir(d))
        if set(SERVER_HINTS) & names or glob.glob(os.path.join(d, '*installer*.jar')) or \
                count_jars(os.path.join(d, 'mods')):
            return 'server', d
    return 'unknown', unwrap(base)


def neo_mc(v):
    """NeoForge 版本 → Minecraft 版本：21.1.x → 1.21.1、20.4.x → 1.20.4、21.0.x → 1.21"""
    m = re.match(r'^(1\.\d+(?:\.\d+)?)-', v)
    if m:                # 1.20.1-47.1.106 這種寫法：前面就是 Minecraft 版本
        return m.group(1)
    try:
        a, b = (int(x) for x in v.split('.')[:2])
    except ValueError:
        return None
    if a == 47:          # NeoForge 給 1.20.1 用的版本（沿用 Forge 的 47.x）
        return '1.20.1'
    if a >= 25:
        return f'{a}.{b}'
    return f'1.{a}' + (f'.{b}' if b else '')


def loader_from_text(t):
    """從啟動器的版本 json（HMCL、PCL、官方）找出載入器與 Minecraft 版本"""
    def mc_guess():
        for rx in (r'net\.fabricmc:intermediary:(\d[\w.\-]*)', r'org\.quiltmc:hashed:(\d[\w.\-]*)',
                   r'"inheritsFrom"\s*:\s*"([^"]+)"', r'--fml\.mcVersion"\s*,\s*"([^"]+)"',
                   r'"id"\s*:\s*"game"\s*,\s*"version"\s*:\s*"([^"]+)"', r'"clientVersion"\s*:\s*"([^"]+)"'):
            m = re.search(rx, t)
            if m:
                return m.group(1)
        return None
    m = re.search(r'net\.neoforged:neoforge:(\d[\w.\-]*)', t)
    if m:
        return {'loader': 'neoforge', 'version': m.group(1), 'mc': neo_mc(m.group(1)) or mc_guess()}
    m = re.search(r'net\.neoforged:forge:(1\.[\d.]+)-(\d[\w.\-]*?)(?=[:"])', t)
    if m:
        return {'loader': 'neoforge', 'version': m.group(2), 'mc': m.group(1)}
    m = re.search(r'net\.minecraftforge:forge:(1\.[\d.]+)-(\d[\w.\-]*?)(?=[:"])', t)
    if m:
        return {'loader': 'forge', 'version': m.group(2), 'mc': m.group(1)}
    m = re.search(r'--fml\.forgeVersion"\s*,\s*"([\d.]+)"', t)
    if m and mc_guess():
        return {'loader': 'forge', 'version': m.group(1), 'mc': mc_guess()}
    m = re.search(r'org\.quiltmc:quilt-loader:(\d[\w.\-+]*)', t)
    if m:
        return {'loader': 'quilt', 'version': m.group(1), 'mc': mc_guess()}
    m = re.search(r'net\.fabricmc:fabric-loader:(\d[\w.\-+]*)', t)
    if m:
        return {'loader': 'fabric', 'version': m.group(1), 'mc': mc_guess()}
    return None


def loader_from_mrpack(deps):
    mc = deps.get('minecraft')
    for key, name in (('neoforge', 'neoforge'), ('forge', 'forge'), ('quilt-loader', 'quilt'),
                      ('fabric-loader', 'fabric')):
        if deps.get(key):
            return {'loader': name, 'version': deps[key], 'mc': mc}
    return None


def loader_from_cf(man):
    mc = (man.get('minecraft') or {}).get('version')
    lds = (man.get('minecraft') or {}).get('modLoaders') or []
    ld = next((x for x in lds if x.get('primary')), lds[0] if lds else None)
    if not ld or '-' not in ld.get('id', ''):
        return None
    name, ver = ld['id'].split('-', 1)
    name = {'forge': 'forge', 'neoforge': 'neoforge', 'fabric': 'fabric', 'quilt': 'quilt'}.get(name.lower())
    return {'loader': name, 'version': ver, 'mc': mc} if name else None


def loader_from_cf_instance(path):
    """CurseForge App 的 minecraftinstance.json：baseModLoader.name 例如 forge-47.2.0"""
    try:
        with open(path, encoding='utf-8-sig') as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    base = d.get('baseModLoader') or {}
    name = base.get('name') or ''
    mc = base.get('minecraftVersion') or d.get('gameVersion')
    if '-' not in name:
        return None
    ld, ver = name.split('-', 1)
    ld = {'forge': 'forge', 'neoforge': 'neoforge', 'fabric': 'fabric', 'quilt': 'quilt'}.get(ld.lower())
    if ld and mc and ver.startswith(mc + '-'):
        ver = ver[len(mc) + 1:]
    return {'loader': ld, 'version': ver, 'mc': mc} if ld else None


def loader_from_mmc(path):
    try:
        with open(path, encoding='utf-8') as f:
            comps = json.load(f).get('components', [])
    except (OSError, ValueError):
        return None
    v = {c.get('uid'): c.get('version') for c in comps}
    mc = v.get('net.minecraft')
    for uid, name in (('net.neoforged', 'neoforge'), ('net.minecraftforge', 'forge'),
                      ('org.quiltmc.quilt-loader', 'quilt'), ('net.fabricmc.fabric-loader', 'fabric')):
        if v.get(uid):
            return {'loader': name, 'version': v[uid], 'mc': mc}
    return None


def loader_from_server_files(d):
    """伺服器包的 variables.txt、startserver.sh、server-setup-config.yaml 裡的版本設定"""
    text = ''
    for f in glob.glob(os.path.join(d, '*')):
        if os.path.isfile(f) and f.lower().endswith(('.sh', '.bat', '.txt', '.yaml', '.yml', '.cfg', '.properties', '.ps1')) \
                and os.path.getsize(f) < 300_000:
            text += '\n' + read(f)
    if not text:
        return None
    def grab(rx):
        m = re.search(rx, text, re.I | re.M)
        return m.group(1).strip().strip('"\'') if m else None
    mc = grab(r'^\s*(?:set\s+|export\s+)?"?(?:MC|MINECRAFT|GAME)_?VERSION"?\s*[=:]\s*"?(\d[\w.\-]*)') or \
        grab(r'^\s*mcVersion\s*:\s*"?(\d[\w.\-]*)')
    loader = (grab(r'^\s*(?:set\s+|export\s+)?"?MODLOADER"?\s*[=:]\s*"?(\w+)') or '').lower()
    lver = grab(r'^\s*(?:set\s+|export\s+)?"?MODLOADER_?VERSION"?\s*[=:]\s*"?(\d[\w.\-+]*)')
    neo = grab(r'^\s*(?:set\s+|export\s+)?"?NEOFORGE_?VERSION"?\s*[=:]\s*"?(\d[\w.\-]*)')
    forge = grab(r'^\s*(?:set\s+|export\s+)?"?FORGE_?VERSION"?\s*[=:]\s*"?(\d[\w.\-]*)') or \
        grab(r'^\s*loaderVersion\s*:\s*"?(\d[\w.\-]*)')
    fabric = grab(r'^\s*(?:set\s+|export\s+)?"?FABRIC_?(?:LOADER_?)?VERSION"?\s*[=:]\s*"?(\d[\w.\-+]*)')
    quilt = grab(r'^\s*(?:set\s+|export\s+)?"?QUILT_?(?:LOADER_?)?VERSION"?\s*[=:]\s*"?(\d[\w.\-+]*)')
    if loader in ('forge', 'neoforge', 'fabric', 'quilt') and lver:
        return {'loader': loader, 'version': lver, 'mc': mc or (neo_mc(lver) if loader == 'neoforge' else None)}
    if neo:
        return {'loader': 'neoforge', 'version': neo, 'mc': mc or neo_mc(neo)}
    if forge and mc:
        if forge.startswith(mc + '-'):
            forge = forge[len(mc) + 1:]
        return {'loader': 'forge', 'version': forge, 'mc': mc}
    if quilt and mc:
        return {'loader': 'quilt', 'version': quilt, 'mc': mc}
    if fabric and mc:
        return {'loader': 'fabric', 'version': fabric, 'mc': mc}
    return None


def loader_from_libraries(d):
    """伺服器包附的 libraries/ 資料夾名稱就是版本：forge/1.20.1-47.4.0、neoforge/21.1.172、fabric-loader/0.16.9…"""
    lib = os.path.join(d, 'libraries')

    def versions(*parts):
        return sorted(listdir(os.path.join(lib, *parts)), key=lambda v: [int(x) if x.isdigit() else 0 for x in re.split(r'[.\-]', v)])

    for v in reversed(versions('net', 'neoforged', 'neoforge')):
        if re.match(r'^\d', v):
            return {'loader': 'neoforge', 'version': v, 'mc': neo_mc(v)}
    for parts in (('net', 'neoforged', 'forge'), ('net', 'minecraftforge', 'forge')):
        for v in reversed(versions(*parts)):
            m = re.match(r'^(1\.[\d.]+)-(\d[\w.\-]*)$', v)
            if m:
                return {'loader': 'neoforge' if 'neoforged' in parts else 'forge', 'version': m.group(2), 'mc': m.group(1)}
    for loader, lpath, mpath in (('fabric', ('net', 'fabricmc', 'fabric-loader'), ('net', 'fabricmc', 'intermediary')),
                                 ('quilt', ('org', 'quiltmc', 'quilt-loader'), ('org', 'quiltmc', 'hashed'))):
        vs = [v for v in versions(*lpath) if re.match(r'^\d', v)]
        if vs:
            mc = next(iter(reversed([v for v in versions(*mpath) if re.match(r'^\d', v)])), None)
            return {'loader': loader, 'version': vs[-1], 'mc': mc}
    return None


def mc_from_run_sh(d):
    t = read(os.path.join(d, 'run.sh'))
    m = re.search(r'net/minecraftforge/forge/(1\.[\d.]+)-', t) or re.search(r'net/neoforged/forge/(1\.[\d.]+)-', t)
    if m:
        return m.group(1)
    m = re.search(r'net/neoforged/neoforge/(\d[\w.\-]*)/', t)
    return neo_mc(m.group(1)) if m else None


def java_for(mc):
    """Minecraft 版本需要的 Java：1.16 以前 8、1.17～1.20.4 用 17、1.20.5～1.21.x 用 21、26.1 以後 25"""
    if re.match(r'^(2[6-9]|[3-9]\d)\.', mc or ''):
        return 25
    m = re.match(r'^1\.(\d+)(?:\.(\d+))?', mc or '')
    if not m:
        return 21
    x, y = int(m.group(1)), int(m.group(2) or 0)
    if x < 17:
        return 8
    if x < 20 or (x == 20 and y < 5):
        return 17
    return 21


def java_bin(n):
    c = sorted(glob.glob(f'/usr/lib/jvm/java-{n}-openjdk-*/bin/java') +
               glob.glob(f'/usr/lib/jvm/java-{n}-openjdk-*/jre/bin/java'))
    return c[0] if c else None


def loader_label(info):
    if not info:
        return '（不知道）'
    name = {'forge': 'Forge', 'neoforge': 'NeoForge', 'fabric': 'Fabric', 'quilt': 'Quilt'}[info['loader']]
    return f'Minecraft {info.get("mc") or "?"} · {name} {info["version"]}'


def parse_loader_input(v):
    """使用者輸入「forge 1.20.1 47.4.0」這類文字"""
    parts = re.split(r'[\s,]+', (v or '').strip().lower())
    if len(parts) < 2 or parts[0] not in ('forge', 'neoforge', 'fabric', 'quilt'):
        return None
    if parts[0] == 'neoforge' and len(parts) == 2:
        v = re.sub(r'^1\.20\.1-', '', parts[1])
        return {'loader': 'neoforge', 'version': v, 'mc': neo_mc(parts[1])}
    if len(parts) < 3:
        return None
    return {'loader': parts[0], 'mc': parts[1], 'version': parts[2]}


# 用戶端才有、伺服器不需要的資料夾和檔案
CLIENT_SKIP = {'versions', 'assets', 'libraries', 'saves', 'screenshots', 'logs', 'crash-reports',
               'resourcepacks', 'shaderpacks', 'texturepacks', 'natives', 'downloads', 'debug',
               'launcher_profiles.json', 'launcher_accounts.json', 'options.txt', 'optionsof.txt',
               'optionsshaders.txt', 'servers.dat', 'servers.dat_old', 'usercache.json',
               'usernamecache.json', 'hmcl.json', '.hmcl', 'pcl', 'pcl.ini', 'journeymap', 'xaero',
               'xaerowaypoints', 'xaeroworldmap', 'replay_recordings', 'essential', '.fabric',
               '.mixin.out', 'command_history.txt', 'realms_persistence.json', 'mmc-pack.json',
               'instance.cfg', 'icon.png', 'manifest.json', 'modlist.html', 'modrinth.index.json'}


def copy_game_files(src, dest, skip_names=(), move=False):
    """把整合包的檔案放進伺服器資料夾，略過用戶端專用的東西；move=True 直接搬（來源是暫存資料夾）"""
    os.makedirs(dest, exist_ok=True)
    skip = {x.lower() for x in skip_names}
    for e in listdir(src):
        low = e.lower()
        p = os.path.join(src, e)
        if low in CLIENT_SKIP or low in skip:
            continue
        if os.path.isfile(p) and low.endswith(('.exe', '.dll', '.lnk', '.bat', '.cmd', '.command', '.jar')):
            continue
        t = os.path.join(dest, e)
        if move and not os.path.exists(t):
            os.rename(p, t)          # 同一顆硬碟：瞬間完成，不用複製
        elif os.path.isdir(p):
            shutil.copytree(p, t, dirs_exist_ok=True)
        else:
            shutil.copy2(p, t)


# 只在用戶端執行的模組（檔名開頭比對，比對前去掉符號、轉小寫）；模組自己標示環境時以標示為準
CLIENT_MOD_NAMES = (
    'optifine', 'oculus', 'iris', 'sodium', 'embeddium', 'rubidium', 'magnesium', 'xenon', 'entityculling',
    'entitytexturefeatures', 'entitymodelfeatures', 'betterf3', 'legendarytooltips', 'toastcontrol',
    'controlling', 'mousetweaks', 'mousewheelie', 'i18nupdatemod', 'fpsreducer', 'notenoughanimations',
    'skinlayers3d', '3dskinlayers', 'fancymenu', 'drippyloadingscreen', 'chatheads', 'betterpingdisplay',
    'smoothfont', 'xaerominimap', 'xaerosminimap', 'xaeroworldmap', 'xaerosworldmap', 'zoomify', 'okzoomer',
    'immediatelyfast', 'enhancedblockentities', 'lambdynamiclights', 'dynamiclights', 'cullleaves',
    'betterclouds', 'continuity', 'indium', 'reesessodiumoptions', 'sodiumextra', 'rrls', 'presencefootsteps',
    'soundphysics', 'ambientsounds', 'satisfyingbuttons', 'visuality', 'fallingleaves', 'eatinganimation',
    'firstpersonmodel', 'replaymod', 'bobby', 'essentialmod', 'torohealth', 'neat', 'betterthirdperson',
    'cameraoverhaul', 'citresewn', 'borderlesswindow', 'fullscreenwindowed', 'customskinloader',
    'betteradvancements', 'jeitweaker_client', 'blur', 'modmenu', 'catalogue', 'ksyxisboolean',
)


def mod_side(jar):
    """回傳 'client'（只在用戶端）、'both'（模組標示兩邊都能用）或 None（沒標示）"""
    try:
        with zipfile.ZipFile(jar) as z:
            names = set(z.namelist())
            if 'fabric.mod.json' in names:
                try:
                    d = json.loads(z.read('fabric.mod.json').decode('utf-8', 'replace'), strict=False)
                except ValueError:
                    return None
                if not isinstance(d, dict):
                    return None
                return 'client' if d.get('environment', '*') == 'client' else 'both'
            if 'quilt.mod.json' in names:
                t = z.read('quilt.mod.json').decode('utf-8', 'replace')
                return 'client' if re.search(r'"environment"\s*:\s*"client"', t) else 'both'
            for toml in ('META-INF/neoforge.mods.toml', 'META-INF/mods.toml'):
                if toml in names:
                    t = z.read(toml).decode('utf-8', 'replace')
                    if re.search(r'^\s*clientSideOnly\s*=\s*true', t, re.M):
                        return 'client'
                    return None
    except Exception:  # noqa: BLE001  壞掉的 jar 可能丟 zlib.error、NotImplementedError
        return None
    return None


def filter_client_mods(server_dir):
    """把只在用戶端執行的模組移到 mods-disabled/，回傳移走的檔名"""
    mods = os.path.join(server_dir, 'mods')
    off = os.path.join(server_dir, 'mods-disabled')
    moved = []
    for jar in sorted(glob.glob(os.path.join(mods, '*.jar'))):
        name = os.path.basename(jar)
        side = mod_side(jar)
        norm = re.sub(r'[^a-z0-9]', '', name.lower())
        if side == 'client' or (side is None and any(norm.startswith(k) for k in CLIENT_MOD_NAMES)):
            os.makedirs(off, exist_ok=True)
            shutil.move(jar, os.path.join(off, name))
            moved.append(name)
    return moved


def fetch(urls, path, sha1=None, sha512=None):
    """下載到 path 並核對雜湊；成功回傳 None，失敗回傳錯誤訊息"""
    last = '沒有下載網址'
    os.makedirs(os.path.dirname(path), exist_ok=True)
    for u in urls:
        try:
            if not u.lower().startswith('https://'):     # 網址是整合包給的：file:// 會讀到 VM 自己的檔案
                last = '只接受 https 網址'
                continue
            req = urllib.request.Request(u, headers={'User-Agent': UA})
            h1, h5 = hashlib.sha1(), hashlib.sha512()
            with urllib.request.urlopen(req, timeout=60) as r, open(path + '.part', 'wb') as f:
                while True:
                    b = r.read(1 << 16)
                    if not b:
                        break
                    h1.update(b)
                    h5.update(b)
                    f.write(b)
            if (sha1 and h1.hexdigest() != sha1.lower()) or (sha512 and h5.hexdigest() != sha512.lower()):
                last = '雜湊值不符'
                continue
            os.replace(path + '.part', path)
            return None
        except Exception as e:  # noqa: BLE001
            last = str(e)[:80]
    try:
        os.remove(path + '.part')
    except OSError:
        pass
    return last


SKIPPED = '__skipped__'   # 下載工作的結果：不是模組（資源包、光影），伺服器用不到


def fetch_named(url, d, only_jar=True):
    """下載到資料夾 d，檔名用轉址後網址的檔名；不是 .jar 就丟掉（資源包、光影伺服器用不到）"""
    path = None
    try:
        req = urllib.request.Request(url, headers={'User-Agent': UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            name = os.path.basename(urllib.parse.unquote(urllib.parse.urlparse(r.geturl()).path).replace('\\', '/'))
            if not name or name.startswith('.') or (only_jar and not name.lower().endswith('.jar')):
                return SKIPPED
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, name)
            with open(path + '.part', 'wb') as f:
                shutil.copyfileobj(r, f, 1 << 16)
            os.replace(path + '.part', path)
        return None
    except Exception as e:  # noqa: BLE001
        if path:
            try:
                os.remove(path + '.part')
            except OSError:
                pass
        return str(e)[:80]


def cf_job(project, file_id, mods_dir, key):
    def run():
        if key:
            try:
                d = http_json(f'https://api.curseforge.com/v1/mods/{project}/files/{file_id}',
                              {'x-api-key': key, 'Accept': 'application/json'}, timeout=30)['data']
            except Exception as e:  # noqa: BLE001
                return f'CurseForge API：{str(e)[:60]}'
            name = os.path.basename(d.get('fileName') or '')
            if not name.lower().endswith('.jar'):
                return SKIPPED
            if not d.get('downloadUrl'):
                return '作者不開放第三方下載，要手動下載'
            sha1 = next((h['value'] for h in d.get('hashes', []) if h.get('algo') == 1), None)
            return fetch([d['downloadUrl']], os.path.join(mods_dir, name), sha1)
        return fetch_named(f'https://www.curseforge.com/api/v1/mods/{project}/files/{file_id}/download', mods_dir)
    return run


VER_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,63}')


def check_versions(info):
    """版本號來自整合包，會放進 bash 指令和網址：有其他字元就不安裝"""
    for k in ('mc', 'version'):
        v = info.get(k)
        if v is not None and not (isinstance(v, str) and VER_RE.fullmatch(v)):
            raise ValueError(f'整合包的版本號有不該出現的字元：{clean(str(v))[:40]!r}')


def loader_install_script(dest, info, java):
    """產生安裝載入器（伺服器版）的 bash 指令"""
    check_versions(info)
    q = shlex.quote(dest)
    j = shlex.quote(java)
    mc, v, ld = info.get('mc'), info['version'], info['loader']
    if ld == 'forge':
        if mc and v.startswith(mc + '-'):
            v = v[len(mc) + 1:]
        url = f'https://maven.minecraftforge.net/net/minecraftforge/forge/{mc}-{v}/forge-{mc}-{v}-installer.jar'
    elif ld == 'neoforge':
        if (mc or '').startswith('1.20.1') or v.startswith('47.'):
            v = v[len('1.20.1-'):] if v.startswith('1.20.1-') else v
            url = f'https://maven.neoforged.net/releases/net/neoforged/forge/1.20.1-{v}/forge-1.20.1-{v}-installer.jar'
        else:
            url = f'https://maven.neoforged.net/releases/net/neoforged/neoforge/{v}/neoforge-{v}-installer.jar'
    elif ld == 'fabric':
        try:
            inst = next(x['version'] for x in http_json('https://meta.fabricmc.net/v2/versions/installer') if x.get('stable'))
        except Exception:  # noqa: BLE001
            inst = '1.0.1'
        url = f'https://meta.fabricmc.net/v2/versions/loader/{mc}/{v}/{inst}/server/jar'
        return (f'cd {q} && echo "下載 Fabric 伺服器啟動器…" && curl -fL --progress-bar -o fabric-server-launch.jar '
                f'{shlex.quote(url)} && echo && echo "Fabric 已安裝（第一次開服會自動下載 Minecraft 伺服器）"')
    elif ld == 'quilt':
        return (f'cd {q} && curl -fL --progress-bar -o quilt-installer.jar '
                f'https://quiltmc.org/api/v1/download-latest-installer/java-universal && '
                f'{j} -jar quilt-installer.jar install server {shlex.quote(mc or "")} {shlex.quote(v)} '
                f'--download-server --install-dir=. && rm -f quilt-installer.jar && echo && echo "Quilt 已安裝"')
    else:
        return 'echo "不支援的載入器"; false'
    return (f'cd {q} && echo {shlex.quote(f"下載 {os.path.basename(url)}…")} && curl -fL --progress-bar -o vm-installer.jar {shlex.quote(url)} && '
            f'{j} -jar vm-installer.jar --installServer && rm -f vm-installer.jar vm-installer.jar.log && '
            f'echo && echo "伺服器已安裝"')


def run_sh_broken(dest):
    """run.sh 指到的 libraries/…/unix_args.txt 不存在（伺服器包沒附 libraries，要先跑安裝檔）"""
    m = re.search(r'@(libraries/\S+?unix_args\.txt)', read(os.path.join(dest, 'run.sh')))
    return bool(m) and not os.path.exists(os.path.join(dest, m.group(1))) and \
        bool(glob.glob(os.path.join(dest, '*installer*.jar')))


def write_run_sh(dest, java):
    """整合包沒有 run.sh 時，依照找到的伺服器 jar 自己寫一個；回傳是否成功"""
    q = shlex.quote(java)
    jars = [os.path.basename(x) for x in glob.glob(os.path.join(dest, '*.jar'))]
    pick = None
    for pat in (r'^fabric-server-launch\.jar$', r'^quilt-server-launch\.jar$', r'^(neo)?forge-.*\.jar$',
                r'^minecraft_server.*\.jar$', r'^server\.jar$'):
        pick = next((j for j in jars if re.match(pat, j) and 'installer' not in j), None)
        if pick:
            break
    if not pick:
        return False
    if java.endswith('java') and '-8-' in java:
        line = f'exec {q} $(grep -v "^#" user_jvm_args.txt | tr "\\n" " ") -jar {shlex.quote(pick)} nogui "$@"'
    else:
        line = f'exec {q} @user_jvm_args.txt -jar {shlex.quote(pick)} nogui "$@"'
    safe_write(os.path.join(dest, 'run.sh'), f'#!/usr/bin/env bash\n# 由 vm 產生\ncd "$(dirname "$0")"\n{line}\n', 0o775)
    return True


def pin_run_sh_java(dest, java):
    """把 run.sh 裡的 java 換成指定版本的完整路徑"""
    p = os.path.join(dest, 'run.sh')
    no_link(p)
    t = read(p)
    if not t:
        return False
    new = re.sub(r'(?m)^(\s*(?:exec\s+)?)java(?=\s)', lambda m: m.group(1) + java, t)
    if new != t:
        safe_write(p, new, 0o775)
        return True
    return False


def inbox_items(d, exts):
    try:
        names = os.listdir(d)
    except OSError:
        return []
    res = []
    for n in names:
        p = os.path.join(d, n)
        if n.startswith('.'):
            continue
        if (exts is None and os.path.isdir(p)) or (os.path.isfile(p) and n.lower().endswith(exts or ())):
            res.append(p)
    return sorted(res, key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0, reverse=True)


def path_size(p):
    if os.path.isfile(p):
        return os.path.getsize(p)
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


class UploadRequest(Exception):
    """請 vm.bat 開檔案視窗上傳（只有用 vm.bat 開 vm 時才會用到）"""

    def __init__(self, kind, target=None):
        super().__init__(kind)
        self.kind = kind
        self.target = target      # 傳完要處理的伺服器或網站名稱


class DownloadRequest(Exception):
    """請 vm.bat 把 ~/.vm-download 的檔案下載到電腦"""


def set_jvm_mem(path, xms, xmx):
    no_link(path)
    lines = [l for l in read(path).splitlines() if not re.match(r'\s*-Xm[sx]', l)]
    if not lines:
        lines = ['# 記憶體設定（vm 產生）']
    lines += [f'-Xms{xms}', f'-Xmx{xmx}']
    safe_write(path, '\n'.join(lines) + '\n')


def mem_gb(v):
    m = re.match(r'^(\d+)([GgMm])$', v or '')
    if not m:
        return None
    return int(m.group(1)) / (1 if m.group(2) in 'Gg' else 1024)


def logs_script(servers, everything):
    """清理每台伺服器的 logs/、crash-reports/、debug/。
    everything=False：只刪 7 天前的檔案。everything=True：全部刪除。
    運行中的伺服器正在寫的 .log 不刪（刪了伺服器會寫到看不到的檔案），全部刪除時改成清空內容。"""
    if not servers:
        return 'echo 沒有伺服器'
    parts = []
    age = '' if everything else ' -mtime +7'
    for s in servers:
        q = shlex.quote(s.path)
        if s.java:
            body = (f'find logs debug -type f ! -name "*.log"{age} -print -delete 2>/dev/null; '
                    f'find crash-reports -type f{age} -print -delete 2>/dev/null')
            if everything:
                body += '; find logs debug -type f -name "*.log" -size +0 -print -exec truncate -s 0 {} + 2>/dev/null'
        else:
            body = f'find logs crash-reports debug -type f{age} -print -delete 2>/dev/null'
        state = '運行中' if s.java else '已關閉'
        parts.append(f'echo; echo {shlex.quote(f"== {s.name}（{state}）")}; '
                     f'( cd {q} && {{ {body}; }}; echo "剩下："; du -sh logs crash-reports debug 2>/dev/null; true )')
    tail = '' if everything else '; echo; echo "（只刪 7 天前的檔案，最近 7 天的記錄會保留）"'
    return '; '.join(parts) + tail


# 系統日誌全部刪除：journald 全清、輪替下來的舊檔刪掉、正在寫的記錄檔清空
JOURNAL_ALL = ('sudo journalctl --rotate >/dev/null; sudo journalctl --vacuum-time=1s; '
               'sudo find /var/log -type f \\( -name "*.gz" -o -name "*.[0-9]" -o -name "*.old" \\) -print -delete; '
               'sudo find /var/log -type f \\( -name "*.log" -o -name syslog -o -name messages \\) -size +0 '
               '-print -exec truncate -s 0 {} +')
# 套件與快取：apt、使用者快取（pip 等）、Python 編譯快取、記憶體裡的檔案快取
CACHE_ALL = (f'sudo apt-get clean && sudo apt-get autoremove -y; rm -rf ~/.cache/pip ~/__pycache__; '
             f'find {shlex.quote(BOT_ROOT)} -name __pycache__ -prune -print -exec rm -rf {{}} + 2>/dev/null; '
             'sync; echo 3 | sudo tee /proc/sys/vm/drop_caches >/dev/null; echo 已釋放記憶體快取')


def residue(servers, bots):
    """已經刪掉的伺服器、機器人、網站留下的東西；回傳 [(說明, 刪除指令)]"""
    res = []
    names = {s.name for s in servers}
    pat = re.compile(r'^(.+)-\d{4}-\d{2}-\d{2}_\d{4}\.tar\.gz$')
    old = {}
    for f in sorted(glob.glob(os.path.join(BACKUP_DIR, '*.tar.gz'))):
        m = pat.match(os.path.basename(f))
        if m and m.group(1) not in names:
            old.setdefault(m.group(1), []).append(f)
    for n, fs in old.items():
        res.append((f'伺服器 {n} 已不存在，還有 {len(fs)} 個備份（{hb(sum(path_size(f) for f in fs))}）',
                    'rm -fv ' + ' '.join(shlex.quote(f) for f in fs)))
    for f in glob.glob('/tmp/stop-*'):
        if f[len('/tmp/stop-'):] not in names:
            res.append((f'不存在的伺服器的停止標記 {f}', f'rm -fv {shlex.quote(f)}'))
    act = read(ACTIVE_FILE).strip()
    if act and act not in names:
        res.append((f'使用中的伺服器 {act} 已不存在（~/.mc-active）', f'rm -fv {shlex.quote(ACTIVE_FILE)}'))
    # 機器人：/etc/systemd/system 裡指到 ~/discord-bots/<資料夾> 的服務，資料夾已經不在
    for unit in sorted(glob.glob('/etc/systemd/system/*.service')):
        dirs = set(re.findall(re.escape(BOT_ROOT) + r'/([^/\s"\':;]+)', read(unit)))
        if dirs and not any(os.path.isdir(os.path.join(BOT_ROOT, d)) for d in dirs):
            u = shlex.quote(os.path.basename(unit))
            res.append((f'機器人資料夾已刪除，還留著服務 {os.path.basename(unit)}',
                        f'sudo systemctl disable --now {u}; sudo rm -fv {shlex.quote(unit)}; sudo systemctl daemon-reload'))
    # 網站：Caddyfile 裡 import 不存在的設定檔（Caddy 會整個啟動失敗）
    bad = [l.split()[1] for l in read(CADDYFILE).splitlines()
           if len(l.split()) == 2 and l.split()[0] == 'import' and re.fullmatch(r'[A-Za-z0-9_.-]+\.caddy', l.split()[1])
           and not os.path.exists(os.path.join(CADDY_DIR, l.split()[1]))]
    for f in bad:
        res.append((f'Caddyfile 還 import 已刪除的 {f}',
                    f'sudo sed -i "/^[[:space:]]*import {f.replace(".", "[.]")}[[:space:]]*$/d" {shlex.quote(CADDYFILE)} && '
                    f'sudo caddy validate --config {shlex.quote(CADDYFILE)} --adapter caddyfile >/dev/null && '
                    'sudo systemctl reload caddy && echo 已拿掉 import ' + f))
    # 網站：/var/www/<名稱> 沒有網站設定、也沒有服務在用（刪掉的靜態網站）
    # 有任何網站設定或服務提到的資料夾都不算殘留
    used = ' '.join(read(u) for u in glob.glob('/etc/systemd/system/*.service') + glob.glob(os.path.join(CADDY_DIR, '*')))
    sites = {os.path.basename(f)[:-6] for f in glob.glob(os.path.join(CADDY_DIR, '*.caddy'))}
    for d in sorted(glob.glob(os.path.join(WWW_ROOT, '*'))):
        n = os.path.basename(d)
        # 後面接的不是檔名字元就算有用到（/var/www/blog"、/var/www/blog; 也算）
        if os.path.isdir(d) and n != 'html' and n not in sites and not re.search(re.escape(d) + r'(?![\w.-])', used):
            res.append((f'網站 {n} 已刪除，還留著 {d}（{hb(path_size(d))}）', f'sudo rm -rf {shlex.quote(d)} && echo 已刪除 {shlex.quote(d)}'))
    for f in sorted(glob.glob(os.path.join(APP_STATE, '*')) + glob.glob(os.path.join(APP_FILES, '*'))):
        if not os.path.isfile(pkg_install(os.path.basename(f))):
            res.append((f'網站程式 {os.path.basename(f)} 的安裝紀錄（~/web 裡已經沒有它）', f'rm -fv {shlex.quote(f)}'))
    return res


def touch(path):
    with open(path, 'a'):
        pass


def rm(path):
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def do_start(s):
    if s.java:
        return f'{s.name} 已經在運行中'
    if s.loop:
        return f'{s.name} 的 start.sh 正在執行（可能在 10 秒自動重開中），稍等一下'
    try:
        isolate_server(s.path)
    except OSError as e:
        return f'沒有開服：{e}'
    rm(s.marker)
    if s.screens and stuff(s, f'cd {shlex.quote(s.path)} && ./start.sh'):
        return f'已在現有的 screen「{s.name}」裡執行 start.sh'
    rc, out = sh(['screen', '-dmS', s.name, './start.sh'], cwd=s.path)
    if rc != 0:
        return f'開服失敗：{out.strip()[:80]}'
    return f'已建立 screen「{s.name}」並執行 start.sh，開服約需數分鐘'


def do_stop(s):
    if not s.java and not s.loop:
        return f'{s.name} 沒有在運行'
    touch(s.marker)
    via = send_stop(s)
    if via == 'screen':
        return f'已放停止標記並送出 stop，{s.name} 存檔後會關閉，不會自動重開'
    if via == 'rcon':
        return f'已放停止標記。screen 主控台沒有反應，改用 RCON 送出 stop，{s.name} 存檔後會關閉，不會自動重開'
    return f'已放停止標記，但 screen 和 RCON 都送不出 stop（{s.name} 沒有 screen、RCON 沒開或連不上），請進主控台手動輸入 stop'


def tps_command(path):
    """Forge 用 forge tps、NeoForge 1.20.2 以後用 neoforge tps、原版和 Fabric 用 tick query"""
    if os.path.isdir(os.path.join(path, 'libraries', 'net', 'neoforged', 'neoforge')):
        return 'neoforge tps'
    if any(os.path.isdir(os.path.join(path, 'libraries', 'net', g, 'forge')) for g in ('minecraftforge', 'neoforged')) \
            or glob.glob(os.path.join(path, 'forge-*.jar')):
        return 'forge tps'
    return 'tick query'


def query_server(s):
    """送出 list 與查 TPS 的指令，從記錄讀回結果"""
    if not s.java or not s.screens:
        return f'{s.name} 沒有在運行'
    try:
        off = os.path.getsize(s.logfile)
    except OSError:
        off = 0
    stuff(s, 'list')
    stuff(s, tps_command(s.path))
    text = ''
    deadline = time.time() + 5
    while time.time() < deadline:
        time.sleep(0.4)
        try:
            with open(s.logfile, 'rb') as f:
                if os.path.getsize(s.logfile) < off:
                    off = 0
                f.seek(off)
                text = f.read().decode('utf-8', 'replace')
        except OSError:
            break
        if ('Overall' in text or 'Average time per tick' in text) and 'players online' in text:
            break
    tps = ms = None
    for l in text.splitlines():
        if 'Overall' in l:
            m = re.search(r'([\d.]+)\s*ms', l)
            ms = float(m.group(1)) if m else None
            m = re.search(r'TPS:?\s*([\d.]+)', l) or re.search(r'([\d.]+)\s*TPS', l)
            tps = float(m.group(1)) if m else None
    m = re.search(r'Average time per tick:\s*([\d.]+)\s*ms', text)     # tick query 只給每 tick 時間
    if m:
        ms = float(m.group(1))
        target = re.search(r'Target tick rate:\s*([\d.]+)', text)
        rate = float(target.group(1)) if target else 20.0
        tps = min(rate, 1000 / ms) if ms else rate
    n = mx = None
    names = []
    m = re.search(r'There are (\d+) of a max of (\d+) players online:?(.*)', text)
    if m:
        n, mx = int(m.group(1)), int(m.group(2))
        names = [x.strip() for x in m.group(3).split(',') if x.strip()]
    if tps is None and n is None:
        return '沒有從記錄讀到回應，伺服器可能還在啟動或卡住'
    s.query = (time.time(), tps, ms, n, mx, names)
    parts = []
    if tps is not None:
        parts.append(f'TPS {tps:.2f}' + (f'（{ms:.1f} ms/tick）' if ms is not None else ''))
    if n is not None:
        parts.append(f'線上 {n}/{mx}' + (f'：{", ".join(names)}' if names else ''))
    return f'{s.name}：' + '　'.join(parts)


# ───────────────────────── 介面元件 ─────────────────────────

C_OK, C_WARN, C_ERR, C_INFO, C_HEAD, C_DIM, C_SEL = range(1, 8)


def init_colors():
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    curses.init_pair(C_OK, curses.COLOR_GREEN, bg)
    curses.init_pair(C_WARN, curses.COLOR_YELLOW, bg)
    curses.init_pair(C_ERR, curses.COLOR_RED, bg)
    curses.init_pair(C_INFO, curses.COLOR_CYAN, bg)
    curses.init_pair(C_HEAD, curses.COLOR_BLACK, curses.COLOR_CYAN)
    curses.init_pair(C_DIM, curses.COLOR_WHITE, bg)
    curses.init_pair(C_SEL, curses.COLOR_BLACK, curses.COLOR_WHITE)


def cp(n):
    return curses.color_pair(n)


def put(win, y, x, s, attr=0):
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x >= w:
        return
    room = w - x - (1 if y == h - 1 else 0)
    if room <= 0:
        return
    try:
        win.addstr(y, x, clip(s, room), attr)
    except curses.error:
        pass


def hline(win, y, title=''):
    h, w = win.getmaxyx()
    s = '─' * 2 + (f' {title} ' if title else '')
    put(win, y, 0, s + '─' * max(0, w - dwidth(s)), cp(C_DIM) | curses.A_DIM)


def keybar(win, y, items):
    """items: [(按鍵, 說明), ...]"""
    h, w = win.getmaxyx()
    x = 1
    for k, d in items:
        need = dwidth(k) + dwidth(d) + 2      # 「鍵 說明 」：80 欄也放得下主畫面兩排
        if x + need > w - 1:
            break
        put(win, y, x, k, cp(C_INFO) | curses.A_BOLD)
        put(win, y, x + dwidth(k), f' {d} ')
        x += need


def box(win, lines, title='', attr=0):
    h, w = win.getmaxyx()
    bw = min(w - 4, max([dwidth(l) for l in lines] + [dwidth(title)]) + 6)
    bh = min(h - 2, len(lines) + 4)
    y0 = max(0, (h - bh) // 2)
    x0 = max(0, (w - bw) // 2)
    if bw < 3 or bh < 3:     # 視窗小到畫不下對話框
        return win
    sub = win.derwin(bh, bw, y0, x0)
    sub.erase()
    sub.bkgd(' ', attr)
    sub.box()
    # 視窗窄、對話框被縮小時截短文字，不要蓋到右邊的框線
    if title:
        put(sub, 0, 2, clip(f' {title} ', max(0, bw - 4)), curses.A_BOLD | attr)
    for i, l in enumerate(lines[:bh - 4]):
        put(sub, 2 + i, 3, clip(l, max(0, bw - 5)), attr)
    sub.refresh()
    return sub


def confirm(win, title, lines, keys='y', hint='y 確認　其他鍵取消'):
    curses.flushinp()   # 等待時多按的鍵不能拿來確認
    box(win, lines + ['', hint], title)
    win.timeout(-1)
    while (ch := win.getch()) == curses.KEY_RESIZE:   # 調整視窗大小不算取消，重畫後繼續等
        win.erase()
        win.refresh()
        box(win, lines + ['', hint], title)
    try:
        c = chr(ch)
    except (ValueError, OverflowError):
        return None
    return c if c in keys else None


def notice(win, title, lines, wait=1.2):
    box(win, lines, title)
    time.sleep(wait)


def prompt(win, label, init=''):
    curses.flushinp()
    cursor(1)
    win.timeout(-1)
    s = init
    while True:
        h, w = win.getmaxyx()
        # 說明太長時截短，輸入的內容超出畫面就只顯示後段，打的字一定看得到
        room = w - 2
        lab = label if dwidth(label + s) <= room or dwidth(label) <= room // 2 else clip(label, max(0, room // 2 - 1)) + '…'
        shown = s
        while shown and dwidth(lab + shown) > room:
            shown = shown[1:]
        put(win, h - 1, 0, fit(lab + shown, w - 1), curses.A_REVERSE)
        try:
            win.move(h - 1, min(w - 2, dwidth(lab + shown)))
        except curses.error:
            pass
        try:
            ch = win.get_wch()
        except curses.error:
            continue
        if ch in ('\n', '\r') or ch == curses.KEY_ENTER:
            break
        if ch == '\x1b':
            s = None
            break
        if ch in (curses.KEY_BACKSPACE, '\x7f', '\b'):
            s = s[:-1]
        elif isinstance(ch, str) and ch.isprintable():
            s += ch
    cursor(0)
    return s


def cursor(v):
    try:
        curses.curs_set(v)
    except curses.error:    # 有些終端機不能隱藏游標
        pass


def menu(win, title, items, foot='↑↓ 選擇　Enter 執行　q 返回'):
    """items: list[str]；回傳選到的 index 或 None"""
    sel = 0
    win.timeout(-1)
    while True:
        win.erase()
        h, w = win.getmaxyx()
        put(win, 0, 0, fit(f' {title}', w), cp(C_HEAD) | curses.A_BOLD)
        rows = max(1, h - 4)
        top = min(max(0, sel - rows + 1), max(0, len(items) - rows))
        for i in range(top, min(len(items), top + rows)):
            attr = cp(C_SEL) if i == sel else 0
            put(win, 2 + i - top, 2, fit(f' {i + 1}. {items[i]}', w - 4), attr)
        if len(items) > rows:
            put(win, 1, max(0, w - 12), f'{sel + 1}/{len(items)}', cp(C_DIM))
        put(win, h - 1, 0, fit(f' {foot}', w), cp(C_DIM) | curses.A_DIM)
        win.refresh()
        ch = win.getch()
        if ch in (curses.KEY_UP, ord('k')):
            sel = (sel - 1) % len(items)
        elif ch in (curses.KEY_DOWN, ord('j')):
            sel = (sel + 1) % len(items)
        elif ch in (10, 13, curses.KEY_ENTER):
            return sel
        elif ord('1') <= ch <= ord('9') and ch - ord('1') < len(items):
            return ch - ord('1')
        elif ch in (ord('q'), 27):
            return None


def run_term(win, title, script, pause=True):
    """暫時離開介面，在一般終端機執行指令（看得到完整輸出，sudo 也能正常運作）"""
    curses.def_prog_mode()
    curses.endwin()
    print(f'\n\033[1;36m=== {title} ===\033[0m\n', flush=True)
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)
    rc = 1
    try:
        rc = subprocess.call(['bash', '-c', script],
                             preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        if pause:
            try:
                input('\n按 Enter 返回管理介面…')
            except EOFError:
                pass
    finally:
        signal.signal(signal.SIGINT, old)
        curses.reset_prog_mode()
        win.clear()
        win.refresh()
    return rc


def pager(win, title, loader, follow=False, mclog=False):
    lines = loader()
    h, w = win.getmaxyx()
    top = max(0, len(lines) - (h - 2))
    hoff = 0
    search = None
    short = mclog
    win.timeout(1000)
    while True:
        h, w = win.getmaxyx()
        body = h - 2
        if follow:
            at_end = top >= len(lines) - body
            lines = loader()
            if at_end:
                top = max(0, len(lines) - body)
        top = max(0, min(top, max(0, len(lines) - body)))
        win.erase()
        tag = '　● 即時跟隨' if follow else ''
        put(win, 0, 0, fit(f' {title}　共 {len(lines)} 行{tag}', w), cp(C_HEAD) | curses.A_BOLD)
        for i in range(body):
            idx = top + i
            if idx >= len(lines):
                break
            raw = lines[idx]
            text = compact(raw) if short else raw
            lv = level_of(raw)
            attr = cp(C_ERR) if lv == 'err' else cp(C_WARN) if lv == 'warn' else 0
            if search and search.lower() in raw.lower():
                attr = cp(C_SEL)
            put(win, 1 + i, 0, text[hoff:], attr)
        keybar(win, h - 1, [('↑↓/PgUp/PgDn', '捲動'), ('←→', '左右'), ('g/G', '頭/尾'),
                            ('f', '跟隨'), ('/', '搜尋'), ('n', '下一個'), ('c', '精簡/原始'), ('q', '返回')])
        win.refresh()
        ch = win.getch()
        if ch == -1:
            continue
        if ch in (ord('q'), 27):
            return
        if ch in (curses.KEY_UP, ord('k')):
            top -= 1
        elif ch in (curses.KEY_DOWN, ord('j')):
            top += 1
        elif ch == curses.KEY_PPAGE:
            top -= body
        elif ch in (curses.KEY_NPAGE, ord(' ')):
            top += body
        elif ch in (ord('g'), curses.KEY_HOME):
            top = 0
        elif ch in (ord('G'), curses.KEY_END):
            top = len(lines)
        elif ch == curses.KEY_LEFT:
            hoff = max(0, hoff - 20)
        elif ch == curses.KEY_RIGHT:
            hoff += 20
        elif ch == ord('f'):
            follow = not follow
            if follow:
                top = len(lines)
        elif ch == ord('c'):
            short = not short
        elif ch == ord('/'):
            q = prompt(win, '搜尋：', search or '')
            win.timeout(1000)
            if q:
                search = q
                follow = False
                hit = next((i for i in range(len(lines) - 1, -1, -1) if q.lower() in lines[i].lower()), None)
                if hit is not None:
                    top = hit - body // 2
        elif ch == ord('n') and search:
            hit = next((i for i in range(top + body // 2 + 1, len(lines)) if search.lower() in lines[i].lower()), None)
            if hit is None:
                hit = next((i for i in range(0, len(lines)) if search.lower() in lines[i].lower()), None)
            if hit is not None:
                top = hit - body // 2
        elif ch == curses.KEY_RESIZE:
            pass


# ───────────────────────── 主程式 ─────────────────────────

NAV_KEYS = (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_RESIZE, ord('k'), ord('j'), curses.KEY_PPAGE,
            curses.KEY_NPAGE, curses.KEY_HOME, curses.KEY_END)


class App:
    def __init__(self, scr, bat=False, after=None):
        self.scr = scr
        self.bat = bat            # 由 vm.bat 開啟：可以請 vm.bat 從電腦上傳檔案
        self.after = after        # 剛上傳完的種類：開啟後直接進入對應的畫面
        self.exit_code = 0
        self.servers = []
        self.bots = []
        self.active = ''
        self.cron_ok = True
        self.sel = 0
        self.msg = ''
        self.msg_time = 0
        self.meter = Meter()
        self.cpu = {}
        self.sites = []
        self.pending = []
        self.services = []
        self.vpn_pending = []
        self.last = 0

    # ---------- 共用 ----------
    def say(self, m):
        self.msg = m
        self.msg_time = time.time()

    def cur(self):
        if not self.servers:
            return None
        self.sel = max(0, min(self.sel, len(self.servers) - 1))
        return self.servers[self.sel]

    def reload(self):
        self.servers = discover(self.servers)
        refresh_servers(self.servers)
        self.bots = discover_bots(self.bots)
        refresh_bots(self.bots)
        self.active = get_active()
        if time.time() - getattr(self, '_cron_t', 0) > 30:   # crontab -l、網站狀態不用每 2 秒查
            self.cron_ok = cron_installed()
            self.sites = discover_sites()
            for x in self.sites:
                if x.manage:
                    x.status = app_menu(x)[0]
            self.pending = pending_apps()
            self.services = discover_services()
            for x in self.services:
                x.status = app_menu(x)[0]
            self.vpn_pending = pending_apps('vpn')
            self._cron_t = time.time()
        self.cpu = self.meter.cpu()
        self.last = time.time()

    # ---------- 主畫面 ----------
    def draw(self):
        scr = self.scr
        scr.erase()
        h, w = scr.getmaxyx()
        up = uptime()
        try:
            la = os.getloadavg()
            load = f'{la[0]:.2f} {la[1]:.2f} {la[2]:.2f}'
        except OSError:
            load = '-'
        head = f' VM 管理 · {os.uname().nodename}'
        right = f'開機 {dur(up)} · 負載 {load} · 台灣 {time.strftime("%H:%M:%S", time.gmtime(time.time() + 8 * 3600))} '
        put(scr, 0, 0, fit(head, w), cp(C_HEAD) | curses.A_BOLD)
        put(scr, 0, max(0, w - dwidth(right) - 1), right, cp(C_HEAD))

        m = meminfo()
        mt, ma = m.get('MemTotal', 0), m.get('MemAvailable', 0)
        du, dt = disk('/')
        c = self.cpu.get('cpu')
        bw = max(6, min(16, (w - 60) // 3))
        y = 1
        put(scr, y, 1, 'CPU ')
        put(scr, y, 5, bar(c, bw), cp(C_OK))
        put(scr, y, 6 + bw, f'{(c or 0) * 100:3.0f}%')
        x = 12 + bw
        put(scr, y, x, '記憶體 ')
        put(scr, y, x + 7, bar((mt - ma) / mt if mt else 0, bw), cp(C_WARN))
        put(scr, y, x + 8 + bw, f'{hb(mt - ma)}/{hb(mt)}')
        x2 = x + 8 + bw + 13
        if du:
            put(scr, y, x2, '磁碟 ')
            put(scr, y, x2 + 5, bar(du / dt, bw), cp(C_INFO))
            put(scr, y, x2 + 6 + bw, f'{hb(du)}/{hb(dt)}')

        hline(scr, 2, '伺服器')
        W = (2, 14, 10, 7, 7, 8, 8, 6, 9, 16)
        put(scr, 3, 0, fit(cols(W, '', '名稱', '狀態', '連接埠', 'RCON', '玩家', '記憶體', 'CPU', '運行時間', 'screen'), w),
            curses.A_BOLD)
        y = 4
        if not self.servers:
            put(scr, y, 2, f'在 {SERVER_ROOT} 底下找不到伺服器（需要有 start.sh 或 run.sh 的資料夾）', cp(C_WARN))
            y += 1
            put(scr, y, 2, '按 u 上傳整合包（zip、mrpack、7z、rar），再按 n 建立伺服器', cp(C_INFO))
            y += 1
        # 伺服器太多、畫面放不下時捲動，選到的那台一定看得到（留空間給機器人、網站、VPN、詳細和底下三行）
        vis = max(1, h - 4 - 6 - bool(self.bots) - bool(self.sites or self.pending) - bool(self.services or self.vpn_pending))
        top = min(max(0, self.sel - vis + 1), max(0, len(self.servers) - vis))
        for i, s in list(enumerate(self.servers))[top:top + vis]:
            st = s.status()
            if st == 'run':
                stxt, sattr = '● 運行中', cp(C_OK)
            elif st == 'starting':
                stxt, sattr = '◐ 啟動中', cp(C_WARN)
            else:
                stxt, sattr = '○ 已停止', cp(C_ERR)
            rss = cpu = age = None
            if s.java:
                rss, _, age = proc_info(s.java)
                cpu = self.meter.proc_cpu(s.java)
            mx = s.props.get('max-players', '?')
            if s.query and time.time() - s.query[0] < 60 and s.query[3] is not None:
                pl = f'{s.query[3]}/{s.query[4]}'
            else:
                pl = f'{len(s.players)}/{mx}' if s.java else '-'
            scrn = f'{len(s.screens)} {s.screens[0][2]}' if s.screens else '無'
            if len(s.screens) > 1:
                scrn = f'{len(s.screens)} 個同名！'
            sel = i == self.sel
            row = cols(W, '▶' if sel else '', ('*' if s.name == self.active else ' ') + (s.name if dwidth(s.name) <= 12 else clip(s.name, 11) + '…'), '',
                       s.props.get('server-port', '25565'),
                       s.props.get('rcon.port', '-') if s.props.get('enable-rcon', '').lower() == 'true' else '關', pl,
                       hb(rss) if rss else '-', f'{cpu * 100:.0f}%' if cpu is not None else '-',
                       dur(age) if age else '-', scrn)
            put(scr, y, 0, fit(row, w), cp(C_SEL) if sel else 0)
            put(scr, y, 16, stxt, (cp(C_SEL) if sel else sattr) | curses.A_BOLD)
            y += 1

        if self.bots:
            put(scr, y, 1, 'DC 機器人', curses.A_BOLD)
            x = 12
            colors = {'ok': cp(C_OK), 'warn': cp(C_WARN), 'err': cp(C_ERR)}
            for b in self.bots:
                txt, kind = b.status()
                if b.active == 'active' and b.pid:
                    rss, _, _ = proc_info(b.pid)
                    if rss:
                        txt += f' {hb(rss)}'
                put(scr, y, x, b.name + ' ')
                x += dwidth(b.name) + 1
                put(scr, y, x, txt, colors[kind] | curses.A_BOLD)
                x += dwidth(txt) + 1
                tg = b.target() if b.is_mc() else None
                if tg:
                    put(scr, y, x, f'→ {tg}', cp(C_INFO))
                    x += dwidth(tg) + 2
                x += 2
            put(scr, y, x, '（d 管理）', curses.A_DIM)
            y += 1

        pending = self.pending
        if self.sites or pending:
            put(scr, y, 1, '網站', curses.A_BOLD)
            x = 12
            for st in self.sites:
                okk = st.state == 'active'
                put(scr, y, x, '●' if okk else '○', (cp(C_OK) if okk else cp(C_ERR)) | curses.A_BOLD)
                txt = (st.domain or st.name) + (f'（{st.status}）' if st.status else '')
                put(scr, y, x + 2, txt, cp(C_INFO))
                x += dwidth(txt) + 5
            for n in pending:
                txt = f'{n} 尚未安裝'
                put(scr, y, x, txt, cp(C_WARN) | curses.A_BOLD)
                x += dwidth(txt) + 3
            put(scr, y, x, '（w 管理）', curses.A_DIM)
            y += 1

        if self.services or self.vpn_pending:
            put(scr, y, 1, 'VPN', curses.A_BOLD)
            x = 12
            for st in self.services:
                okk = st.state == 'active'
                put(scr, y, x, '●' if okk else '○', (cp(C_OK) if okk else cp(C_ERR)) | curses.A_BOLD)
                txt = st.status or st.name
                put(scr, y, x + 2, txt, cp(C_INFO))
                x += dwidth(txt) + 5
            for n in self.vpn_pending:
                txt = f'{n} 尚未安裝'
                put(scr, y, x, txt, cp(C_WARN) | curses.A_BOLD)
                x += dwidth(txt) + 3
            put(scr, y, x, '（V 管理，按 Shift+V）', curses.A_DIM)
            y += 1

        s = self.cur()
        hline(scr, y, '詳細')
        y += 1
        foot = 3
        if s:
            info = ' '
            if s.query and s.query[1] is not None:
                info += f'TPS {s.query[1]:.2f}（{int(time.time() - s.query[0])} 秒前）　'
            if s.name == self.active:
                info += '* 使用中（排程作用在這台）　'
            info += f'連接埠 {s.props.get("server-port", "25565")}　RCON {s.props.get("rcon.port", "-")}　堆積上限 {s.xmx()}　{s.path}'
            sharers = port_sharers(s, self.servers)
            if sharers:
                info += f'　（連接埠和 {"、".join(x.name for x in sharers)} 共用，同時只能開一台）'
            put(scr, y, 0, info, cp(C_INFO))
            y += 1
            names = s.players if s.java else []
            if s.query and time.time() - s.query[0] < 60 and s.query[5]:
                names = s.query[5]
            if s.java:
                put(scr, y, 1, '線上：' + (', '.join(names) if names else '（沒有人）'))
                y += 1
            warn = []
            if not self.cron_ok:
                warn.append('還沒安裝自動排程：按 c → 8 安裝（只作用在使用中的伺服器）')
            elif not self.active:
                warn.append('還沒設定使用中的伺服器：選好要用的那台按 a')
            if os.path.exists(s.marker):
                if s.java:
                    warn.append(f'停止標記 {s.marker} 存在：下次 stop 後不會自動重開（不需要的話執行 rm {s.marker}）')
                else:
                    warn.append('停止標記存在（開服時會自動移除）')
            if len(s.screens) > 1:
                warn.append('有多個同名 screen，排程和指令可能送錯地方，請進命令列用 screen -ls 處理')
            if s.java and not s.screens:
                warn.append('伺服器在跑但找不到同名 screen，無法從這裡送指令')
            for wl in warn:
                put(scr, y, 1, '⚠ ' + wl, cp(C_WARN))
                y += 1
            room = h - y - foot - 1
            if room > 0:
                put(scr, y, 1, '最新記錄（l 看完整記錄）', curses.A_DIM)
                y += 1
                for l in tail_lines(s.logfile, room, 200_000):
                    lv = level_of(l)
                    put(scr, y, 2, compact(l), cp(C_ERR) if lv == 'err' else cp(C_WARN) if lv == 'warn' else cp(C_DIM))
                    y += 1

        if self.msg and time.time() - self.msg_time < 15:
            put(scr, h - 3, 0, fit(' ' + self.msg, w), cp(C_INFO) | curses.A_BOLD)
        # 上排：選到的伺服器（進入 → 開關 → 查看 → 內容 → 設定）；下排：整台 VM（新增 → 其他服務 → 查看 → 維護 → 系統）
        keybar(scr, h - 2, [('↑↓', '選擇'), ('Enter', '主控台'), ('s', '開服'), ('x', '關服'), ('r', '重啟'), ('t', 'TPS'),
                            ('l', '記錄'), ('m', '模組'), ('b', '備份'), ('a', '使用中'), ('e', '管理')])
        keybar(scr, h - 1, [('n', '新增'), ('u', '上傳'), ('d', '機器人'), ('w', '網站'), ('V', 'VPN'), ('p', '效能'), ('v', 'VM記錄'),
                            ('c', '維護'), ('!', '命令列'), ('R', '重開VM'), ('q', '離開')])
        scr.refresh()

    def loop(self):
        try:
            self._loop()
        except DownloadRequest:
            self.exit_code = DOWNLOAD_CODE
        except UploadRequest as u:
            self.exit_code = UPLOAD_CODES[u.kind]
            # 傳完開回 vm 時要用的對象：網頁檔案 → 網站名稱；地圖、模組 → 要求上傳的那台伺服器
            try:
                with open(UPLOAD_TARGET, 'w', encoding='utf-8') as f:
                    f.write(u.target or '')
            except OSError:
                pass

    def _loop(self):
        self.reload()
        if self.after:
            self.after_upload(self.after)
            self.after = None
            self.reload()
        else:
            rm(UPLOAD_TARGET)
            if self.bat:
                self.offer_download()
        while True:
            if time.time() - self.last >= REFRESH:
                self.reload()
            self.draw()
            self.scr.timeout(1000)
            ch = self.scr.getch()
            if ch == -1:
                continue
            try:
                if self.dispatch(ch):
                    return
            except (UploadRequest, DownloadRequest):
                raise
            except Exception as e:  # noqa: BLE001  一個動作出錯不要把整個管理介面關掉
                notice(self.scr, '發生錯誤', [f'{type(e).__name__}: {e}'[:150], '這個動作沒有完成，管理介面照常運作。'], 3)
            if ch not in NAV_KEYS:
                self.reload()

    def dispatch(self, ch):
        """主畫面的按鍵；回傳 True = 離開"""
        s = self.cur()
        if ch in (ord('q'), ord('Q')):
            return True
        elif ch == ord('u'):
            self.upload_menu(s)
        elif ch in (curses.KEY_UP, ord('k')):
            self.sel -= 1
        elif ch in (curses.KEY_DOWN, ord('j')):
            self.sel += 1
        elif ch == curses.KEY_RESIZE:
            pass
        elif ch == ord('!'):
            run_term(self.scr, '命令列（輸入 exit 回到管理介面）', 'cd ~; exec bash -i', pause=False)
        elif ch == ord('p'):
            self.perf()
        elif ch == ord('v'):
            self.vm_logs()
        elif ch == ord('R'):
            self.reboot_vm()
        elif ch == ord('c'):
            self.maintenance(s)
        elif ch == ord('d'):
            self.discord_bots()
        elif ch == ord('w'):
            self.website()
        elif ch == ord('V'):
            self.vpn()
        elif ch == ord('n'):
            self.new_server()
        elif s is None:
            self.say('找不到伺服器')
        elif ch in (10, 13, curses.KEY_ENTER):
            self.attach(s)
        elif ch == ord('a'):
            self.make_active(s)
        elif ch == ord('s'):
            self.start_server(s)
        elif ch == ord('e'):
            self.manage(s)
        elif ch == ord('x'):
            self.stop(s)
        elif ch == ord('r'):
            self.restart(s)
        elif ch == ord('t'):
            notice(self.scr, '查詢中', [f'正在向 {s.name} 送出 list 與 {tps_command(s.path)}…'], 0)
            self.say(query_server(s))
        elif ch == ord('l'):
            self.server_logs(s)
        elif ch == ord('m'):
            self.mods(s)
        elif ch == ord('b'):
            self.backup(s)

    # ---------- 動作 ----------
    def attach(self, s):
        if os.environ.get('STY'):
            self.say('你現在就在某個 screen 裡，直接進入會變成 screen 套 screen。請先 Ctrl+A D 離開再開 vm')
            return
        if not s.screens:
            self.say(f'{s.name} 沒有 screen，請先按 s 開服')
            return
        pid, name, state = s.screens[0]
        args = ['screen', '-r', f'{pid}.{name}']
        if state.startswith('Attached'):
            if confirm(self.scr, '已在別處開著', [f'{name} 正被別的視窗連著。',
                                              '要把那邊踢掉、改在這裡進入嗎？']) != 'y':
                return
            args = ['screen', '-d', '-r', f'{pid}.{name}']
        notice(self.scr, f'進入 {name} 主控台', ['離開請按 Ctrl+A 放開，再按 D，就會回到這裡。',
                                                 '主控台裡別按 Ctrl+C，那會直接關服。'], 1.8)
        curses.def_prog_mode()
        curses.endwin()
        subprocess.call(args)
        curses.reset_prog_mode()
        self.scr.clear()

    def broadcast_wait(self, s, text, secs=10):
        if not send_command(s, f'say {text}', 5):
            notice(self.scr, '倒數', ['找不到伺服器的 screen、RCON 也連不上，無法在遊戲內廣播，直接執行。'], 2)
            return True
        end = time.time() + secs     # 按到其他鍵（或調整視窗）不會讓倒數變快
        while (left := end - time.time()) > 0:
            box(self.scr, [f'已在遊戲內廣播：{text}', f'{int(left) + 1} 秒後執行…', '', 'q 取消'], '倒數')
            self.scr.timeout(max(1, int(min(1, left) * 1000)))
            if self.scr.getch() in (ord('q'), 27):
                return False
        return True

    def stop(self, s):
        if not s.java and not s.loop:
            self.say(f'{s.name} 沒有在運行')
            return
        if backup_running():
            self.say(BUSY_BACKUP)
            return
        k = confirm(self.scr, '關服', [f'要關閉 {s.name} 嗎？（放停止標記，不會自動重開）'], 'yw',
                    'y 立即關服　w 先廣播並倒數 10 秒　其他鍵取消')
        if k == 'w' and not self.broadcast_wait(s, '伺服器將在 10 秒後關閉，請找安全的地方'):
            self.say('已取消')
            return
        if k in ('y', 'w'):
            self.say(do_stop(s))

    def restart(self, s):
        if not s.java:
            self.say(f'{s.name} 沒有在運行，要開服請按 s')
            return
        if backup_running():
            self.say(BUSY_BACKUP)
            return
        k = confirm(self.scr, '重啟伺服器', [f'要重啟 {s.name} 嗎？'], 'yw',
                    'y 立即重啟　w 先廣播並倒數 10 秒　其他鍵取消')
        if k not in ('y', 'w'):
            return
        if k == 'w' and not self.broadcast_wait(s, '伺服器將在 10 秒後重啟，請找安全的地方'):
            self.say('已取消')
            return
        if s.loop:
            rm(s.marker)  # 有標記會變成真的關掉
            via = send_stop(s)
            if via:
                self.say(f'已送出 stop{"（screen 沒反應，改用 RCON）" if via == "rcon" else ""}，start.sh 會在存檔後 10 秒自動重開 {s.name}')
            else:
                self.say(f'screen 和 RCON 都送不出 stop，{s.name} 沒有重啟')
            return
        # 沒有 start.sh 迴圈（例如手動執行 run.sh）：先關，等它結束再開
        self.say(do_stop(s))
        ok = self.wait_stopped([s])
        if ok:
            refresh_servers(self.servers)
            self.say(do_start(s))
        else:
            self.say('等待關服逾時或已取消，沒有重新開服')

    def wait_stopped(self, servers, timeout=180):
        t0 = time.time()
        self.scr.timeout(500)
        while True:
            alive = [s.name for s in servers if java_alive(s)]
            if not alive:
                return True
            el = time.time() - t0
            if el > timeout:
                return False
            box(self.scr, [f'等待伺服器存檔並關閉…　{int(el)} 秒 / 最多 {timeout} 秒',
                           '還在運行：' + ', '.join(alive), '', 'q 取消等待（伺服器仍會繼續關閉）'], '關服中')
            if self.scr.getch() in (ord('q'), 27):
                return None

    def reboot_vm(self):
        if backup_running():
            self.say(BUSY_BACKUP)
            return
        running = [s for s in self.servers if s.java or s.loop]
        lines = ['將重開整台 VM：所有玩家會斷線，SSH 也會中斷。']
        if running:
            lines += ['會先安全關閉：' + ', '.join(s.name for s in running),
                      '（放停止標記並送出 stop，等存檔完成後才重開）']
        lines += ['開機後只有「使用中的伺服器」會自動開服（要先裝好排程），', '其他伺服器要自己再開。約 1～2 分鐘後再連回來。']
        if confirm(self.scr, '重開 VM', lines, 'Y', '按大寫 Y（Shift+Y）確認　其他鍵取消') != 'Y':
            self.say('已取消重開 VM')
            return
        failed = []
        for s in running:
            touch(s.marker)
            if not send_stop(s):
                failed.append(s.name)
        if failed:
            self.say('送不出 stop（screen、RCON 都不行）：' + ', '.join(failed) + '。為免來不及存檔，沒有重開 VM，請先進主控台手動輸入 stop')
            return
        if running:
            ok = self.wait_stopped(running)
            if ok is None:
                self.say('已取消重開（伺服器已送出關閉，記得之後按 s 開回來）')
                return
            if ok is False and confirm(self.scr, '等待逾時', ['伺服器 3 分鐘內沒有關閉。',
                                                         '仍要強制重開嗎？可能來不及存檔。']) != 'y':
                self.say('已取消重開（伺服器已送出關閉，記得之後按 s 開回來）')
                return
        curses.endwin()
        print('\n正在重開 VM，SSH 會斷線。約 1～2 分鐘後再連回來。\n', flush=True)
        if subprocess.call(['sudo', 'reboot']) != 0:
            print('重開失敗：sudo reboot 沒有成功，請看上面的錯誤訊息。', flush=True)
            sys.exit(1)
        sys.exit(0)

    def backup(self, s):
        try:
            isolate_server(s.path)
        except OSError as e:
            self.say(f'沒有備份：{e}')
            return
        if confirm(self.scr, '立即備份', [f'執行 {s.name} 的 backup.sh？', '過程中伺服器會暫停寫入存檔，約 1 分鐘。']) == 'y':
            run_term(self.scr, f'備份 {s.name}',
                     f'cd {shlex.quote(s.path)} && ./backup.sh; echo; echo 最近的備份：; ls -lht {shlex.quote(BACKUP_DIR)} | head -6')

    # ---------- 使用中的伺服器 ----------
    def make_active(self, s):
        """把 s 設為使用中：排程只作用在它，Minecraft 機器人改成監測它；可選擇順便關舊的、開新的"""
        if not NAME_RE.match(s.name):
            notice(self.scr, '名稱不能用', [f'資料夾名稱「{s.name}」有空白或特殊符號，排程和 screen 會出錯。',
                                         '請在命令列用 mv 改成英文、數字、- 或 _ 組成的名稱。'], 3.5)
            return
        others = [x for x in self.servers if x is not s and (x.java or x.loop)]
        lines = [f'把 {s.name} 設為使用中的伺服器？', '',
                 '之後排程只作用在它：開機自動開服、04:50 備份、05:00 重啟、清記錄。',
                 'Discord 的 Minecraft 機器人也會改成監測它。']
        if self.active == s.name:
            lines = [f'{s.name} 已經是使用中的伺服器。', '要重新同步排程和 Discord 機器人嗎？']
        if others:
            names = '、'.join(x.name for x in others)
            lines += ['', f'{names} 正在運行。']
            keys, hint = 'yk', f'y 切換並關閉 {names}、開啟 {s.name}　k 只切換　其他鍵取消'
        elif not (s.java or s.loop):
            keys, hint = 'yk', f'y 切換並開啟 {s.name}　k 只切換（不開服）　其他鍵取消'
        else:
            keys, hint = 'y', 'y 確認　其他鍵取消'
        k = confirm(self.scr, '設為使用中', lines, keys, hint)
        if not k:
            return
        missing = [fn for fn in ('start.sh', 'backup.sh') if not os.path.exists(os.path.join(s.path, fn))]
        if missing and os.path.exists(os.path.join(s.path, 'run.sh')):
            if confirm(self.scr, '補上腳本', [f'{s.name} 沒有 {"、".join(missing)}，排程的開服或備份會失敗。',
                                           '要用 vm 的版本補上嗎？（只補缺少的，不會動到其他檔案）']) == 'y':
                try:
                    write_scripts(s.path, missing)
                except OSError as e:
                    notice(self.scr, '寫入失敗', [str(e)[:150]], 3)
        if k == 'y' and others and backup_running():
            self.say(BUSY_BACKUP)
            return
        set_active(s.name)
        self.active = s.name
        if not cron_installed():
            if confirm(self.scr, '安裝排程', ['還沒安裝自動排程（開機開服、備份、重啟、清記錄）。',
                                           '要現在安裝嗎？只作用在使用中的伺服器。']) == 'y':
                self.install_schedule()
        for b in self.bots:
            if b.is_mc():
                self.bot_switch(b, s)
        msg = f'{s.name} 已設為使用中'
        if k == 'y' and others:
            for x in others:
                do_stop(x)
            ok = self.wait_stopped(others)
            if not ok:
                self.say(msg + '；舊的伺服器還沒關好，沒有開新的，請稍後按 s')
                return
            refresh_servers(self.servers)
            msg += '；' + do_start(s)
        elif k == 'y' and not (s.java or s.loop):
            msg += '；' + do_start(s)
        self.say(msg)

    def install_schedule(self):
        self._cron_t = 0
        new_active = None
        if not get_active():
            s = self.cur()
            if not s:
                notice(self.scr, '排程', ['找不到伺服器，無法設定排程。'], 2)
                return
            new_active = s.name
        cur = cron_read()
        if cur is None:
            notice(self.scr, '排程', ['讀不到目前的排程（crontab -l 失敗），為了不洗掉其他排程，這次不更新。'], 3)
            return
        kept = cron_plan(cur)
        show = [f'使用中的伺服器：{get_active() or new_active}' + ('（會設為使用中）' if new_active else ''), '',
                '安裝 6 行 ~/mc-cron.sh 排程（已經有的 vm 排程會換成新版）：',
                '  台灣 04:50 備份、05:00 重啟、每週一 05:00 清理後重開 VM、06:00 清記錄、開機自動開服',
                '其他排程會保留。']
        if confirm(self.scr, '安裝／更新自動排程', show, 'Y', '按大寫 Y（Shift+Y）確認　其他鍵取消') != 'Y':
            self.say('已取消，排程沒有改變')
            return
        if new_active:
            set_active(new_active)
            self.active = new_active
        try:
            with open(CRON_SCRIPT, 'w', encoding='utf-8') as f:
                f.write(MC_CRON_SH)
            os.chmod(CRON_SCRIPT, 0o755)
        except OSError as e:
            notice(self.scr, '寫入失敗', [str(e)], 3)
            return
        ok, err = cron_write(kept + ([''] if kept else []) + CRON_BLOCK)
        self.cron_ok = ok
        notice(self.scr, '排程', ['已更新排程，之後只作用在使用中的伺服器。' if ok else f'寫入失敗：{err}'], 1.8 if ok else 3)

    # ---------- 新增伺服器 ----------
    def new_server(self):
        os.makedirs(SERVER_INBOX, exist_ok=True)
        zips = inbox_items(SERVER_INBOX, PACK_EXTS)
        if not zips:
            self.offer_upload('pack', '新增伺服器', ['~/server-inbox 裡沒有整合包（.zip、.mrpack、.7z、.rar）。'])
            return
        i = menu(self.scr, '新增伺服器：選擇整合包（~/server-inbox）',
                 [f'{os.path.basename(z)}　{hb(os.path.getsize(z))}' for z in zips])
        if i is None:
            return
        zpath = zips[i]
        stem = re.sub(r'[^A-Za-z0-9_-]+', '-', os.path.splitext(os.path.basename(zpath))[0]).strip('-_').lower()[:32]
        stem = re.sub(r'-+', '-', stem)
        name = stem or 'server'
        while True:
            name = prompt(self.scr, '資料夾名稱（英文、數字、- 或 _，也是 screen 名稱）：', name)
            if name is None:
                return
            name = name.strip()
            if not NAME_RE.match(name):
                notice(self.scr, '名稱不能用', ['只能用英文、數字、- 和 _，開頭要是英文或數字，最多 32 字。'], 2.5)
            elif os.path.exists(os.path.join(SERVER_ROOT, name)):
                notice(self.scr, '名稱重複', [f'~/server/{name} 已經存在，請換一個名稱。'], 2.5)
            else:
                break
        ports = self.ask_ports()
        if ports is None:
            return
        port, rport = ports
        sharers = [x.name for x in self.servers if x.props.get('server-port', '25565') == str(port)]
        xmx = self.ask_xmx('9G')
        if xmx is None:
            return
        xms = '4G' if mem_gb(xmx) >= 4 else xmx
        dest = os.path.join(SERVER_ROOT, name)
        if confirm(self.scr, '確認新增伺服器', [
                f'整合包：{os.path.basename(zpath)}', f'資料夾：~/server/{name}（screen 名稱 {name}）',
                f'遊戲連接埠：{port}　RCON：{rport}（只給本機，不用開防火牆）', f'記憶體：-Xms{xms} -Xmx{xmx}'] +
                ([f'（遊戲連接埠和 {"、".join(sharers)} 相同：同一時間只能開其中一台）'] if sharers else []) + ['',
                '會自動判斷整合包種類、下載缺的模組並安裝伺服器，',
                '再產生 start.sh、backup.sh、eula.txt，並設定 server.properties',
                '（連接埠、RCON、白名單與正版驗證開啟、人數上限 10、難度 hard、重生點保護 16、',
                '視野 8、模擬距離 6、關閉卡頓強制關服）和 user_jvm_args.txt。', '',
                '按 y 代表你同意 Minecraft EULA（https://aka.ms/MinecraftEULA）。']) != 'y':
            self.say('已取消新增伺服器')
            return
        os.makedirs(SERVER_ROOT, exist_ok=True)
        notes = self.prepare_server(zpath, dest)
        if notes is None:
            return
        try:
            if os.path.exists(os.path.join(dest, 'start.sh')):
                os.replace(os.path.join(dest, 'start.sh'), os.path.join(dest, 'start.sh.orig'))
                notes.append('整合包原本的 start.sh 已改名為 start.sh.orig')
            write_scripts(dest)
            for fn in ('start.sh', 'backup.sh', 'run.sh'):
                p = os.path.join(dest, fn)
                if os.path.exists(p):
                    os.chmod(p, 0o755)
            props = os.path.join(dest, 'server.properties')
            if not os.path.exists(props):
                open(props, 'w').close()
            pack_props = {}
            pack_default = os.path.join(dest, 'default-server.properties')
            if os.path.isfile(pack_default) and not os.path.islink(pack_default):
                # 整合包附 default-server.properties 時，Default Server Properties 模組會在第一次開服把
                # server.properties 整個換掉（洗掉下面的設定）：先把包的預設值併進來（vm 的設定優先），
                # 再放 local/default-used.marker 讓模組不再動它
                pack_props = {k.strip(): v.strip() for k, v in
                              (l.split('=', 1) for l in read(pack_default).splitlines()
                               if '=' in l and not l.lstrip().startswith('#'))}
                os.makedirs(os.path.join(dest, 'local'), exist_ok=True)
                open(os.path.join(dest, 'local', 'default-used.marker'), 'a').close()
                notes.append('整合包的 default-server.properties 已併進 server.properties（vm 的設定優先）')
            kv_update(props, {**pack_props, 'server-port': port, 'enable-rcon': 'true', 'rcon.port': rport,
                              'rcon.password': secrets.token_urlsafe(18), 'broadcast-rcon-to-ops': 'false',
                              'white-list': 'true', 'enforce-whitelist': 'true', **NEW_SERVER_PROPS})
            set_jvm_mem(os.path.join(dest, 'user_jvm_args.txt'), xms, xmx)
            safe_write(os.path.join(dest, 'eula.txt'), 'eula=true\n')
        except OSError as e:
            notice(self.scr, '設定檔寫入失敗', [str(e)[:100]], 3)
            return
        notes += self.apply_defaults(dest, props)
        # 和別台共用的連接埠之前就開過了，不用再問
        if not sharers and confirm(self.scr, 'VM 防火牆', [f'要現在開放 VM 防火牆的 {port} 嗎？（iptables）',
                                                       'Oracle 安全清單那邊還是要到網頁主控台手動新增。']) == 'y':
            run_term(self.scr, f'開放連接埠 {port}', open_port_script(port))
        self.reload()
        self.sel = next((k for k, x in enumerate(self.servers) if x.name == name), self.sel)
        confirm(self.scr, f'已新增 {name}', [
            f'資料夾：~/server/{name}　遊戲連接埠 {port}　RCON {rport}', '',
            '接下來：',
            f'1. Oracle 安全清單新增輸入規則：TCP {port}' + ('（和其他伺服器共用，已經加過就不用再加）' if sharers else ''),
            '2. 選它按 a 設為使用中（排程和 Discord 機器人會跟著切換）',
            '3. 按 s 開服（第一次會比較久），出現 Done 後',
            '4. Enter 進主控台輸入 whitelist add 玩家名稱'] +
            ([''] + [f'⚠ {n}' for n in notes] if notes else []) + ['', '整合包檔案還留在 ~/server-inbox，確認沒問題後可以在 u 選單刪掉。'],
            '', '按任意鍵返回')

    def apply_defaults(self, dest, props):
        """套用初始化時填的預設值：MOTD、人數上限、白名單、管理員；回傳要提醒的事"""
        d = load_defaults()
        notes = []
        upd = {}
        if d.get('motd'):
            upd['motd'] = d['motd']
        if d.get('max_players'):
            upd['max-players'] = d['max_players']
        if upd:
            try:
                kv_update(props, upd)
            except OSError as e:
                notes.append(f'server.properties 寫入失敗：{e}')
        changed = False
        for key, fname, op in (('whitelist', 'whitelist.json', False), ('ops', 'ops.json', True)):
            people = d.get(key) or []
            if not people:
                continue
            ok = []
            for p in people:
                if not p.get('uuid'):
                    box(self.scr, [f'正在查詢 {p.get("name")} 的 UUID…'], '套用預設值')
                    r = mojang_uuid(p.get('name', ''))
                    if r:
                        p['name'], p['uuid'] = r
                        changed = True
                if p.get('uuid'):
                    ok.append(p)
                else:
                    notes.append(f'查不到 {p.get("name")} 的正版帳號，沒有加進 {fname}')
            try:
                merge_player_file(os.path.join(dest, fname), ok, op)
            except OSError as e:
                notes.append(f'{fname} 寫入失敗：{e}')
        if changed:
            try:
                save_defaults(d)
            except OSError:
                pass
        return notes

    def ask_ports(self, skip=None):
        """問遊戲連接埠和 RCON 連接埠；回傳 (遊戲, RCON)，取消回傳 None。
        遊戲連接埠可以和其他伺服器相同（同時只能開一台）；RCON 每台都要不同，也不能和任何遊戲連接埠相同。
        skip = 正在修改的那台（它自己現在用的連接埠不算衝突）"""
        game, rcon = used_ports(self.servers, skip)
        cur_game, cur_rcon = '25565', ''
        if skip:
            skip.load_props()
            cur_game = skip.props.get('server-port', '25565')
            cur_rcon = skip.props.get('rcon.port', '')
        init = cur_game if cur_game.isdigit() and int(cur_game) not in rcon else str(free_port(25565, rcon))
        while True:
            v = prompt(self.scr, '遊戲連接埠（玩家連線用；可以和其他伺服器相同，相同的同時只能開一台）：', init)
            if v is None:
                return None
            v = v.strip()
            if valid_port(v) and int(v) not in rcon:
                port = int(v)
                break
            notice(self.scr, '連接埠不能用', ['請輸入 1025～65535 之間的數字，', '不能和任何一台伺服器的 RCON 連接埠相同。'], 2.5)
        taken = game | rcon | {port}
        init = cur_rcon if cur_rcon.isdigit() and int(cur_rcon) not in taken else str(free_port(25575, taken))
        while True:
            v = prompt(self.scr, 'RCON 連接埠（vm 和 Discord 機器人在本機用，每台都要不同，不用開防火牆）：', init)
            if v is None:
                return None
            v = v.strip()
            if valid_port(v) and int(v) not in taken:
                return port, int(v)
            notice(self.scr, '連接埠不能用', ['請輸入 1025～65535 之間的數字，',
                                          '不能和其他伺服器的 RCON 或任何遊戲連接埠相同。'], 2.5)

    def ask_xmx(self, init):
        """問最大記憶體 -Xmx；回傳像 9G 的字串，取消回傳 None"""
        total = meminfo().get('MemTotal', 0) / 1024 ** 3
        while True:
            v = prompt(self.scr, f'最大記憶體 -Xmx（例如 9G；VM 共 {total:.0f}G，同時開多台要加總留 2～3G 給系統）：', init)
            if v is None:
                return None
            if mem_gb(v.strip()):
                return v.strip().upper()
            notice(self.scr, '格式不對', ['請輸入像 9G 或 6144M 這樣的值。'], 2)

    # ---------- 開服 ----------
    def start_server(self, s):
        """開服前確認：同一個遊戲連接埠已經有別台在跑就不能開（會搶不到連接埠）"""
        if s.java or s.loop:
            self.say(do_start(s))
            return
        busy = [x for x in port_sharers(s, self.servers) if x.java or x.loop]
        if busy:
            names = '、'.join(x.name for x in busy)
            if confirm(self.scr, '連接埠被占用', [
                    f'{s.name} 的遊戲連接埠 {s.props.get("server-port", "25565")} 和 {names} 相同，',
                    f'{names} 正在運行，兩台不能同時開。', '',
                    f'要先關閉 {names}，等它存檔關好再開啟 {s.name} 嗎？'],
                    'y', f'y 關閉 {names} 後開啟 {s.name}　其他鍵取消') != 'y':
                self.say('已取消開服')
                return
            if backup_running():
                self.say(BUSY_BACKUP)
                return
            for x in busy:
                do_stop(x)
            if not self.wait_stopped(busy):
                self.say(f'{names} 還沒關好，沒有開啟 {s.name}，請稍後再按 s')
                return
            refresh_servers(self.servers)
            self.say(do_start(s))
            return
        others = [x.name for x in self.servers if x is not s and (x.java or x.loop)]
        lines = [f'要開啟 {s.name} 嗎？']
        if others:
            lines += ['', f'⚠ {"、".join(others)} 正在運行，同時開兩台可能記憶體不足。']
        if self.active and self.active != s.name:
            lines += ['', f'提醒：使用中的是 {self.active}，排程不會作用在 {s.name}（要切換請按 a）。']
        if confirm(self.scr, '開服', lines) == 'y':
            self.say(do_start(s))

    # ---------- 伺服器管理 ----------
    def manage(self, s):
        """選到的伺服器：連接埠、記憶體、server.properties、刪除"""
        while True:
            refresh_servers([s])
            sharers = port_sharers(s, self.servers)
            share = f'（和 {"、".join(x.name for x in sharers)} 共用）' if sharers else ''
            items = [(f'修改連接埠：遊戲 {s.props.get("server-port", "25565")}{share}　RCON {s.props.get("rcon.port", "-")}', 'ports'),
                     (f'修改記憶體：目前 -Xmx {s.xmx()}', 'mem'),
                     ('編輯 server.properties（nano：Ctrl+O 存檔、Ctrl+X 離開）', 'props'),
                     (f'刪除 {s.name}（伺服器資料夾、備份、停止標記等，無法復原）', 'delete')]
            title = f'管理 {s.name}' + ('（運行中：改完要按 r 重啟才生效）' if s.java or s.loop else '')
            i = menu(self.scr, title, [x[0] for x in items])
            if i is None:
                return
            a = items[i][1]
            if a == 'ports':
                self.edit_ports(s)
            elif a == 'mem':
                self.edit_mem(s)
            elif a == 'props':
                if os.path.islink(os.path.join(s.path, 'server.properties')):
                    notice(self.scr, 'server.properties', ['它是符號連結，為了安全不從這裡編輯。'], 3)
                    continue
                run_term(self.scr, f'{s.name}/server.properties',
                         f'nano {shlex.quote(os.path.join(s.path, "server.properties"))}', pause=False)
                self.sync_bots_rcon(s)
            elif a == 'delete' and self.delete_server(s):
                return

    def sync_bots_rcon(self, s):
        """監測 s 的 Minecraft 機器人：RCON 連接埠、密碼和 server.properties 不同時同步並重開"""
        s.load_props()
        done = []
        for b in self.bots:
            if not (b.is_mc() and b.target() == s.name):
                continue
            env = env_read(b.envfile)
            upd = {}
            if s.props.get('rcon.port') and env.get('RCON_PORT') != s.props['rcon.port']:
                upd['RCON_PORT'] = s.props['rcon.port']
            if s.props.get('rcon.password') and env.get('RCON_PASSWORD') != s.props['rcon.password']:
                upd['RCON_PASSWORD'] = s.props['rcon.password']
            if not upd:
                continue
            try:
                kv_update(b.envfile, upd, 0o600)
            except OSError:
                continue
            refresh_bots([b])
            if b.active == 'active':
                bot_ctl(b, 'restart')
            done.append(b.name)
        return done

    def edit_ports(self, s):
        old = s.props.get('server-port', '25565')
        ports = self.ask_ports(skip=s)
        if ports is None:
            return
        port, rport = ports
        try:
            kv_update(os.path.join(s.path, 'server.properties'), {'server-port': port, 'rcon.port': rport})
        except OSError as e:
            notice(self.scr, '寫入失敗', [str(e)[:150]], 3)
            return
        bots = self.sync_bots_rcon(s)
        lines = [f'{s.name}：遊戲連接埠 {port}　RCON {rport}']
        if bots:
            lines.append(f'Discord 機器人 {"、".join(bots)} 已同步 RCON 連接埠')
        if s.java or s.loop:
            lines.append('伺服器正在運行，按 r 重啟後才會用新的連接埠。')
        if str(port) != old:
            game, _ = used_ports(self.servers, s)
            if port not in game:
                lines += ['', f'記得到 Oracle 安全清單新增輸入規則：TCP {port}']
                if confirm(self.scr, '修改連接埠', lines + ['', f'要現在開放 VM 防火牆的 {port} 嗎？（iptables）']) == 'y':
                    run_term(self.scr, f'開放連接埠 {port}', open_port_script(port))
                return
        notice(self.scr, '修改連接埠', lines, 2.5)

    def edit_mem(self, s):
        cur = s.xmx()
        xmx = self.ask_xmx(cur if mem_gb(cur) else '9G')
        if xmx is None:
            return
        xms = '4G' if mem_gb(xmx) >= 4 else xmx
        try:
            set_jvm_mem(os.path.join(s.path, 'user_jvm_args.txt'), xms, xmx)
        except OSError as e:
            notice(self.scr, '寫入失敗', [str(e)[:150]], 3)
            return
        run = read(os.path.join(s.path, 'run.sh'))
        if run and 'user_jvm_args' not in run:
            notice(self.scr, '修改記憶體', [f'已寫入 user_jvm_args.txt（-Xms{xms} -Xmx{xmx}），',
                                         '但這台的 run.sh 沒有讀 user_jvm_args.txt，記憶體要改 run.sh 裡的 -Xmx。'], 4)
            return
        self.say(f'{s.name} 記憶體已改成 -Xms{xms} -Xmx{xmx}' + ('，按 r 重啟後生效' if s.java or s.loop else ''))

    def delete_server(self, s):
        """刪除伺服器資料夾和它留下的東西（停止標記、沒裝完的暫存、閒置 screen、備份可選擇保留）；回傳 True = 已刪除"""
        refresh_servers(self.servers)
        name, path = s.name, s.path
        if s.java or s.loop:
            notice(self.scr, '刪除伺服器', [f'{name} 正在運行，請先按 x 關服，等它完全關閉後再刪除。'], 3)
            return False
        if backup_running():
            notice(self.scr, '刪除伺服器', [BUSY_BACKUP], 2.5)
            return False
        # 只刪 ~/server 底下真正的資料夾（符號連結指到別處的不刪，免得刪到其他地方）
        if os.path.islink(os.path.join(SERVER_ROOT, name)) or \
                os.path.dirname(path) != os.path.realpath(SERVER_ROOT):
            notice(self.scr, '刪除伺服器', [f'{os.path.join(SERVER_ROOT, name)} 是指到別處的連結，',
                                         '為了安全不自動刪除，請在命令列自己處理。'], 3.5)
            return False
        bpat = os.path.join(BACKUP_DIR, glob.escape(name) +
                            '-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]_[0-9][0-9][0-9][0-9].tar.gz')
        backups = sorted(glob.glob(bpat) + glob.glob(bpat + '.part'))
        temps = [d for d in (os.path.join(SERVER_ROOT, '.importing-' + name),) if os.path.exists(d)]
        screens = [x for x in list_screens() if x[1] == name]
        others = [x for x in self.servers if x is not s]
        port = s.props.get('server-port', '25565')
        port_unused = port.isdigit() and all(x.props.get('server-port', '25565') != port for x in others)
        bots = [b.name for b in self.bots if b.is_mc() and b.target() == name]
        lines = [f'要刪除伺服器 {name} 嗎？會刪掉：', '',
                 f'・伺服器資料夾 ~/server/{name}（{hb(path_size(path))}：地圖、模組、設定、記錄）',
                 '・停止標記' + ('、新增時沒裝完的暫存資料夾' if temps else '') + ('、同名的閒置 screen' if screens else '')]
        if backups:
            lines.append(f'・{len(backups)} 個備份（{hb(sum(path_size(f) for f in backups))}）：可以選擇保留')
        if self.active == name:
            lines.append('・它是使用中的伺服器：會取消使用中（之後選另一台按 a）')
        lines += ['', '刪除後無法復原！']
        if backups:
            k = confirm(self.scr, '刪除伺服器', lines, 'YK', 'Y 全部刪除（含備份）　K 刪除但保留備份　其他鍵取消（大寫）')
        else:
            k = confirm(self.scr, '刪除伺服器', lines, 'Y', '按大寫 Y（Shift+Y）確認　其他鍵取消')
        if not k:
            self.say('已取消刪除')
            return False
        try:
            if mc_uid() is not None:
                mc_share(path)      # Minecraft 建立的資料夾可能只有它自己能進去，先拿回權限才刪得乾淨
        except OSError:
            pass
        q = shlex.quote
        parts = [f'screen -S {q(f"{pid}.{n}")} -X quit 2>/dev/null' for pid, n, _ in screens]
        parts += ['screen -wipe >/dev/null 2>&1',
                  f'rm -rf {q(path)} && echo 已刪除 ~/server/{q(name)}',
                  f'rm -fv {q(s.marker)}']
        parts += [f'rm -rf {q(d)} && echo 已刪除 {q(d)}' for d in temps]
        if k == 'Y' and backups:
            parts.append('rm -fv ' + ' '.join(q(f) for f in backups))
        run_term(self.scr, f'刪除伺服器 {name}', '; '.join(parts) + '; true')
        if os.path.exists(path):
            notice(self.scr, '刪除伺服器', [f'{path} 沒有刪乾淨（可能是權限問題），', '請在命令列用 sudo rm -rf 處理。'], 4)
            self.reload()
            return False
        if self.active == name:
            rm(ACTIVE_FILE)
            self.active = ''
        if port_unused and confirm(self.scr, 'VM 防火牆', [f'已經沒有伺服器用連接埠 {port} 了。',
                                                       f'要關閉 VM 防火牆的 {port} 嗎？（iptables）',
                                                       'Oracle 安全清單的規則要到網頁主控台自己刪。']) == 'y':
            run_term(self.scr, f'關閉連接埠 {port}', close_port_script(port))
        self.reload()
        msg = f'已刪除 {name}'
        if bots:
            msg += f'；Discord 機器人 {"、".join(bots)} 還在監測它，請選另一台按 a（或 d → 切換監測的伺服器）'
        self.say(msg)
        return True

    # ---------- 上傳與匯入 ----------
    def offer_upload(self, kind, title, lines, target=None):
        label = UPLOAD_LABELS[kind]
        if self.bat:
            if confirm(self.scr, title, lines + ['', f'要現在從電腦上傳{label}嗎？（會跳出選檔案的視窗）']) == 'y':
                raise UploadRequest(kind, target)
            return
        notice(self.scr, title, lines + ['', '用 vm.bat 開 vm 時按 u 可以直接上傳，',
                                         f'或用 WinSCP 傳到 {UPLOAD_DIRS[kind]}/'], 3.5)

    def upload_menu(self, s):
        while True:
            n_pack = len(inbox_items(SERVER_INBOX, PACK_EXTS))
            n_world = len(inbox_items(WORLD_INBOX, WORLD_EXTS) + inbox_items(WORLD_INBOX, None))
            n_mods = len(inbox_items(INBOX, ('.jar',)))
            items, acts = [], []
            if self.bat:
                items.append('從這台電腦上傳檔案（整合包、地圖、模組 .jar、網站）')
            else:
                items.append('從電腦上傳（要用電腦上的 vm.bat 開 vm 才能直接上傳）')
            acts.append('upload')
            items.append('從網址下載到 VM（直接下載連結）')
            acts.append('url')
            items.append(f'用整合包新增伺服器（server-inbox：{n_pack} 個）')
            acts.append('pack')
            if s:
                items.append(f'匯入地圖到 {s.name}（換地圖或還原備份；world-inbox：{n_world} 個）')
                acts.append('world')
                items.append(f'安裝待裝模組到 {s.name}（mods-inbox：{n_mods} 個）')
                acts.append('mods')
            items.append('刪除已上傳的檔案')
            acts.append('clean')
            i = menu(self.scr, '上傳／匯入', items)
            if i is None:
                return
            a = acts[i]
            if a == 'upload':
                if not self.bat:
                    notice(self.scr, '從電腦上傳', [
                        '在電腦上點兩下 vm.bat 開 vm，再按 u → 1，就會跳出選檔案的視窗。',
                        '也可以直接把檔案拖到 vm.bat 上，或用 WinSCP 傳到：',
                        f'  整合包 zip → {SERVER_INBOX}/', f'  地圖 → {WORLD_INBOX}/', f'  模組 → {INBOX}/',
                        f'  網站檔案 → {SITE_INBOX}/（再到 w 選網站）'], 5)
                    continue
                k = menu(self.scr, '要上傳什麼？', [
                    '整合包（zip、mrpack、7z、rar）→ ~/server-inbox，傳完接著新增伺服器',
                    '地圖（world 資料夾、zip、7z、rar、tar.gz）→ ~/world-inbox，傳完接著匯入',
                    '模組（.jar，可多選）→ ~/mods-inbox，傳完接著安裝',
                    '網站檔案（網頁或網站程式的資料夾、zip）→ ~/web-inbox，傳完放進 ~/web/<名稱>'])
                if k is not None:
                    kind = ('pack', 'world', 'mods', 'web')[k]
                    raise UploadRequest(kind, s.name if s and kind in ('world', 'mods') else None)
            elif a == 'url':
                self.download_url(s)
            elif a == 'clean':
                self.clean_inbox()
            else:
                self.after_upload(a, s)
                return

    def after_upload(self, kind, s=None):
        if kind == 'pack':
            rm(UPLOAD_TARGET)
            self.new_server()
            return
        if kind == 'web':
            self.web_uploaded()
            return
        if s is None:
            # 從電腦上傳完開回來：用上傳前選的那台
            name = read(UPLOAD_TARGET).strip()
            rm(UPLOAD_TARGET)
            s = (next((x for x in self.servers if x.name == name), None)
                 or next((x for x in self.servers if x.name == self.active), None) or self.cur())
        if s is None:
            notice(self.scr, '還沒有伺服器', ['檔案已上傳。請先按 n 用整合包 zip 新增伺服器，',
                                          '再按 u 把地圖或模組裝到那台伺服器。'], 3.5)
            return
        if kind == 'world':
            self.import_world(s)
        elif kind == 'mods':
            self.mods(s)

    def curseforge_link(self, url, kind):
        """CurseForge 的網頁連結（要等 5 秒的那種）→ 用 API 換成真正的下載網址；回傳 (網址, 檔名) 或 None"""
        m = re.search(r'curseforge\.com/minecraft/([\w-]+)/([\w-]+)(?:/(?:files|download)/(\d+))?', url)
        if not m:
            notice(self.scr, 'CurseForge 連結', ['看不懂這個 CurseForge 網址，請貼整合包或模組的頁面網址。'], 2.5)
            return None
        cls = {'mc-mods': 6, 'modpacks': 4471, 'worlds': 17}.get(m.group(1))   # slug 要搭配類別才唯一
        slug, file_id = m.group(2), m.group(3)
        d = load_defaults()
        key = d.get('curseforge_key')
        if not key:
            k = confirm(self.scr, 'CurseForge 下載頁', [
                'CurseForge 的下載頁要在瀏覽器等 5 秒才開始下載，VM 直接抓只會抓到網頁。', '',
                '方法一：在電腦用瀏覽器下載，再用 vm.bat 上傳（或拖到 vm.bat 上）',
                '方法二：瀏覽器開始下載後按 Ctrl+J，在那個下載上按右鍵「複製連結」，',
                '　　　　貼上 edge.forgecdn.net 或 mediafilez.forgecdn.net 開頭的網址',
                '方法三：設定 CurseForge API 金鑰（console.curseforge.com 免費申請），之後直接貼頁面網址'],
                'k', 'k 現在輸入 API 金鑰　其他鍵返回')
            if k != 'k':
                return None
            key = (prompt(self.scr, 'CurseForge API 金鑰：') or '').strip()
            if not key:
                return None
            d['curseforge_key'] = key
            try:
                save_defaults(d)
            except OSError:
                pass
        hdr = {'x-api-key': key, 'Accept': 'application/json'}
        box(self.scr, [f'向 CurseForge 查詢 {slug}…'], '下載')
        try:
            res = http_json(f'https://api.curseforge.com/v1/mods/search?gameId=432&slug={urllib.parse.quote(slug)}' +
                            (f'&classId={cls}' if cls else ''), hdr, timeout=20).get('data') or []
            mod = next((x for x in res if x.get('slug') == slug), res[0] if res else None)
            if not mod:
                notice(self.scr, 'CurseForge', [f'找不到 {slug}'], 2.5)
                return None
            fid = int(file_id or mod.get('mainFileId') or 0)
            f = http_json(f'https://api.curseforge.com/v1/mods/{mod["id"]}/files/{fid}', hdr, timeout=20)['data']
            spid = f.get('serverPackFileId')
            if kind == 'pack' and spid and not f.get('isServerPack'):
                if confirm(self.scr, '有伺服器版', [f'{f.get("displayName") or f.get("fileName")} 有伺服器版（Server Pack）。',
                                                  '伺服器版不用再下載模組，比較快也比較穩。', '',
                                                  '要改下載伺服器版嗎？']) == 'y':
                    f = http_json(f'https://api.curseforge.com/v1/mods/{mod["id"]}/files/{spid}', hdr, timeout=20)['data']
        except urllib.error.HTTPError as e:
            notice(self.scr, 'CurseForge', ['API 金鑰不對（403）' if e.code == 403 else f'查詢失敗：HTTP {e.code}'], 3)
            return None
        except Exception as e:  # noqa: BLE001
            notice(self.scr, 'CurseForge', [f'查詢失敗：{str(e)[:100]}'], 3)
            return None
        if not f.get('downloadUrl'):
            notice(self.scr, 'CurseForge', [f'{f.get("fileName")}：作者不開放用 API 下載，', '請用瀏覽器下載後再用 vm.bat 上傳。'], 4)
            return None
        return f['downloadUrl'], os.path.basename(f.get('fileName') or '')

    def download_url(self, s=None):
        k = menu(self.scr, '下載什麼？', ['整合包（zip、mrpack…）→ ~/server-inbox', '地圖壓縮檔 → ~/world-inbox',
                                       '模組 .jar → ~/mods-inbox'])
        if k is None:
            return
        kind = ('pack', 'world', 'mods')[k]
        url = prompt(self.scr, '網址（直接下載連結，或 CurseForge 頁面網址；Esc 取消）：')
        if not url or not re.match(r'^https?://\S+$', url.strip()):
            if url:
                notice(self.scr, '網址不對', ['要以 http:// 或 https:// 開頭。'], 2)
            return
        url = url.strip()
        host = urllib.parse.urlparse(url).netloc.lower()
        name = ''
        if host.endswith('curseforge.com') and '/api/' not in url:
            r = self.curseforge_link(url, kind)
            if not r:
                return
            url, name = r
        elif host.endswith(('pan.quark.cn', 'drive.google.com', 'mega.nz', 'pan.baidu.com', 'onedrive.live.com',
                            '1drv.ms', 'aliyundrive.com', 'alipan.com', 'lanzou.com')) or 'lanzou' in host:
            notice(self.scr, '網盤連結', ['網盤的分享頁要登入或在瀏覽器操作，VM 抓不到。',
                                       '請在電腦下載後，用 vm.bat 上傳（或把檔案拖到 vm.bat 上）。'], 4)
            return
        if not name:
            guess = urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(url).path))
            name = prompt(self.scr, '存成檔名（留空 = 用網站給的檔名）：', guess if '.' in guess else '')
            if name is None:
                return
            name = os.path.basename(name.strip())
        d = UPLOAD_DIRS[kind]
        os.makedirs(d, exist_ok=True)
        before = set(os.listdir(d))
        out = f'-o {shlex.quote(name)}' if name else '-OJ'
        rc = run_term(self.scr, f'下載到 {d}',
                      f'cd {shlex.quote(d)} && curl -fL --progress-bar {out} {shlex.quote(url)} && echo && echo 下載完成')
        new = [os.path.join(d, x) for x in set(os.listdir(d)) - before] or \
              ([os.path.join(d, name)] if name and os.path.exists(os.path.join(d, name)) else [])
        if rc != 0 or not new:
            for x in set(os.listdir(d)) - before:   # 下載到一半的檔案刪掉，免得之後被當成正常的整合包
                p = os.path.join(d, x)
                shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else rm(p)
            notice(self.scr, '下載失敗', ['看剛剛畫面上 curl 的錯誤訊息（網址失效、要登入，或網站擋了下載）。'], 3)
            return
        path = new[0]
        try:
            with open(path, 'rb') as fh:
                head = fh.read(1024).lower()
        except OSError:
            head = b''
        if b'<html' in head or b'<!doctype' in head:
            rm(path)
            notice(self.scr, '抓到的是網頁', ['這個網址打開的是網頁，不是檔案（例如要等幾秒才下載的下載頁）。',
                                          '請在瀏覽器開始下載後，到下載清單複製真正的檔案連結，',
                                          '或在電腦下載後用 vm.bat 上傳。'], 4)
            return
        exts = {'pack': PACK_EXTS, 'world': WORLD_EXTS, 'mods': ('.jar',)}[kind]
        if not path.lower().endswith(exts):
            v = prompt(self.scr, f'存成了 {os.path.basename(path)}，vm 認不得這個副檔名。請輸入正確的檔名（例如 pack.zip）：',
                       os.path.basename(path) + exts[0])
            if v and v.strip():
                np_ = os.path.join(d, os.path.basename(v.strip()))
                try:
                    if os.path.isdir(np_):
                        raise OSError('已經有同名資料夾')
                    os.replace(path, np_)
                    path = np_
                except OSError as e:
                    notice(self.scr, '改名失敗', [str(e)[:100], f'檔案還是 {os.path.basename(path)}'], 3)
        if confirm(self.scr, '下載完成', [f'{os.path.basename(path)}（{hb(path_size(path))}）已存到 {d}/', '要接著處理嗎？']) == 'y':
            self.after_upload(kind, s)

    def clean_inbox(self):
        while True:
            files = [(p, '整合包') for p in inbox_items(SERVER_INBOX, PACK_EXTS)] + \
                    [(p, '地圖') for p in inbox_items(WORLD_INBOX, WORLD_EXTS)] + \
                    [(p, '地圖') for p in inbox_items(WORLD_INBOX, None)] + \
                    [(p, '模組') for p in inbox_items(INBOX, ('.jar',))] + \
                    [(p, '網頁') for p in self.site_inbox()]
            if not files:
                notice(self.scr, '刪除已上傳的檔案', ['上傳資料夾都是空的。'], 1.5)
                return
            i = menu(self.scr, '刪除已上傳的檔案（選一個刪除）',
                     [f'[{k}] {os.path.basename(p)}{"/" if os.path.isdir(p) else ""}　{hb(path_size(p))}'
                      for p, k in files])
            if i is None:
                return
            p = files[i][0]
            if confirm(self.scr, '刪除', [p, '刪除後無法復原。']) == 'y':
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    rm(p)

    def import_world(self, s):
        exts = WORLD_EXTS
        srcs = [(p, '上傳') for p in inbox_items(WORLD_INBOX, exts) + inbox_items(WORLD_INBOX, None)]
        srcs += [(p, '備份') for p in inbox_items(BACKUP_DIR, ('.tar.gz',))]
        if not srcs:
            self.offer_upload('world', '匯入地圖', ['~/world-inbox 裡沒有地圖，~/backups 也沒有備份。'], s.name)
            return
        i = menu(self.scr, f'匯入地圖到 {s.name}：選擇來源',
                 [f'[{k}] {os.path.basename(p)}{"/" if os.path.isdir(p) else ""}　{hb(path_size(p))}' for p, k in srcs])
        if i is None:
            return
        src, kind = srcs[i]
        if backup_running():        # 備份正在打包 world/，這時候換地圖會讓備份壞掉
            self.say('正在備份地圖（約 1 分鐘），完成後再匯入')
            return
        level = level_name(s.path)
        if s.java or s.loop:
            if confirm(self.scr, '要先關服', [f'{s.name} 正在運行，換地圖前要先關閉。',
                                          '要現在關服嗎？（放停止標記並送出 stop）']) != 'y':
                return
            do_stop(s)
            if not self.wait_stopped([s]):
                self.say('伺服器還沒關好，沒有換地圖')
                return
            refresh_servers(self.servers)
        world = os.path.join(s.path, level)
        old = world + '-old'
        lines = [f'來源：{os.path.basename(src)}（{kind}）', f'目的地：{world}', '',
                 f'目前的 {level}/ 會改名成 {level}-old/（確認沒問題再到 c 維護刪掉）。']
        if os.path.exists(old):
            lines.append(f'⚠ 已經有 {level}-old/，會先刪掉它。')
        if os.path.isdir(src):
            lines.append('上傳的資料夾會直接搬過去（不會留在 world-inbox）。')
        if confirm(self.scr, '確認匯入地圖', lines, 'Y', '按大寫 Y（Shift+Y）確認　其他鍵取消') != 'Y':
            self.say('已取消匯入地圖')
            return
        box(self.scr, ['正在解壓並檢查地圖…', '檔案大時要等一下。'], '匯入地圖')
        tmp = os.path.join(s.path, '.world-import')
        target = os.path.join(tmp, 'x')
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            if mc_uid() is not None:
                mc_share(s.path)
            os.makedirs(tmp, exist_ok=True)
        except OSError as e:
            notice(self.scr, '匯入地圖', [f'無法準備伺服器資料夾：{e}'], 3)
            return
        moved_old = False
        try:
            extract_any(src, target)
            root = find_world_root(target)
            if not root:
                raise ValueError('裡面找不到 level.dat，這不是 Minecraft 地圖')
            prev = os.path.join(tmp, 'prev-old')
            if os.path.exists(old):
                os.rename(old, prev)       # 先移開，換好才刪
            if os.path.exists(world):
                os.rename(world, old)
                moved_old = True
            os.rename(root, world)
            lock = os.path.join(world, 'session.lock')
            if os.path.exists(lock):
                rm(lock)
        except Exception as e:  # noqa: BLE001
            try:
                if moved_old and not os.path.exists(world):
                    os.rename(old, world)      # 換到一半失敗：把原本的地圖改回來
                prev = os.path.join(tmp, 'prev-old')
                if os.path.exists(prev) and not os.path.exists(old):
                    os.rename(prev, old)
            except OSError as e2:
                notice(self.scr, '還原失敗', [f'請手動檢查 {s.path}：{str(e2)[:80]}'], 4)
            if os.path.isdir(target) and os.path.isdir(os.path.dirname(src)) and not os.path.exists(src) \
                    and src.startswith(WORLD_INBOX):
                try:
                    shutil.move(target, src)   # 上傳的資料夾搬回原位
                except OSError:
                    pass
            shutil.rmtree(tmp, ignore_errors=True)
            notice(self.scr, '匯入失敗', [str(e)[:120], '', '原本的地圖沒有變動。'], 3.5)
            return
        shutil.rmtree(tmp, ignore_errors=True)
        self.reload()
        if confirm(self.scr, '地圖已換好', [f'{s.name} 的 {level}/ 已換成 {os.path.basename(src)}。',
                                         f'舊地圖在 {level}-old/。', '', '要現在開服嗎？']) == 'y':
            refresh_servers(self.servers)
            self.say(do_start(s))
        else:
            self.say(f'{s.name} 的地圖已換好，按 s 開服')

    # ---------- 整合包安裝 ----------
    def pick_java(self, mc):
        """找符合 Minecraft 版本的 Java，沒有就問要不要安裝；回傳 java 的路徑（找不到就回傳 'java'）"""
        n = java_for(mc)
        b = java_bin(n)
        if b:
            return b
        if n in self.__dict__.setdefault('_java_asked', {}):
            return self._java_asked[n]      # 剛剛問過了，不再問一次
        if confirm(self.scr, f'需要 Java {n}', [f'Minecraft {mc or "?"} 需要 Java {n}，VM 上還沒有。',
                                              f'要現在安裝 openjdk-{n}-jre-headless 嗎？']) == 'y':
            run_term(self.scr, f'安裝 Java {n}',
                     f'sudo apt-get update -q && sudo apt-get install -y -q openjdk-{n}-jre-headless')
            b = java_bin(n)
        self._java_asked[n] = b or 'java'
        return b or 'java'

    def run_jobs(self, jobs, title):
        """同時下載多個檔案並顯示進度；jobs = [(名稱, 函式)]，回傳失敗的 [(名稱, 錯誤)]"""
        self.skipped = 0
        if not jobs:
            return []
        fails = []
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=6)
        try:
            futs = {ex.submit(fn): label for label, fn in jobs}
            pending = set(futs)
            while pending:
                done, pending = concurrent.futures.wait(pending, timeout=0.4)
                for f in done:
                    try:
                        err = f.result()
                    except Exception as e:  # noqa: BLE001
                        err = str(e)[:80]
                    if err == SKIPPED:
                        self.skipped += 1
                    elif err:
                        fails.append((futs[f], err))
                n = len(jobs) - len(pending)
                box(self.scr, [title, '', f'{bar(n / len(jobs), 30)}  {n} / {len(jobs)}',
                               f'失敗 {len(fails)} 個' if fails else '', '', '下載中，請稍候…'], '下載模組')
        except BaseException:
            # Ctrl+C：排隊中的下載全部取消，只等正在下載的幾個結束，之後才清資料夾（不然會被重新建出來）
            box(self.scr, ['已中斷，等正在下載的檔案結束…'], '下載模組')
            ex.shutdown(wait=True, cancel_futures=True)
            raise
        ex.shutdown(wait=True)
        return fails

    def ask_loader(self, why):
        while True:
            v = prompt(self.scr, f'{why}請輸入載入器 例如 forge 1.20.1 47.4.0、neoforge 21.1.172、fabric 1.20.1 0.16.9（Esc 跳過）：')
            if v is None or not v.strip():
                return None
            info = parse_loader_input(v)
            if info:
                return info
            notice(self.scr, '格式不對', ['格式：載入器 Minecraft版本 載入器版本，例如 forge 1.20.1 47.4.0'], 2.5)

    def prepare_server(self, src, dest):
        """解壓整合包、判斷種類、下載模組、安裝載入器；回傳要提醒的事（失敗回傳 None）"""
        tmp = os.path.join(SERVER_ROOT, '.importing-' + os.path.basename(dest))   # 隱藏資料夾：不會被當成伺服器
        shutil.rmtree(tmp, ignore_errors=True)
        base = os.path.basename(src)

        def prog(n, total):
            box(self.scr, [f'正在解壓 {base}…', f'{bar(n / max(total, 1), 30)}  {n} / {total} 個檔案'], '新增伺服器')
        box(self.scr, [f'正在解壓 {base}…', '檔案大時要等一下。'], '新增伺服器')
        notes = []
        try:
            enc = extract_archive(src, tmp, prog)
            if enc in ('gbk', 'cp950'):
                notes.append(f'檔名是 {"BIG5" if enc == "cp950" else "GBK"} 編碼，已自動轉成正確的中文')
            kind, root = analyze_pack(tmp)
            info = None
            if kind == 'mrpack':
                with open(os.path.join(root, 'modrinth.index.json'), encoding='utf-8') as f:
                    idx = json.load(f)
                info = loader_from_mrpack(idx.get('dependencies') or {})
                os.makedirs(dest)
                jobs, skipped = [], 0
                for fi in idx.get('files', []):
                    path = fi.get('path', '')
                    top = path.replace('\\', '/').split('/')[0].lower()
                    if (fi.get('env') or {}).get('server') == 'unsupported' or top in CLIENT_SKIP:
                        skipped += 1
                        continue
                    target = safe_join(dest, path)
                    if not target:
                        continue
                    h = fi.get('hashes') or {}
                    jobs.append((path, (lambda u=fi.get('downloads') or [], t=target, a=h.get('sha1'), b=h.get('sha512'):
                                        fetch(u, t, a, b))))
                fails = self.run_jobs(jobs, f'{idx.get("name", "Modrinth 整合包")}：下載 {len(jobs)} 個檔案')
                for sub in ('overrides', 'server-overrides'):
                    if os.path.isdir(os.path.join(root, sub)):
                        copy_game_files(os.path.join(root, sub), dest, move=True)
                notes.append(f'Modrinth 整合包：下載 {len(jobs) - len(fails)} 個檔案，略過 {skipped} 個用戶端專用檔案')
                if fails:
                    notes.append(f'{len(fails)} 個下載失敗：' + '、'.join(os.path.basename(x) for x, _ in fails[:5]) +
                                 '（重新新增一次，或手動放進 mods/）')
            elif kind == 'curseforge':
                with open(os.path.join(root, 'manifest.json'), encoding='utf-8-sig') as f:
                    man = json.load(f)
                info = loader_from_cf(man)
                os.makedirs(dest)
                ov = safe_join(root, man.get('overrides') or 'overrides')
                if ov and os.path.isdir(ov):
                    copy_game_files(ov, dest, move=True)
                d = load_defaults()
                key = d.get('curseforge_key')
                if not key:
                    k = prompt(self.scr, 'CurseForge API 金鑰（console.curseforge.com 免費申請，Enter 跳過改用網站下載）：')
                    if k and k.strip():
                        key = k.strip()
                        d['curseforge_key'] = key
                        try:
                            save_defaults(d)
                        except OSError:
                            pass
                files = [x for x in man.get('files', []) if x.get('required', True)]
                mods_dir = os.path.join(dest, 'mods')
                jobs = [(f'{x["projectID"]}/{x["fileID"]}', cf_job(x['projectID'], x['fileID'], mods_dir, key))
                        for x in files if 'projectID' in x and 'fileID' in x]
                fails = self.run_jobs(jobs, f'{man.get("name", "CurseForge 整合包")}：下載 {len(jobs)} 個模組')
                got = len(jobs) - len(fails) - self.skipped
                notes.append(f'CurseForge 整合包：{got} 個模組下載成功' +
                             (f'，略過 {self.skipped} 個資源包／光影' if self.skipped else '') +
                             (f'，{len(fails)} 個失敗' if fails else ''))
                if fails:
                    lst = os.path.join(dest, 'curseforge-missing.txt')
                    with open(lst, 'w', encoding='utf-8') as f:
                        f.write('# 這些模組沒下載成功：用瀏覽器打開下載，再用 vm.bat 傳到 ~/mods-inbox，vm 按 m → i 安裝\n')
                        for label, err in fails:
                            pid, fid = label.split('/')
                            f.write(f'https://www.curseforge.com/api/v1/mods/{pid}/files/{fid}/download   # {err}\n')
                    notes.append(f'{len(fails)} 個模組要手動下載：清單在 ~/server/{os.path.basename(dest)}/curseforge-missing.txt')
            elif kind == 'client':
                names = set(listdir(root))
                info = None
                game = root
                vname = None
                if 'mmc-pack.json' in names:
                    info = loader_from_mmc(os.path.join(root, 'mmc-pack.json'))
                    game = os.path.join(root, '.minecraft' if '.minecraft' in names else 'minecraft')
                elif 'minecraftinstance.json' in names:
                    info = loader_from_cf_instance(os.path.join(root, 'minecraftinstance.json'))
                else:
                    vers = os.path.join(root, 'versions')
                    cands = [v for v in listdir(vers) if os.path.isfile(os.path.join(vers, v, v + '.json'))]
                    iso = [v for v in cands if os.path.isdir(os.path.join(vers, v, 'mods'))]
                    if iso:
                        vname = max(iso, key=lambda v: count_jars(os.path.join(vers, v, 'mods')))
                        game = os.path.join(vers, vname)
                        info = loader_from_text(read(os.path.join(game, vname + '.json')))
                    else:
                        for v in sorted(cands, key=lambda v: os.path.getmtime(os.path.join(vers, v, v + '.json')),
                                        reverse=True):
                            info = loader_from_text(read(os.path.join(vers, v, v + '.json')))
                            if info:
                                break
                copy_game_files(game, dest, [vname + '.json', vname + '.jar'] if vname else [], move=True)
                notes.append('用戶端整合包：已複製 mods、config 等伺服器需要的檔案（略過啟動器、資源包、光影）')
                if os.path.isdir(os.path.join(game, 'saves')) and listdir(os.path.join(game, 'saves')):
                    notes.append('整合包附的存檔（saves）沒有複製，要用的話按 u → 匯入地圖')
            elif kind == 'ftb':
                os.rename(root, dest)
                notes.append('FTB 伺服器包：用 FTB Server Installer 下載模組與載入器')
            elif kind == 'server':
                os.rename(root, dest)
                if not os.path.exists(os.path.join(dest, 'run.sh')):
                    info = loader_from_server_files(dest) or loader_from_libraries(dest)
            else:
                os.rename(root, dest)
                notes.append('看不出這是哪種整合包，已原樣解壓')
        except (Exception, KeyboardInterrupt) as e:  # noqa: BLE001
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(dest, ignore_errors=True)
            confirm(self.scr, '已取消' if isinstance(e, KeyboardInterrupt) else '解壓或安裝失敗',
                    ['已中斷，沒裝好的資料夾已刪除。'] if isinstance(e, KeyboardInterrupt)
                    else [f'{type(e).__name__}: {str(e)[:200]}', '', '沒裝好的資料夾已刪除。'], '', '按任意鍵返回')
            return None
        shutil.rmtree(tmp, ignore_errors=True)

        if kind in ('mrpack', 'curseforge', 'client'):
            try:
                moved = filter_client_mods(dest)
            except OSError:
                moved = []
            if moved:
                notes.append(f'{len(moved)} 個只在用戶端執行的模組移到 mods-disabled/：' + '、'.join(moved[:4]) +
                             ('…' if len(moved) > 4 else '') + '（m 可以再啟用）')

        try:
            return self.install_loader_into(dest, kind, info, notes)
        except KeyboardInterrupt:
            return self.install_failed(dest, '安裝被中斷了。')
        except Exception as e:  # noqa: BLE001
            return self.install_failed(dest, f'安裝時出錯：{str(e)[:100]}')

    def install_failed(self, dest, why):
        if confirm(self.scr, '安裝失敗', [why, '', f'要刪掉這個沒裝好的資料夾 {dest} 嗎？',
                                         'y 刪除（可以重新新增）　其他鍵保留（自己處理）']) == 'y':
            shutil.rmtree(dest, ignore_errors=True)
            self.say(f'已刪除 {os.path.basename(dest)}，可以按 n 重新新增')
        return None

    def run_in_server(self, dest, title, script):
        """用 MC_USER 執行整合包或載入器的安裝程式，做完把檔案拿回來"""
        mc_share(dest)
        rc = run_term(self.scr, title, as_mc(script))
        mc_share(dest)
        return rc

    def install_loader_into(self, dest, kind, info, notes):
        """安裝伺服器（載入器）；失敗回傳 None"""
        if info:
            check_versions(info)
        q = shlex.quote(dest)
        if kind == 'ftb':
            ids = ftb_ids(dest)
            if not ids or not ids[1]:
                return self.install_failed(dest, 'install.sh 裡找不到 pack_id／version_id（可能是還沒填好的範本）')
            java = self.pick_java(None)
            path = f'PATH={shlex.quote(os.path.dirname(java))}:$PATH ' if java != 'java' else ''
            url = 'https://github.com/FTBTeam/FTB-Server-Installer/releases/latest/download/ftb-server-linux-'
            script = (f'cd {q} && case "$(uname -m)" in aarch64|arm64) a=arm64;; *) a=amd64;; esac && '
                      f'echo "下載 FTB Server Installer…" && curl -fL --progress-bar -o ftb-server-installer {url}$a && '
                      f'chmod +x ftb-server-installer && '
                      f'{path}./ftb-server-installer -pack {ids[0]} -version {ids[1]} -auto -no-java -dir .')
            if self.run_in_server(dest, f'FTB 安裝程式（pack {ids[0]} / version {ids[1]}）', script) != 0:
                return self.install_failed(dest, 'FTB Server Installer 失敗（看剛剛畫面上的錯誤訊息）')
        if not os.path.exists(os.path.join(dest, 'run.sh')) or run_sh_broken(dest):
            inst = sorted(glob.glob(os.path.join(dest, '*installer*.jar')))
            if inst:
                name = os.path.basename(inst[0])
                low = name.lower()
                m = re.search(r'(?:^|-)forge-(1\.\d+(?:\.\d+)?)-', name)
                n = re.search(r'^neoforge-(\d[\w.]*?)-installer', name)
                mc = (info or {}).get('mc') or (m.group(1) if m else neo_mc(n.group(1)) if n else None)
                if ('fabric' in low or 'quilt' in low) and not mc:
                    mc = (prompt(self.scr, f'{name}：請輸入 Minecraft 版本（例如 1.20.1）：') or '').strip() or None
                    if not mc:
                        return self.install_failed(dest, '沒有 Minecraft 版本，無法安裝 Fabric／Quilt 伺服器')
                java = self.pick_java(mc)
                j, jar = shlex.quote(java), shlex.quote(name)
                lv = (info or {}).get('version') if (info or {}).get('loader') in ('fabric', 'quilt') else None
                if 'fabric' in low:
                    cmd = f'{j} -jar {jar} server -mcversion {shlex.quote(mc)} -downloadMinecraft' + \
                        (f' -loader {shlex.quote(lv)}' if lv else '')
                elif 'quilt' in low:
                    cmd = f'{j} -jar {jar} install server {shlex.quote(mc)}' + (f' {shlex.quote(lv)}' if lv else '') + \
                        ' --download-server --install-dir=.'
                else:
                    cmd = f'{j} -jar {jar} --installServer'
                if self.run_in_server(dest, f'安裝伺服器（{name}）', f'cd {q} && {cmd}') != 0:
                    return self.install_failed(dest, f'{name} 安裝失敗（看剛剛畫面上的錯誤訊息）')
                if not os.path.exists(os.path.join(dest, 'run.sh')):
                    write_run_sh(dest, java)
                info = info or ({'loader': 'fabric' if 'fabric' in low else 'quilt', 'version': '?', 'mc': mc}
                                if ('fabric' in low or 'quilt' in low) else None)
            else:
                if not info and kind != 'server':
                    info = self.ask_loader('找不到載入器版本，')
                scripts = [x for x in ('startserver.sh', 'ServerStart.sh', 'start-server.sh', 'start.sh')
                           if os.path.exists(os.path.join(dest, x))]
                if not info and scripts:
                    safe_write(os.path.join(dest, 'eula.txt'), 'eula=true\n')
                    k = confirm(self.scr, '伺服器包附有安裝腳本', [
                        f'找不到版本資訊，但整合包附了 {scripts[0]}。', '',
                        f'y 執行 {scripts[0]} 讓它自己安裝（它可能會直接開服：看到 Done 後輸入 stop）',
                        'v 自己輸入載入器版本'], 'yv', 'y 或 v 選擇　其他鍵跳過')
                    if k == 'v':
                        info = self.ask_loader('')
                    elif k == 'y':
                        self.run_in_server(dest, f'執行 {scripts[0]}', f'cd {q} && bash ./{scripts[0]}')
                        if not os.path.exists(os.path.join(dest, 'run.sh')) and not write_run_sh(dest, self.pick_java(None)):
                            orig = scripts[0] + '.orig' if scripts[0] == 'start.sh' else scripts[0]
                            safe_write(os.path.join(dest, 'run.sh'),
                                       f'#!/usr/bin/env bash\ncd "$(dirname "$0")"\nexec bash ./{orig} "$@"\n', 0o775)
                            notes.append(f'run.sh 會執行整合包的 {orig}；它若自己有重開迴圈，停止標記可能無效')
                elif not info and kind == 'server':
                    info = self.ask_loader('伺服器包沒有 run.sh，也找不到版本資訊，')
                if info:
                    if not info.get('mc') and info['loader'] in ('forge', 'fabric', 'quilt'):
                        mc = prompt(self.scr, f'{loader_label(info)}：請輸入 Minecraft 版本（例如 1.20.1）：')
                        info['mc'] = (mc or '').strip() or None
                        if not info['mc']:
                            return self.install_failed(dest, '沒有 Minecraft 版本，無法安裝伺服器')
                    java = self.pick_java(info.get('mc'))
                    notes.append(f'載入器：{loader_label(info)}（' + (f'Java {java_for(info.get("mc"))}' if java != 'java'
                                                                       else '用系統預設的 java') + '）')
                    if self.run_in_server(dest, f'安裝 {loader_label(info)}', loader_install_script(dest, info, java)) != 0:
                        return self.install_failed(dest, f'{loader_label(info)} 安裝失敗：版本號可能打錯，或下載不到安裝檔')
                    if not os.path.exists(os.path.join(dest, 'run.sh')):
                        write_run_sh(dest, java)
        if not os.path.exists(os.path.join(dest, 'run.sh')):
            return self.install_failed(dest, '沒有 run.sh，伺服器無法啟動：找不到這個整合包的啟動方式。'
                                             '（保留的話，自己在資料夾裡建立 run.sh 寫上啟動 java 的指令）')
        mc = (info or {}).get('mc') or mc_from_run_sh(dest)
        if mc:
            b = java_bin(java_for(mc)) or self.pick_java(mc)
            if b and b != 'java' and pin_run_sh_java(dest, b):
                notes.append(f'run.sh 固定使用 Java {java_for(mc)}（{b}）')
        return notes

    # ---------- Discord 機器人 ----------
    def discord_bots(self):
        if not self.bots:
            notice(self.scr, 'Discord 機器人', [f'在 {BOT_ROOT} 底下找不到機器人。',
                                                '每個機器人要有自己的資料夾，裡面放 .service 檔。'], 2.5)
            return
        while True:
            refresh_bots(self.bots)
            if len(self.bots) == 1:
                self.bot_menu(self.bots[0])
                return
            i = menu(self.scr, 'Discord 機器人', [f'{b.name}　{b.status()[0]}' for b in self.bots])
            if i is None:
                return
            self.bot_menu(self.bots[i])

    def bot_menu(self, b):
        q_unit = shlex.quote(b.unit)
        q_file = shlex.quote(b.unit_file)
        journal = f'sudo -n journalctl -u {q_unit} -n 2000 --no-pager -o cat'
        acts = [('狀態（systemctl status）', 'status'), ('即時記錄', 'log'), ('啟動', 'start'), ('停止', 'stop'),
                ('重開（改了 bot.env 或 bot.py 之後用）', 'restart'), ('編輯設定 bot.env', 'env'),
                ('安裝／更新服務（設為開機自動執行）', 'install'), ('取消開機自動執行並停止', 'disable')]
        mc = b.is_mc()
        if mc:
            acts.append(('切換監測的伺服器', 'switch'))
        n_install = 7
        while True:
            refresh_bots([b])
            st = b.status()[0]
            auto = '開機自動執行' if b.enabled == 'enabled' else '不會開機自動執行'
            if not b.installed():
                auto = f'先選 {n_install} 安裝服務'
            watch = f'　監測：{b.target() or "未設定"}' if mc else ''
            i = menu(self.scr, f'Discord 機器人 · {b.name}　{st}　{auto}{watch}', [x[0] for x in acts])
            if i is None:
                return
            a = acts[i][1]
            if a == 'status':
                pager(self.scr, f'{b.name} · 狀態',
                      lambda: [clean(l) for l in sh(f'systemctl status {q_unit} --no-pager -n 30')[1].splitlines()])
            elif a == 'log':
                pager(self.scr, f'{b.name} · 記錄',
                      lambda: [clean(l) for l in (sh(journal)[1] or '（沒有內容）').splitlines()], follow=True)
            elif a in ('start', 'stop', 'restart'):
                if not b.installed():
                    notice(self.scr, '尚未安裝', [f'這個機器人還沒安裝成服務，請先選 {n_install}。'], 2)
                    continue
                if a == 'stop' and confirm(self.scr, '停止機器人',
                                           [f'要停止 {b.name} 嗎？',
                                            '停止期間不會發 Discord 通知，重開 VM 後會自動再啟動。']) != 'y':
                    continue
                ok, err = bot_ctl(b, a)
                label = {'start': '已啟動', 'stop': '已停止', 'restart': '已重開'}[a]
                notice(self.scr, b.name, [f'{label} {b.name}' if ok else f'失敗：{err}'], 1.2 if ok else 3)
            elif a == 'env':
                if not os.path.exists(b.envfile):
                    notice(self.scr, '找不到 bot.env', [f'{b.envfile} 不存在。',
                                                        '先在命令列執行 cp bot.env.example bot.env'], 3)
                    continue
                run_term(self.scr, f'編輯 {b.name} 的 bot.env（Ctrl+O 存檔，Ctrl+X 離開）',
                         f'nano {shlex.quote(b.envfile)}', pause=False)
                refresh_bots([b])
                if b.active == 'active' and confirm(self.scr, '套用設定',
                                                    ['設定要重開機器人才會生效，現在重開嗎？']) == 'y':
                    ok, err = bot_ctl(b, 'restart')
                    notice(self.scr, b.name, ['已重開，新設定生效' if ok else f'失敗：{err}'], 1.2 if ok else 3)
            elif a == 'install':
                if confirm(self.scr, '安裝／更新服務',
                           [f'把 {b.unit} 複製到 /etc/systemd/system/，', '設為開機自動執行並（重新）啟動？']) == 'y':
                    run_term(self.scr, f'安裝 {b.unit}',
                             f'sudo cp {q_file} /etc/systemd/system/ && sudo systemctl daemon-reload && '
                             f'sudo systemctl enable {q_unit} && sudo systemctl restart {q_unit} && sleep 2; '
                             f'echo; systemctl status {q_unit} --no-pager -n 15')
            elif a == 'disable':
                if not b.installed():
                    notice(self.scr, '取消開機自動執行', [f'{b.name} 還沒安裝成服務，不用取消。'], 2)
                    continue
                if confirm(self.scr, '取消開機自動執行',
                           [f'要停止 {b.name}，並且之後開機不再自動執行嗎？', f'之後可再選 {n_install} 裝回來。']) == 'y':
                    run_term(self.scr, f'停用 {b.unit}', f'sudo systemctl disable --now {q_unit}; '
                             f'echo; systemctl status {q_unit} --no-pager -n 5')
            elif a == 'switch':
                self.bot_switch(b)

    def bot_switch(self, b, target=None):
        """把機器人改成監測另一台伺服器：改 bot.env 的資料夾、名稱、RCON，再重開機器人"""
        if not os.path.exists(b.envfile):
            notice(self.scr, '找不到 bot.env', [f'{b.name}：{b.envfile} 不存在，沒有切換。'], 2.5)
            return
        if not self.servers:
            notice(self.scr, '切換伺服器', [f'在 {SERVER_ROOT} 底下找不到伺服器。'], 2.5)
            return
        cur = b.target()
        if target is None:
            labels = [f'{s.name}　連接埠 {s.props.get("server-port", "25565")}　RCON {s.props.get("rcon.port", "-")}' +
                      ('　（目前）' if s.name == cur else '')
                      for s in self.servers]
            i = menu(self.scr, f'{b.name} 要監測哪一台伺服器？', labels)
            if i is None:
                return
            s = self.servers[i]
        else:
            s = target
        s.load_props()
        envs = env_read(b.envfile)
        if s.props.get('enable-rcon', 'false').lower() != 'true' or not s.props.get('rcon.password'):
            if confirm(self.scr, '這台沒開 RCON', [
                    f'{s.name} 的 server.properties 沒有開 RCON（或沒設密碼）。',
                    '切過去後開關服通知、聊天轉發照常，但 /online、/cmd、/tps、',
                    'Discord→遊戲 的訊息不能用。要開的話在 server.properties 設：',
                    'enable-rcon=true、rcon.port、rcon.password，再重開伺服器。', '',
                    '仍要切換嗎？']) != 'y':
                return
        init = envs.get('SERVER_NAME', '') if s.name == cur else s.name
        name = prompt(self.scr, '通知裡顯示的伺服器名稱（Enter 確定，Esc 取消）：', init)
        if name is None:
            return
        name = name.replace(' ', '') or s.name
        rcon_on = s.props.get('enable-rcon', 'false').lower() == 'true' and s.props.get('rcon.password')
        # 沒開 RCON 時 RCON_PORT=0：不要沿用舊伺服器的連接埠，不然機器人的指令會送到別台
        updates = {'SERVER_DIR': s.path, 'SERVER_NAME': name,
                   'RCON_PORT': (s.props.get('rcon.port') or '25575') if rcon_on else '0'}
        if rcon_on:
            updates['RCON_PASSWORD'] = s.props['rcon.password']
        try:
            kv_update(b.envfile, updates, 0o600)
        except OSError as e:
            notice(self.scr, '寫入失敗', [str(e)], 3)
            return
        refresh_bots([b])
        if b.active == 'active':
            ok, err = bot_ctl(b, 'restart')
            notice(self.scr, b.name, [f'已改成監測 {s.name}，機器人已重開' if ok else f'設定已改，但重開失敗：{err}'],
                   1.5 if ok else 3)
        else:
            notice(self.scr, b.name, [f'已改成監測 {s.name}。', '機器人目前沒在執行，啟動後生效。'], 2)

    # ---------- 網站 ----------
    def journal(self, title, unit):
        """某個 systemd 服務的記錄（即時）"""
        pager(self.scr, title, lambda: [clean(l) for l in sh(
            f'sudo -n journalctl -u {shlex.quote(unit)} -n 1000 --no-pager -o short-iso')[1].splitlines()], follow=True)

    def website(self):
        """所有網站：每個 /etc/caddy/<名稱>.caddy 是一個網站；~/web 裡還沒裝的網站程式也列出來"""
        while True:
            self.sites = discover_sites()
            acts = []
            for x in self.sites:
                dot = '●' if x.state == 'active' else '○'
                new = '　⚠ 新版還沒套用（選它 → 更新程式）' if x.kind == 'app' and app_outdated(x.name) else ''
                acts.append((f'{x.name}　{dot} {x.domain}　→ {x.target()}{new}', 'site', x))
            for n in pending_apps():
                acts.append((f'{n}　尚未安裝（~/web/{n}/install.sh）→ 安裝', 'install', n))
            acts.append(('新增網站（靜態網頁、本機程式、網站程式）', 'new', None))
            if self.sites:
                acts.append(('HTTPS（Caddy）記錄', 'caddy', None))
            i = menu(self.scr, '網站　Caddy 依網域轉送，HTTPS 憑證自動申請與續期', [a[0] for a in acts])
            if i is None:
                return
            _, a, x = acts[i]
            if a == 'site':
                self.site_menu(x)
            elif a == 'install':
                self.app_install(x)
            elif a == 'new':
                self.new_site()
            elif a == 'caddy':
                self.journal('HTTPS（Caddy）記錄', 'caddy')
            self._cron_t = 0

    def ask_domain(self, init='', skip=''):
        """問網域並檢查格式、是否已被別的網站使用；回傳網域或 None"""
        while True:
            v = prompt(self.scr, '網域（例如 blog.duckdns.org，Esc 取消）：', init)
            if v is None:
                return None
            v = v.strip().lower().removeprefix('https://').removeprefix('http://').split('/')[0]
            used = [x.name for x in discover_sites() if x.domain == v and x.name != skip]
            if not DOMAIN_RE.match(v):
                notice(self.scr, '網域', [f'「{v}」不是網域，例如 blog.duckdns.org'], 2)
            elif used:
                notice(self.scr, '網域', [f'{v} 已經是 {used[0]} 網站的網域'], 2)
            else:
                return v
            init = v

    def dns_lines(self, domain):
        ip, got = public_ip(), resolve(domain)
        if ip and got == ip:
            return [f'✓ {domain} 指向這台 VM（{ip}）']
        return [f'⚠ {domain} 指向 {got or "（查不到）"}，這台 VM 是 {ip or "（查不到）"}：',
                '  先到 DuckDNS 把 current ip 改成 VM 的 IP，不然 HTTPS 憑證會申請失敗。']

    def new_site(self):
        k = menu(self.scr, '新增網站：哪一種？', [
            '靜態網頁：HTML、CSS、圖片（用 vm.bat 上傳資料夾或 zip）',
            '本機程式：已經在這台 VM 的某個埠執行（Node、Python…），由 Caddy 轉過去',
            '網站程式：附 install.sh 的安裝檔（要登入、背景服務的網站），上傳後照它的步驟安裝'])
        if k is None:
            return
        if k == 2:
            pend = pending_apps()
            if pend:
                i = 0 if len(pend) == 1 else menu(self.scr, '要安裝哪一個？', [f'~/web/{n}' for n in pend])
                if i is not None:
                    self.app_install(pend[i])
                return
            self.offer_upload('web', '網站程式', ['把網站程式的資料夾（裡面有 install.sh，資料夾名稱就是網站名稱）',
                                                  '或它的 zip 上傳到 ~/web-inbox，vm 會放進 ~/web/<名稱> 並開始安裝。'])
            return
        name = ''
        while True:
            name = prompt(self.scr, '網站名稱（英文、數字、- _，例如 blog；Esc 取消）：', name)
            if name is None:
                return
            name = name.strip()
            if not NAME_RE.match(name):
                notice(self.scr, '網站名稱', ['只能用英文、數字、- 和 _，開頭不能是符號。'], 2)
            elif os.path.exists(site_file(name)):
                notice(self.scr, '網站名稱', [f'{name} 已經有了，換一個名稱。'], 2)
            elif any(os.path.isdir(d) and os.listdir(d) for d in (f'{WWW_ROOT}/{name}', os.path.join(WEB_DIR, name))):
                notice(self.scr, '網站名稱', [f'~/web/{name} 或 {WWW_ROOT}/{name} 已經有檔案，換一個名稱',
                                           '（或先把舊檔案移走，避免不該公開的檔案被放上網）。'], 3)
            else:
                break
        domain = self.ask_domain()
        if domain is None:
            return
        port = service = ''
        if k == 1:
            taken = {x.port for x in discover_sites()}
            while True:
                port = prompt(self.scr, '程式聽的本機埠（例如 8080，Esc 取消）：', port)
                if port is None:
                    return
                port = port.strip()
                if not valid_port(port):
                    notice(self.scr, '連接埠', ['請輸入 1025～65535 的數字（半形）。'], 2)
                elif port in taken:
                    notice(self.scr, '連接埠', [f'{port} 已經給別的網站用了。'], 2)
                else:
                    break
            service = self.ask_service('')
            if service is None:
                return
        lines = [f'名稱：{name}', f'網址：https://{domain}',
                 f'資料夾：~/web/{name}', f'內容：{"靜態網頁" if k == 0 else "轉給本機 " + port + " 埠的程式"}'
                 + (f'（程式服務 {service}）' if service else ''), ''] + self.dns_lines(domain)
        if k == 1 and not port_listening(port):
            lines += [f'⚠ 現在沒有程式在聽 {port} 埠：程式開起來之前網站會顯示 502。']
        lines += ['', '會自動：沒有 Caddy 就安裝、開 VM 防火牆 80／443、寫設定、套用。',
                  'Oracle 安全清單的 TCP 80、443 要自己開（只要開一次）。']
        if confirm(self.scr, '新增網站', lines) != 'y':
            return
        if not shutil.which('caddy') or not self.firewall_web_ok():
            run_term(self.scr, '安裝 Caddy、開放 80／443',
                     CADDY_INSTALL + '; ' + open_port_script(80) + '; ' + open_port_script(443))
            if not shutil.which('caddy'):
                notice(self.scr, '新增網站', ['Caddy 沒有裝好，網站沒有新增。'], 3)
                return
        src = os.path.join(WEB_DIR, name)
        os.makedirs(src, exist_ok=True)
        if k == 0:
            root = f'{WWW_ROOT}/{name}'
            with open(os.path.join(src, 'index.html'), 'w', encoding='utf-8') as f:
                f.write(f'<!doctype html><meta charset="utf-8"><title>{name}</title><p>{name} 建置中。</p>\n')
            err = publish_site(src, root)
            if err:
                notice(self.scr, '新增失敗', [err], 4)
                return
            text = SITE_STATIC.format(name=name, domain=domain, root=root)
        else:
            text = SITE_PROXY.format(name=name, domain=domain, port=port,
                                     service_line=f'# service: {service}\n' if service else '')
        err = self.site_write(name, text, new=True)
        if err:
            if k == 0:
                sh(['sudo', '-n', 'rm', '-rf', f'{WWW_ROOT}/{name}'])
                shutil.rmtree(src, ignore_errors=True)
            notice(self.scr, '新增失敗', [err, '', '已還原，Caddy 設定沒有改變。'], 4)
            return
        msg = [f'已新增 https://{domain}', '第一次打開要等 10～60 秒申請 HTTPS 憑證。']
        if k == 0:
            if self.bat:
                if confirm(self.scr, '新增網站', msg + ['', '要現在上傳網頁檔案嗎？（資料夾或 zip，裡面要有 index.html）']) == 'y':
                    raise UploadRequest('web', name)
                return
            msg += ['', f'網頁檔案：用 vm.bat 上傳，或用 WinSCP 放進 ~/web/{name} 再選「重新發布」。']
        else:
            msg += ['', f'程式檔案建議放在 ~/web/{name}。']
        notice(self.scr, '新增網站', msg, 3)

    def firewall_web_ok(self):
        return all(sh(f'sudo -n iptables -C INPUT {FW_RULE.format(p)}')[0] == 0 for p in (80, 443))

    def ask_service(self, init):
        """問網站程式的 systemd 服務名稱（可空白）；回傳名稱、'' 或 None（取消）"""
        while True:
            v = prompt(self.scr, '程式的 systemd 服務名稱（例如 blog；沒有就直接 Enter，Esc 取消）：', init)
            if v is None:
                return None
            v = v.strip().removesuffix('.service')
            if not v:
                return ''
            if re.fullmatch(r'[A-Za-z0-9@._-]+', v) and sh(['systemctl', 'cat', v + '.service'])[0] == 0:
                return v
            notice(self.scr, '服務名稱', [f'找不到服務 {v}.service（systemctl cat 失敗）。', '沒有服務就留空白。'], 2.5)
            init = v

    def site_write(self, name, text, new=False):
        """寫入 /etc/caddy/<名稱>.caddy 並套用；失敗就還原，回傳錯誤訊息（成功回傳 ''）"""
        path = site_file(name)
        old, old_cf = read(path), read(CADDYFILE)
        ok_, err = sudo_write(path, text)
        if ok_ and new:
            ok_, err = caddy_import(name)
        if ok_:
            ok_, err = caddy_apply()
        if ok_:
            return ''
        if new:
            sh(['sudo', '-n', 'rm', '-f', path])
            sudo_write(CADDYFILE, old_cf)
        else:
            sudo_write(path, old)
        caddy_apply()
        return err or '寫入失敗'

    def site_menu(self, x):
        while True:
            x = Site(x.path)
            if not os.path.exists(x.path):
                return
            x.status, items = app_menu(x)
            acts = [('狀態（網域、程式、HTTPS 檢查）', 'status')]
            if x.service:
                acts.append(('程式記錄（即時）', 'log'))
            acts += [(it['label'], 'app', it) for it in items]
            if x.kind == 'static':
                acts += [('更新網頁內容（從電腦上傳資料夾或 zip）', 'deploy'),
                         (f'重新發布 ~/web/{x.name}（在 VM 上改過檔案時）', 'publish')]
            if x.service:
                acts.append(('重新啟動程式', 'restart'))
            if x.kind != 'app':   # 網站程式的網域由它的 install.sh 管
                acts.append(('改網域', 'domain'))
            if x.kind == 'proxy':
                acts.append(('改本機埠、程式服務名稱', 'port'))
            acts.append(('編輯設定檔（進階：Caddy 語法）', 'edit'))
            if x.kind == 'app':
                acts.append(('更新程式（上傳新版，沿用設定）', 'update'))
            acts.append(('刪除網站', 'delete'))
            i = menu(self.scr, f'網站 · {x.name}　https://{x.domain}　→ {x.target()}', [a[0] for a in acts])
            if i is None:
                return
            a, it = acts[i][1], acts[i][2] if len(acts[i]) > 2 else None
            if a == 'app':
                self.app_action(x, it)
            elif a == 'update':
                self.app_update(x.name)
            elif a == 'status':
                d = shlex.quote(x.domain)
                script = (f'echo "網址：https://{x.domain}"; echo "指向：$(getent ahostsv4 {d} | awk \'NR==1{{print $1}}\')"; '
                          'echo "這台 VM：$(curl -fs --max-time 5 https://api.ipify.org)"; echo; '
                          'systemctl status caddy --no-pager -n 0 2>&1 | head -3; echo; ')
                if x.service:
                    script += f'systemctl status {shlex.quote(x.service)} --no-pager -n 5 2>&1; echo; '
                if x.port:
                    script += f'echo "本機 {x.port} 埠：$(ss -Hltn "sport = :{x.port}" | grep -q . && echo 有程式在聽 || echo 沒有程式在聽)"; '
                # 連不上時 curl 還是會印 000，換成「連不到」
                script += (f'c=$(curl -s -o /dev/null -w \'%{{http_code}}\' --max-time 10 https://{d}/); '
                           '[ "$c" = 000 ] && c=連不到; echo "HTTPS 回應：$c"')
                pager(self.scr, f'{x.name} · 狀態', lambda: [clean(l) for l in sh(script, timeout=40)[1].splitlines()])
            elif a == 'deploy':
                self.site_deploy(x)
            elif a == 'publish':
                if not www_dir(x.root):
                    notice(self.scr, '重新發布', [f'網頁資料夾 {x.root} 不在 {WWW_ROOT}/ 底下，為了安全不自動發布。'], 3)
                    continue
                err = publish_site(os.path.join(WEB_DIR, x.name), x.root)
                notice(self.scr, '重新發布', [f'https://{x.domain} 已更新（瀏覽器按 Ctrl+F5 重新整理）。' if not err else err], 2.5)
            elif a == 'log':
                self.journal(f'{x.name} · 程式記錄', x.service)
            elif a == 'restart':
                rc, out = sh(['sudo', '-n', 'systemctl', 'restart', x.service], timeout=60)
                notice(self.scr, x.name, [f'已重新啟動 {x.service}' if rc == 0 else f'失敗：{clean(out)[:100]}'], 1.5)
            elif a == 'domain':
                d = self.ask_domain(x.domain, skip=x.name)
                if d and d != x.domain:
                    if confirm(self.scr, '改網域', [f'{x.domain} → {d}', ''] + self.dns_lines(d)) == 'y':
                        old = read(x.path)
                        text = old.replace(x.addr_line, f'{d} {{', 1) if x.addr_line else old
                        err = self.site_write(x.name, text) if text != old else '找不到網域那一行，請用「編輯設定檔」修改'
                        notice(self.scr, '改網域', [f'已改成 https://{d}' if not err else f'失敗，已還原：{err}'], 2.5)
            elif a == 'port':
                self.site_port(x)
            elif a == 'edit':
                old = read(x.path)
                run_term(self.scr, f'編輯 {x.path}（Ctrl+O 存檔，Ctrl+X 離開）', f'sudo nano {shlex.quote(x.path)}', pause=False)
                if read(x.path) != old:
                    ok_, err = caddy_apply()
                    if not ok_:
                        sudo_write(x.path, old)
                        caddy_apply()
                    notice(self.scr, '套用設定', ['已套用' if ok_ else f'設定有錯，已還原：{err}'], 2.5 if ok_ else 4)
            elif a == 'delete':
                self.site_delete(x)

    def site_port(self, x):
        port = prompt(self.scr, '程式聽的本機埠（Esc 取消）：', x.port)
        if port is None:
            return
        port = port.strip()
        if not valid_port(port):
            notice(self.scr, '連接埠', ['請輸入 1025～65535 的數字（半形）。'], 2)
            return
        if port in {s.port for s in discover_sites() if s.name != x.name}:
            notice(self.scr, '連接埠', [f'{port} 已經給別的網站用了。'], 2)
            return
        service = self.ask_service(x.service)
        if service is None:
            return
        old = read(x.path)
        text = re.sub(r'(reverse_proxy\s+)\S+', rf'\g<1>127.0.0.1:{port}', old, count=1)
        text = re.sub(r'^#\s*service:.*\n', '', text, flags=re.M)
        if service and x.addr_line:
            text = text.replace(x.addr_line, f'# service: {service}\n{x.addr_line}', 1)
        err = self.site_write(x.name, text) if text != old else ''
        notice(self.scr, x.name, ['已更新' if not err else f'失敗，已還原：{err}'], 2)

    def site_delete(self, x):
        lines = [f'刪除網站 {x.name}（https://{x.domain}）？', '會拿掉 Caddy 設定，網址就打不開了。']
        if x.kind == 'static':
            lines += [f'網頁檔案 ~/web/{x.name} 也會一起刪除。']
        elif x.kind == 'app':
            lines += [f'程式、資料和 ~/web/{x.name} 不會動；再執行 install.sh --update 會重新加回。',
                      '要完全移除請看這個網站程式的說明。']
        else:
            lines += [f'程式和 ~/web/{x.name} 不會動' + (f'；要停掉程式：sudo systemctl disable --now {x.service}' if x.service else '') + '。']
        if confirm(self.scr, '刪除網站', lines, 'Y', '按大寫 Y（Shift+Y）確認　其他鍵取消') != 'Y':
            return
        caddy_import(x.name, False)
        sh(['sudo', '-n', 'rm', '-f', x.path])
        ok_, err = caddy_apply()
        if x.kind == 'static':
            if www_dir(x.root):
                sh(['sudo', '-n', 'rm', '-rf', x.root])
            shutil.rmtree(os.path.join(WEB_DIR, x.name), ignore_errors=True)
        notice(self.scr, '刪除網站', [f'已刪除 {x.name}' if ok_ else f'已刪除設定，但 Caddy 套用失敗：{err}'], 2)

    def site_inbox(self):
        """~/web-inbox 裡的網頁檔案（網站程式不算）"""
        return sorted((p for p in inbox_items(SITE_INBOX, ('.zip', '.7z', '.rar', '.tar.gz', '.tgz')) + inbox_items(SITE_INBOX, None)
                       if not is_app_item(p)), key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0, reverse=True)

    def site_deploy(self, x, src=None):
        """把剛上傳的資料夾或壓縮檔放進 ~/web/<名稱>，再發布上線"""
        if not www_dir(x.root):
            notice(self.scr, '更新網頁內容', [f'網頁資料夾 {x.root} 不在 {WWW_ROOT}/ 底下，為了安全不自動更新。'], 3)
            return
        if src is None:
            items = self.site_inbox()
            if self.bat:
                k = 'u' if not items else confirm(self.scr, '更新網頁內容', [
                    f'已經上傳過 {os.path.basename(items[0])}，還沒放進網站。'], 'ui', 'u 從電腦上傳新的　i 用這個　其他鍵取消')
                if k == 'u':
                    raise UploadRequest('web', x.name)
                if k != 'i':
                    return
            elif not items:
                notice(self.scr, '更新網頁內容', ['用 vm.bat 開 vm 才能直接上傳；或用 WinSCP 把資料夾或 zip 傳到',
                                                 f'{SITE_INBOX}/ 再選一次，或直接改 ~/web/{x.name} 後選「重新發布」。'], 4)
                return
            src = items[0]
        if confirm(self.scr, '更新網頁內容', [f'用 {os.path.basename(src)} 取代 {x.name} 的網頁？',
                                             f'（~/web/{x.name} 裡原本的檔案會全部換掉）']) != 'y':
            return
        stage = os.path.join(SITE_INBOX, f'.deploy-{x.name}')   # 開頭是 . 的不會出現在上傳清單
        shutil.rmtree(stage, ignore_errors=True)
        try:
            if os.path.isdir(src):
                shutil.copytree(src, stage)   # 先複製：取消或失敗時上傳的資料夾還在
            else:
                extract_archive(src, stage)
            root = unwrap(stage)
            rm(os.path.join(root, '.vm-files'))
            if not os.path.exists(os.path.join(root, 'index.html')) and confirm(self.scr, '找不到 index.html', [
                    '最上層沒有 index.html，網址打開會是空白或 404。', '仍要更新嗎？']) != 'y':
                return
            dest = os.path.join(WEB_DIR, x.name)
            shutil.rmtree(dest, ignore_errors=True)
            shutil.copytree(root, dest)
            err = publish_site(dest, x.root)
            if not err:
                if os.path.isdir(src):
                    shutil.rmtree(src, ignore_errors=True)
                else:
                    rm(src)
        except Exception as e:  # noqa: BLE001
            err = str(e)[:150]
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        if err:
            notice(self.scr, '更新失敗', [err], 4)
        else:
            notice(self.scr, '更新網頁內容', [f'https://{x.domain} 已更新（瀏覽器按 Ctrl+F5 重新整理）。'], 2.5)

    def web_uploaded(self):
        """~/web-inbox 收到檔案：網站程式放進 ~/web/<名稱> 並安裝或更新，網頁放進對應的網站。
        ~/.vm-upload-target：vm.bat 傳過的網站程式（一行一個），或要更新網頁的網站名稱"""
        names = read(UPLOAD_TARGET).split()
        rm(UPLOAD_TARGET)
        try:
            done, errs = merge_packages()
        except OSError as e:
            done, errs = [], [str(e)[:150]]
        if errs:
            notice(self.scr, '網站程式', errs, 4)
        apps = list(dict.fromkeys(done + [n for n in names if os.path.isfile(pkg_install(n))]))
        for n in apps:
            self.app_after_upload(n)
        site = next((n for n in names if n not in apps), '')
        if self.site_inbox() or not (apps or errs):
            self.site_after_upload(site)

    def site_after_upload(self, name):
        statics = [x for x in discover_sites() if x.kind == 'static']
        x = next((s for s in statics if s.name == name), None)
        if x is None:
            if not statics:
                notice(self.scr, '網頁檔案已上傳', ['還沒有靜態網站：按 w → 新增網站 → 靜態網頁，再選「更新網頁內容」。'], 3.5)
                return
            i = 0 if len(statics) == 1 else menu(self.scr, '網頁檔案要放到哪個網站？', [f'{s.name}　{s.domain}' for s in statics])
            if i is None:
                return
            x = statics[i]
        items = self.site_inbox()
        if not items:
            notice(self.scr, '更新網頁內容', [f'{SITE_INBOX} 裡沒有剛上傳的檔案。'], 2)
            return
        if len(items) > 1:
            notice(self.scr, '更新網頁內容', [f'{SITE_INBOX} 有 {len(items)} 個上傳，先用最新的 {os.path.basename(items[0])}；',
                                             '其他的之後再選，或用 u → 刪除已上傳的檔案清掉。'], 3)
        self.site_deploy(x, items[0])

    # ---------- 網站程式（附 install.sh） ----------
    def app_install(self, name):
        if not os.path.isfile(pkg_install(name)):
            notice(self.scr, '安裝網站程式', [f'~/web/{name} 裡沒有 install.sh。'], 2.5)
            return
        vpn = pkg_kind(name) == 'vpn'
        need = ['會安裝 WireGuard，照畫面設定連線位址、連接埠和第一台裝置；不需要網域。',
                '過程中會說明 Oracle 安全清單要開哪個 UDP 連接埠。'] if vpn else \
            [f'會執行 ~/web/{name}/install.sh，照畫面輸入設定（網域等）。', '網域要先指向這台 VM，Oracle 安全清單要開 TCP 80、443。']
        if confirm(self.scr, f'安裝 {name}', need + ['要開始安裝嗎？']) != 'y':
            return
        app_done(name, run_term(self.scr, f'安裝 {name}', install_cmd(name)))
        self._cron_t = 0
        if vpn:
            self.offer_download()
            if app_installed(name):
                self.service_menu(Service(service_file(name)))
        elif app_installed(name):
            self.site_menu(Site(site_file(name)))

    def app_after_upload(self, name):
        if not app_installed(name):
            self.app_install(name)
        elif confirm(self.scr, f'更新 {name}', [f'新版已放進 ~/web/{name}。',
                                                '現在更新嗎？沿用原本的設定和資料，會中斷幾秒。']) == 'y':
            app_done(name, run_term(self.scr, f'更新 {name}', install_cmd(name, '--update')))
            self._cron_t = 0

    def app_update(self, name):
        lines = ['更新會沿用原本的設定和資料，會中斷幾秒。']
        have = os.path.isfile(pkg_install(name))
        if self.bat:
            keys, hint = 'u', 'u 從電腦上傳新版並更新　其他鍵取消'
            if have:
                keys, hint = 'ui', f'u 從電腦上傳新版並更新　i 用 VM 上現有的 ~/web/{name} 重新安裝　其他鍵取消'
            k = confirm(self.scr, f'更新 {name}', lines, keys, hint)
            if k == 'u':
                raise UploadRequest('web', name)
            if k != 'i':
                return
        elif not have:
            self.offer_upload('web', f'更新 {name}', [f'~/web/{name} 裡沒有 install.sh。'], name)
            return
        elif confirm(self.scr, f'更新 {name}', lines + ['', f'用 ~/web/{name} 裡的版本安裝？']) != 'y':
            return
        app_done(name, run_term(self.scr, f'更新 {name}', install_cmd(name, '--update')))
        self._cron_t = 0

    def app_action(self, x, it):
        """執行網站程式管理選單的一項（格式見 app_menu）"""
        act, label = it['act'], it['label']
        msg = [l for l in it['msg'].split('|')] if it['msg'] else []
        cmd = ['sudo', '-n', x.manage]
        try:
            if act == 'show':
                pager(self.scr, f'{x.name} · {label}',
                      lambda: [clean(l) for l in sh(cmd + shlex.split(it['args']), timeout=60)[1].splitlines()])
            elif act == 'install':
                if not os.path.isfile(pkg_install(x.name)):
                    self.offer_upload('web', label, [f'~/web/{x.name} 裡沒有 install.sh。'], x.name)
                elif not msg or confirm(self.scr, label, msg) == 'y':
                    app_done(x.name, run_term(self.scr, f'{x.name} · {label}',
                                              install_cmd(x.name, ' '.join(shlex.quote(a) for a in shlex.split(it['args'])))))
            elif act in ('run', 'confirm'):
                if act == 'confirm' and confirm(self.scr, label, msg) != 'y':
                    return
                run_term(self.scr, f'{x.name} · {label}', ' '.join(shlex.quote(a) for a in cmd + shlex.split(it['args'])))
            elif act in ('input', 'ask'):
                v = prompt(self.scr, f'{msg[0] if msg else label}（Esc 取消）：')
                vals = [w for w in re.split(r'[,;\s]+', v or '') if w]
                if not vals:
                    return
                if act == 'ask':
                    if len(vals) > 1:
                        notice(self.scr, label, ['名稱裡不能有空白或逗號。'], 2)
                        return
                    run_term(self.scr, f'{x.name} · {label}', ' '.join(shlex.quote(a) for a in cmd + fill_args(it['args'], vals)))
                    self.offer_download()
                    return
                out = sh(cmd + fill_args(it['args'], vals), timeout=60)[1]
                notice(self.scr, label, [clean(l) for l in out.splitlines()] or ['完成'], 2.5)
            elif act == 'pick':
                opts = [l.strip() for l in sh(cmd + shlex.split(it['list']), timeout=30)[1].splitlines() if l.strip()]
                if not opts:
                    notice(self.scr, label, ['沒有可以選的項目。'], 2)
                    return
                i = menu(self.scr, f'{label}：選一個', [os.path.basename(o) for o in opts])
                if i is None:
                    return
                show = os.path.basename(opts[i])
                if confirm(self.scr, label, [l.replace('{}', show) for l in msg] or [f'{label}：{show}？'],
                           'Y', '按大寫 Y（Shift+Y）確認　其他鍵取消') == 'Y':
                    run_term(self.scr, f'{x.name} · {label}',
                             ' '.join(shlex.quote(a) for a in cmd + fill_args(it['args'], [opts[i]])))
                    self.offer_download()
        except ValueError as e:   # shlex 解析失敗
            notice(self.scr, label, [f'選單格式有誤：{e}'], 3)
        self._cron_t = 0

    # ---------- VPN ----------
    def vpn(self):
        """裝好的直接進管理選單；還沒裝就引導上傳和安裝"""
        have, pend = discover_services(), pending_apps('vpn')
        if have or pend:
            i = 0
            if len(have) + len(pend) > 1:
                i = menu(self.scr, 'VPN', [f'{x.name}　{"●" if x.state == "active" else "○"}' for x in have] +
                         [f'{n}　尚未安裝（~/web/{n}/install.sh）→ 安裝' for n in pend])
            if i is None:
                return
            if i < len(have):
                self.service_menu(have[i])
            else:
                self.app_install(pend[i - len(have)])
        else:
            self.offer_upload('web', 'VPN', ['這台 VM 還沒有 VPN。先準備好安裝檔：vpn 專案的 web/vpn 資料夾（裡面有 install.sh），',
                                             '把它放到電腦上 vm.bat 旁邊的 web/vpn，再用 vm.bat 選 4；或現在上傳這個資料夾。'], 'vpn')
        self._cron_t = 0

    def service_menu(self, x):
        while os.path.exists(x.path):
            x = Service(x.path)
            x.status, items = app_menu(x)
            acts = [(it['label'], 'app', it) for it in items]
            new = '　⚠ 新版還沒套用' if app_outdated(x.name) else ''
            acts += [('記錄（即時）', 'log', None), ('重新啟動（裝置會在幾秒內自動恢復連線）', 'restart', None),
                     (f'更新程式（上傳新版，沿用設定）{new}', 'update', None)]
            state = '執行中' if x.state == 'active' else '沒有在執行（看記錄）'
            i = menu(self.scr, f'VPN · {x.name}　{state}' + (f'　{x.status}' if x.status else ''), [a[0] for a in acts])
            if i is None:
                return
            _, a, it = acts[i]
            if a == 'app':
                self.app_action(x, it)
            elif a == 'log':
                self.journal(f'{x.name} 記錄', x.service)
            elif a == 'restart':
                rc, out = sh(['sudo', '-n', 'systemctl', 'restart', x.service], timeout=60)
                notice(self.scr, '重新啟動', ['已重新啟動'] if rc == 0 else [clean(out)[-150:]], 1.5)
            elif a == 'update':
                self.app_update(x.name)

    def offer_download(self):
        """管理指令放了檔案在 ~/.vm-download：請 vm.bat 下載到電腦"""
        files = listdir(DOWNLOAD_DIR)
        if not files:
            return
        lines = ['　'.join(files), '', '這是裝置的設定檔，含私密金鑰：匯入後請刪除，不要傳給別人。']
        if not self.bat:
            notice(self.scr, '設定檔', [f'用 WinSCP 下載 {DOWNLOAD_DIR}/，下載後刪除（要先開啟顯示隱藏檔）；',
                                       '或改用電腦上的 vm.bat 開 vm，會直接幫你下載。'] + lines, 4)
            return
        k = confirm(self.scr, '下載設定檔到這台電腦？', lines, 'yd', 'y 下載　d 不需要，從 VM 刪除　其他鍵之後再說')
        if k == 'y':
            raise DownloadRequest
        if k == 'd':
            for f in files:
                rm(os.path.join(DOWNLOAD_DIR, f))

    # ---------- 記錄 ----------
    def server_logs(self, s):
        q = shlex.quote(s.path)
        items = ['latest.log（即時跟隨）', 'debug.log', '只看錯誤與警告', '最新的崩潰報告', '記錄檔清單']
        while True:
            i = menu(self.scr, f'{s.name} 的記錄', items)
            if i is None:
                return
            if i == 0:
                pager(self.scr, f'{s.name} · latest.log', lambda: tail_lines(s.logfile), follow=True, mclog=True)
            elif i == 2:
                pager(self.scr, f'{s.name} · 錯誤與警告',
                      lambda: [l for l in tail_lines(s.logfile, 50000) if level_of(l)], mclog=True)
            elif i == 3:
                files = sorted(glob.glob(os.path.join(s.path, 'crash-reports', '*')), key=os.path.getmtime)
                if not files:
                    notice(self.scr, '崩潰報告', ['沒有任何崩潰報告 🎉'], 1.2)
                    continue
                f = files[-1]
                pager(self.scr, os.path.basename(f), lambda: [clean(l) for l in read(f).splitlines()])
            elif i == 1:
                pager(self.scr, f'{s.name} · debug.log',
                      lambda: tail_lines(os.path.join(s.path, 'logs', 'debug.log')), mclog=True)
            elif i == 4:
                pager(self.scr, f'{s.name} · logs/', lambda: sh(f'ls -lht {q}/logs {q}/crash-reports 2>&1')[1].splitlines())

    def vm_logs(self):
        items = [('系統日誌（最近 500 行）', 'sudo -n journalctl -n 500 --no-pager'),
                 ('開機與重開機紀錄', 'last -x -F reboot shutdown | head -40'),
                 ('SSH 登入紀錄', 'sudo -n journalctl -u ssh -n 200 --no-pager'),
                 ('記憶體不足（OOM）被強制結束的紀錄',
                  "sudo -n journalctl -k --no-pager | grep -iE 'out of memory|oom-kill|killed process' | tail -200; true"),
                 ('排程（crontab -l）', 'crontab -l'),
                 ('備份檔清單', f'ls -lht {shlex.quote(BACKUP_DIR)}'),
                 ('磁碟用量', f'df -h /; echo; du -sh {shlex.quote(SERVER_ROOT)}/* {shlex.quote(BACKUP_DIR)} 2>/dev/null')]
        while True:
            i = menu(self.scr, 'VM 記錄', [x[0] for x in items])
            if i is None:
                return
            cmd = items[i][1]
            pager(self.scr, items[i][0], lambda: [clean(l) for l in (sh(cmd)[1] or '（沒有內容）').splitlines()])

    # ---------- 維護 ----------
    def maintenance(self, s):
        bq = shlex.quote(BACKUP_DIR)
        servers = self.servers
        groups = {}
        for f in glob.glob(os.path.join(BACKUP_DIR, '*.tar.gz')):
            m = re.match(r'^(.+)-\d{4}-\d{2}-\d{2}_\d{4}\.tar\.gz$', os.path.basename(f))
            groups.setdefault(m.group(1) if m else '', []).append(f)
        old = [f for k, fs in groups.items() if k
               for f in sorted(fs, key=os.path.getmtime, reverse=True)[3:] if time.time() - os.path.getmtime(f) > 7 * 86400]
        backup7 = ('rm -fv ' + ' '.join(shlex.quote(f) for f in old) + '; echo 完成') if old else \
            'echo 沒有可以刪的舊備份（每台至少留最新 3 份，只刪 7 天以前的）'
        running = [x.name for x in servers if x.java]
        idle = [x for x in servers if not x.java and not x.loop]   # start.sh 正在等重開的不算關著
        markers = 'rm -fv ' + ' '.join(shlex.quote(x.marker) for x in idle) + '; echo 完成' if idle else 'echo 沒有關著的伺服器'
        logs = logs_script(servers, True)
        left = residue(servers, self.bots)
        uploads = ' '.join(shlex.quote(d) + '/*' for d in (SERVER_INBOX, WORLD_INBOX, INBOX, SITE_INBOX))
        # (選單文字, 指令, 全部刪除時的指令, 確認訊息)
        #   全部刪除時的指令：None = 確認後執行；'Y' = 大寫 Y 確認後執行；'cron' = 安裝排程；其他 = 讓使用者選 7 天或全部
        logs7 = logs_script(servers, False) + '; ' + \
            'echo; echo "== 系統日誌（含 Discord 機器人、網站）"; sudo journalctl --vacuum-time=7d; ' \
            'sudo find /var/log -type f \\( -name "*.gz" -o -name "*.[0-9]" \\) -mtime +7 -print -delete'
        logs_all = logs + '; echo; echo "== 系統日誌（含 Discord 機器人、網站）"; ' + JOURNAL_ALL
        run_note = (('運行中的 ' + '、'.join(running) + ' 正在寫的 .log 只清空內容（不刪檔）。') if running
                    else '伺服器都關著，記錄會全部刪除。')
        items = [('一鍵清理全部：記錄、停止標記、死掉的 screen、套件與快取，最後系統日誌全刪',
                  'df -h / | tail -1; echo; echo "== 伺服器記錄"; ' + logs + '; echo; echo "== 停止標記"; ' + markers +
                  '; echo; echo "== 死掉的 screen"; screen -wipe; echo; echo "== 套件與快取"; ' + CACHE_ALL +
                  '; echo; echo "== 系統日誌（含 Discord 機器人、網站）"; ' + JOURNAL_ALL + '; echo; df -h / | tail -1', 'Y',
                  ['會清掉：所有伺服器的記錄與崩潰報告、關著的伺服器的停止標記、死掉的 screen、',
                   '套件快取與用不到的套件、程式快取，最後系統日誌全部刪除（含 Discord 機器人、網站的記錄；',
                   '開關機、登入、OOM 紀錄也都查不到了）。',
                   run_note + ('運行中的停止標記保留。' if running else ''), '不會動：地圖、備份、上傳的檔案、設定。']),
                 ('所有記錄：伺服器（logs、crash-reports、debug）、Discord 機器人、網站、系統日誌', logs7, logs_all,
                  ['所有伺服器的記錄和崩潰報告、系統日誌（含 Discord 機器人、網站）都會刪除，', '之後查不到以前的錯誤。',
                   run_note]),
                 ('套件與快取（apt、pip、Python 快取、記憶體快取）', CACHE_ALL, None, ['清除套件快取、移除用不到的套件、清掉程式快取？']),
                 ('停止標記與死掉的 screen', markers + '; screen -wipe; echo; screen -ls; true', None,
                  ['移除關著的伺服器的停止標記，清掉已經死掉的 screen？', '（運行中的停止標記保留，免得正在關的伺服器又被重開）']),
                 ('備份（7 = 每台留最新 3 份，其餘刪 7 天以前的）', backup7,
                  f'find {bq} -name "*.tar.gz" -print -delete; echo; echo 剩下的備份：; ls -lh {bq}',
                  ['全部刪除後就沒有任何備份了，存檔壞掉將無法還原！', '下一次每日備份（04:50）之前都會是零備份。']),
                 ('上傳暫存（~/server-inbox、world-inbox、mods-inbox、web-inbox）',
                  f'du -sh {uploads} 2>/dev/null; rm -rf {uploads}; echo 已清空', 'Y',
                  ['上傳後還沒用到的整合包、地圖、模組、網站檔案都會刪除。']),
                 (f'已刪除的伺服器、機器人、網站留下的東西（{len(left) or "沒有"}{" 項" if left else ""}）',
                  '; '.join(c for _, c in left) or 'echo 沒有殘留', 'Y',
                  [d for d, _ in left[:12]] + ([f'…等 {len(left)} 項'] if len(left) > 12 else []) or ['沒有找到殘留。']),
                 ('安裝／更新自動排程（只作用在使用中的伺服器）', '', 'cron', None)]
        olds = [(x, level_name(x.path) + '-old') for x in servers]
        olds = [(x, o) for x, o in olds if os.path.isdir(os.path.join(x.path, o))]
        if olds:
            items.append(('還原或換地圖留下的舊地圖（' + '、'.join(f'{x.name}/{o}' for x, o in olds) + '）',
                          'du -sh ' + ' '.join(shlex.quote(os.path.join(x.path, o)) for x, o in olds) + '; ' +
                          '; '.join(f'rm -rf {shlex.quote(os.path.join(x.path, o))} && echo 已刪除 {shlex.quote(x.name + "/" + o)}'
                                    for x, o in olds),
                          'Y', ['確認新的 world 沒問題後再刪。']))
        i = menu(self.scr, '維護與清理', [x[0] for x in items])
        if i is None:
            return
        label, script, script_all, msg = items[i]
        if script_all == 'cron':
            self.install_schedule()
        elif script_all == 'Y':
            if script.startswith('echo 沒有'):
                notice(self.scr, label, msg, 2)
            elif confirm(self.scr, label, msg + ['', '刪除後無法復原。'], 'Y', '按大寫 Y（Shift+Y）確認　其他鍵取消') == 'Y':
                run_term(self.scr, label, script)
        elif script_all is None:
            if confirm(self.scr, label, msg) == 'y':
                run_term(self.scr, label, script)
        else:
            k = confirm(self.scr, label, ['要刪除哪些？', '', '7　只刪 7 天以前的（保留最近 7 天）', 'A　全部刪除（Shift+A）'],
                        '7A', '7 或 A 選擇　其他鍵取消')
            if k == '7':
                run_term(self.scr, label + '（保留 7 天）', script)
            elif k == 'A':
                if confirm(self.scr, '確定全部刪除？', msg + ['', '刪除後無法復原。'], 'Y',
                           '按大寫 Y（Shift+Y）確認　其他鍵取消') == 'Y':
                    run_term(self.scr, label + '（全部刪除）', script_all)
                else:
                    self.say('已取消')
        self._cron_t = 0

    # ---------- 模組 ----------
    def mods(self, s):
        on_dir = os.path.join(s.path, 'mods')
        off_dir = os.path.join(s.path, 'mods-disabled')
        filt = ''
        sel = 0
        top = 0
        note = ''
        while True:
            os.makedirs(INBOX, exist_ok=True)
            on = sorted(glob.glob(os.path.join(on_dir, '*.jar')), key=lambda p: os.path.basename(p).lower())
            off = sorted(glob.glob(os.path.join(off_dir, '*.jar')), key=lambda p: os.path.basename(p).lower())
            inbox = sorted(glob.glob(os.path.join(INBOX, '*.jar')))
            rows = [(p, True) for p in on] + [(p, False) for p in off]
            rows.sort(key=lambda r: os.path.basename(r[0]).lower())
            if filt:
                rows = [r for r in rows if filt.lower() in os.path.basename(r[0]).lower()]
            scr = self.scr
            scr.erase()
            h, w = scr.getmaxyx()
            put(scr, 0, 0, fit(f' 模組管理 · {s.name}　啟用 {len(on)}　停用 {len(off)}　待安裝 {len(inbox)}（~/mods-inbox）', w),
                cp(C_HEAD) | curses.A_BOLD)
            put(scr, 1, 1, '⚠ 改完要重啟伺服器才生效；玩家電腦上的模組也要跟著一致（純伺服器端模組除外）', cp(C_WARN))
            put(scr, 2, 1, f'篩選：{filt or "（無）"}　{note}', cp(C_INFO))
            body = h - 5
            sel = max(0, min(sel, len(rows) - 1))
            if sel < top:
                top = sel
            if sel >= top + body:
                top = sel - body + 1
            for i in range(body):
                idx = top + i
                if idx >= len(rows):
                    break
                p, en = rows[idx]
                mark = '[✓]' if en else '[ ]'
                line = f' {mark} {os.path.basename(p)}' + ('' if en else '　（已停用）')
                attr = cp(C_SEL) if idx == sel else (0 if en else cp(C_DIM) | curses.A_DIM)
                put(scr, 3 + i, 1, fit(line, w - 2), attr)
            keybar(scr, h - 1, [('/', '篩選'), ('空白', '啟用/停用'), ('i', '安裝待裝模組'), ('D', '永久刪除(限已停用)'),
                                ('q', '返回')])
            scr.refresh()
            scr.timeout(-1)
            ch = scr.getch()
            note = ''
            if ch in (ord('q'), 27):
                return
            if ch in (curses.KEY_UP, ord('k')):
                sel -= 1
            elif ch in (curses.KEY_DOWN, ord('j')):
                sel += 1
            elif ch == curses.KEY_PPAGE:
                sel -= body
            elif ch == curses.KEY_NPAGE:
                sel += body
            elif ch == ord('/'):
                r = prompt(scr, '篩選檔名：', filt)
                if r is not None:
                    filt = r
                    sel = 0
            elif ch == ord(' ') and rows:
                p, en = rows[sel]
                dst = off_dir if en else on_dir
                os.makedirs(dst, exist_ok=True)
                target = os.path.join(dst, os.path.basename(p))
                if os.path.exists(target):
                    note = '目的地已有同名檔案，沒有移動'
                else:
                    try:
                        shutil.move(p, target)
                        note = ('已停用 ' if en else '已啟用 ') + os.path.basename(p)
                    except OSError as e:
                        note = f'移動失敗：{e}'[:80]
            elif ch == ord('D') and rows:
                p, en = rows[sel]
                if en:
                    note = '請先按空白停用，再刪除'
                elif confirm(scr, '永久刪除', [os.path.basename(p), '刪除後無法復原。']) == 'y':
                    try:
                        os.remove(p)
                        note = '已刪除 ' + os.path.basename(p)
                    except OSError as e:
                        note = f'刪除失敗：{e}'[:80]
            elif ch == ord('i'):
                if not inbox:
                    self.offer_upload('mods', '安裝模組', ['~/mods-inbox 裡沒有 .jar。'], s.name)
                    continue
                names = [os.path.basename(p) for p in inbox]
                if confirm(scr, '安裝模組', ['要把下列模組移進 mods/ 嗎？'] + names[:12] +
                           ([f'…等 {len(names)} 個'] if len(names) > 12 else [])) == 'y':
                    done = skip = bad = 0
                    os.makedirs(on_dir, exist_ok=True)
                    for p in inbox:
                        t = os.path.join(on_dir, os.path.basename(p))
                        if os.path.exists(t):
                            skip += 1
                            continue
                        try:
                            shutil.move(p, t)
                            done += 1
                        except OSError:
                            bad += 1
                    note = f'已安裝 {done} 個' + (f'，{skip} 個同名已存在而略過' if skip else '') + \
                        (f'，{bad} 個搬移失敗' if bad else '')

    # ---------- 效能 ----------
    def perf(self):
        meter = Meter()
        meter.cpu()
        meter.net()
        for s in self.servers:
            if s.java:
                meter.proc_cpu(s.java)
        self.scr.timeout(1000)
        t_refresh = 0
        top = []
        while True:
            if time.time() - t_refresh > 4:
                refresh_servers(self.servers)
                # 記憶體前 5：掃全部程式（含 root、caddy 等其他使用者的），4 秒更新一次就好
                top = []
                for d in os.listdir('/proc'):
                    if d.isdigit():
                        rss = proc_info(int(d))[0]
                        cmd = read(f'/proc/{d}/cmdline').replace('\0', ' ').strip()
                        if rss and cmd:
                            top.append((rss, int(d), cmd))
                top = sorted(top, reverse=True)[:5]
                t_refresh = time.time()
            cpu = meter.cpu()
            net = meter.net()
            scr = self.scr
            scr.erase()
            h, w = scr.getmaxyx()
            put(scr, 0, 0, fit(' 效能監測（每秒更新）', w), cp(C_HEAD) | curses.A_BOLD)
            bw = max(10, min(40, w - 40))
            y = 2
            c = cpu.get('cpu')
            put(scr, y, 1, 'CPU 總計  ')
            put(scr, y, 11, bar(c, bw), cp(C_OK))
            put(scr, y, 12 + bw, f'{(c or 0) * 100:5.1f}%')
            y += 1
            cores = sorted([k for k in cpu if k != 'cpu'], key=lambda k: int(k[3:]))
            for k in cores:
                put(scr, y, 3, f'核心 {k[3:]:<3}')
                put(scr, y, 11, bar(cpu[k], bw), cp(C_OK) | curses.A_DIM)
                put(scr, y, 12 + bw, f'{cpu[k] * 100:5.1f}%')
                y += 1
            try:
                la = os.getloadavg()
                put(scr, y, 1, f'負載 {la[0]:.2f} {la[1]:.2f} {la[2]:.2f}（核心數 {len(cores)}，超過核心數代表 CPU 不夠用）　開機 {dur(uptime())}')
            except OSError:
                pass
            y += 2
            m = meminfo()
            mt, ma = m.get('MemTotal', 0), m.get('MemAvailable', 0)
            put(scr, y, 1, '記憶體    ')
            put(scr, y, 11, bar((mt - ma) / mt if mt else 0, bw), cp(C_WARN))
            put(scr, y, 12 + bw, f'{hb(mt - ma)} / {hb(mt)}')
            y += 1
            st, sf = m.get('SwapTotal', 0), m.get('SwapFree', 0)
            put(scr, y, 3, f'可用 {hb(ma)}　檔案快取 {hb(m.get("Cached", 0))}　Swap {hb(st - sf)} / {hb(st)}')
            y += 1
            du, dt = disk('/')
            if du:
                put(scr, y, 1, '磁碟 /    ')
                put(scr, y, 11, bar(du / dt, bw), cp(C_INFO))
                put(scr, y, 12 + bw, f'{hb(du)} / {hb(dt)}')
                y += 1
            if net:
                put(scr, y, 1, f'網路      ↓ {hb(net[0])}/s　↑ {hb(net[1])}/s')
                y += 1
            y += 1
            hline(scr, y, '伺服器')
            y += 1
            W = (2, 16, 9, 10, 10, 8, 8, 10, 24)
            put(scr, y, 0, cols(W, '', '名稱', 'PID', '記憶體', '堆積上限', 'CPU', '執行緒', '運行時間', 'TPS'), curses.A_BOLD)
            y += 1
            for s in self.servers:
                if not s.java:
                    put(scr, y, 0, cols(W, '', s.name, '-', '-', s.xmx(), '-', '-', '-', '（已停止）'), cp(C_DIM) | curses.A_DIM)
                    y += 1
                    continue
                rss, th, age = proc_info(s.java)
                pc = meter.proc_cpu(s.java)
                tps = '-'
                if s.query and s.query[1] is not None:
                    tps = f'{s.query[1]:.2f}（{int(time.time() - s.query[0])} 秒前）'
                put(scr, y, 0, cols(W, '', s.name, s.java, hb(rss), s.xmx(),
                                    f'{pc * 100:.0f}%' if pc is not None else '-', th or '-', dur(age), tps))
                y += 1
            y += 1
            hline(scr, y, '記憶體用量前 5 的程式')
            y += 1
            for rss, p, cmd in top:
                put(scr, y, 2, f'{hb(rss):>7}  {p:<8} {cmd}')
                y += 1
            keybar(scr, h - 1, [('t', '查詢所有伺服器 TPS'), ('q', '返回')])
            scr.refresh()
            ch = scr.getch()
            if ch in (ord('q'), 27):
                return
            if ch == ord('t'):
                msgs = []
                for s in self.servers:
                    if s.java:
                        box(scr, [f'正在查詢 {s.name}…'], 'TPS')
                        msgs.append(query_server(s))
                notice(scr, 'TPS', msgs or ['沒有運行中的伺服器'], 2.5)


# ───────────────────────── 初始化新 VM（--setup，一般終端機，不用 curses） ─────────────────────────

BOT_SERVICE = '''[Unit]
Description=Minecraft Discord bot (mc-discord-bot)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User={user}
WorkingDirectory={dir}
EnvironmentFile={dir}/bot.env
Environment=PYTHONUNBUFFERED=1
ExecStart={dir}/venv/bin/python {dir}/bot.py
Restart=always
RestartSec=10
MemoryMax=200M

[Install]
WantedBy=multi-user.target
'''

BOT_ENV_EXAMPLE = '''# Minecraft ↔ Discord 機器人設定（格式：名稱=值，不要加空格）
# 由 vm --setup 產生；之後用 vm → d → 6 編輯

# 機器人的 Token（Developer Portal → 機器人 → 重設 Token）
DISCORD_TOKEN=
# 發通知的頻道 ID（也是 Discord→遊戲 的頻道）
DISCORD_CHANNEL_ID=
# 群組（伺服器）ID：讓斜線指令立刻出現
DISCORD_GUILD_ID=
# 管理員的使用者 ID，多個用逗號隔開；留空 = 管理指令停用
ADMIN_IDS=
# 監測的伺服器資料夾（vm 按 a 或 d → 9 會自動改）
SERVER_DIR=
# 通知裡顯示的名稱（不要有空格）
SERVER_NAME=伺服器
# RCON：和 server.properties 的 rcon.port、rcon.password 相同（按 a 會自動同步）
RCON_PORT=25575
RCON_PASSWORD=
# 1 = 頻道訊息轉進遊戲，0 = 不轉
BRIDGE_TO_MC=1

# ───── 以下都是選填，沒寫就用預設值（拿掉最前面的 # 才會生效）─────
# 主動告警（TPS、磁碟、記憶體、網站、流量）：0 = 全部關閉
#ALERTS=1
# TPS 連續 3 分鐘低於這個值就告警
#ALERT_TPS=15
# 磁碟用量百分比、可用記憶體 MB 數
#ALERT_DISK_PCT=90
#ALERT_MEM_MB=500
# 要監控的網站網址，多個用逗號隔開；連不上或 HTTPS 憑證快到期會告警
#WATCH_URLS=https://my-site.example.com
# 沒人在線幾分鐘後自動關服（0 = 不自動關）；關掉後任何人用 /wake 開回來
#AUTO_STOP_MINUTES=0
# 每週日晚上 9 點發本週摘要：0 = 不發
#WEEKLY_SUMMARY=1
# Oracle 免費的每月流出流量（GB），超過 50%、80%、95%、100% 會通知
#OCI_EGRESS_LIMIT_GB=10240
# 1 = 查 Oracle 本月費用並在開始收費時通知；需要先裝 oci 套件並設定動態群組權限（打 /oracle 看步驟）
#OCI_COST_ALERT=0
# 費用達到這個金額就通知，之後每多 OCI_COST_STEP 再通知一次
#OCI_COST_THRESHOLD=0.01
#OCI_COST_STEP=1
'''

APT_PKGS = ['screen', 'unzip', '7zip', 'unar', 'curl', 'nano', 'htop', 'python3-venv', 'iptables-persistent',
            'netfilter-persistent']
DISCORD_API = 'https://discord.com/api/v10'
BOT_PERMS = 1024 + 2048 + 65536 + 64 + 32768   # 檢視頻道、傳送訊息、讀取訊息歷史、新增反應、附加檔案


class C:
    B = '\033[1m'
    CY = '\033[1;36m'
    G = '\033[32m'
    Y = '\033[33m'
    R = '\033[31m'
    D = '\033[2m'
    E = '\033[0m'


def say_step(n, total, title):
    print(f'\n{C.CY}━━ {n}/{total} {title} ━━{C.E}', flush=True)


def ok(msg):
    print(f'  {C.G}✓{C.E} {msg}', flush=True)


def warn(msg):
    print(f'  {C.Y}⚠ {msg}{C.E}', flush=True)


def info(msg):
    print(f'  {msg}', flush=True)


def ask(label, default='', secret=False, check=None, allow_empty=False):
    """問一個值；check(值) 回傳錯誤訊息字串代表不接受"""
    while True:
        hint = f' {C.D}[{default}]{C.E}' if default and not secret else ''
        try:
            v = (getpass.getpass(f'  {label}：') if secret else input(f'  {label}{hint}：')).strip()
        except EOFError:
            v = ''
        if v == '-' and allow_empty:
            return ''          # 輸入 - 清除原本存的值
        if not v:
            v = default
        if not v and not allow_empty:
            warn('這一項不能空白')
            continue
        err = check(v) if (check and v) else None
        if err:
            warn(err)
            continue
        return v


def yesno(label, default=True):
    d = 'Y/n' if default else 'y/N'
    while True:
        try:
            v = input(f'  {label} [{d}]：').strip().lower()
        except EOFError:
            v = ''
        if not v:
            return default
        if v in ('y', 'yes', '是', '要', '好'):
            return True
        if v in ('n', 'no', '否', '不', '不要'):
            return False
        warn('請輸入 y 或 n（直接按 Enter = 預設值）')


def run_cmd(script, quiet=False):
    """執行 bash 指令並顯示輸出，回傳結束代碼"""
    if not quiet:
        print(f'  {C.D}$ {script}{C.E}', flush=True)
    return subprocess.call(['bash', '-c', script])


def dpkg_installed(pkg):
    rc, out = sh(['dpkg-query', '-W', '-f=${Status}', pkg], timeout=10)
    return rc == 0 and 'install ok installed' in out


def digits_check(v):
    return None if re.fullmatch(r'\d{15,21}', v) else '要是 Discord 的數字 ID（一長串數字）；在 Discord 開「開發者模式」後右鍵 → 複製 ID'


def ids_check(v):
    parts = [x for x in re.split(r'[,\s]+', v) if x]
    return None if parts and all(re.fullmatch(r'\d{15,21}', x) for x in parts) else '用逗號隔開的數字 ID'


def discord_get(path, token):
    return http_json(DISCORD_API + path, {'Authorization': f'Bot {token}',
                                          'User-Agent': 'DiscordBot (https://github.com, 1.0) vm'})


def setup_discord(bot_py):
    """問 Discord 設定並寫入 bot.env；回傳 True 代表可以啟動機器人"""
    envf = os.path.join(MC_BOT_DIR, 'bot.env')
    cur = env_read(envf) if os.path.exists(envf) else {}
    if cur.get('DISCORD_TOKEN') and cur.get('DISCORD_CHANNEL_ID'):
        info(f'已經有 bot.env（頻道 {cur.get("DISCORD_CHANNEL_ID")}）。')
        if not yesno('要重新填寫 Discord 設定嗎？（選 n 保留現在的）', False):
            return True
    info('需要：機器人 Token、頻道 ID、你的使用者 ID（README「建立 Discord 機器人」）。')
    info(f'{C.D}Token 輸入時不會顯示在畫面上；直接按 Enter 可以先跳過機器人，之後再執行 python3 ~/vm.py --setup{C.E}')
    saved = cur.get('DISCORD_TOKEN', '')
    if saved:
        info(f'{C.D}已經存過 Token：直接按 Enter 沿用，輸入 - 跳過機器人{C.E}')
    while True:
        token = ask('機器人 Token（貼上後按 Enter，畫面不會顯示）', saved, secret=True, allow_empty=True)
        saved = ''       # 這次的 Token 不能用時，再按 Enter 就是跳過
        if not token:
            warn('已跳過 Discord 機器人設定')
            return False
        try:
            me = discord_get('/users/@me', token)
            app = discord_get('/applications/@me', token)
        except urllib.error.HTTPError as e:
            warn('Token 錯誤（Discord 回應 401）' if e.code == 401 else f'Discord 回應錯誤 {e.code}')
            continue
        except Exception as e:  # noqa: BLE001
            warn(f'連不到 Discord 檢查 Token（{e}）；先照填，之後看機器人記錄')
            me, app = {}, {}
        break
    if me:
        ok(f'Token 正確：機器人是 {me.get("username")}')
    app_id = (app or {}).get('id') or (me or {}).get('id')
    flags = int((app or {}).get('flags') or 0)
    bridge = yesno('要把 Discord 頻道的訊息轉進遊戲嗎？', cur.get('BRIDGE_TO_MC', '1') != '0')
    if bridge and app and not flags & ((1 << 18) | (1 << 19)):
        warn('這個機器人還沒打開 Message Content Intent：Developer Portal → 機器人 → 特權閘道意圖 → 打開 → 儲存變更')
        warn('沒打開的話機器人會啟動失敗。打開後再按 Enter 繼續')
        try:
            input('  ')
        except EOFError:
            pass
    if app_id:
        info('還沒邀請機器人進群組的話，用瀏覽器打開這個網址並選群組授權：')
        info(f'{C.B}https://discord.com/oauth2/authorize?client_id={app_id}&scope=bot+applications.commands'
             f'&permissions={BOT_PERMS}{C.E}')
    guild = cur.get('DISCORD_GUILD_ID', '')
    while True:
        chan = ask('發通知的頻道 ID', cur.get('DISCORD_CHANNEL_ID', ''), check=digits_check)
        try:
            c = discord_get(f'/channels/{chan}', token)
            guild = c.get('guild_id') or guild
            ok(f'找到頻道 #{c.get("name")}')
            break
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                warn('機器人看不到這個頻道：確認 ID 正確、機器人已邀請進群組並有「檢視頻道」權限')
                if yesno('仍然使用這個 ID 嗎？', False):
                    break
                continue
            warn(f'檢查頻道失敗（{e.code}），先照填')
            break
        except Exception:  # noqa: BLE001
            break
    guild = ask('群組（伺服器）ID（讓斜線指令立刻出現；- 清除）', guild, check=digits_check, allow_empty=True)
    admins = ask('管理員的使用者 ID（多個用逗號隔開；Enter 沿用，- 清除 = 管理指令停用）', cur.get('ADMIN_IDS', ''),
                 check=ids_check, allow_empty=True)
    name = ask('通知裡顯示的伺服器名稱（不要有空格）', cur.get('SERVER_NAME', '伺服器'),
               check=lambda v: '不要有空格' if ' ' in v else None)
    with open(os.path.join(MC_BOT_DIR, 'bot.env.example'), 'w', encoding='utf-8') as f:
        f.write(BOT_ENV_EXAMPLE)
    if not os.path.exists(envf):
        with open(envf, 'w', encoding='utf-8') as f:
            f.write(BOT_ENV_EXAMPLE)
    updates = {'DISCORD_TOKEN': token, 'DISCORD_CHANNEL_ID': chan, 'DISCORD_GUILD_ID': guild,
               'ADMIN_IDS': ','.join(x for x in re.split(r'[,\s]+', admins) if x),
               'SERVER_NAME': name, 'BRIDGE_TO_MC': '1' if bridge else '0'}
    if not cur.get('SERVER_DIR'):
        # 還沒有伺服器：先指向一個不存在的資料夾，之後在 vm 按 a 會自動改成正確的
        updates['SERVER_DIR'] = os.path.join(SERVER_ROOT, 'not-set')
    if not cur.get('RCON_PASSWORD'):
        updates['RCON_PASSWORD'] = secrets.token_urlsafe(18)
    kv_update(envf, updates, 0o600)
    ok(f'已寫入 {envf}（權限 600，只有你能讀）')
    return True


def setup_players():
    d = load_defaults()
    info('之後用 vm 新增伺服器時，會自動把這些人加進白名單和管理員（正版帳號名稱）。')
    for key, label in (('whitelist', '白名單玩家'), ('ops', '管理員（op）')):
        cur = ', '.join(p['name'] for p in d.get(key, []))
        v = ask(f'{label}，用逗號隔開（Enter 沿用，- 清除）', cur, allow_empty=True)
        people = []
        for n in [x for x in re.split(r'[,\s]+', v) if x]:
            old = next((p for p in d.get(key, []) if p['name'].lower() == n.lower() and p.get('uuid')), None)
            r = (old['name'], old['uuid']) if old else mojang_uuid(n)
            if r:
                people.append({'name': r[0], 'uuid': r[1]})
                ok(f'{r[0]}　{r[1]}')
            else:
                warn(f'查不到 {n}（拼錯或不是正版帳號？）；先記下名稱，新增伺服器時會再查一次')
                people.append({'name': n})
        d[key] = people
    d['motd'] = ask('伺服器清單上顯示的文字 motd（不設定 = 用整合包的；- 清除）', d.get('motd', ''), allow_empty=True)
    mp = ask(f'最多同時上線人數（不設定 = {NEW_SERVER_PROPS["max-players"]}；- 清除）', str(d.get('max_players') or ''), allow_empty=True,
             check=lambda v: None if v.isdigit() and 0 < int(v) < 1000 else '請輸入數字')
    d['max_players'] = int(mp) if mp else None
    info(f'{C.D}CurseForge 的「用戶端整合包」要用 API 金鑰下載模組（console.curseforge.com 免費申請）；用 Server Pack 或 Modrinth 就不需要{C.E}')
    key = ask('CurseForge API 金鑰（不設定 = 之後用到時再問；Enter 沿用，- 清除）', d.get('curseforge_key', ''), secret=True, allow_empty=True)
    d['curseforge_key'] = key or None
    save_defaults(d)
    ok(f'已存到 {DEFAULTS_FILE}')


def setup():
    me = getpass.getuser()
    print(f'\n{C.B}VM 初始化{C.E}（{me}@{os.uname().nodename}，{os.uname().machine}）')
    print(f'{C.D}可以重複執行：已經完成的步驟會跳過；中途斷線就重新執行一次。整合包和地圖之後再用 vm 按 u 上傳。{C.E}')
    if os.geteuid() == 0:
        print(f'{C.R}請用 ubuntu 帳號執行，不要加 sudo。{C.E}')
        sys.exit(1)
    if sh(['sudo', '-n', 'true'])[0] != 0:
        info('需要 sudo 權限，請輸入密碼：')
        if subprocess.call(['sudo', '-v']) != 0:
            print(f'{C.R}沒有 sudo 權限，無法繼續。{C.E}')
            sys.exit(1)
    total = 9
    results = []

    # 1. 套件與 Java
    say_step(1, total, '安裝系統套件與 Java')
    have = [v for v in ('17', '21') if dpkg_installed(f'openjdk-{v}-jre-headless')]   # 重跑時沿用已裝的版本
    jv = ask('Java 版本：17（Minecraft 1.18～1.20.4，例如落幕曲）、21（1.20.5 以後）、或 17,21 兩個都裝', ','.join(have) or '17',
             check=lambda v: None if {x for x in re.split(r'[,\s]+', v) if x} <= {'17', '21'} and v.strip(', ')
             else '請輸入 17、21 或 17,21')
    javas = [x for x in re.split(r'[,\s]+', jv) if x]
    pkgs = APT_PKGS + [f'openjdk-{v}-jre-headless' for v in javas]
    missing = [p for p in pkgs if not dpkg_installed(p)]
    if missing:
        info('要安裝：' + ' '.join(missing))
        rc = run_cmd('echo iptables-persistent iptables-persistent/autosave_v4 boolean true | sudo debconf-set-selections && '
                     'echo iptables-persistent iptables-persistent/autosave_v6 boolean true | sudo debconf-set-selections && '
                     'sudo DEBIAN_FRONTEND=noninteractive apt-get update -q && '
                     'sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q ' + ' '.join(missing))
        if rc != 0:
            print(f'{C.R}套件安裝失敗，請檢查網路後重新執行 python3 ~/vm.py --setup{C.E}')
            sys.exit(1)
        ok('套件安裝完成')
    else:
        ok('套件都已經裝好了')
    jbin = sorted(glob.glob(f'/usr/lib/jvm/java-{javas[0]}-openjdk-*/bin/java'))
    cur_java = os.path.realpath(shutil.which('java') or '')
    if jbin and not any(f'/java-{v}-' in cur_java for v in javas):   # 目前的預設已經是選的版本就不換
        sh(['sudo', 'update-alternatives', '--set', 'java', jbin[0]])
    _, out = sh('java -version 2>&1 | head -1')
    ok(f'預設 java：{out.strip()}')
    results.append('套件與 Java')

    # 2. 資料夾與 vm
    say_step(2, total, '建立資料夾與 vm 指令')
    for d in (SERVER_ROOT, BACKUP_DIR, SERVER_INBOX, WORLD_INBOX, INBOX, SITE_INBOX, WEB_DIR, MC_BOT_DIR):
        os.makedirs(d, exist_ok=True)
    ok('~/server、~/backups、~/server-inbox、~/world-inbox、~/mods-inbox、~/web-inbox、~/web、~/discord-bots/mc-discord-bot')
    rc_file = os.path.join(HOME, '.bashrc')
    if "alias vm=" not in read(rc_file):
        with open(rc_file, 'a', encoding='utf-8') as f:
            f.write("\n# vm 管理終端\nalias vm='python3 ~/vm.py'\n")
        ok('已加入 alias：下次登入後在 VM 上打 vm 就能開啟')
    else:
        ok('vm 指令已經設定過了')
    try:
        if isolate_all(ok, warn) == 0:
            ok(f'Minecraft 會用沒有 sudo 權限的 {MC_USER} 帳號執行')
    except OSError as e:
        warn(str(e))
    results.append('資料夾、vm 指令與 Minecraft 專用帳號')

    # 3. 時區
    say_step(3, total, '確認時區（排程用 UTC）')
    _, tz = sh(['timedatectl', 'show', '-p', 'Timezone', '--value'])
    tz = tz.strip() or '未知'
    if tz in ('Etc/UTC', 'UTC'):
        ok('時區是 UTC，排程時間（台灣 04:50 備份、05:00 重啟）會正確')
    else:
        warn(f'時區是 {tz}，但排程是用 UTC 寫的')
        if yesno('要把時區改回 UTC 嗎？', True):
            # cron 只在啟動時讀時區，要重開它排程才會照 UTC 跑
            run_cmd('sudo timedatectl set-timezone Etc/UTC && sudo systemctl restart cron')
    results.append(f'時區 {tz}')

    # 4. 防火牆
    say_step(4, total, 'VM 防火牆（iptables）')
    info('Oracle 的 Ubuntu 預設只開 22（SSH）。玩家要能連線，這裡和 Oracle 安全清單都要開遊戲埠。')
    port = ask('要開放的遊戲連接埠（多個用逗號隔開，例如 25565,25566）', '25565',
               check=lambda v: None if [x for x in re.split(r'[,\s]+', v) if x] and
               all(x.isdigit() and 1024 < int(x) < 65536 for x in re.split(r'[,\s]+', v) if x)
               else '請輸入 1025～65535 的數字')
    for p in [x for x in re.split(r'[,\s]+', port) if x]:
        run_cmd(open_port_script(int(p)), quiet=True)
    info(f'{C.D}RCON 的 25575 不用開：機器人和伺服器在同一台，只用本機連線。{C.E}')
    results.append(f'防火牆開放 {port}')

    # 5. 玩家預設值
    say_step(5, total, 'Minecraft 預設值（白名單、管理員）')
    if yesno('要設定新伺服器的白名單和管理員嗎？', True):
        setup_players()
        results.append('白名單與管理員預設值')

    # 6. Discord 機器人
    say_step(6, total, 'Discord 機器人')
    bot_py = os.path.join(MC_BOT_DIR, 'bot.py')
    bot_ok = False
    if not os.path.exists(bot_py):
        warn(f'找不到 {bot_py}，跳過機器人（vm.bat 的「初始化」會自動上傳 bot.py）')
    elif yesno('要設定 Discord 機器人嗎？', True):
        venv_py = os.path.join(MC_BOT_DIR, 'venv', 'bin', 'python')
        if sh([venv_py, '-c', 'import discord'])[0] != 0:
            info('建立 Python 環境並安裝 discord.py（約 1 分鐘）…')
            rc = run_cmd(f'cd {shlex.quote(MC_BOT_DIR)} && python3 -m venv venv && '
                         'venv/bin/pip install -q --disable-pip-version-check "discord.py>=2.3"')
            if rc != 0:
                warn('discord.py 安裝失敗，稍後重新執行 --setup')
        else:
            ok('Python 環境已經裝好了')
        if setup_discord(bot_py):
            unit = os.path.join(MC_BOT_DIR, MC_BOT_UNIT)
            with open(unit, 'w', encoding='utf-8') as f:
                f.write(BOT_SERVICE.format(user=me, dir=MC_BOT_DIR))
            q = shlex.quote(unit)
            since = f'@{int(time.time())}'     # 用 epoch，不受時區影響
            run_cmd(f'sudo cp {q} /etc/systemd/system/ && sudo systemctl daemon-reload && '
                    f'sudo systemctl enable --quiet {MC_BOT_UNIT} && sudo systemctl restart {MC_BOT_UNIT}')
            info('等機器人登入…')
            for _ in range(15):
                time.sleep(1)
                _, log = sh(f'sudo -n journalctl -u {MC_BOT_UNIT} -n 30 --no-pager -o cat --since "{since}"')
                if '已登入 Discord' in log:
                    break
            _, active = sh(['systemctl', 'is-active', MC_BOT_UNIT])
            if '已登入 Discord' in log:
                ok('機器人已上線，開機會自動執行（vm → d 管理）')
                bot_ok = True
            else:
                warn(f'機器人狀態：{active.strip()}，最後幾行記錄：')
                for l in log.strip().splitlines()[-6:]:
                    info(f'{C.D}{l}{C.E}')
                warn('修正後用 vm → d → 5 重開，或重新執行 --setup')
    results.append('Discord 機器人' + ('（已上線）' if bot_ok else '（未完成）'))

    # 7. 排程
    say_step(7, total, '自動排程（備份、重啟、每週重開 VM）')
    with open(CRON_SCRIPT, 'w', encoding='utf-8') as f:
        f.write(MC_CRON_SH)
    os.chmod(CRON_SCRIPT, 0o755)
    cur = cron_read()
    if cur is None:
        good, err = False, '讀不到目前的排程（crontab -l 失敗），為了不洗掉其他排程，這次沒有寫入'
    else:
        kept = cron_plan(cur)
        good, err = cron_write(kept + ([''] if kept else []) + CRON_BLOCK)
    if good:
        ok('已安裝 6 行排程：台灣 04:50 備份、05:00 重啟、週一 05:00 清理後重開 VM、06:00 清記錄')
        info(f'{C.D}排程只作用在「使用中的伺服器」：建好伺服器後在 vm 選它按 a{C.E}')
    else:
        warn(f'排程寫入失敗：{err}')
    results.append('自動排程')

    # 8. 網站程式、VPN
    say_step(8, total, '網站程式與 VPN（可以之後再裝）')
    done, errs = merge_packages()
    for e in errs:
        warn(e)
    info(f'{C.D}自己的網站之後在 vm 按 w → 新增網站；這裡只處理 ~/web 底下附 install.sh 的網站程式和 VPN{C.E}')
    if update_apps(done, warn) == 0:
        for n in app_packages():
            if app_installed(n):
                ok(f'{n} 已安裝（vm 按 {app_key(n)} 管理）')
    pend = pending_apps() + pending_apps('vpn')
    if not pend and not app_packages():
        info(f'{C.D}沒有網站程式和 VPN，跳過。{C.E}')
    for n in pend:
        vpn = pkg_kind(n) == 'vpn'
        if vpn:
            info(f'{n}：自己的 VPN（WireGuard），不需要網域；Oracle 安全清單要開一個 UDP 連接埠，安裝時會說明。')
        else:
            info(f'{n}：安裝前要先準備好它要的設定（網域指向這台 VM、Oracle 安全清單開 TCP 80/443 等）。')
        if yesno(f'現在安裝 {n} 嗎？（還沒準備好選 n，之後在 vm 按 {app_key(n)} 安裝）', False):
            if app_done(n, run_cmd(install_cmd(n))) == 0:
                results.append(f'VPN {n}' if vpn else f'網站程式 {n}')
            else:
                warn(f'{n} 沒有裝好；修正後在 vm 按 {app_key(n)} 再裝一次')

    # 9. 完成
    say_step(9, total, '完成')
    for r in results:
        ok(r)
    print(f'''
{C.B}接下來：{C.E}
  1. Oracle Cloud 安全清單新增輸入規則：來源 0.0.0.0/0 · TCP · 目的地連接埠 {port}
  2. 在 vm 按 u 上傳整合包（或把整合包拖到電腦上的 vm.bat）
  3. 按 n 選 zip 建立伺服器 → 選它按 a 設為使用中並開服
  4. 要用舊地圖：按 u → 匯入地圖
  5. 網站：在 vm 按 w 新增網站；VPN：在 vm 按 V 安裝和管理裝置
''')
    try:
        input('按 Enter 開啟 vm（Ctrl+C 離開）…')
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return True


def main(stdscr, bat=False, after=None):
    for d in (SERVER_INBOX, INBOX, WORLD_INBOX, SITE_INBOX):   # 上傳用的資料夾，先建好
        os.makedirs(d, exist_ok=True)
    cursor(0)
    init_colors()
    stdscr.keypad(True)
    app = App(stdscr, bat=bat, after=after)
    app.loop()
    return app.exit_code


def setup_locale():
    try:
        locale.setlocale(locale.LC_ALL, '')
    except locale.Error:
        pass
    if 'utf' not in (locale.getlocale()[1] or '').lower().replace('-', ''):
        for loc in ('C.UTF-8', 'C.utf8', 'en_US.UTF-8'):
            try:
                locale.setlocale(locale.LC_ALL, loc)
                os.environ['LC_ALL'] = loc
                break
            except locale.Error:
                continue


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='Oracle VM 管理終端')
    ap.add_argument('--setup', action='store_true', help='初始化 VM（可重複執行）')
    ap.add_argument('--bat', action='store_true', help='由 vm.bat 開啟（按 u 可以從電腦上傳檔案）')
    ap.add_argument('--after', choices=sorted(UPLOAD_CODES), help='剛上傳完的檔案種類')
    ap.add_argument('--web-update', action='store_true', help='把 ~/web-inbox 的網站程式放進 ~/web；已安裝而且有新版的直接更新')
    ap.add_argument('--stop', metavar='名稱', help='對這台伺服器送出 stop（先 screen、沒反應改用 RCON；排程用，不放停止標記）')
    ap.add_argument('--send', nargs=2, metavar=('名稱', '指令'), help='對這台伺服器送一行指令（RCON 優先，沒開 RCON 才用 screen；排程、備份用）')
    ap.add_argument('--isolate', nargs='*', metavar='名稱', help=f'讓伺服器改用 {MC_USER} 帳號執行（不填名稱 = 全部）；開服前、更新時用')
    ap.add_argument('--share', metavar='名稱', help=f'讓 {MC_USER} 可以讀寫這台伺服器的資料夾（start.sh 用，伺服器要關著）')
    args = ap.parse_args()
    setup_locale()
    if args.isolate == []:
        try:
            sys.exit(1 if isolate_all() else 0)
        except OSError as e:
            print(e)
            sys.exit(1)
    if args.isolate or args.share:
        try:
            for n in args.isolate or [args.share]:
                if not SRV_RE.fullmatch(n) or not os.path.isdir(os.path.join(SERVER_ROOT, n)):
                    raise OSError(f'找不到伺服器 {n}')
                (isolate_server if args.isolate else mc_share)(os.path.join(SERVER_ROOT, n))
        except OSError as e:
            print(e)
            sys.exit(1)
        sys.exit(0)
    if args.stop or args.send:
        name = args.stop or args.send[0]
        if not SRV_RE.fullmatch(name) or not os.path.isdir(os.path.join(SERVER_ROOT, name)):
            print(f'找不到伺服器 {name}')
            sys.exit(2)
        srv = Server(os.path.join(SERVER_ROOT, name))
        srv.load_props()
        srv.screens = [x for x in list_screens() if x[1] == srv.name and not x[2].startswith('Dead')]
        if args.stop:
            via = send_stop(srv)
            print({'screen': '已用 screen 送出 stop', 'rcon': 'screen 沒反應，已改用 RCON 送出 stop'}.get(via, 'screen 和 RCON 都送不出 stop'))
        else:
            via = send_command(srv, args.send[1])
            print({'rcon': '已用 RCON 送出', 'screen': '已用 screen 送出'}.get(via, 'RCON 和 screen 都送不出去'))
        sys.exit(0 if via else 1)
    if args.web_update:
        done, errs = merge_packages()
        for e in errs:
            print(e)
        sys.exit(1 if update_apps(done) or errs else 0)
    if args.setup:
        try:
            if not setup():
                sys.exit(0)
        except KeyboardInterrupt:
            print('\n已中斷；重新執行 python3 ~/vm.py --setup 會從頭檢查，做過的步驟會跳過。')
            sys.exit(1)
    if not shutil.which('screen'):
        print('找不到 screen 指令：請先執行 python3 ~/vm.py --setup（或 sudo apt install screen）')
        sys.exit(1)
    os.environ.setdefault('ESCDELAY', '50')
    code = 0
    try:
        code = curses.wrapper(main, args.bat, args.after)
    except KeyboardInterrupt:
        pass
    sys.exit(code or 0)
