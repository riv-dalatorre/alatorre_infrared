#!/usr/bin/env bash
# Sets up a Raspberry Pi (Raspbian Buster) to run the infrared camera from this checkout at boot.
# Run as the user the camera should run as (pi). Safe to run again after every pull.
set -euo pipefail

# The services run as whoever runs this, so under sudo they would run as root and save to /root/DCIM.
if ((EUID == 0)); then
  echo "Run as the camera's user (pi), not root." >&2
  exit 1
fi

repo_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
user=$(id -un)
reboot_needed=false

# Raspbian moved Buster to legacy.raspbian.org; the address in Buster images now gives apt a 404.
old_buster_source='http://raspbian\.raspberrypi\.org/raspbian/\? buster'
if grep -q "^deb $old_buster_source" /etc/apt/sources.list; then
  sudo sed -i "s#$old_buster_source#http://legacy.raspbian.org/raspbian/ buster#" /etc/apt/sources.list
  echo "Switched /etc/apt/sources.list to legacy.raspbian.org"
fi

missing=()
for package in python3-picamera python3-numpy python3-pil python3-rpi.gpio python3-spidev python3-pip \
    ffmpeg fonts-dejavu-core; do
  if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q "install ok installed"; then
    missing+=("$package")
  fi
done
if ((${#missing[@]})); then
  sudo apt-get update
  sudo apt-get install -y "${missing[@]}"
fi
sudo pip3 install --quiet -r "$repo_dir/requirements.txt"

# raspi-config's get_* functions print 0 when a feature is on.
if [[ $(sudo raspi-config nonint get_camera) != 0 ]]; then
  sudo raspi-config nonint do_camera 0
  reboot_needed=true
fi
if [[ $(sudo raspi-config nonint get_spi) != 0 ]]; then
  sudo raspi-config nonint do_spi 0
  reboot_needed=true
fi
# 12 MP stills and the 1080p encoder need more GPU memory than the default 128 MB.
if [[ $(sudo raspi-config nonint get_config_var gpu_mem /boot/config.txt) != 256 ]]; then
  sudo raspi-config nonint do_memory_split 256
  reboot_needed=true
fi
# A desktop would take CPU and memory the camera needs.
if [[ $(sudo raspi-config nonint get_boot_cli) != 0 ]]; then
  sudo raspi-config nonint do_boot_behaviour B1
  reboot_needed=true
fi

# Booting faster, from the next boot. The kernel otherwise boots at 700 MHz until raspi-config's service switches
# to the ondemand governor, 30 s in; and printing to the console slows it.
for option in quiet cpufreq.default_governor=performance; do
  if ! grep -qw -- "$option" /boot/cmdline.txt; then
    sudo sed -i "1 s/\$/ $option/" /boot/cmdline.txt
  fi
done
# Services the camera doesn't use, which share the single core with it while it starts: avahi (raspberrypi.local),
# Bluetooth, media keys, printing, NFS, the desktop's GL driver check and the Pi 4's EEPROM update.
# keyboard-setup stays, for a keyboard on the console. They are only kept from starting at boot: stopping avahi
# while the system runs fails, as something asks for it again as soon as it stops.
unused=()
for unit in avahi-daemon.socket avahi-daemon.service bluetooth.service hciuart.service triggerhappy.socket \
    triggerhappy.service cups.socket cups.path cups.service cups-browsed.service nfs-client.target \
    gldriver-test.service rpi-eeprom-update.service; do
  if [[ $(systemctl is-enabled "$unit" 2>/dev/null) == enabled ]]; then
    unused+=("$unit")
  fi
done
if ((${#unused[@]})); then
  sudo systemctl disable "${unused[@]}"
fi
if ! grep -q '^dtoverlay=disable-bt' /boot/config.txt; then
  printf '\n[all]\ndtoverlay=disable-bt\n' | sudo tee -a /boot/config.txt >/dev/null
fi
# /boot changes only with system updates, and checking it took 2.6 s of every boot before the camera could start.
if grep -qE '^\S+\s+/boot\s+vfat\s+\S+\s+\S+\s+2$' /etc/fstab; then
  sudo sed -i -E 's#^(\S+\s+/boot\s+vfat\s+\S+\s+\S+\s+)2$#\10#' /etc/fstab
fi

# The previous software started from root's crontab and would fight over the camera.
if sudo crontab -l 2>/dev/null | grep -q launcher.sh; then
  sudo crontab -l | { grep -v launcher.sh || true; } | sudo crontab -
  echo "Removed the old launcher.sh line from root's crontab"
fi

for template in "$repo_dir"/systemd/*.service; do
  sed -e "s|@USER@|$user|g" -e "s|@REPO_DIR@|$repo_dir|g" "$template" \
    | sudo tee "/etc/systemd/system/$(basename "$template")" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable infrared-capture.service infrared-ui.service infrared-splash.service
# The boot splash's frame, drawn by the screen's own code so that it follows it.
sudo env PYTHONPATH="$repo_dir" python3 -B -m infrared_camera.boot_splash save

if $reboot_needed; then
  echo "Set up. Reboot to apply the camera, SPI, memory and boot settings: sudo reboot"
else
  sudo systemctl restart infrared-capture.service infrared-ui.service
  echo "Set up and started."
fi
