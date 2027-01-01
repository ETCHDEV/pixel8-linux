#!/bin/sh
# build.sh TO WORK: build libcamera for the cameras of this phone, and the plugin with which PipeWire gives them to apps
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
TO=${1:?} WORK=${2:?}
LIBCAMERA=e70da9c0b78c569f5d080d35b9f9d9fe24c7a233	# Trijal08/libcamera, knows the camera blocks of the Tensor chips
JOBS=$(($(nproc) - 1))

fetch() {
	echo "fetching $2"
	mkdir -p "$WORK/$2"
	curl -fsSL "$1" | tar -xzf - -C "$WORK/$2" --strip-components=1
}
run() { echo "$1"; shift; "$@" > "$WORK/log" 2>&1 || { tail -n 30 "$WORK/log" >&2; exit 1; }; }

for p in curl tar git meson ninja pkg-config pipewire; do
	command -v $p >/dev/null || { echo "$p is missing" >&2; exit 1; }
done

fetch "https://codeload.github.com/Trijal08/libcamera/tar.gz/$LIBCAMERA" libcamera
cd "$WORK/libcamera"
# The front and the ultrawide camera, which it does not know yet
git apply "$HERE/pixel8.patch"
export LDFLAGS="-Wl,-rpath,$TO/lib"
run "preparing libcamera" meson setup build --prefix="$TO" --libdir=lib --buildtype=release -Dpipelines=exynos-becore -Dipas=exynos-becore \
	-Dcam=enabled -Dqcam=disabled -Dgstreamer=enabled -Dv4l2=enabled -Dpycamera=disabled -Dlc-compliance=disabled \
	-Ddocumentation=disabled -Dtest=false -Dtracing=disabled -Dwerror=false
run "building libcamera" nice ninja -C build -j $JOBS
run "installing libcamera" meson install -C build --no-rebuild

# The plugin has to fit the PipeWire that is installed, so this version is not fixed here
version=$(pipewire --version | sed -n 's/^Linked with libpipewire //p')
[ -n "$version" ] || { echo "the version of PipeWire is not known" >&2; exit 1; }
fetch "https://gitlab.freedesktop.org/pipewire/pipewire/-/archive/$version/pipewire-$version.tar.gz" pipewire
cd "$WORK/pipewire"
# The newer libcamera has other names for these
sed -i -E 's/properties::CameraLocation(Front|Back|External)/properties::Location\1/' spa/plugins/libcamera/*.cpp
if grep -q 'libcamera::Span<' spa/plugins/libcamera/*.cpp; then
	sed -i 's/libcamera::Span</std::span</; 1i #include <span>' spa/plugins/libcamera/libcamera-source.cpp
fi
export PKG_CONFIG_PATH="$TO/lib/pkgconfig"
run "preparing the plugin of PipeWire" meson setup build --prefix="$TO" --libdir=lib --buildtype=release -Dauto_features=disabled \
	-Dspa-plugins=enabled -Dlibcamera=enabled -Dsession-managers= -Dexamples=disabled -Dtests=disabled -Dman=disabled -Ddocs=disabled
run "building the plugin of PipeWire" nice ninja -C build -j $JOBS spa/plugins/libcamera/libspa-libcamera.so
install -D -m 755 build/spa/plugins/libcamera/libspa-libcamera.so "$TO/lib/spa-0.2/libcamera/libspa-libcamera.so"
! command -v restorecon >/dev/null || restorecon -R "$TO"
