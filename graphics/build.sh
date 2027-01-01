#!/bin/sh
# build.sh TO WORK: build the part of Mesa again that ended browsers and other programs with GTK 4 on this graphics chip
#
# The program asks Mesa to share a picture. For a picture that was not made to be shared, the driver refuses, but Mesa says
# that it went well and gives a number that is no file. See egl-export-failed.patch. The rest of Mesa stays the one of the
# distribution: this is only libEGL_mesa, and if it does not fit any more after an update, the one of the distribution is used
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
TO=${1:?} WORK=${2:?}
JOBS=$(($(nproc) - 1))

run() { echo "$1"; shift; "$@" > "$WORK/log" 2>&1 || { tail -n 30 "$WORK/log" >&2; exit 1; }; }

# It has to fit the Mesa that is installed to the letter, like libgallium-26.3.2-2ubuntu1.so
gallium=$(ldconfig -p | sed -n 's/.*=> \(.*libgallium-.*\.so\)$/\1/p' | head -n 1)
[ -n "$gallium" ] || gallium=$(ls /usr/lib/aarch64-linux-gnu/libgallium-*.so /usr/lib64/libgallium-*.so 2>/dev/null | head -n 1)
full=$(echo "$gallium" | sed -n 's/.*libgallium-\(.*\)\.so$/\1/p')
base=$(echo "$full" | sed 's/^\([0-9.]*\).*/\1/')
[ -n "$base" ] || { echo "the version of Mesa is not known" >&2; exit 1; }

echo "fetching Mesa $base"
mkdir -p "$WORK/mesa"
curl -fsSL "https://archive.mesa3d.org/mesa-$base.tar.xz" | tar -xJf - -C "$WORK/mesa" --strip-components=1
cd "$WORK/mesa"
if ! git apply --check "$HERE/egl-export-failed.patch" 2>/dev/null; then
	echo "this Mesa does not need the patch, or is too different"
	exit 3
fi
git apply "$HERE/egl-export-failed.patch"
echo "$full" > VERSION
run "preparing Mesa" meson setup build --prefix=/usr --buildtype=release -Db_ndebug=true -Dplatforms=x11,wayland -Dglvnd=enabled -Degl=enabled \
	-Dgbm=enabled -Dglx=disabled -Dgallium-drivers=softpipe -Dvulkan-drivers= -Dllvm=disabled -Dgallium-va=disabled -Dvideo-codecs= -Dbuild-tests=false
run "building the part of Mesa" nice ninja -C build -j $JOBS src/egl/libEGL_mesa.so.0.0.0
mkdir -p "$TO/lib/mesa"
# As meson does it when it installs: without the path to the folder of the build
DESTDIR="$WORK/root" meson install -C build --no-rebuild --only-changed > "$WORK/log" 2>&1 || true
if [ -n "$(find "$WORK/root" -name 'libEGL_mesa.so.0.0.0' 2>/dev/null)" ]; then
	install -m 755 "$(find "$WORK/root" -name 'libEGL_mesa.so.0.0.0')" "$TO/lib/mesa/libEGL_mesa.so.0"
else
	install -m 755 build/src/egl/libEGL_mesa.so.0.0.0 "$TO/lib/mesa/libEGL_mesa.so.0"
fi
! command -v restorecon >/dev/null || restorecon -R "$TO"
