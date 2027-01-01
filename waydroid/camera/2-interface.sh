#!/bin/bash
# 2. the C++ code of Android's camera interface, made by aidl from the build tools 33.0.2 (AIDL: path of that program)
# W: folder with the sources, see README.md. ANDROID_NDK: folder of the Android NDK r30
set -uo pipefail
W=$(cd "${W:?}" && pwd); TC=$(ls -d "${ANDROID_NDK:?}"/toolchains/llvm/prebuilt/* | head -1); B=$TC/bin; MAP="-ffile-prefix-map=$W=."; HERE=$(cd "$(dirname "$0")" && pwd); mkdir -p "$W/b" "$W/log"
A=${AIDL:?}; cd "$W/aidl-src" || exit 1; rm -rf "$W/gen" "$W/b/aidl"; mkdir -p "$W/gen/src" "$W/gen/include" "$W/b/aidl" "$W/dep/lib"
parts="common common/fmq graphics/common camera/common camera/metadata camera/device camera/provider"; I=; for d in $parts; do I="$I -I $d/aidl"; done
for d in $parts; do $A --lang=ndk --structured --stability=vintf --min_sdk_version=33 $I -o "$W/gen/src" -h "$W/gen/include" $(find "$d/aidl/android" -name '*.aidl') || exit 1; done
cd "$W/gen/src" || exit 1
{
	find . -name '*.cpp' | grep -v /metadata/
	find . -name SensorPixelMode.cpp -o -name RequestAvailableDynamicRangeProfilesMap.cpp -o -name ScalerAvailableStreamUseCases.cpp
} | sed 's,^\./,,' > "$W/b/aidl/list"
export W B MAP; one() { "$B/aarch64-linux-android33-clang++" -std=c++20 -O2 -fPIC $MAP -DBINDER_STABILITY_SUPPORT -Wno-deprecated-declarations -Wno-deprecated-anon-enum-enum-conversion -I"$W/ndkcpp" -I"$W/gen/include" -c "$1" -o "$W/b/aidl/$(echo "$1" | tr / _).o"; }; export -f one
xargs -P 6 -n 1 bash -c 'one "$0"' < "$W/b/aidl/list" || exit 1
rm -f "$W/dep/lib/libcamaidl.a"; "$B/llvm-ar" rcs "$W/dep/lib/libcamaidl.a" "$W"/b/aidl/*.o; echo "interface: $(ls "$W"/b/aidl/*.o | wc -l) files"
