# Oracle VM Management Tool

[繁體中文](README.md) | English

Double-click `vm.bat` on Windows to manage an Ubuntu VM on Oracle Cloud:

- Run Minecraft servers (modpack import, scheduled restarts and backups)
- Run a Discord notification bot
- Upload and host websites with HTTPS
- Set up your own VPN

> `203.0.113.10` and `my-site.example.com` in this document are examples. Replace them with your own IP and domain. `xxx` stands for a server folder name.
>
> The tool's interface is in Traditional Chinese. Where this document refers to an on-screen label, the original text is shown in parentheses.

## Table of Contents

- [What's Included](#whats-included)
- [Quick Start](#quick-start)
- [The vm Management Terminal](#the-vm-management-terminal)
- [Minecraft Servers](#minecraft-servers)
- [Discord Bot](#discord-bot)
- [Hosting Websites](#hosting-websites)
- [Setting Up a VPN](#setting-up-a-vpn)
- [Troubleshooting](#troubleshooting)
- [Security Notes](#security-notes)
- [License](#license)
- [Third-Party Software](#third-party-software)

## What's Included

| File | Purpose |
|---|---|
| `vm.bat` | Windows control panel: connect, upload files, initialize and update the VM |
| `vm.py` | Management terminal on the VM, using only the Python standard library |
| `bot.py` | Minecraft ↔ Discord bot |
| `WinSCP/` | Portable WinSCP, for browsing files on the VM |

## Quick Start

### 1. Create a VM on Oracle Cloud

1. Go to cloud.oracle.com → Compute → Instances → Create instance.
2. For the image, choose Canonical Ubuntu 24.04 (not Minimal).
3. For the shape, choose Ampere `VM.Standard.A1.Flex`, for example 2 OCPUs and 12 GB. Refer to Oracle's website for current free tier limits.
4. For networking, choose a public subnet and check "Automatically assign public IPv4 address".
5. Paste your SSH public key. If you already have a private key, you can print its public key like this:

   ```powershell
   ssh-keygen -y -f ssh-key.key
   ```

6. Once the instance is created, note its public IP.

`Out of capacity` means no machines are available at the moment. Try again later.

### 2. Open Ports

Go to Networking → Virtual cloud networks → VCN → Security Lists → Default Security List and add ingress rules. Set the source CIDR to `0.0.0.0/0` and leave the source port blank:

| Destination port | Protocol | Purpose |
|---|---|---|
| 25565 | TCP | Minecraft |
| 80, 443 | TCP | Websites (only if you host any) |
| 51820 | **UDP** | VPN (only if you install it) |

- Ports must be open in both the security list and the VM's own firewall; `vm` helps you configure the latter.
- Do not delete the rule for port 22 (SSH).
- Do not expose port 25575 (RCON) to the internet.

### 3. Initialize

1. Download this project, name your SSH private key `ssh-key.key`, and place it next to `vm.bat`.
2. Double-click `vm.bat` and enter the VM's IP, username (default `ubuntu`), and key file. The settings are saved to `vm.conf`, so you won't need to enter them again.
3. Choose `3` to initialize a new VM, and follow the prompts for the Java version, port, whitelist, and Discord settings.

If the connection drops or you enter something wrong, just choose `3` again. Completed steps are skipped. Your computer needs the OpenSSH client that is built into Windows.

### vm.bat Menu

| Option | Function |
|---|---|
| 1 | Open the vm management terminal (or just press Enter) |
| 2 | Upload modpacks, maps, mods, or websites; you can also drag files onto `vm.bat` |
| 3 | Initialize a new VM |
| 4 | Update `vm.py`, `bot.py`, and the web apps and VPN in `web` on the VM, and switch servers to run under the dedicated account |
| 5 | Change connection settings |
| 6 | SSH command line |

## The vm Management Terminal

Choose `1` in `vm.bat`, or type `vm` on the VM. Servers keep running after you exit.

| Key | Function |
|---|---|
| ↑↓ · Enter | Select a server · Open the console (press Ctrl+A, release, then press D to leave) |
| `s` · `x` · `r` | Start · Stop · Restart |
| `t` · `l` | TPS and online players · Server log |
| `m` · `b` | Mods · Back up now |
| `a` · `e` | Set as active · Manage (port, memory, delete) |
| `n` · `u` | New server · Upload / import |
| `d` · `w` · `v` | Discord bot · Websites · VPN |
| `p` · `V` · `c` | Performance monitor · VM logs (Shift+V) · Maintenance and cleanup |
| `!` · `R` · `q` | Command line · Safely stop servers and reboot the VM · Quit |

**Do not press Ctrl+C in the console.** It shuts down the server, and the server will not restart automatically.

### Folders on the VM

```text
~/
├─ server/xxx/       One Minecraft server
├─ backups/          Map backups
├─ *-inbox/          Uploaded files
├─ discord-bots/     Discord bot
├─ web/<name>/       Website and VPN installers
├─ vm.py  mc-cron.sh
└─ .mc-active        The active server
```

## Minecraft Servers

### Adding a Server

1. `u` → upload a modpack from your computer, or drag the modpack onto `vm.bat`.
2. `n` → choose the modpack, then enter a name, port, and memory size.
3. After you accept the EULA, mods are downloaded, the loader is installed, and scripts are generated automatically.
4. Select the new server and press `a` to set it as active and start it.
5. When `Done` appears in the log, open the console and enter `whitelist add <player name>`.

Modpacks from CurseForge, Modrinth (`.mrpack`), and exports from common launchers are supported, with the Forge, NeoForge, Fabric, and Quilt loaders. Archives must not be password-protected.

Only one server can run on a given port at a time. Adjust memory in `user_jvm_args.txt`; set `-Xmx` to about 75% of the VM's memory.

### Dedicated Account

Minecraft, mods, and modpack installers all run under the `vm-minecraft` account. It has no sudo privileges, can only read and write its own server folders, and cannot read the Discord token, website data, or backups. `vm` creates the account automatically.

- `start.sh` and `backup.sh` are generated by `vm`. If you modify them, they are replaced and your version is kept as `.old`. To change how a server starts, edit `run.sh`.
- Updating from an older version: press `4` in `vm.bat`, then **fully stop the server and start it again** (`x`, then `s`). A restart alone will not apply the change.
- All servers share this account and are not isolated from each other.

### Scheduled Tasks

In `vm`, press `c` → `8` to install. Tasks apply only to the active server:

| Taiwan time (UTC+8) | Action |
|---|---|
| VM boot | Start the server automatically |
| Daily 04:50 | Back up |
| Daily 04:55 | Announce the upcoming restart |
| Tue–Sun 05:00 | Restart the server |
| Mon 05:00 | Stop the server, clean up, and reboot the VM |
| Daily 06:00 | Delete logs older than 7 days |

### Backup and Restore

- **Location and retention**: `~/backups`, kept for 7 days per server, with at least 3 always retained.
- **Back up now**: press `b`.
- **Restore or switch maps**: `u` → Import map (匯入地圖).
- For important maps, download an extra copy to your computer.

## Discord Bot

- **Notifications**: chat, joins and leaves, advancements, deaths, server start / stop, and crashes (advancement and death messages are translated into Traditional Chinese).
- **Alerts**: low TPS, nearly full disk or memory, website problems, and excessive traffic.
- **TPS support** (`/tps`, `/status`, alerts): Forge, NeoForge, and vanilla and Fabric 1.20.3 or later.
- **Player records** (`/stats`, `/top`, `/seen`): both the 26.x and older map folder structures.

### Creating the Discord Bot

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications).
2. Bot → Reset Token, then copy the token (it is shown only once).
3. On the same page, enable Message Content Intent.
4. OAuth2 → URL Generator: choose Guild Install and check `bot` and `applications.commands`. For permissions, check View Channels, Send Messages, Read Message History, Add Reactions, and Attach Files. Use the generated URL to invite the bot.
5. Enable Developer Mode in Discord, then copy the channel ID, server ID, and your own user ID.
6. Run `vm.bat` and choose `3` to enter them. To change them later, use `vm` → `d` → `6`.

### Settings (bot.env)

| Name | Description |
|---|---|
| `DISCORD_TOKEN` | The bot's token |
| `DISCORD_CHANNEL_ID` | ID of the channel for notifications |
| `DISCORD_GUILD_ID` | Discord server ID, which makes slash commands appear immediately |
| `ADMIN_IDS` | User IDs of admins, separated by commas; leave blank to disable admin commands |
| `BRIDGE_TO_MC` | `1` relays channel messages into the game, `0` does not |
| `AUTO_STOP_MINUTES` | Stop the server after this many minutes with no players online; `0` disables this |
| `WATCH_URLS` | Website URLs to monitor |

`vm` keeps the server folder and RCON settings in sync. Other optional settings are explained in the generated `bot.env`.

### Commands

| Who | Commands |
|---|---|
| Everyone | `/online` `/tps` `/servers` `/status` `/apply` `/stats` `/top` `/seen` `/mods` `/waypoint` `/notify` `/wake` |
| Admins | `/cmd` `/start` `/stop` `/restart` `/switch` `/backup` `/backups` `/restore` `/logs` `/crash` `/kick` `/ban` `/pardon` `/oracle` |

## Hosting Websites

1. Get a domain, for example a free subdomain from [DuckDNS](https://www.duckdns.org), and point it to the VM's public IP.
2. Open TCP ports 80 and 443 in the Oracle security list.
3. Upload the website with `vm.bat`, then press `w` in `vm` to add it.

Caddy obtains and renews HTTPS certificates automatically. Three types of website are supported:

| Type | Description |
|---|---|
| Static site | The folder contains `index.html`; published automatically |
| Local program | A program you installed yourself that listens only on a port on `127.0.0.1` |
| Web app | The folder contains `install.sh`; `vm` runs it to install and update |

The `install.sh` specification for web apps is described at the top of `vm.py` (in Chinese).

This project does not include any websites. To deploy a web app that comes with an `install.sh`, upload it in either way:

- Put its folder in `web/` next to `vm.bat` (`web/<site name>/install.sh`) and choose `4` in `vm.bat`.
- Choose `2` in `vm.bat` to upload a folder or zip.

`web/` is listed in `.gitignore` and will not be committed.

## Setting Up a VPN

Use your VM as your own VPN (WireGuard) and switch it on or off with one tap on your PC or phone. You don't need a domain.

1. Get the `web/vpn` folder from the [vpn](https://github.com/AndyHuang0212/vpn) project and put it in `web/vpn` next to `vm.bat`.
2. Add an ingress rule to the Oracle security list: source `0.0.0.0/0`, protocol **UDP**, destination port 51820.
3. Choose `4` in `vm.bat` to upload it, then press `v` in `vm` and follow the prompts.
4. Scan the QR code with your phone. For a PC, `vm.bat` downloads the configuration file, which you then import into the VPN app.

Afterwards, press `v` to add, disable, or delete devices, issue new configurations, check status and traffic, and update or uninstall the VPN. The Windows and Android apps are in the vpn project.

VPN devices can't reach other services on the VM, and Minecraft servers and websites are not affected.

## Troubleshooting

| Problem | Solution |
|---|---|
| Players can't connect | Check the security list and the VM firewall; run `ss -tlnp \| grep 25565` on the VM; make sure the modpack versions match |
| Blocked by the whitelist | Enter `whitelist add <player name>` in the console |
| Server crashes on startup | Check the newest file in `crash-reports`, or use `/crash` in Discord |
| Out of memory | Adjust `-Xmx` in `user_jvm_args.txt`, or lower `simulation-distance` |
| Server lag | Start by lowering `simulation-distance` in `server.properties` |
| Disk full | In `vm`, press `c` → `1` for one-key cleanup; if that isn't enough, use `c` → `5` to clear old backups |
| Slash commands don't appear | Check `DISCORD_GUILD_ID`, then press Ctrl+R in Discord |
| Discord messages don't reach the game | Make sure Message Content Intent is enabled |
| Website won't open | Check that the domain points to the VM's public IP and that ports 80 and 443 are open in the security list, then press `w` in `vm` to see the status |
| VPN won't connect | Open **UDP** 51820 in the security list, then press `v` in `vm` to see the status and logs |

## Security Notes

- `ssh-key.key` is the key to your VM. Back it up carefully, and consider encrypting it if you keep it on a USB drive.
- Never publish your Discord token, website secrets, or DuckDNS token. If any of them leaks, reset it immediately.
- VPN configuration files and QR codes contain private keys. Delete them after importing; if one leaks, press `v` in `vm` and issue a new configuration.
- `.gitignore` already excludes keys, `vm.conf`, `*.env`, `secret*.txt`, `WinSCP.ini`, `vpn-signing/`, and `web/`. Still check `git status` before committing.
- RCON is for use inside the VM only. Do not expose it to the internet.
- Only install mods and modpacks from sources you trust. The dedicated account protects the rest of the VM, but it cannot protect the server's own maps and settings.

## License

The code in this project is licensed under the [MIT License](LICENSE). The third-party software listed below is subject to its own license terms.

## Third-Party Software

- [WinSCP](https://winscp.net): GNU GPL v3. The full license text is in `WinSCP/license.txt`, and the source code is available from the [WinSCP download page](https://winscp.net/eng/downloads.php) or [GitHub](https://github.com/winscp/winscp).

This project is not affiliated with Mojang, Microsoft, Oracle, or Discord.
