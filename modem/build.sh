#!/bin/sh
# build.sh TO WORK: build the programs for the modem from source and put them into the folder TO
#
#   exynos-modem            answers what the modem asks the phone for: files, settings, clock
#   sit-proxy               shares the control channel of the modem between programs
#   carrier-settings-tool   makes the settings for calls over LTE from those of Android on the phone
#   ModemManager            with the plugin for this modem, which is not in the official one yet
set -eu
TO=${1:?} WORK=${2:?}
TOOLS=ba67b6f063f3de125c8fd8b49784799e6fc24f2e	# ETCHDEV/exynos-modem
MM=5fca97d3620bb619a599e20cab634646ceb31b58	# ETCHDEV/ModemManager
JOBS=$(($(nproc) - 1))

fetch() {
	echo "fetching $1 $2"
	mkdir -p "$WORK/$3"
	curl -fsSL "https://codeload.github.com/$1/tar.gz/$2" | tar -xzf - -C "$WORK/$3" --strip-components=1
}
run() { echo "$1"; shift; "$@" > "$WORK/log" 2>&1 || { tail -n 30 "$WORK/log" >&2; exit 1; }; }

for p in curl tar cargo meson ninja pkg-config; do
	command -v $p >/dev/null || { echo "$p is missing" >&2; exit 1; }
done

fetch ETCHDEV/exynos-modem $TOOLS tools
cd "$WORK/tools"
mv .cargo cargo-of-others 2>/dev/null || true	# settings for building on another computer
export CARGO_HOME="$WORK/cargo" CARGO_NET_RETRY=5
run "building the programs of the modem" nice cargo build --release --locked -j $JOBS --features sit-proxy/polkit \
	-p exynos-modem -p sit-proxy -p samsung-sit-ffi -p carrier-settings

# The plugin takes its library from here
ffi=$WORK/ffi
mkdir -p "$ffi/lib/pkgconfig" "$ffi/include"
cp target/release/libsamsung_sit_ffi.a "$ffi/lib/"
cp crates/samsung-sit-ffi/include/samsung_sit_ffi.h "$ffi/include/"
sed -e "s|@prefix@|$ffi|" -e 's|@version@|0.1.0|' -e '/^Libs:/s/$/ -lsqlite3 -lm/' \
	crates/samsung-sit-ffi/samsung-sit-ffi.pc.in > "$ffi/lib/pkgconfig/samsung-sit-ffi.pc"

fetch ETCHDEV/ModemManager $MM mm
cd "$WORK/mm"
export PKG_CONFIG_PATH="$ffi/lib/pkgconfig" LDFLAGS="-Wl,-rpath,$TO/lib"
run "preparing ModemManager" meson setup output --prefix="$TO" --libdir=lib --sbindir=sbin --sysconfdir=/etc --localstatedir=/var \
	--buildtype=release -Dsystemdsystemunitdir="$TO/unused" -Ddbus_policy_dir="$TO/unused" -Dudevdir="$TO/unused" \
	-Dplugin_samsung_sit=enabled -Dplugin_foxconn=disabled -Dplugin_qcom_soc=disabled -Dqmi=false -Dmbim=false -Dqrtr=false \
	-Dpolkit=permissive -Dsystemd_journal=true -Dsystemd_suspend_resume=true \
	-Dgtk_doc=false -Dvapi=false -Dintrospection=false -Dman=false -Dtests=false -Dexamples=false -Dbash_completion=false
# Only the service and the plugin: mmcli, the rules and the policies are those of the distribution
run "building ModemManager" nice ninja -C output -j $JOBS src/ModemManager src/plugins/libmm-plugin-samsung-sit.so

mkdir -p "$TO/bin" "$TO/sbin" "$TO/lib/ModemManager"
install -m 755 output/src/ModemManager "$TO/sbin/"
install -m 755 output/src/plugins/libmm-plugin-samsung-sit.so "$TO/lib/ModemManager/"
install -m 755 output/libmm-glib/libmm-glib.so.0 "$TO/lib/"
for p in exynos-modem sit-proxy carrier-settings-tool; do install -m 755 "$WORK/tools/target/release/$p" "$TO/bin/"; done
! command -v restorecon >/dev/null || restorecon -R "$TO"
