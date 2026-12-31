#!/bin/bash
# 3. libcamera for Android. Needs meson, ninja, pkg-config, and python3 with jinja2, ply and pyyaml
# W: folder with the sources, see README.md. ANDROID_NDK: folder of the Android NDK r30
set -uo pipefail
W=$(cd "${W:?}" && pwd); TC=$(ls -d "${ANDROID_NDK:?}"/toolchains/llvm/prebuilt/* | head -1); B=$TC/bin; MAP="-ffile-prefix-map=$W=."; HERE=$(cd "$(dirname "$0")" && pwd); mkdir -p "$W/b" "$W/log"
cat > "$W/cross.ini" <<X
[binaries]
ar = '$B/llvm-ar'
c = ['$B/aarch64-linux-android33-clang']
cpp = ['$B/aarch64-linux-android33-clang++']
c_ld = 'lld'
cpp_ld = 'lld'
strip = '$B/llvm-strip'
pkg-config = '$(command -v pkg-config)'
cmake = 'false'
[properties]
pkg_config_libdir = '$W/dep/lib/pkgconfig'
[built-in options]
c_args = ['-I$W/dep/include', '$MAP']
cpp_args = ['-I$W/dep/include', '$MAP']
c_link_args = ['-L$W/dep/lib']
cpp_link_args = ['-L$W/dep/lib']
[host_machine]
system = 'android'
cpu_family = 'aarch64'
cpu = 'armv8'
endian = 'little'
X
cd "$W/libcamera" || exit 1; rm -rf "$W/b/lc" "$W/out/vendor"
meson setup "$W/b/lc" --cross-file "$W/cross.ini" -Dprefix=/vendor -Dlibdir=lib64 -Dsysconfdir=etc -Dbuildtype=release -Dwerror=false -Dcpp_std=c++20 \
	-Dandroid=enabled -Dandroid_platform=generic -Dpipelines=exynos-becore -Dipas=exynos-becore -Dcam=disabled -Dqcam=disabled -Dgstreamer=disabled \
	-Dpycamera=disabled -Dv4l2=disabled -Dtest=false -Dlc-compliance=disabled -Dtracing=disabled -Dudev=disabled -Ddocumentation=disabled > "$W/log/lc-setup" 2>&1 || { tail -5 "$W/log/lc-setup"; exit 1; }
ninja -C "$W/b/lc" > "$W/log/lc" 2>&1 || { grep -m5 error "$W/log/lc"; exit 1; }
DESTDIR="$W/out" meson install -C "$W/b/lc" --no-rebuild > "$W/log/lc-inst" 2>&1 && cp "$TC/sysroot/usr/lib/aarch64-linux-android/libc++_shared.so" "$W/out/vendor/lib64/" && echo "libcamera is ready"
