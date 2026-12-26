# Infrared camera

Software for a helmet-mounted infrared camera: a Raspberry Pi Zero W with the HQ camera, a 160x80
ST7735 LCD, a push-button rotary encoder and a side port for a remote (tongue) switch.

Two services start at boot:

- `infrared-capture` owns the camera and side port, takes photos, video and timelapses, and saves them to `~/DCIM`.
- `infrared-ui` draws the screen and reads the knob. It talks to the capture service over a Unix socket.

## Install

On the Pi (Raspbian Buster):

```sh
git clone https://github.com/riv-dalatorre/alatorre_infrared.git
cd alatorre_infrared
./setup.sh
```

`setup.sh` installs the dependencies, enables the camera and SPI, sets the GPU memory to 256 MB,
boots to the console, removes the old `launcher.sh` crontab line and installs both services and a
boot splash. It says when a reboot is needed.

To boot faster, it also turns off what the camera doesn't use: Bluetooth, avahi (the
`raspberrypi.local` name), media keys, printing, NFS and the check of `/boot` at each boot. To have
`raspberrypi.local` back: `sudo systemctl enable --now avahi-daemon`.

To update: `git pull && ./setup.sh`.

## Use

| Action | Result |
| --- | --- |
| Press | Photo |
| Press and release in video or timelapse mode | Start/stop recording |
| Hold, turn about 90° and release | Open the menu (a photo that press took is discarded) |
| In the menu: turn | Move between items |
| In the menu: press | Open or edit the item; press again to finish editing |
| In the menu: hold 1 s and release | Go back: from editing to the list, from Settings to the main menu, from the main menu to the viewfinder |

The main menu has Focus, Playback, Settings, Sync, Wi-Fi, Power off and Exit. Settings has Mode, ISO, Shutter,
Contrast, Format and Photo size (photo mode only), Interval (timelapse mode only), IR balance, Delete
all and Back.

Mode is Photo, Video or Timelapse. A timelapse takes a frame every Interval (0.5 s to 10 min) with
the photo settings, so long exposures work, and saves them as a 1080p video played at 30 fps. The
preview shades the top and bottom that a timelapse frame leaves out, and while recording the panel
shows the frames taken.

ISO, Shutter and Contrast are edited beside the preview and its histogram. Contrast spreads the levels
about mid-grey, in steps of 10: -100 is flat grey, -50 half the spread, 0 as the camera makes it and
+100 twice the spread. It applies to photos and video. Delete all asks No or Yes, then deletes every
photo and video, stopping any recording.

**Focus** magnifies the preview 2x to 16x; press to go back to the menu. It closes after 60 s without
input, the menu after 20 s.

**Playback** (in the menu) shows the photos and videos in `~/DCIM`, newest first. The panel beside
them says what turning, pressing and holding do.

| In playback | Turn | Press | Hold 1 s and release |
| --- | --- | --- | --- |
| Browsing | Older / newer | Open the photo, or play the video | Back to the viewfinder |
| A photo | Magnify, 1x to 32x, or pan across or down | At 1x back to browsing; magnified, switch turning between magnify, pan across and pan down | Back to browsing |
| A video | Pause and step frame by frame | Play / pause | Back to browsing |

A magnified photo shows a map of where the view is in its lower left corner.

Holding the button, turning the knob about a quarter turn and letting go, anywhere in playback, asks
whether to delete the file shown: turn to Yes and press to delete it, or press on No or hold to keep it.

Videos don't play while recording, and a photo or recording from the side port closes playback.

With a switch plugged into the side port, the switch is the trigger and the knob's press is not:
each closing takes a photo, holding it closed keeps taking photos, and in video or timelapse mode
each closing starts or stops recording.

Photos are `AIR####.jpg` (or `.png`), 12 MP or 3 MP. Videos and timelapses are `AIR####.mp4`,
1080p30 without sound. A recording is written as `AIR####.h264` and turned into the `.mp4` a few
seconds after it stops; if the power goes before that, the `.h264` stays and plays in VLC, or
converts with `ffmpeg -r 30 -i AIR0001.h264 -c copy AIR0001.mp4`.

Settings persist in `~/.config/infrared-camera/settings.json`.

## Wi-Fi

**Wi-Fi** (in the menu) lists the networks in range, strongest first, then the saved ones out of
range. A tick marks a saved network and a lock one that needs a passphrase. Hidden, enterprise and
WPA3-only networks aren't listed. Hold 1 s and release to go back to the menu.

| Pressing | Does |
| --- | --- |
| A saved network | Offers Connect (if in range and not the current one) and Forget |
| An open network | Connects |
| A new secured network | Asks for its passphrase |

| Typing a passphrase | |
| --- | --- |
| Turn | Choose a character |
| Hold and turn | Choose abc, ABC, 123, symbols (space first) or OK |
| Press | Type the character; on OK, connect (8 to 63 characters) |
| Hold 1 s and release | Delete the last character; with none, back to the list |

Connecting takes up to 30 s, during which the camera is off its current network; if it fails, the
camera goes back to that network. A new network is saved only once the camera has an address on it.
A passphrase that fails comes back, under "Couldn't connect", to correct: the camera's Wi-Fi can't
tell a wrong passphrase from other failures. Typing closes after 60 s without input.

## Google Photos sync

**Sync** (in the menu) uploads the photos and videos it hasn't uploaded before to a Google Photos
library over Wi-Fi, oldest first. It checks the Wi-Fi and Google's access, then says how many files
are waiting: turn to Continue and press to upload them, or press on Back. While it uploads, the screen
shows its progress and the knob does nothing until it ends. If it can't start, or has to stop, it says
why; press to go back to the menu. Nothing runs for Sync until it is chosen.

Uploads go to the library and to an album called `infrared`, which the first upload makes; if the album
is deleted, the next upload makes another. Its id is kept in
`~/.config/infrared-camera/google-photos-album`. Uploads count against the Google account's storage. They ran at
about 1 MB/s on this camera's Wi-Fi, so 3 GB takes about 50 minutes. Each file uploaded is listed in
`~/DCIM/.google-photos-uploaded`; delete that file to upload everything again. A file Google rejects
stays waiting, and `logs/ui.log` says why.

Setting it up takes three steps, each done once.

### 1. Wi-Fi

The camera joins any network it knows. To add one, such as a phone's hotspot, use Wi-Fi in the menu,
or `sudo raspi-config`, then System Options, Wireless LAN.

### 2. A Google Cloud project

On any computer, signed in to any Google account:

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project, such as
   "Infrared camera".
2. APIs & Services, Library: find **Photos Library API** and enable it.
3. Google Auth Platform (APIs & Services, OAuth consent screen), Get started: name the app, such as
   "Infrared camera", give your email address where asked, and choose the **External** audience.
4. Data Access, Add or remove scopes: under Manually add scopes, paste
   `https://www.googleapis.com/auth/photoslibrary.appendonly`, then Add to table, Update and Save.
5. Audience: **Publish app**, so that the publishing status is In production. While it is in Testing,
   Google ends the camera's access after 7 days. An app only you use needs no verification by Google.
6. Clients, Create client: application type **Desktop app**, any name. Download its JSON file.
7. Copy that file to the camera as `client_secret.json` in pi's home directory:
   `scp client_secret_*.json pi@<camera address>:client_secret.json`

### 3. Authorize the camera

**A. On the camera's own desktop.** Connect a screen to the camera's mini HDMI port, and a keyboard
and mouse to its USB port through an OTG adapter. Log in at the console as pi, then free memory for
the browser and start the desktop:

```sh
sudo systemctl stop infrared-ui infrared-capture
startx
```

On the desktop, open a terminal and run:

```sh
cd ~/alatorre_infrared
python3 -m infrared_camera.authorize_google_photos ~/client_secret.json
```

Chromium opens Google's page, which takes a minute or so on a Pi Zero; the terminal also prints its
address. Sign in to the account the photos should go to. At "Google hasn't verified this app", choose
Advanced, then Go to Infrared camera (unsafe). Tick the box to add to your Google Photos library, if
there is one, and Continue. The page then says the camera is authorized and the terminal says where
it saved the credentials. Close Chromium and restart the camera with `sudo reboot`.

**B. From another computer's browser**, if the camera's browser can't sign in. On that computer:

```sh
ssh -L 8765:127.0.0.1:8765 pi@<camera address>
cd ~/alatorre_infrared
python3 -m infrared_camera.authorize_google_photos ~/client_secret.json
```

Open the address it prints in that computer's browser, then sign in and allow access as in A. Google
sends the browser back to `http://127.0.0.1:8765`, which the SSH tunnel takes to the camera.

Either way, the credentials are saved in `~/.config/infrared-camera/google-photos.json`, readable
only by pi, and `client_secret.json` can be deleted. Sync then keeps working without signing in again,
unless the camera's access is removed in the Google account's security settings or Sync goes unused
for six months. Sync then says "Access expired": authorize the camera again.

## Wiring (BCM numbering)

| Pin | Use |
| --- | --- |
| 23, 24 | Encoder A, B |
| 22 | Encoder button (to ground) |
| 21 | Side port trigger (to ground while closed) |
| 20 | Side port plug detect (to ground while plugged in) |
| SPI0 CE1, 9, 19 | LCD chip select, data/command, backlight |

## Logs and tests

What was done on the camera, and any errors, go to `logs/capture.log` and `logs/ui.log` in this
checkout, rotated by size. The journal has the same lines but loses them at power-off.

```sh
tail -f logs/capture.log logs/ui.log
journalctl -u infrared-capture -u infrared-ui -f
python3 -m unittest
```
