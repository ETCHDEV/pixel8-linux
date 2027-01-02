#!/bin/sh
# build.sh TO WORK: the same libcamera that the distribution has, with the cameras of this phone in it, into TO/lib/camera.
# The linker finds it there first (files/etc/ld.so.conf.d), so every program has the cameras and nothing is replaced.
# For a release that has no patches here, or if the linker does not read that file, it is a newer libcamera and a plugin
# with which PipeWire gives the cameras to apps.
#
# build.sh needs: what else has to be installed, as the distribution's library uses it. The names are those of Fedora
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
R=${PIXEL8_ROOT:-}	# the pretend phone of the tests
FORK=e70da9c0b78c569f5d080d35b9f9d9fe24c7a233	# Trijal08/libcamera, knows the camera blocks of the Tensor chips
NEWEST=0.8.0	# the release it is made from

# ---- the library of the distribution ----

library=$(ldconfig -p 2>/dev/null | sed -n 's/.* => //p' | grep '/libcamera\.so\.[0-9.]*$' | grep -v '^/opt/pixel8/' | sort -V | tail -n 1)
[ -z "$library" ] || library=$(readlink -f "$library")
release=${library##*/libcamera.so.}

# has WORD: whether the word is in this library or the one that belongs to it
has() { [ -n "$library" ] && cat "$library" "${library%/*}/libcamera-base.so.$release" 2>/dev/null | grep -qa "$1"; }

# The linker reads the folder that our file goes to
linker() { grep -qs '^include.*ld\.so\.conf\.d/\*\.conf' "$R/etc/ld.so.conf"; }

if [ "$1" = needs ]; then
	for p in libpisp.so:libpisp-devel libyuv.so:libyuv-devel liblttng-ust.so:lttng-ust-devel libdw.so:elfutils-devel \
		libunwind.so:libunwind-devel libEGL.so:libglvnd-devel PipelineHandlerVirtual:libjpeg-turbo-devel; do
		if has "${p%:*}"; then echo "${p#*:}"; fi
	done
	exit
fi

TO=${1:?} WORK=${2:?}
JOBS=$(($(nproc) - 1))

# ---- tools ----

fetch() {
	echo "fetching $2"
	mkdir -p "$WORK/$2"
	curl -fsSL "$1" | tar -xzf - -C "$WORK/$2" --strip-components=1
}
run() { echo "$1"; shift; "$@" > "$WORK/log" 2>&1 || { tail -n 30 "$WORK/log" >&2; exit 1; }; }

for p in curl tar git meson ninja pkg-config pipewire; do
	command -v $p >/dev/null || { echo "$p is missing" >&2; exit 1; }
done

# ---- the source ----

# The source of the package with its patches, as they can add controls, and the numbers of the controls are in every app
debian_source() {
	package=$(dpkg -S "$library" 2>/dev/null | sed -n '1s/: .*//p')
	[ -n "$package" ] || return 1
	package=$(dpkg-query -W -f '${source:Package}=${source:Version}' "$package")
	mkdir -p "$WORK/apt/parts" "$WORK/apt/lists/partial" "$WORK/apt/cache/archives/partial" "$WORK/source"
	for f in /etc/apt/sources.list /etc/apt/sources.list.d/*; do
		[ -e "$f" ] || continue
		case $f in
		*.sources) sed 's/^Types:.*/Types: deb-src/' "$f" ;;
		*.list) sed -n 's/^deb /deb-src /p' "$f" ;;
		*) continue ;;
		esac > "$WORK/apt/parts/${f##*/}"
	done
	set -- -q -o Dir::Etc::SourceList=/dev/null -o Dir::Etc::SourceParts="$WORK/apt/parts" \
		-o Dir::State::Lists="$WORK/apt/lists" -o Dir::Cache="$WORK/apt/cache"
	echo "fetching the source of $package"
	(cd "$WORK/apt" && apt-get "$@" update && apt-get "$@" source --download-only "$package") > "$WORK/log" 2>&1 || return 1
	tar -xf "$WORK"/apt/*.orig.tar.?z -C "$WORK/source" --strip-components=1 || return 1
	tar -xf "$WORK"/apt/*.debian.tar.?z -C "$WORK/source" || return 1
	cd "$WORK/source"
	for p in $(sed 's/[ #].*//' debian/patches/series 2>/dev/null); do git apply "debian/patches/$p" || return 1; done
}

# source_of RELEASE: libcamera with the cameras of the Tensor chips
source_of() {
	cd "$WORK"
	fetch "https://codeload.github.com/Trijal08/libcamera/tar.gz/$FORK" fork
	if [ "$1" != "$release" ] || ! command -v dpkg >/dev/null || ! debian_source; then
		rm -rf "$WORK/source"
		fetch "https://gitlab.freedesktop.org/camera/libcamera/-/archive/v$1/libcamera-v$1.tar.gz" source
	fi
	# What belongs to these chips alone is the same for every release. The patches are what differs
	cd "$WORK/fork"
	tar -cf "$WORK/new.tar" src/ipa/exynos-becore src/libcamera/pipeline/exynos-becore src/libcamera/control_ids_exynos_becore.yaml \
		src/libcamera/converter/converter_exynos_gdc.cpp include/libcamera/internal/converter/converter_exynos_gdc.h \
		include/libcamera/ipa/exynos-becore.mojom include/linux/exynos-gdc.h include/linux/media/samsung
	cd "$WORK/source"
	tar -xf "$WORK/new.tar"
	git apply "$HERE"/patches/all/*.patch "$HERE/patches/$1"/*.patch
}

# ---- in the place of the distribution's library ----

# The same pipelines and options as the library of the distribution, so that no other camera is lost
pipelines() {
	list=exynos-becore
	for p in imx8-isi:PipelineHandlerISI ipu3:PipelineHandlerIPU3 mali-c55:PipelineHandlerMaliC55 rkisp1:PipelineHandlerRkISP1 \
		rpi/pisp:PipelineHandlerPiSP rpi/vc4:PipelineHandlerVc4 simple:SimplePipelineHandler uvcvideo:PipelineHandlerUVC \
		vimc:PipelineHandlerVimc virtual:PipelineHandlerVirtual; do
		if has "${p#*:}"; then list=$list,${p%:*}; fi
	done
	echo "$list"
}

# as OPTION LIBRARY: the option as the distribution has it
as() { if has "$2"; then echo "-D$1=enabled"; else echo "-D$1=disabled"; fi; }

same() {
	source_of "$release"
	# shellcheck disable=SC2046 # one word for each option
	run "preparing libcamera $release" meson setup build --prefix="$TO" --libdir=lib/camera --bindir=lib/camera/bin \
		--includedir=lib/camera/include --datadir=lib/camera/share --libexecdir=lib/camera/libexec --sysconfdir=/etc \
		--buildtype=release -Dpipelines="$(pipelines)" $(as tracing liblttng-ust.so) $(as libunwind libunwind.so) \
		-Dcam=enabled -Dqcam=disabled -Dgstreamer=disabled -Dv4l2=disabled -Dpycamera=disabled -Dlc-compliance=disabled \
		-Ddocumentation=disabled -Dtest=false -Dwerror=false
	run "building libcamera $release" nice ninja -C build -j $JOBS
	run "installing libcamera $release" meson install -C build --no-rebuild --destdir "$WORK/new"
	new=$WORK/new$TO/lib/camera
	fits || { why="a libcamera $release with the cameras would not fit the programs of this system"; return 0; }
	# Only what programs need to run, nothing that others would be built with
	rm -rf "$new/include" "$new/pkgconfig" "$new"/libcamera*.so "$TO/lib/camera"
	mkdir -p "$TO/lib"
	mv "$new" "$TO/lib/camera"
}

# What a program needs that was built with the library of the distribution: all symbols, and the same number for each control
fits() {
	for l in libcamera libcamera-base; do
		# Not the weak ones, as a compiler can leave them out and then each program brings its own
		nm -D --defined-only "${library%/*}/$l.so.$release" | sed -n 's/^[0-9a-f]* [^WVu] \(.*9libcamera.*\)/\1/p' | sort > "$WORK/symbols-old"
		nm -D --defined-only "$new/$l.so.$release" | sed 's/^[0-9a-f]* . //' | sort > "$WORK/symbols-new"
		[ -s "$WORK/symbols-old" ] || return 1
		! comm -23 "$WORK/symbols-old" "$WORK/symbols-new" | grep . >&2 || return 1
	done
	cat > "$WORK/numbers.cpp" <<-'END'
		#include <iostream>
		#include <libcamera/libcamera.h>
		int main()
		{
			for (auto *map : { &libcamera::controls::controls, &libcamera::properties::properties })
				for (auto &[number, id] : *map)
					std::cout << number << ' ' << id->name() << ' ' << id->type() << '\n';
		}
	END
	g++ -std=c++20 -w -I"$new/include/libcamera" "$WORK/numbers.cpp" -o "$WORK/numbers" -L"$new" -lcamera -lcamera-base || return 1
	LD_LIBRARY_PATH=${library%/*} "$WORK/numbers" | sort > "$WORK/numbers-old" || return 1
	LD_LIBRARY_PATH=$new "$WORK/numbers" | sort > "$WORK/numbers-new" || return 1
	[ -s "$WORK/numbers-old" ] || return 1
	! comm -23 "$WORK/numbers-old" "$WORK/numbers-new" | grep . >&2
}

# ---- next to the distribution's library, only for PipeWire ----

plugin() {
	source_of $NEWEST
	export LDFLAGS="-Wl,-rpath,$TO/lib"
	run "preparing libcamera" meson setup build --prefix="$TO" --libdir=lib --buildtype=release -Dpipelines=exynos-becore -Dipas=exynos-becore \
		-Dcam=enabled -Dqcam=disabled -Dgstreamer=disabled -Dv4l2=disabled -Dpycamera=disabled -Dlc-compliance=disabled \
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
}

# ---- start ----

# Only the files of the way that was taken stay
old() {
	rm -rf "$TO"/lib/libcamera* "$TO"/lib/pkgconfig/libcamera* "$TO/lib/gstreamer-1.0" "$TO/lib/spa-0.2" "$TO/share/libcamera" \
		"$TO/libexec/libcamera" "$TO/include/libcamera" "$TO/bin/cam"
}

why=
if ! linker; then
	why="the linker of this system does not read /etc/ld.so.conf.d"
elif [ -z "$release" ] || [ ! -d "$HERE/patches/$release" ]; then
	why="there are no patches for libcamera ${release:-of this system} yet"
else
	same
fi
old
if [ -n "$why" ]; then
	echo "$why, so only apps that use PipeWire get the cameras"
	rm -rf "$TO/lib/camera"
	plugin
fi
! command -v restorecon >/dev/null || restorecon -R "$TO"
