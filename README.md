# linkplay-pi

Displays currently playing track info from a [LinkPlay](https://developer.arylic.com/httpapi/) device on a Raspberry Pi with an [Inky wHAT](https://shop.pimoroni.com/products/inky-what) e-ink display.

Polls the device every 5 seconds and only refreshes the display when something changes (title, artist, album, source, or volume).

## Features

- Track title (Playfair Display, wraps to 2 lines), artist, and album
- Source label and volume in the footer (Spotify, AirPlay, Bluetooth, etc.)
- Vinyl record graphic for analog inputs (Line-In, Optical) — no metadata shown
- Dithered rendering for smooth text edges on e-ink

## Requirements

- Python 3.8+
- Raspberry Pi with Inky wHAT attached (for hardware use)
- A LinkPlay device on your local network

## Raspberry Pi setup (one-liner)

```bash
curl -sSL https://raw.githubusercontent.com/cwardzala/linkplay-pi/main/install.sh | bash
```

The installer will:
1. Install system packages (`python3-venv`, `git`, SPI/I2C support)
2. Clone this repo to `~/linkplay-pi`
3. Create a virtualenv and install Python dependencies
4. Download fonts (Playfair Display + Inter)
5. Enable I2C and SPI via `raspi-config`
6. Optionally install and enable a systemd service so it starts on boot

> **Note:** Update the `REPO_URL` at the top of `install.sh` to point to your fork before hosting it.

## Manual setup

**1. Clone and enter the project:**

```bash
git clone <repo-url> linkplay-pi
cd linkplay-pi
```

**2. Download fonts:**

```bash
python3 src/download_fonts.py
```

This fetches Playfair Display and Inter from Google Fonts into a local `fonts/` directory. No internet access needed after this step.

**3. Install dependencies:**

On the Raspberry Pi:

```bash
pip3 install -r requirements.txt
```

For local development (no Inky hardware):

```bash
pip3 install -r requirements-local.txt
```

## Running

**On the Pi:**

```bash
python3 src/nowplaying.py --host 192.168.0.186
```

**Local development** (opens an emulator window — no hardware needed):

```bash
INKY_DISPLAY=what:black python3 src/nowplaying.py --host 192.168.0.186
```

The `INKY_DISPLAY` value is `<type>:<colour>` — type is `phat`, `what`, or `impression`; colour is `black`, `red`, or `yellow`.

### Configuring the device IP

The device IP can be set three ways, in order of precedence:

| Method | Example |
|--------|---------|
| `--host` CLI flag | `python3 src/nowplaying.py --host 192.168.1.50` |
| `LINKPLAY_HOST` env var | `LINKPLAY_HOST=192.168.1.50 python3 src/nowplaying.py` | (the systemd service reads it from `/etc/linkplay-pi.env`) |
| Default in source | Edit `DEVICE_URL` in `src/nowplaying.py` |

### Music Assistant (via Home Assistant)

Music Assistant plays to LinkPlay speakers over DLNA in *flow mode*: the whole
queue is sent as one continuous stream, so the speaker only ever reports the
first track's title. To show the real track, point the display at the Music
Assistant `media_player` entity in Home Assistant:

| Env var | Example |
|---------|---------|
| `LINKPLAY_HA_URL` | `http://homeassistant.local:8123` |
| `LINKPLAY_HA_TOKEN` | A long-lived access token (HA profile → Security) |
| `LINKPLAY_HA_ENTITY` | `media_player.living_room_2` (the one with `app_id: music_assistant`) |

When all three are set, track info and cover art for DLNA playback come from
Home Assistant. Every other source (Spotify, AirPlay, Bluetooth, Line-In,
Optical, …) still reads the speaker directly, and the display falls back to
the speaker's own data if Home Assistant isn't playing anything.

For the systemd service, add them to `/etc/linkplay-pi.env` (the installer
creates it, root-only, with `LINKPLAY_HOST` already set):

```bash
sudo nano /etc/linkplay-pi.env   # LINKPLAY_HA_URL=..., LINKPLAY_HA_TOKEN=..., LINKPLAY_HA_ENTITY=...
sudo systemctl restart nowplaying
```

## Running on boot (systemd)

**1. Copy the project to your Pi:**

```bash
scp -r . pi@raspberrypi.local:/home/pi/linkplay-pi
```

**2. Set your device IP** in a root-only env file the service reads:

```bash
sudo install -m 600 /dev/null /etc/linkplay-pi.env
echo "LINKPLAY_HOST=192.168.x.x" | sudo tee /etc/linkplay-pi.env
```

**3. Install and enable the service:**

```bash
sudo cp nowplaying.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now nowplaying
```

**Check status / logs:**

```bash
sudo systemctl status nowplaying
journalctl -u nowplaying -f
```

## Supported sources

| Mode | Label | Display |
|------|-------|---------|
| Spotify | Spotify | Track info |
| AirPlay | AirPlay | Track info |
| Bluetooth | Bluetooth | Track info |
| USB | USB | Track info |
| DLNA | DLNA | Track info |
| Network | Network | Track info |
| Line-In | Line-In | Vinyl graphic |
| Line-In 2 | Line-In 2 | Vinyl graphic |
| Optical | Optical | Centered source name |
