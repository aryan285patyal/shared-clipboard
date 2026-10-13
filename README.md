# shared-clipboard

Text clipboard sync between a Linux GNOME/Wayland machine and a Windows PC, meant to run
alongside [Deskflow](https://github.com/deskflow/deskflow), whose clipboard sharing doesn't
work on Wayland.

- `clipsync.py` (Linux) listens on TCP 24802 and accepts only the configured Windows IP.
- `clipsync.ps1` (Windows, plain PowerShell) connects to the Linux machine and syncs both ways.
- Only text is synced. Line endings are converted automatically.

## Setup

**Shared key** (never committed):

```sh
python3 -c "import secrets;print(secrets.token_urlsafe(24))" > ~/clipsync/.key && chmod 600 ~/clipsync/.key
```

Copy the same key into `clipsync.key` next to `clipsync.ps1` on Windows.

**Linux**

```sh
sudo apt install xclip          # recommended; falls back to wl-clipboard, which steals focus briefly
python3 clipsync.py --allow <windows-ip>
cp clipsync.desktop ~/.config/autostart/   # start at login; logs to ~/clipsync/clipsync.log
```

If ufw is enabled: `sudo ufw allow from <windows-ip> to any port 24802 proto tcp`.

**Windows**

Set `$LinuxHost` at the top of `clipsync.ps1`, then:

```
powershell -ExecutionPolicy Bypass -File C:\clipsync\clipsync.ps1
```

To start it at login, put a shortcut in `shell:startup` with this target:
`powershell -WindowStyle Hidden -ExecutionPolicy Bypass -File C:\clipsync\clipsync.ps1`

## Protocol

Each frame is a 4-byte big-endian length followed by the payload. The first frame from Windows
is `AUTH <key>`. After that, both sides send `T` followed by UTF-8 text with LF line endings.
