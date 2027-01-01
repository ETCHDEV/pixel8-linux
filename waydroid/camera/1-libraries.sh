#!/bin/bash
# 1. the libraries that libcamera and the provider need, for Android
# W: folder with the sources, see README.md. ANDROID_NDK: folder of the Android NDK r30
set -uo pipefail
W=$(cd "${W:?}" && pwd); TC=$(ls -d "${ANDROID_NDK:?}"/toolchains/llvm/prebuilt/* | head -1); B=$TC/bin; MAP="-ffile-prefix-map=$W=."; HERE=$(cd "$(dirname "$0")" && pwd); mkdir -p "$W/b" "$W/log"
D=$W/dep; mkdir -p $D $W/b $W/log
A="-GNinja -DCMAKE_TOOLCHAIN_FILE=$ANDROID_NDK/build/cmake/android.toolchain.cmake -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=33 -DANDROID_STL=c++_static -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=$D -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DCMAKE_C_FLAGS=$MAP -DCMAKE_CXX_FLAGS=$MAP"
( cmake $A -S $W/src/libjpeg-turbo -B $W/b/jpeg -DENABLE_SHARED=OFF -DWITH_TURBOJPEG=OFF -DWITH_TOOLS=OFF -DWITH_TESTS=OFF && ninja -C $W/b/jpeg install ) > $W/log/jpeg 2>&1; echo "jpeg $?" &
( mkdir -p $W/b/yaml && cd $W/b/yaml && CC=$B/aarch64-linux-android33-clang AR=$B/llvm-ar RANLIB=$B/llvm-ranlib CFLAGS="-O2 -fPIC $MAP" $W/src/libyaml/configure --host=aarch64-linux-android --prefix=$D --disable-shared --enable-static --with-pic && make -j4 install ) > $W/log/yaml 2>&1; echo "yaml $?" &
( cmake $A -S $W/src/libyuv -B $W/b/yuv -DUNIT_TEST=OFF -DCMAKE_DISABLE_FIND_PACKAGE_JPEG=ON -DCMAKE_POLICY_VERSION_MINIMUM=3.5 && ninja -C $W/b/yuv yuv && mkdir -p $D/lib $D/include && cp $W/b/yuv/libyuv.a $D/lib/ && cp -R $W/src/libyuv/include/libyuv $W/src/libyuv/include/libyuv.h $D/include/ ) > $W/log/yuv 2>&1; echo "yuv $?" &
( mkdir -p $W/b/exif && cd $W/b/exif && CC=$B/aarch64-linux-android33-clang AR=$B/llvm-ar RANLIB=$B/llvm-ranlib CFLAGS="-O2 -fPIC $MAP" $W/src/libexif/configure --host=aarch64-linux-android --prefix=$D --disable-shared --enable-static --with-pic --disable-nls --disable-docs && make -j4 install ) > $W/log/exif 2>&1; echo "exif $?" &
wait; ls $D/lib $D/lib/pkgconfig
