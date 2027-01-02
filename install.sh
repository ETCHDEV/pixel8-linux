#!/bin/sh
# Everything a Linux distribution on the Google Pixel 8 needs next to the kernel. Run it on the phone:
#
#   curl -fsSL https://raw.githubusercontent.com/ETCHDEV/pixel8-linux/main/install.sh | sudo sh
#
#   install.sh                 all parts: files, graphics, modem, camera
#   install.sh files           firmware, speakers, heat and charging, sleep, sensors, sound settings
#   install.sh graphics        Mesa 26.3 where the distribution has an older one, and fixes for crashes of browsers
#   install.sh modem           calls, texts and mobile data. Builds ModemManager and the programs next to it
#   install.sh camera          the three cameras, for all programs. Builds the libcamera of the distribution with them
#   install.sh waydroid        Android apps with the graphics chip and the cameras, see waydroid/README.md
#   install.sh check           what is there and what is missing. Changes nothing
#   install.sh undo            take the files and programs out again and bring back what was there before
#
# Through the pipe the words go to the end: curl ... | sudo sh -s -- files modem
# Later the same is there as /opt/pixel8/bin/pixel8-setup. Running it again brings the parts up to date.
# What is built goes to /opt/pixel8, no program of the distribution is replaced.
set -eu
umask 022

REPO=ETCHDEV/pixel8-linux
REF=${PIXEL8_REF:-main}
R=${PIXEL8_ROOT:-}	# the pretend phone of the tests
STATE=$R/var/lib/pixel8/setup
OPT=/opt/pixel8

say() { echo "pixel8: $*"; }
stop() { echo "pixel8: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

# ---- the phone ----

is() { tr '\0' '\n' 2>/dev/null < /proc/device-tree/compatible | grep -qx "$1"; }

the_phone() {
	[ "$(id -u)" = 0 ] || stop "please run this as root, with sudo"
	if ! is google,shiba; then
		! is google,gs301 || stop "only the Pixel 8 is supported. Nobody has tried this on a Pixel 8 Pro or 8a, and their speakers would stay quiet"
		stop "this is not a Pixel 8 with a mainline kernel"
	fi
	have systemctl || stop "this needs systemd"
	[ ! -e /run/ostree-booted ] || stop "the system cannot be written here (ostree)"
	[ "$(getenforce 2>/dev/null)" != Enforcing ] || say "note: SELinux blocks here. This was only tested with SELinux that reports and does not block"
}

# ---- programs of the distribution ----

# need PACKAGE...: install what is missing. The names are those of Fedora
need() {
	if have dnf; then
		install="dnf -y -q install"
	elif have apt-get; then
		install="apt-get -y -q install"
		# shellcheck disable=SC2046 # one word for each package
		set -- $(for p in "$@"; do debian $p; done)
	else
		say "no dnf or apt-get here, so please install these yourself (names as in Fedora): $*"
		return 0
	fi
	missing=
	for p in "$@"; do there "$p" || missing="$missing $p"; done
	[ -n "$missing" ] || return 0
	say "installing$missing"
	# The lists of Debian can be old. Nothing may ask here, as the input can be this script
	if have apt-get; then apt-get -q update > /dev/null || stop "the lists of the packages could not be fetched"; fi
	# shellcheck disable=SC2086 # one word for each package
	DEBIAN_FRONTEND=noninteractive $install $missing < /dev/null || stop "these packages could not be installed"
}

there() {
	if have dnf; then rpm -q "$1"; else dpkg-query -W -f '${Status}' "$1" 2>/dev/null | grep 'ok installed'; fi > /dev/null 2>&1
}

# debian PACKAGE: the names that Debian and Ubuntu have for one of Fedora
debian() {
	case $1 in
	ModemManager) echo modemmanager ;;
	NetworkManager-wwan) echo network-manager ;;
	dbus-devel) echo libdbus-1-dev ;;
	device-mapper) echo dmsetup ;;
	gcc-c++) echo g++ ;;
	git-core) echo git ;;
	glib2-devel) echo libglib2.0-dev ;;
	gnutls-devel) echo libgnutls28-dev ;;
	iproute) echo iproute2 ;;
	libevent-devel) echo libevent-dev ;;
	libgudev-devel) echo libgudev-1.0-dev ;;
	libjpeg-turbo-devel) echo libjpeg-dev ;;
	libpisp-devel) echo libpisp-dev ;;
	libunwind-devel) echo libunwind-dev ;;
	libyaml-devel) echo libyaml-dev ;;
	libyuv-devel) echo libyuv-dev ;;
	lttng-ust-devel) echo liblttng-ust-dev ;;
	elfutils-devel) echo libdw-dev ;;
	elfutils-libelf-devel) echo libelf-dev ;;
	expat-devel) echo libexpat1-dev ;;
	libX11-devel) echo libx11-dev libx11-xcb-dev ;;
	libXext-devel) echo libxext-dev ;;
	libXfixes-devel) echo libxfixes-dev ;;
	libXrandr-devel) echo libxrandr-dev ;;
	libdrm-devel) echo libdrm-dev ;;
	libglvnd-devel) echo libglvnd-dev libglvnd-core-dev ;;
	libxcb-devel) echo libxcb-dri3-dev libxcb-present-dev libxcb-randr0-dev libxcb-shm0-dev libxcb-sync-dev libxcb-xfixes0-dev ;;
	libxshmfence-devel) echo libxshmfence-dev ;;
	libxslt) echo xsltproc ;;
	libzstd-devel) echo libzstd-dev ;;
	wayland-devel) echo libwayland-dev libwayland-egl-backend-dev ;;
	wayland-protocols-devel) echo wayland-protocols ;;
	xz) echo xz-utils ;;
	zlib-devel) echo zlib1g-dev ;;
	linux-firmware) echo linux-firmware-misc ;;
	pipewire-plugin-libcamera) echo libspa-0.2-libcamera ;;
	pipewire-utils) echo pipewire-bin ;;
	pkgconf-pkg-config) echo pkg-config ;;
	polkit-devel) echo libpolkit-gobject-1-dev ;;
	python3-gobject) echo python3-gi libglib2.0-bin ;;
	python3-pyyaml) echo python3-yaml ;;
	rust) echo rustc ;;
	sqlite-devel) echo libsqlite3-dev ;;
	systemd-devel) echo libsystemd-dev libudev-dev ;;
	*) echo "$1" ;;
	esac
}

# ---- files ----

# In $STATE: PART.files has the files that were put there, before/ has those of others from the same places. An interrupted
# run must do no harm: first the copies of the others, then the list, then the files

# put FOLDER PART: the files of FOLDER into the system
put() {
	mkdir -p "$STATE/before"
	list=$STATE/$2.files
	touch "$list"
	(cd "$1" && find . -type f ! -name .DS_Store | sed 's/^\.//' | sort) > "$STATE/new"
	while read -r f; do
		if [ -e "$R$f" ] && [ ! -e "$STATE/before$f" ] && ! cat "$STATE"/*.files | grep -qxF "$f"; then
			mkdir -p "$STATE/before${f%/*}"
			cp -a "$R$f" "$STATE/before$f.part"
			mv "$STATE/before$f.part" "$STATE/before$f"
		fi
	done < "$STATE/new"
	sort -u "$list" "$STATE/new" > "$STATE/both"
	mv "$STATE/both" "$list"
	while read -r f; do
		mode=644
		[ "$(head -c 2 "$1$f")" != '#!' ] || mode=755
		mkdir -p "$R${f%/*}"
		install -m $mode "$1$f" "$R$f"
	done < "$STATE/new"
	# What an older version had put there
	comm -23 "$list" "$STATE/new" > "$STATE/old"
	while read -r f; do take "$f"; done < "$STATE/old"
	mv "$STATE/new" "$list"
	forget "$STATE/old"
	! have restorecon || xargs restorecon < "$list" 2>/dev/null || true
}

# take FILE: bring back the one from before, or remove it. Only files in these places were ever put anywhere
take() {
	case $1 in */../* | */..) return 0 ;; /usr/?* | /etc/apt/*/pixel8-mesa* | /etc/ld.so.conf.d/*pixel8*) ;; *) return 0 ;; esac
	if [ -e "$STATE/before$1" ]; then
		cp -a "$STATE/before$1" "$R$1.part"
		mv -f "$R$1.part" "$R$1"
	else
		rm -f "${R:-}/${1#/}"
	fi
}

# forget LIST: the copies of the files in it are not needed any more, nor the list
forget() {
	while read -r f; do rm -f "$STATE/before/${f#/}"; done < "$1"
	rm -f "$1"
}

reload() {
	systemctl daemon-reload
	udevadm control --reload
	! have ldconfig || ldconfig
	# An older version had a file there
	! have glib-compile-schemas || [ ! -d /usr/share/glib-2.0/schemas ] || glib-compile-schemas /usr/share/glib-2.0/schemas 2>/dev/null || true
}

# ---- the parts ----

files() {
	need python3 python3-gobject alsa-utils pipewire-utils wireplumber pulseaudio-utils iio-sensor-proxy device-mapper kmod linux-firmware
	put "$HERE/files" files
	reload
	systemctl -q enable pixel8-firmware pixel8-thermal pixel8-panel-glow
	systemctl -q restart pixel8-thermal || true	# now already, as the phone gets warm while it builds the rest
	systemctl -q --global enable pixel8-speaker-rotate
	say "files: done"
}

graphics() {
	mesa
	# Programs with GTK 4 crash without this, see graphics/build.sh. The phone works without it too, so no reason to stop
	need gcc meson ninja-build pkgconf-pkg-config git-core bison flex xz python3-mako python3-packaging python3-pyyaml libdrm-devel \
		wayland-devel wayland-protocols-devel expat-devel libX11-devel libXext-devel libXfixes-devel libXrandr-devel libxcb-devel \
		libxshmfence-devel libglvnd-devel zlib-devel libzstd-devel elfutils-libelf-devel
	if "$HERE/graphics/build.sh" "$OPT" "$WORK"; then
		put "$HERE/graphics/mesa-egl" mesa-egl
	else
		say "graphics: without the fix for programs with GTK 4. Browsers may crash when they change to the full screen"
	fi
	video
	say "graphics: done"
}

# GStreamer before 1.28.8 has a fault with VP9 on the video chip
video() {
	version=
	if have rpm; then version=$(rpm -q --qf '%{version}' gstreamer1 2>/dev/null) || version=; fi
	if have dpkg-query; then version=$(dpkg-query -W -f '${Version}' libgstreamer1.0-0 2>/dev/null) || version=; fi
	case $version in
	1.[0-9].* | 1.1[0-9].* | 1.2[0-7].* | 1.28.[0-7] | 1.28.[0-7][!0-9]*) put "$HERE/video" video ;;
	*) if [ -e "$STATE/video.files" ]; then undo_part video; fi ;;
	esac
}

# The graphics chip needs Mesa 26.3
mesa() {
	version=
	if have rpm; then version=$(rpm -q --qf '%{version}' mesa-dri-drivers 2>/dev/null) || version=; fi
	if have dpkg-query; then version=$(dpkg-query -W -f '${Version}' libgl1-mesa-dri 2>/dev/null) || version=; fi
	case $version in
	"") say "graphics: the version of Mesa is not known here. It has to be 26.3 or newer"; return 0 ;;
	2[0-5].* | 26.[0-2].*) ;;
	*) say "graphics: Mesa $version is new enough"; return 0 ;;
	esac
	# shellcheck source=/dev/null
	which=$(. /etc/os-release; echo "${ID:-}-${VERSION_ID:-}")
	if [ ! -d "$HERE/graphics/$which" ]; then
		say "graphics: Mesa $version is too old, it has to be 26.3 or newer. There is no help for $which here"
		return 0
	fi
	put "$HERE/graphics/$which" graphics
	apt-get -q update > /dev/null || stop "the lists of the packages could not be fetched"
	# First only pretend: if anything else would change, take it back
	plan=$(apt-get -s dist-upgrade | sed -n 's/^\(Inst\|Remv\) \([^ ]*\) .*(\([^ ]*\) .*/\2 \3/p')
	if echo "$plan" | grep -v ' 26\.3\.' | grep -q .; then
		say "graphics: first bring the system up to date with apt full-upgrade, then run this again. Nothing was changed"
		while read -r f; do take "$f"; done < "$STATE/graphics.files"
		rm -f "$STATE/graphics.files"
		apt-get -q update > /dev/null || true
		return 0
	fi
	DEBIAN_FRONTEND=noninteractive apt-get -y -q dist-upgrade < /dev/null || stop "Mesa could not be installed"
	say "graphics: Mesa $(dpkg-query -W -f '${Version}' libgl1-mesa-dri)"
}

modem() {
	[ -s "$STATE/files.files" ] || files	# the modem gets its firmware from there
	[ -e "$STATE/modemmanager" ] || { mkdir -p "$STATE"; systemctl is-enabled ModemManager > "$STATE/modemmanager" 2>/dev/null || true; }
	need ModemManager NetworkManager-wwan python3-gobject iproute gcc meson ninja-build cargo rust gettext libxslt pkgconf-pkg-config \
		glib2-devel libgudev-devel polkit-devel systemd-devel dbus-devel sqlite-devel
	"$HERE/modem/build.sh" "$OPT" "$WORK"
	put "$HERE/modem/files" modem
	reload
	systemd-tmpfiles --create exynos-modem.conf
	systemctl -q enable exynos-modem pixel8-modem sit-proxy ModemManager
	systemctl -q --global enable pixel8-call-audio
	say "modem: done"
}

camera() {
	need pipewire pipewire-plugin-libcamera git-core gcc gcc-c++ meson ninja-build pkgconf-pkg-config python3-jinja2 python3-ply python3-pyyaml \
		openssl gnutls-devel libyaml-devel libevent-devel systemd-devel dbus-devel glib2-devel
	# shellcheck disable=SC2046 # one word for each package
	need $("$HERE/camera/build.sh" needs)
	"$HERE/camera/build.sh" "$OPT" "$WORK"
	# For the linker, or only for PipeWire if there is no library for this distribution
	if [ -e "$OPT/lib/camera" ]; then put "$HERE/camera/files" camera; else put "$HERE/camera/plugin" camera; fi
	reload
	udevadm trigger --subsystem-match=dma_heap
	say "camera: done"
}

waydroid() {
	need waydroid
	install -D -m 755 "$HERE/waydroid/waydroid-setup" /usr/local/bin/waydroid-setup
	say "waydroid: now run waydroid-setup as the user of the desktop, without sudo. waydroid-setup --undo takes it out again"
}

undo() {
	# No loud speakers without the calibration and the protection: not now, and not by the level that the sound system saved
	rm -f /usr/lib/udev/rules.d/99-pixel8-speaker.rules
	udevadm control --reload
	if have amixer; then
		for name in "Analog PCM Volume" "R Analog PCM Volume"; do amixer -q -c aocaudio cset name="$name" 0 2>/dev/null || true; done
	fi
	quiet_state /var/lib/alsa/asound.state
	for unit in pixel8-firmware pixel8-thermal pixel8-panel-glow exynos-modem pixel8-modem sit-proxy; do
		systemctl -q disable $unit 2>/dev/null || true
	done
	for unit in pixel8-speaker-rotate pixel8-call-audio; do systemctl -q --global disable $unit 2>/dev/null || true; done
	if [ "$(cat "$STATE/modemmanager" 2>/dev/null)" = disabled ]; then systemctl -q disable ModemManager || true; fi
	rm -f "$STATE/modemmanager"
	undo_files
	rm -rf /opt/pixel8
	reload
	say "taken out. These stay: the firmware and the calibration, which the kernel needs (/lib/firmware, /var/lib/pixel8),"
	say "the settings that the modem saved (/var/lib/exynos-modem), and the packages that were installed"
}

# quiet_state FILE: the level of the speakers in the saved state of the mixer. alsactl cannot save it again, as it stops at
# a control that only the driver may read
quiet_state() {
	[ -e "$R$1" ] || return 0
	sed "/name 'R* *Analog PCM Volume'/,/value/s/value [0-9][0-9]*/value 0/" "$R$1" > "$R$1.part"
	cat "$R$1.part" > "$R$1"
	rm -f "$R$1.part"
}

undo_files() {
	for part in files graphics mesa-egl video modem camera; do undo_part $part; done
}

undo_part() {
	[ -e "$STATE/$1.files" ] || return 0
	while read -r f; do take "$f"; done < "$STATE/$1.files"
	mv "$STATE/$1.files" "$STATE/undone"
	forget "$STATE/undone"
}

# ---- what is there ----

# The plugin of the distribution's PipeWire stands for all programs here: the linker has to give it our library. And the
# distribution must still have the same release, otherwise this needs "install.sh camera" again
cameras_for_all() {
	ldd "$(find /usr/lib /usr/lib64 -name libspa-libcamera.so 2>/dev/null | head -n 1)" | grep '=> /opt/pixel8/lib/camera/libcamera\.so' || return 1
	release=$(find /opt/pixel8/lib/camera -name 'libcamera.so.*.*.*')
	find /usr/lib /usr/lib64 -name "${release##*/}" 2>/dev/null | grep .
}

# ask NAME TEST
ask() { if eval "$2" >/dev/null 2>&1; then echo "ok       $1"; else echo "MISSING  $1"; fi; }

check() {
	ask 'kernel: graphics' 'ls /dev/dri/renderD*'
	ask 'kernel: screen' 'ls /sys/class/backlight/19440000.dsi.0'
	ask 'firmware of this phone' 'ls /lib/firmware/google/*/aoc.bin* /var/lib/pixel8/firmware/google/*/aoc.bin* 2>/dev/null | grep .'
	ask 'calibration of the speakers' '[ -s /var/lib/pixel8/speaker.cal ]'
	ask 'sound card' 'grep aocaudio /proc/asound/cards'
	ask 'other partitions are protected' '[ "$(blockdev --getro /dev/disk/by-partlabel/persist)" = 1 ] && [ "$(blockdev --getro /dev/disk/by-partlabel/linux)" = 0 ]'
	ask 'heat and charging' 'systemctl is-active pixel8-thermal'
	ask 'light sensor' 'systemctl is-active pixel8-panel-glow'
	ask 'sleep that lets calls through' 'systemctl show -p ExecStart systemd-suspend.service | grep pixel8/suspend'
	ask 'programs of the modem' '[ -x /opt/pixel8/sbin/ModemManager ] && systemctl is-active exynos-modem sit-proxy'
	ask 'modem' 'systemctl is-active ModemManager && mmcli -L | grep Modem/'
	ask 'calls over LTE' 'ls /lib/firmware/samsung/s5300/carrierconfig/ims.db /var/lib/pixel8/firmware/samsung/s5300/carrierconfig/ims.db 2>/dev/null | grep .'
	cam=/opt/pixel8/lib/camera/bin/cam
	[ -x $cam ] || cam=/opt/pixel8/bin/cam
	ask 'three cameras' '[ "$(timeout 20 $cam -l 2>/dev/null | grep -c "^[0-9]:")" = 3 ]'
	ask 'cameras for all programs, not only with PipeWire' cameras_for_all
	systemctl --failed --no-legend --plain | sed 's/ .*//; s/^/FAILED   /'
}

# ---- start ----

main() {
	the_phone
	case ${1:-} in
	check | undo)
		[ $# = 1 ] || stop "$1 stands alone"
		"$1"
		[ "$1" = check ] || say "please restart the phone now"
		return
		;;
	esac
	[ $# -gt 0 ] || set -- files graphics modem camera
	for part in "$@"; do
		case $part in files | graphics | modem | camera | waydroid) ;; *) stop "unknown word: $part. They are at the start of install.sh" ;; esac
	done
	need curl tar gzip diffutils findutils
	WORK=$(mktemp -d /var/tmp/pixel8-setup.XXXXXX)
	trap 'rm -rf "${WORK:?}"' EXIT
	trap 'exit 1' INT TERM HUP
	# The files next to this script, if it was started from a copy of the repository. Through the pipe $0 is only "sh", and
	# what is in the current folder is nobody's business
	HERE=
	case $0 in install.sh | */install.sh) HERE=$(cd "$(dirname "$0")" && pwd) ;; esac
	if [ -z "$HERE" ] || [ ! -e "$HERE/modem/build.sh" ]; then
		say "fetching $REPO ($REF)"
		HERE=$WORK/repo
		mkdir "$HERE"
		curl -fsSL "https://codeload.github.com/$REPO/tar.gz/$REF" | tar -xzf - -C "$HERE" --strip-components=1 || stop "the repository could not be fetched"
	fi
	for part in "$@"; do "$part"; done
	install -D -m 755 "$HERE/install.sh" "$OPT/bin/pixel8-setup"
	say "please restart the phone now"
}

# In one piece at the end, so that nothing runs if the download breaks off
[ -n "$R" ] || main "$@"
