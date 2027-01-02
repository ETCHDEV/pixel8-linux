# Linux on the Google Pixel 8

One command that sets up what the kernel and the distribution cannot do by themselves on a Pixel 8: firmware and calibration from the phone's own Android partitions, calls and mobile data, the cameras, protected speakers, charging by temperature, and a sleep that still lets calls through.

The phone needs a kernel that knows it. That is [ETCHDEV/kernel-mainline](https://github.com/ETCHDEV/kernel-mainline), and everything that belongs into a kernel is there, not here.

```sh
curl -fsSL https://raw.githubusercontent.com/ETCHDEV/pixel8-linux/main/install.sh | sudo sh
```

Run it on the phone, then restart. It fetches this repository, installs missing packages and builds the programs for the modem and the cameras from source. That takes about ten minutes, and the phone gets warm. You can read [`install.sh`](install.sh) first, it is short.

| Part | What works with it | Why it is not in the kernel or the distribution |
|---|---|---|
| `files` | sound, speakers, microphones, vibration, sensors, Wi-Fi and Bluetooth with the phone's own data | the firmware belongs to Google and the calibration to each phone, so nobody may ship them |
| | speakers as loud as in Android, with protection | the level depends on the calibration of each phone |
| | charging and speed by the temperature of the case | the numbers are Android's, and differ between phones |
| | a sleep that lasts and still lets calls, texts and alarms through | the modem wakes the phone often for reasons of its own, and the sleep would end each time |
| | automatic brightness that leaves out the light of the screen | the sensor sits below the screen |
| | no accidents: all partitions but the one of Linux can only be read and are hidden in file managers | the bootloader, the calibration and the modem's identity are on the same storage |
| `graphics` | the graphics chip on Ubuntu 26.10 | it needs Mesa 26.3. This takes the finished package of Ubuntu 27.04, and nothing else from there |
| | no crashes of browsers and other programs with GTK 4 | Mesa reports success when it could not share a picture. The patch is [`graphics/egl-export-failed.patch`](graphics/egl-export-failed.patch) |
| | VP9 videos do not end the browser | a fault in GStreamer before 1.28.8, so the processor decodes VP9 until then. H.264, HEVC and AV1 use the video chip |
| `modem` | calls with and without VoLTE, texts, mobile data | the plugin for this modem is not in the official ModemManager yet |
| `camera` | all three cameras with autofocus, in all apps | the official libcamera does not know these camera blocks yet |
| `waydroid` | Android apps with the graphics chip, storage, video, cameras | see [`waydroid`](waydroid), not part of the one command |

Only some parts, or something else:
```sh
curl -fsSL https://raw.githubusercontent.com/ETCHDEV/pixel8-linux/main/install.sh | sudo sh -s -- files modem
```
`waydroid` adds the script for Android apps. Later the same is there without the internet:
```sh
sudo /opt/pixel8/bin/pixel8-setup check     # what is there and what is missing
sudo /opt/pixel8/bin/pixel8-setup undo      # out again, and the files from before are back
```

## What it does to the system
- What is built goes to `/opt/pixel8`. No program of the distribution is replaced, so updates do not break it, and nothing here breaks updates. After an update of libcamera run `camera` again, and after one of Mesa `graphics`. `check` says if the cameras need it
- The cameras come with the same libcamera that the distribution has, built once more from its source with [these patches](camera/patches) and with all the other cameras it knows. A file in `/etc/ld.so.conf.d` lets the linker find it first, so every program has the cameras, whatever the desktop. Before that, the setup compares the symbols and the numbers of the controls with those of the distribution's library
- Apps can set what libcamera has controls for: exposure, gain, exposure compensation, white balance, autofocus, zoom, frame rate, brightness, contrast, gamma, saturation, sharpness and noise reduction. Not yet: a fixed distance for the lens, test pictures of the sensor
- Apps are told what each camera can really do. Main camera: 8064x6144 at 24 pictures a second, 4080x3072 at 82, 4K at 120, 1920x1080 at 238. Ultrawide: 4032x3016 at 30 and 4K at 60. Front: 3840x2736 at 30 and 4K at 60. This needs a kernel that has these modes, with an older one it is less. Many apps do not use it: KDE's camera takes its photos from the preview in 1920x1440, GNOME's in up to 1920x1080, and through PipeWire there are only 30 pictures a second
- Whoever is logged in may use `/dev/dma_heap/system`. Pictures in that memory are quick to read for apps, without it KDE's camera shows about one a second
- There are patches for libcamera 0.7.0 and 0.8.0, both tested. With another release, or where the linker does not read `/etc/ld.so.conf.d`, the setup builds a newer libcamera next to it and a plugin for PipeWire, and only apps that use PipeWire get the cameras. Then run `camera` again also after an update of PipeWire
- The other files go below `/usr`, the lists are in `/var/lib/pixel8/setup`
- The limits for heat and the level of the speakers come from Android's files on the phone, which are copied once to `/var/lib/pixel8/android`. If Android was updated, remove `/var/lib/pixel8/android-done` and restart to copy them again. Without them, or if they make no sense, a Pixel 8 uses the same numbers built in. `journalctl -b -u pixel8-thermal` says which ones are in use
- `undo` leaves the firmware, the calibration and Android's numbers, the settings that the modem saved in `/var/lib/exynos-modem`, and the packages
- Android's partitions are only read, and a rule keeps others from writing there by accident. Root can still lift it with `blockdev --setrw`. The modem's identity stays in memory and is never shown
- Nothing depends on the desktop. When the phone goes to sleep by itself is a setting of the desktop. For desktops that only tell systemd that nobody uses the phone, it sleeps 10 minutes later, and `IdleActionSec=` in a file in `/etc/systemd/logind.conf.d` changes that
- With GNOME and Phosh it is better to leave the sleep to systemd: their power service can keep the screen dark for a call after a wake-up. This is done with `gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-battery-type nothing`, and the same with `-ac-type`

## What you need
- A Pixel 8 with the kernel above and with Android still on one of its slots, for the firmware. The Pixel 8 Pro and 8a stop with a message, as nobody has tried this on them. The numbers for heat would come from their own Android, but the speakers would stay quiet, because a wrong level can destroy them
- systemd. With `dnf` or `apt` the packages come by themselves, on others the script says what is needed
- Mesa 26.3 or newer for the graphics. Fedora 45 has it, for Ubuntu 26.10 see `graphics` above
- SELinux that reports and does not block (`enforcing=0`). Nobody has tried it with SELinux that blocks, as Fedora has it. The script says so if it finds that. Ubuntu does not use it
- A kernel of your own needs `FW_LOADER_COMPRESS_XZ`, `FW_LOADER_COMPRESS_ZSTD`, `BLK_DEV_DM`, `PM_WAKELOCKS`, `PM_DEBUG`, `DEBUG_FS` and `RTC_CLASS`. Without `PM_DEBUG` some wake-ups that matter are slept over

Tested on one Pixel 8 with Fedora 45 and Ubuntu 26.10, both with Phosh.

## Not in here
- **Fingerprint:** it writes to the secure storage of the phone for good, which is nothing for a script that runs by itself
- **GPS:** the kernel has the driver, but a position needs closed programs of Broadcom
- **eSIM:** not tried

## If something does not work
```sh
curl -fsSL https://raw.githubusercontent.com/ETCHDEV/pixel8-linux/main/install.sh | sudo sh -s -- check
journalctl -b -u pixel8-firmware -u pixel8-modem -u pixel8-speaker -u pixel8-thermal
```
Logs of the modem can have your phone number in them, so look before you share them.

**The modem crashes again and again:** it saves settings of its own and starts with them. If a start with them fails, Android's are used from then on. If it crashes later than that, do it by hand and restart:
```sh
sudo touch /var/lib/pixel8/modem-android-settings      # remove it to go back to the modem's own
```

**No calls over LTE:** the settings for that (`ims.db`) are made at the start from Android's `product` partition. If that is gone, take `product/etc/CarrierSettings` from Google's image for this phone:
```sh
sudo /opt/pixel8/bin/carrier-settings-tool build-db CarrierSettings /usr/share/pixel8/aosp-carrier-defaults.txt /lib/firmware/samsung/s5300/carrierconfig/ims.db
```


`tests/run.sh` tests all this with a pretend phone, on any computer with Python.

## Where things come from
- [Trijal08](https://github.com/Trijal08): the kernel for the Tensor phones, [exynos-modem](https://github.com/Trijal08/exynos-modem), the [ModemManager](https://github.com/Trijal08/ModemManager) with this modem, [libcamera](https://github.com/Trijal08/libcamera). The setup builds the first two from [ETCHDEV/exynos-modem](https://github.com/ETCHDEV/exynos-modem) and [ETCHDEV/ModemManager](https://github.com/ETCHDEV/ModemManager), which add some fixes, and libcamera with the cameras of the Pixel 8. The parts of it by Steffen Deusch and Trijal keep their names in [`camera/patches`](camera/patches). The rules for the modem and the settings of the carriers come from [pmaports](https://github.com/Trijal08/pmaports)
- The numbers for heat, speakers and light are read from Android on the phone. Those built in for heat and speakers, and the steps of the charge current, are Android's for the Pixel 8

Made with AI assistance (Claude Opus 5.6) and tested on a Pixel 8.

## License
GPL-3.0-or-later, except for `waydroid`, which has its own, see [`waydroid/README.md`](waydroid/README.md). `aosp-carrier-defaults.txt` has the default values of Android's CarrierConfigManager (Apache-2.0). The programs that are built, and `camera/patches`, have the licenses of their projects: GPL-2.0-or-later for the modem, LGPL-2.1-or-later and CC0-1.0 for libcamera.
