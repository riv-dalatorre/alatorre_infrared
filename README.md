# Infrared camera

Software for a helmet-mounted infrared camera: a Raspberry Pi Zero W with the HQ camera, a 160x80
ST7735 LCD, a push-button rotary encoder and a side port for a remote (tongue) switch.

Two services start at boot:

- `infrared-capture` owns the camera and side port, takes photos and video, and saves them to `~/DCIM`.
- `infrared-ui` draws the screen and reads the knob. It talks to the capture service over a Unix socket.

## Install

On the Pi (Raspbian Buster):

```sh
git clone https://github.com/riv-dalatorre/alatorre_infrared.git
cd alatorre_infrared
./setup.sh
```

`setup.sh` installs the dependencies, enables the camera and SPI, sets the GPU memory to 256 MB,
boots to the console, removes the old `launcher.sh` crontab line and installs both services. It
says when a reboot is needed.

To update: `git pull && ./setup.sh`.

## Use

| Action | Result |
| --- | --- |
| Press | Photo |
| Press and release in video mode | Start/stop recording |
| Hold, turn about 90° and release | Open the menu (a photo that press took is discarded) |
| In the menu: turn | Move between items |
| In the menu: press | Open or edit the item; press again to finish editing |
| In the menu: hold 1 s and release | Go back: from editing to the list, from Settings to the main menu, from the main menu to the viewfinder |

The main menu has Focus, Playback, Settings, Power off and Exit. Settings has Mode, ISO, Shutter,
Contrast, Format and Photo size (photo mode only), IR balance, Delete all and Back.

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
each closing takes a photo, holding it closed keeps taking photos, and in video mode each closing
starts or stops recording.

Photos are `AIR####.jpg` (or `.png`), 12 MP or 3 MP. Videos are `AIR####.mp4`, 1080p30 without
sound. A recording is written as `AIR####.h264` and turned into the `.mp4` a few seconds after it
stops; if the power goes before that, the `.h264` stays and plays in VLC, or converts with
`ffmpeg -r 30 -i AIR0001.h264 -c copy AIR0001.mp4`.

Settings persist in `~/.config/infrared-camera/settings.json`.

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
