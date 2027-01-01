#!/bin/bash
# Builds Mesa for the Android in Waydroid (Android 13, arm64, Mali GPUs) and packs it for waydroid-setup.
#   ANDROID_NDK=/path/to/android-ndk-r30 ./build.sh [WORKDIR]
# Needs: meson, ninja, bison, flex, glslang, LLVM with clang, libclc, SPIRV-Tools and SPIRV-LLVM-Translator of the same LLVM version,
# pkg-config, python3 with mako, pyyaml and packaging. Works on Linux and on macOS.
set -euo pipefail
V=26.3.2 SUM=a517285df253e605b5f5cb3ed600c2b2d44540e32ce46aa118d244bec89b103d
HERE=$(cd "$(dirname "$0")" && pwd); G=$(mkdir -p "${1:-build}" && cd "${1:-build}" && pwd); S=$G/mesa-$V; J=${JOBS:-$(getconf _NPROCESSORS_ONLN)}
TC=$(ls -d "${ANDROID_NDK:?set ANDROID_NDK to the folder of the Android NDK r30}"/toolchains/llvm/prebuilt/*/bin | head -1); [ -x "$TC/aarch64-linux-android33-clang" ]
sha() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -c1-64; }

if [ ! -d "$S" ]; then
	[ -f "$G/mesa.tar.xz" ] || curl -fL -o "$G/mesa.tar.xz" https://archive.mesa3d.org/mesa-$V.tar.xz
	[ "$(sha "$G/mesa.tar.xz")" = $SUM ] || { echo "wrong checksum of mesa.tar.xz" >&2; exit 1; }
	tar -xJf "$G/mesa.tar.xz" -C "$G"
	for p in "$HERE"/patches/*.patch; do patch -d "$S" -p1 < "$p"; done
fi
cd "$S"

# 1. the shader compilers that run on this computer
if [ ! -x "$G/tools/panfrost_compile" ]; then
	rm -rf "$G/b-host"
	meson setup "$G/b-host" -Dbuildtype=release -Dplatforms= -Dgallium-drivers= -Dvulkan-drivers= -Dglx=disabled -Degl=disabled -Dgbm=disabled \
		-Dopengl=false -Dllvm=enabled -Dmesa-clc=enabled -Dinstall-mesa-clc=true -Dtools=panfrost -Dprecomp-compiler=enabled \
		-Dinstall-precomp-compiler=true -Dallow-fallback-for=libdrm
	if [ "$(uname)" = Darwin ]; then	# there is no libdrm for macOS, but its headers are enough here
		meson subprojects download libdrm; mkdir -p "$G/drm"; cp subprojects/libdrm-*/xf86drm*.h subprojects/libdrm-*/include/drm/*.h "$G/drm/"
		CPATH="$G/drm" ninja -k0 -C "$G/b-host" -j"$J" src/compiler/clc/mesa_clc src/compiler/spirv/vtn_bindgen2 src/panfrost/clc/panfrost_compile || true
		# one file needs Linux and is not used by the compilers, so link without its library
		[ -x "$G/b-host/src/panfrost/clc/panfrost_compile" ] || (cd "$G/b-host" && ninja -t commands src/panfrost/clc/panfrost_compile | tail -1 |
			sed 's, src/panfrost/lib/kmod/libpankmod_lib.a,,' | bash)
	else ninja -C "$G/b-host" -j"$J" src/compiler/clc/mesa_clc src/compiler/spirv/vtn_bindgen2 src/panfrost/clc/panfrost_compile; fi
	mkdir -p "$G/tools"; cp "$G"/b-host/src/compiler/clc/mesa_clc "$G"/b-host/src/compiler/spirv/vtn_bindgen2 "$G"/b-host/src/panfrost/clc/panfrost_compile "$G/tools/"
fi

# 2. Mesa for Android
cat > "$G/cross.ini" <<X
[binaries]
ar = '$TC/llvm-ar'
c = ['$TC/aarch64-linux-android33-clang']
cpp = ['$TC/aarch64-linux-android33-clang++', '-fno-exceptions', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables', '--start-no-unused-arguments', '-static-libstdc++', '--end-no-unused-arguments']
c_ld = 'lld'
cpp_ld = 'lld'
strip = '$TC/llvm-strip'
pkg-config = '/usr/bin/false'

[host_machine]
system = 'android'
cpu_family = 'aarch64'
cpu = 'armv8'
endian = 'little'
X
export PATH=$G/tools:$PATH; rm -rf "$G/b-android" "$G/out" "$G/layer"
meson setup "$G/b-android" --cross-file "$G/cross.ini" -Dprefix=/vendor -Dlibdir=lib64 -Dbuildtype=release -Db_ndebug=true -Dstrip=true \
	-Dplatforms=android -Dplatform-sdk-version=33 -Dandroid-stub=true -Dandroid-libbacktrace=disabled \
	-Degl=enabled -Dgbm=enabled -Dglx=disabled -Dopengl=true -Dgles1=enabled -Dgles2=enabled -Dllvm=disabled \
	-Dgallium-drivers=panfrost -Dvulkan-drivers=panfrost -Dgallium-va=disabled -Dvideo-codecs= \
	-Degl-lib-suffix=_mesa -Dgles-lib-suffix=_mesa -Dgbm-backends-path=/vendor/lib64 -Dmesa-clc=system -Dprecomp-compiler=system \
	-Dzstd=disabled -Dexpat=disabled -Dxmlconfig=disabled -Dshader-cache=enabled -Dallow-fallback-for=libdrm --force-fallback-for=libdrm
ninja -C "$G/b-android" -j"$J"; DESTDIR=$G/out meson install -C "$G/b-android" --no-rebuild >/dev/null

# 3. the names and sonames Android looks for
O=$G/out/vendor/lib64 L=$G/layer/vendor/lib64; mkdir -p "$L/egl" "$L/hw"
cp "$O"/libgallium_dri.so "$O"/libgbm_mesa.so "$O"/gbm/dri_gbm.so "$L/"; cp "$O"/libEGL_mesa.so "$O"/libGLESv1_CM_mesa.so "$L/egl/"
relink() {	# library, soname, file
	local t; t=$(ninja -C "$G/b-android" -t targets all | grep -oE "^src/[^ ]*$1:" | tr -d ':' | head -1)
	(cd "$G/b-android" && ninja -t commands "$t" | tail -1 | sed -E "s#-Wl,-soname,$1#-Wl,-soname,$2#; s#-o $t#-o $3#" | bash)
	"$TC/llvm-strip" --strip-unneeded "$3"; "$TC/llvm-readelf" -d "$3" | grep -qF "[$2]"
}
relink libvulkan_panfrost.so vulkan.panfrost.so "$L/hw/vulkan.panfrost.so"
relink libGLESv2_mesa.so libGLESv2.so "$L/egl/libGLESv2_mesa.so"
(cd "$G/layer/vendor" && find lib64 -name '*.so' | LC_ALL=C sort) > "$G/layer/files"
echo "Mesa $V + patches for Android 13 arm64, NDK r30, panfrost and panvk" > "$G/layer/VERSION"
COPYFILE_DISABLE=1 tar -C "$G/layer" -czf "$G/mesa-$V-android13-arm64.tgz" files VERSION vendor
echo "built $G/mesa-$V-android13-arm64.tgz, sha256 $(sha "$G/mesa-$V-android13-arm64.tgz")"
echo "The setup script accepts only the checksum in its line SHA256=."
