# Record the GNOME demo

Use a disposable Debian 13 VM with no personal data or physical audio devices.
Build the [Linux client and brain](../../README.md#try-it-no-api-key) first.
Install the following tools in the VM, then disconnect its network.

```sh
sudo apt install xvfb xauth dbus-daemon gnome-shell gnome-backgrounds dconf-cli \
  firefox-esr pipewire pipewire-pulse wireplumber pulseaudio-utils \
  xdotool wmctrl ffmpeg fonts-dejavu-core python3-gi gir1.2-gtk-3.0 at-spi2-core
```

Run `scripts/demo/record.sh` as an ordinary user from the repository root.
Leave loopback port 18766 free. Allow about 4 GB of RAM for FFmpeg.
Check `assets/cachivache-desktop.gif` for legibility and privacy before committing it.
The temporary home, Firefox profile and raw capture are removed on exit.

- The script starts Xvfb, GNOME Shell, D-Bus, PipeWire and a silent virtual speaker.
  It uses a local fake provider. The instant commands run through the real Linux client.
- Background mode needs a running Private target. The first workspace holds Firefox
  with a native chooser for redraws and the project's GTK fixture for volume requests.
  The recording shows the second workspace. The Firefox launcher opens a new offline
  window. The script opens GNOME Quick Settings so you can see the slider move.
- The strip below the desktop contains editorial captions. The script checks the window
  and reads the volume back with `wpctl`. The Bluetooth caption comes from the instant
  planner for the same request sent to the dry-run client. No headphones are connected.
- A delayed fake reply leaves time to interrupt the final dry run. The script invokes
  Stop through the local control socket and checks both replies. The shortcuts are
  shown for reference. X11 ignores simulated key presses for Stop.

The wordmarks and pipeline diagram are hand-written SVGs. The [earlier CLI
transcript](../../assets/cachivache-commands.gif) shows three dry runs.
