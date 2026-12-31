#!/bin/bash
# 4. the camera provider, and the package for waydroid-setup
# W: folder with the sources, see README.md. ANDROID_NDK: folder of the Android NDK r30
set -uo pipefail
W=$(cd "${W:?}" && pwd); TC=$(ls -d "${ANDROID_NDK:?}"/toolchains/llvm/prebuilt/* | head -1); B=$TC/bin; MAP="-ffile-prefix-map=$W=."; HERE=$(cd "$(dirname "$0")" && pwd); mkdir -p "$W/b" "$W/log"
L=$W/libcamera; P=$HERE/provider; O=$W/b/prov; N=android.hardware.camera.provider-service.libcamera; rm -rf "$O"; mkdir -p "$O" "$W/stub"
# the libbinder_ndk of the NDK lacks what a service needs, so link against names only
{ "$B/llvm-nm" -D --defined-only "$TC/sysroot/usr/lib/aarch64-linux-android/33/libbinder_ndk.so" | awk '{print $NF}' | sed 's/@.*//' | grep -E '^A[A-Z]'
  printf '%s\n' AServiceManager_addService AIBinder_markVintfStability ABinderProcess_startThreadPool ABinderProcess_setThreadPoolMaxThreadCount ABinderProcess_joinThreadPool AStatus_getDescription AStatus_deleteDescription
} | sort -u | sed 's/.*/void &(void) {}/' > "$W/stub/b.c"
"$B/aarch64-linux-android33-clang" -shared -nostdlib -Wl,-soname,libbinder_ndk.so -o "$W/stub/libbinder_ndk.so" "$W/stub/b.c" || exit 1
I="-I$P -I$W/ndkcpp -I$W/gen/include -I$W/out/vendor/include/libcamera -I$L/include -I$W/b/lc/include -I$W/dep/include -I$L/src/android -I$L/include/android/metadata -I$L/include/android/hardware/libhardware/include -I$L/include/android/system/core/include"
F="-O2 -fPIE $MAP -ffile-prefix-map=$HERE=. -Wall -Wextra -Wno-unused-parameter -Wno-missing-field-initializers -Wno-deprecated-declarations -DBINDER_STABILITY_SUPPORT ${EXTRA:-}"
for f in gralloc jpeg info session main; do "$B/aarch64-linux-android33-clang++" -std=c++20 $F $I -c "$P/$f.cpp" -o "$O/$f.o" & done
for f in camera_metadata jpeg/exif; do "$B/aarch64-linux-android33-clang++" -std=c++20 $F $I -DLIBCAMERA_BASE_PRIVATE -c "$L/src/android/$f.cpp" -o "$O/l-$(basename $f).o" & done
"$B/aarch64-linux-android33-clang" -w $F $I -c "$L/src/android/metadata/camera_metadata.c" -o "$O/meta.o" & wait
V=$W/pack/vendor; rm -rf "$W/pack"; mkdir -p "$V/bin/hw" "$V/lib64/libcamera/ipa" "$V/share"; cp -R "$HERE/files/etc" "$V/"; cp -R "$W/out/vendor/share/libcamera" "$V/share/"
"$B/aarch64-linux-android33-clang++" -pie -s -Wl,--gc-sections -o "$V/bin/hw/$N" "$O"/*.o -L"$W/stub" -L"$W/out/vendor/lib64" -L"$W/dep/lib" -lcamaidl -lcamera -lcamera-base -ljpeg -lexif -lyuv -lbinder_ndk -llog || exit 1
for f in libcamera.so libcamera-base.so libc++_shared.so libcamera/ipa/ipa_exynos_becore.so; do "$B/llvm-strip" -o "$V/lib64/$f" "$W/out/vendor/lib64/$f"; done
(cd "$V" && find . -type f ! -name '._*' ! -name .DS_Store | sed 's,^\./,,' | sort > ../files); echo "libcamera 0.8.0 for Tensor phones, camera service for Android 13" > "$W/pack/VERSION"
X=; if [ "$(uname)" = Darwin ]; then X=--no-xattrs; export COPYFILE_DISABLE=1; fi
tar $X --uid 0 --gid 0 -czf "$W/camera-0.8.0-android13-arm64.tgz" -C "$W/pack" files VERSION vendor 2>/dev/null || tar --owner 0 --group 0 -czf "$W/camera-0.8.0-android13-arm64.tgz" -C "$W/pack" files VERSION vendor
echo "$W/camera-0.8.0-android13-arm64.tgz: $(wc -l < "$W/pack/files") files"
