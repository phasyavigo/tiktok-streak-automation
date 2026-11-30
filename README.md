# TikTok Streak Keeper

A small script that sends one chat per day (🔥 by default) to your TikTok friends to keep your streaks alive, so you never have to open TikTok yourself.

- Runs automatically in the background: at every login/boot, every day at `00:01`, and a re-check every 30 minutes.
- Each friend gets only one message per day. After a failure it backs off before retrying (about 1 hour, or 3 hours if TikTok answers with Access Denied).
- Uses your real **Brave** browser instead of an automated one, so TikTok's anti-bot protection doesn't block it.
- Works on **macOS** and **Windows**. Needs Brave and Python 3.8+, with no extra libraries.

> TikTok's terms prohibit automation. One message a day is low risk, but your account could still be actioned. A streak also needs your friends to reply; this script only sends your side. TikTok on the web can't send stickers, so it sends text/emoji.

## How it works on each OS

| | macOS | Windows |
|---|---|---|
| Brave control | AppleScript to your own Brave | DevTools Protocol to Brave with a **dedicated profile** |
| TikTok login | uses the login you already have in Brave | log in once in the dedicated profile (`streak login`) |
| Window | a new Brave window, minimized right away | a Brave window appears briefly (about 1 minute), then closes itself |
| Schedule | launchd | Task Scheduler |

Why a dedicated profile on Windows? AppleScript only exists on macOS. On Windows the script controls Brave through DevTools, and Brave (like Chrome 136+) doesn't allow DevTools on the main profile. The window can't be minimized either: a page that isn't visible stops rendering, and TikTok stalls with it.

## Install on macOS

1. Log in to TikTok in Brave.
2. In Brave's menu bar, open **View → Developer** and check **Allow JavaScript from Apple Events**.
3. Run:
   ```bash
   ./install.sh
   ```
4. Add your friends' names to `~/.tiktok-streak/config.json` (see [Config](#config)).
5. Check, try, then turn it on:
   ```bash
   ~/.tiktok-streak/streak check
   ```
   ```bash
   ~/.tiktok-streak/streak test
   ```
   ```bash
   ~/.tiktok-streak/streak enable
   ```
   The first time it runs, macOS asks "… wants to control Brave Browser". Click **Allow**.

## Install on Windows

1. Install [Brave](https://brave.com) and [Python 3](https://www.python.org/downloads/) (check **Add python.exe to PATH**).
2. Open PowerShell in this folder and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1
   ```
3. Log in to TikTok in the dedicated profile:
   ```powershell
   & "$env:USERPROFILE\.tiktok-streak\streak.cmd" login
   ```
   Log in in the Brave window that opens, then close it.
4. Add your friends' names:
   ```powershell
   notepad "$env:USERPROFILE\.tiktok-streak\config.json"
   ```
5. Check, try, then turn it on:
   ```powershell
   & "$env:USERPROFILE\.tiktok-streak\streak.cmd" check
   ```
   ```powershell
   & "$env:USERPROFILE\.tiktok-streak\streak.cmd" test
   ```
   ```powershell
   & "$env:USERPROFILE\.tiktok-streak\streak.cmd" enable
   ```
   `check` should show `Tab visibility : visible`. If it says `hidden`, don't minimize the Brave window that appears.

## Config

The config file is `~/.tiktok-streak/config.json` (on Windows: `%USERPROFILE%\.tiktok-streak\config.json`).

```json
{
  "targets": [
    {"name": "CosmicMade"},
    {"name": "Jilflox4-crew.backup"}
  ],
  "message": "🔥",
  "earliest_time": "00:01"
}
```

### Which name goes in `targets`?

Use the **bold name** each friend has in your TikTok **Inbox**, exactly as it is shown (same capitalization, dots, numbers, and spaces). These are the highlighted names here:

<p align="center">
  <img src="docs/inbox-names.png" width="320" alt="TikTok Inbox with each friend's bold name highlighted">
</p>

- The grey line below a name ("Active 1 hour ago", "Say hi to …") is not part of the name.
- Skip entries that aren't people, such as **System notifications**.
- The list on tiktok.com/messages shows the same names, so you can copy them from there.
- After the first successful run, each chat's ID is saved in `state.json`, so the chat is still found if your friend changes their name later.

### Options

| Key | Meaning |
|---|---|
| `targets` | the friends to send to (see above) |
| `message` | the text to send |
| `earliest_time` | the earliest time of day to send |
| `window` | `"minimized"` or `"normal"` (macOS only) |
| `driver` | `"auto"`, `"applescript"`, or `"devtools"` |
| `brave_path` | path to Brave if it isn't detected automatically |
| `debug_port` | DevTools port, default `9333` |

## Commands

| Command | What it does |
|---|---|
| `streak login` | open the TikTok login page in Brave |
| `streak check` | check Brave control and TikTok login |
| `streak test [--show]` | dry run: open each chat and type the message, does **not** send |
| `streak run [--force]` | send today's streaks (this is what the schedule calls) |
| `streak enable` / `disable` | turn the automatic schedule on / off |
| `streak status` | status per friend and recent log lines |

The log is in `~/.tiktok-streak/logs/streak.log`. When something needs your attention (login expired, Brave setting turned off, …) you get a notification, at most once a day.
