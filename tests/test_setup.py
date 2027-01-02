#!/usr/bin/python3
"""Tests of the shell programs that set up firmware, modem and speakers, with a pretend phone in a folder.

python3 tests/test_setup.py, or make check. Needs no phone and no root. SHELLS="dash bash" names the shells to try.
"""
import atexit
import glob
import hashlib
import os
import re
import shutil
import signal
import struct
import subprocess
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = os.environ.get('FILES', HERE + '/../files')
SHELLS = [s for s in os.environ.get('SHELLS', 'sh dash').split() if shutil.which(s)]
GPU = '/lib/firmware/arm/mali/arch11.8/mali_csffw.bin'
MODEM = '/lib/firmware/samsung/s5300'
VAR = '/var/lib/pixel8'

# What the programs would do to the real system. A pretend device starts with the name of the folder in fs/ that is on it
TOOLS = {
    'blockdev': 'echo "$1 ${2##*/}" >> $P/log',
    'sync': ':', 'modprobe': ':',
    'sleep': 'echo "$1" >> $P/slept; [ ! -e $P/bin/on-sleep ] || . $P/bin/on-sleep',
    'dmesg': 'cat $P/dmesg 2>/dev/null',
    'losetup': '''case "$*" in -d*) echo "detach" >> $P/log; exit;; -f) echo $P/dev/loop0; exit;; esac
[ ! -e $P/simple-losetup ] || case "$*" in *--*) exit 1;; esac
while [ $# -gt 0 ]; do case $1 in -o) off=$2; shift;; --sizelimit) shift;; -*) ;; *) last=$1;; esac; shift; done
echo "attach $off" >> $P/log
tail -c +$((off + 1)) $last | head -c 512 > $P/dev/loop0; case "$*" in *) echo $P/dev/loop0;; esac''',
    'dmsetup': '''case $1 in remove) echo "unmap" >> $P/log; exit;; mknodes) exit;; esac
cat > $P/table; read -r _ _ _ dev first < $P/table; mkdir -p $P/dev/mapper
tail -c +$((first * 512 + 1)) $dev | head -c 512 > $P/dev/mapper/$3''',
    'mount': '''[ "$1$3" = -t-o ] || exit 2
case $4 in ro,*) ;; *) echo "WRITABLE" >> $P/log;; esac
name=$(head -n 1 "$5" | tr -d '\\0' | sed -n 's/^FS://p'); [ -n "$name" ] && [ -d "$P/fs/$name" ] || exit 1
[ "$(cat $P/fs/$name.type 2>/dev/null || echo ext4)" = $2 ] || exit 1
echo "mount $name" >> $P/log; echo "$6" >> $P/mounts; cp -Rp $P/fs/$name/. "$6/"''',
    'umount': 'n=$(ls $P/old | wc -l | tr -d " "); mv "$1" $P/old/$n; mkdir "$1"; grep -vx "$1" $P/mounts > $P/m; mv $P/m $P/mounts',
    'mountpoint': 'grep -qsx "$2" $P/mounts',
    'amixer': '''case "$*" in *cget*) mode=get;; *) mode=set;; esac
[ -e $P/card ] || exit 1
if [ $mode = get ]; then name=${4#name=}; else name=${5#name=}; fi
grep -qsx "$name" $P/broken && exit 1
case $name in *"Protection cd"*) [ -e $P/firmware-loaded ] || exit 1;; esac
[ $mode = get ] || echo "$name=$6" >> $P/mixer''',
}


def super_image(tables, damage=()):
    """super with one table of partitions for each slot: {name: [(first sector, sectors), ...]}"""
    most, first = 65536, 12288
    image = bytearray(4 << 20)
    geo = struct.pack('<II32sIII', 0x616C4467, 52, bytes(32), most, len(tables), 4096)
    geo = geo[:8] + hashlib.sha256(geo).digest() + geo[40:]
    for at in 4096, 8192:
        image[at:at + 52] = geo
    for i, table in enumerate(tables * 2):
        parts = extents = b''
        for name, pieces in table.items():
            parts += struct.pack('<36sIIII', name.encode(), 1, len(extents) // 24, len(pieces), 0)
            for sector, count in pieces:
                extents += struct.pack('<QIQI', count, 0, sector, 0)
        body = parts + extents
        head = struct.pack('<IHHI32sI32s', 0x414C5030, 10, 2, 256, bytes(32), len(body), hashlib.sha256(body).digest())
        head += struct.pack('<IIIIII', 0, len(table), 52, len(parts), len(extents) // 24, 24)
        head = head.ljust(256, b'\0')
        head = head[:12] + hashlib.sha256(head).digest() + head[44:]
        at = first + i * most
        image[at:at + len(head + body)] = head + body
        if i in damage:
            image[at + 100] ^= 255
        for name, pieces in table.items():
            if pieces:
                mark = b'FS:' + name.encode() + b'\n'
                image[pieces[0][0] * 512:pieces[0][0] * 512 + len(mark)] = mark
    return bytes(image)


def write_tool(path, text):
    with open(path, 'w') as f:
        f.write(f'#!/bin/sh\nP=$PIXEL8_ROOT\n{text}\n')
    os.chmod(path, 0o755)


class Phone(unittest.TestCase):
    shell = SHELLS[0]
    tools = None            # the folder with TOOLS, the same for all

    @classmethod
    def setUpClass(cls):
        if not Phone.tools:
            Phone.tools = tempfile.mkdtemp()
            atexit.register(shutil.rmtree, Phone.tools)
            for name, text in TOOLS.items():
                write_tool(f'{Phone.tools}/{name}', text)

    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        for d in 'bin', 'old', 'lib/firmware', 'proc', 'dev/disk/by-partlabel':
            os.makedirs(f'{self.root}/{d}')

    def tool(self, name, text):
        """Another one, for this test only."""
        write_tool(f'{self.root}/bin/{name}', text)

    def phone(self, name):
        self.put('/proc/device-tree/compatible', f'google,{name}\0google,gs301-{name}\0google,gs301\0')

    def put(self, path, data='', age=None):
        path = self.root + path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(data if isinstance(data, bytes) else str(data).encode())
        if age is not None:
            os.utime(path, (time.time() - age,) * 2)

    def get(self, path):
        """The content, None if it is not there."""
        try:
            with open(self.root + path, 'rb') as f:
                return f.read()
        except FileNotFoundError:
            return None

    def partition(self, name, data=None):
        self.put('/dev/' + name, data or f'FS:{name}\n')
        os.symlink(f'{self.root}/dev/{name}', f'{self.root}/dev/disk/by-partlabel/{name}')

    def run_it(self, program, *args):
        env = dict(os.environ, PATH=f'{self.root}/bin:{self.tools}:' + os.environ['PATH'], PIXEL8_ROOT=self.root)
        r = subprocess.run([self.shell, f'{FILES}/usr/lib/pixel8/{program}', *args], env=env, capture_output=True, text=True, timeout=120)
        self.said = r.stdout + r.stderr
        self.assertNotIn('WRITABLE', (self.get('/log') or b'').decode())
        return r.returncode

    def log(self):
        return (self.get('/log') or b'').decode()


class Firmware(Phone):
    REG = '/lib/firmware/google/usf/shiba/'

    def setUp(self):
        super().setUp()
        self.phone('shiba')
        self.vendor('vendor_a')
        for f in 'sensors/registry/tmd3719_als_fac_cal.reg', 'sensors/registry/icm45631_accel_fac_cal.reg', 'audio/speaker.cal':
            self.put('/fs/persist/' + f, 'of this phone ' + f)
        self.put('/fs/persist.type', 'f2fs')
        self.partition('persist')
        self.tables({'vendor_a': [(2048, 100)]}, {})

    def vendor(self, name):
        v = f'/fs/{name}/'
        for f in ('fw_bcmdhd.bin_4398_d0 bcmdhd.cal_ROW bcmdhd.cal_MMW bcmdhd_txcap.blob_4398_d0 bcmdhd_clm.blob_4398_d0 brcm/BCM.hcd '
                  'cs35l41-dsp1-spk-prot.wmfw cs35l41-dsp1-spk-prot.bin R-cs35l41-dsp1-spk-prot.bin cs40l26.wmfw cs40l26.bin mfc_fw.bin '
                  'aoc.bin google/edgetpu-rio.fw google/gxp-callisto.fw uecapconfig/NA_COMMON.binarypb uecapconfig/IN_GEN.binarypb '
                  'carrierconfig/cfg.db carrierconfig/confseqs/1 mali_csffw-r49p0.bin mali_csffw-r54p3.bin mali_csffw-legacy-r56p0.bin').split():
            self.put(v + 'firmware/' + f, f'{name} {f}')
        for f in 'shiba_common.reg', 'shiba_dvt.reg', 'append/motion_state.reg', 'append/power.reg':
            self.put(v + 'etc/sensors/registry/' + f, f)
        for f in self.NUMBERS:
            self.put(v + 'etc/' + f, f'{name} {f}')

    NUMBERS = 'thermal_info_config.json', 'mixer_paths_aidl.xml'

    def numbers(self):
        """Android's files with numbers that are here now."""
        return [(self.get(f'{VAR}/android/{f}') or b'').decode() for f in self.NUMBERS]

    def tables(self, *tables, **more):
        if os.path.lexists(self.root + '/dev/disk/by-partlabel/super'):
            os.unlink(self.root + '/dev/disk/by-partlabel/super')
        self.partition('super', super_image(list(tables), **more))

    def setup(self):
        return self.run_it('firmware-setup')

    def test_first_start(self):
        self.assertEqual(self.setup(), 0, self.said)
        for path, text in {'/brcm/brcmfmac4398d0-pcie.txt': 'vendor_a bcmdhd.cal_ROW', '/google/zuma/aoc.bin': 'vendor_a aoc.bin',
                           '/samsung/s5300/uecapconfig/IN_GEN.binarypb': 'vendor_a uecapconfig/IN_GEN.binarypb',
                           '/samsung/s5300/carrierconfig/confseqs/1': 'vendor_a carrierconfig/confseqs/1',
                           '/cs40l26.wmfw': 'vendor_a cs40l26.wmfw', '/google/usf/shiba/append/power.reg': 'append/power.reg',
                           '/google/usf/fac_cal/tmd3719_als_fac_cal.reg': 'of this phone sensors/registry/tmd3719_als_fac_cal.reg'}.items():
            self.assertEqual(self.get('/lib/firmware' + path), text.encode(), path)
        self.assertEqual(os.stat(self.root + VAR + '/speaker.cal').st_mode & 0o777, 0o600)
        self.assertEqual(self.log().count('--setro'), 2)
        self.assertEqual(self.get('/mounts'), b'')              # nothing is left behind
        self.assertIn('detach', self.log())
        self.assertIn('ims.db is missing', self.said)
        self.assertEqual(glob.glob(self.root + '/lib/firmware/**/*.new', recursive=True), [])

    def test_numbers_of_android(self):
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual(self.numbers(), ['vendor_a ' + f for f in self.NUMBERS])

    def test_numbers_for_a_phone_that_is_set_up_already(self):
        """Once, and nothing else is looked at or copied again."""
        self.setup()
        self.put(MODEM + '/carrierconfig/ims.db', 'made')
        shutil.rmtree(self.root + VAR + '/android')
        os.unlink(self.root + VAR + '/android-done')
        self.put('/fs/vendor_a/firmware/aoc.bin', 'newer')
        self.put('/log')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual(self.numbers(), ['vendor_a ' + f for f in self.NUMBERS])
        self.assertEqual((self.get('/lib/firmware/google/zuma/aoc.bin'), self.log().count('mount'), self.get('/mounts')), (b'vendor_a aoc.bin', 1, b''))
        self.put('/log')
        self.assertEqual((self.setup(), self.said, self.log()), (0, '', ''))

    def test_numbers_that_cannot_be_written_now(self):
        self.tool('install', """for last; do :; done; case $last in */mixer*) [ -e $P/space ] || exit 1;; esac; exec /usr/bin/install "$@" """)
        self.assertEqual(self.setup(), 0, self.said)
        self.assertIn('mixer_paths_aidl.xml cannot be copied', self.said)
        self.put('/space')
        self.setup()
        self.assertEqual(self.numbers(), ['vendor_a ' + f for f in self.NUMBERS])

    def test_android_without_numbers(self):
        os.unlink(self.root + '/fs/vendor_a/etc/' + self.NUMBERS[0])
        self.assertEqual(self.setup(), 0, self.said)
        self.assertIn('going on without vendor/etc/' + self.NUMBERS[0], self.said)
        self.assertEqual(self.numbers(), ['', 'vendor_a ' + self.NUMBERS[1]])
        self.put(MODEM + '/carrierconfig/ims.db', 'made')
        self.put('/log')
        self.assertEqual((self.setup(), self.said, self.log()), (0, '', ''))

    def test_numbers_when_android_is_gone(self):
        """A phone that is set up does not wait for it at every start."""
        def no_vendor():
            self.tables({}, {})

        def no_super():
            os.unlink(self.root + '/dev/disk/by-partlabel/super')
        self.setup()
        self.put(MODEM + '/carrierconfig/ims.db', 'made')
        for gone in no_vendor, no_super:
            with self.subTest(gone.__name__):
                os.unlink(self.root + VAR + '/android-done')
                gone()
                self.assertEqual(self.setup(), 0, self.said)
                self.put('/slept')
                self.put('/log')
                self.assertEqual((self.setup(), self.said, self.log(), self.get('/slept')), (0, '', '', b''))

    def test_numbers_when_vendor_cannot_be_mounted(self):
        self.setup()
        os.unlink(self.root + VAR + '/android-done')
        shutil.rmtree(self.root + VAR + '/android')
        self.put('/fs/vendor_a.type', 'not known')
        self.setup()
        self.put('/fs/vendor_a.type', 'erofs')
        self.setup()
        self.assertEqual(self.numbers(), ['vendor_a ' + f for f in self.NUMBERS])

    def test_names_for_each_phone(self):
        for name in 'shiba', 'husky', 'akita':
            with self.subTest(name):
                shutil.rmtree(self.root + '/lib/firmware')
                shutil.rmtree(self.root + VAR, ignore_errors=True)
                os.makedirs(self.root + '/lib/firmware')
                self.phone(name)
                self.assertEqual(self.setup(), 0, self.said)
                spk = '/lib/firmware/cirrus/cs35l41-dsp1-spk-prot-' + name
                self.assertEqual([self.get(spk + end) for end in ('.wmfw', '.bin', '-r.bin')],
                                 [b'vendor_a cs35l41-dsp1-spk-prot.wmfw', b'vendor_a cs35l41-dsp1-spk-prot.bin', b'vendor_a R-cs35l41-dsp1-spk-prot.bin'])
                self.assertEqual(self.get(f'/lib/firmware/google/usf/{name}/append/power.reg'), b'append/power.reg')
                self.assertEqual(len(glob.glob(self.root + '/lib/firmware/google/usf/*')), 2)

    def test_later_starts_do_nothing(self):
        self.setup()
        self.put(MODEM + '/carrierconfig/ims.db', 'made')
        self.put('/log')
        self.assertEqual((self.setup(), self.said, self.log(), self.get('/slept')), (0, '', '', None))

    def test_phone_that_was_set_up_by_the_first_version(self):
        """It works with what it has. Only what is missing is added."""
        self.put(VAR + '/firmware-done')
        self.put(VAR + '/calibration-done')
        for f in '/brcm/brcmfmac4398d0-pcie.txt', '/samsung/s5300/carrierconfig/cfg.db', '/samsung/s5300/carrierconfig/ims.db':
            self.put('/lib/firmware' + f, 'by hand')
        self.assertEqual(self.setup(), 0, self.said)
        for f in '/brcm/brcmfmac4398d0-pcie.txt', '/samsung/s5300/carrierconfig/cfg.db', '/samsung/s5300/carrierconfig/ims.db':
            self.assertEqual(self.get('/lib/firmware' + f), b'by hand')
        self.assertEqual(self.get(MODEM + '/carrierconfig/confseqs/1'), b'vendor_a carrierconfig/confseqs/1')
        self.assertEqual(self.get('/lib/firmware/google/zuma/aoc.bin'), b'vendor_a aoc.bin')
        self.assertNotIn('mount persist', self.log())

    def test_copy_of_the_networks_that_was_interrupted(self):
        """However it was interrupted, the next start completes it."""
        self.put(VAR + '/firmware-done')
        self.put(MODEM + '/carrierconfig/cfg.db', 'vendor_a carr')
        self.put(MODEM + '/uecapconfig/NA_COMMON.binarypb', '')
        # and this time the disk is full in the middle
        self.tool('install', """for last; do :; done; case $last in */confseqs/*) [ -e $P/space ] || exit 1;; esac; exec /usr/bin/install "$@" """)
        self.assertNotEqual(self.setup(), 0)
        self.assertIn('confseqs/1 is missing or cannot be copied', self.said)
        self.put('/space')
        self.assertEqual(self.setup(), 0, self.said)
        for f in 'carrierconfig/cfg.db', 'carrierconfig/confseqs/1', 'uecapconfig/NA_COMMON.binarypb':
            self.assertEqual(self.get(f'{MODEM}/{f}').decode(), 'vendor_a ' + f)

    def test_missing_file_is_named_and_the_rest_is_not_written_again(self):
        os.unlink(self.root + '/fs/vendor_a/firmware/brcm/BCM.hcd')
        self.assertNotEqual(self.setup(), 0)
        self.assertIn('vendor/firmware/brcm/BCM.hcd is missing', self.said)
        paths = [p for p in glob.glob(self.root + '/lib/firmware/**/*', recursive=True) if os.path.isfile(p) and not os.path.islink(p)]
        before = {p: os.stat(p).st_ino for p in paths}
        self.assertGreater(len(before), 15)
        self.assertNotEqual(self.setup(), 0)
        self.assertEqual({p: os.stat(p).st_ino for p in paths}, before)
        self.put('/fs/vendor_a/firmware/brcm/BCM.hcd', 'x')
        self.assertEqual(self.setup(), 0, self.said)

    def test_half_a_file_is_replaced(self):
        self.put('/lib/firmware/google/zuma/aoc.bin', 'vendor_a ao')
        self.setup()
        self.assertEqual(self.get('/lib/firmware/google/zuma/aoc.bin'), b'vendor_a aoc.bin')

    def test_files_of_a_package_stay(self):
        self.put('/lib/firmware/google/zuma/aoc.bin.zst', 'packed')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertIsNone(self.get('/lib/firmware/google/zuma/aoc.bin'))

    def test_files_of_a_package_that_are_not_packed_stay(self):
        package = '/lib/firmware/google/zuma/aoc.bin', MODEM + '/carrierconfig/cfg.db'
        for f in package:
            self.put(f, 'package')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual([self.get(f) for f in package], [b'package'] * 2)
        self.assertIn("not like Android's, they stay: 2\n", self.said)
        self.assertEqual(self.get('/lib/firmware/cs40l26.wmfw'), b'vendor_a cs40l26.wmfw')

    def test_our_own_copies_follow_android_until_all_is_there(self):
        """Or the files of two versions of Android would be mixed."""
        os.unlink(self.root + '/fs/vendor_a/firmware/brcm/BCM.hcd')
        self.assertNotEqual(self.setup(), 0)
        self.put('/lib/firmware/cs40l26.bin', 'of a package that came now')
        for f in 'aoc.bin', 'cs40l26.bin', 'carrierconfig/cfg.db', 'brcm/BCM.hcd':
            self.put('/fs/vendor_a/firmware/' + f, 'newer')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual([self.get(f) for f in ('/lib/firmware/google/zuma/aoc.bin', MODEM + '/carrierconfig/cfg.db', '/lib/firmware/cs40l26.bin')],
                         [b'newer', b'newer', b'of a package that came now'])

    def test_calibration_without_values(self):
        self.put('/fs/persist/audio/speaker.cal', bytes(48))
        self.setup()
        self.assertIn('no speaker calibration', self.said)
        self.assertIsNone(self.get(VAR + '/calibration-done'))
        self.put('/fs/persist/audio/speaker.cal', bytes(range(48)))
        self.setup()
        self.assertEqual((self.get(VAR + '/speaker.cal'), self.get(VAR + '/calibration-done')), (bytes(range(48)), b''))

    def test_slot_b(self):
        self.vendor('vendor_b')
        self.put('/proc/bootconfig', 'androidboot.slot_suffix = "_b"\n')
        self.tables({'vendor_a': [(2048, 100)]}, {'vendor_a': [(2048, 100)], 'vendor_b': [(4096, 100)]})
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual(self.get('/lib/firmware/google/zuma/aoc.bin'), b'vendor_b aoc.bin')
        self.assertIn(f'attach {4096 * 512}\n', self.log())

    def test_slot_b_without_android(self):
        self.put('/proc/cmdline', 'quiet androidboot.slot_suffix=_b rw')
        self.tables({'vendor_a': [(2048, 100)]}, {'vendor_b': []})
        self.assertEqual(self.setup(), 0, self.said)

    def test_in_pieces(self):
        self.tables({'vendor_a': [(2048, 100), (6000, 50), (5000, 8)]}, {})
        self.assertEqual(self.setup(), 0, self.said)
        dev = self.root + '/dev/super'
        self.assertEqual(self.get('/table').decode(), f'0 100 linear {dev} 2048\n100 50 linear {dev} 6000\n150 8 linear {dev} 5000\n')
        self.assertIn('unmap', self.log())
        self.assertNotIn('detach', self.log())

    def test_damaged_table(self):
        self.tables({'vendor_a': [(2048, 100)]}, {}, damage=[0])     # there is a copy
        self.assertEqual(self.setup(), 0, self.said)

    def test_no_android_any_more(self):
        """The calibration is still copied, and it says what is wrong."""
        self.partition_empty()
        self.assertNotEqual(self.setup(), 0)
        self.assertIn('super has no table', self.said)
        self.assertEqual(self.get(VAR + '/calibration-done'), b'')
        self.assertIsNone(self.get(VAR + '/firmware-2-done'))

    def partition_empty(self):
        os.unlink(self.root + '/dev/disk/by-partlabel/super')
        self.partition('super', bytes(1 << 20))

    def test_simple_losetup(self):
        self.put('/simple-losetup')
        self.assertEqual(self.setup(), 0, self.said)

    def test_calibration_comes_before_the_sensors_can_start(self):
        order = []
        for d, _, files in os.walk(self.root + '/lib/firmware'):
            order += files
        self.tool('install', 'for last; do :; done; echo "${last#$P}" >> $P/order; exec /usr/bin/install "$@"')
        self.assertEqual(self.setup(), 0, self.said)
        order = self.get('/order').decode().split()
        sensors = [f for f in order if 'google/usf' in f]
        self.assertEqual(sensors[-1], self.REG + 'append/power.reg.new')
        self.assertLess(max(i for i, f in enumerate(sensors) if 'fac_cal' in f), min(i for i, f in enumerate(sensors) if '/shiba/' in f))

    def test_model_with_mmwave(self):
        for sku, name in (('GPJ41', 'ROW'), ('GKWS6', 'MMW')):
            self.put('/proc/bootconfig', f'androidboot.hardware.sku = "{sku}"\n')
            self.put(VAR + '/firmware-2-done')
            os.unlink(self.root + VAR + '/firmware-2-done')
            self.setup()
            self.assertEqual(self.get('/lib/firmware/brcm/brcmfmac4398d0-pcie.txt').decode(), 'vendor_a bcmdhd.cal_' + name)

    # the GPU

    def kernel_sees(self, path=GPU):
        """What the kernel loads: a file as it is comes before packed ones."""
        for end in '', '.zst', '.xz':
            p = self.root + path + end
            if os.path.islink(p):
                p = self.root + os.readlink(p)
            if os.path.exists(p):
                with open(p) as f:
                    return f.read()

    def test_gpu_of_the_distribution(self):
        for end in '.xz', '.zst', '':
            with self.subTest(end):
                self.put(GPU + end, 'linux-firmware')
                self.assertEqual(self.setup(), 0, self.said)
                self.assertEqual(self.kernel_sees(), 'linux-firmware')
                self.assertFalse(os.path.lexists(self.root + VAR + '/mali_csffw.bin'))
                os.unlink(self.root + GPU + end)
                os.unlink(self.root + VAR + '/firmware-2-done')

    def test_gpu_without_linux_firmware(self):
        self.setup()
        self.assertEqual(self.kernel_sees(), 'vendor_a mali_csffw-r54p3.bin')
        self.assertIn('install linux-firmware', self.said)
        # the next start: /run is empty, and Android is not looked at again
        os.unlink(self.root + '/run/pixel8/mali_csffw.bin')
        self.put('/log')
        self.setup()
        self.assertEqual((self.kernel_sees(), self.log()), ('vendor_a mali_csffw-r54p3.bin', ''))
        # the distribution brings one, and it is used from the next start on
        self.put(GPU + '.xz', 'linux-firmware')
        os.unlink(self.root + '/run/pixel8/mali_csffw.bin')
        self.setup()
        self.assertEqual(self.kernel_sees(), 'linux-firmware')

    def test_gpu_on_a_phone_that_is_set_up(self):
        self.put(GPU + '.xz', 'x')
        self.setup()
        os.unlink(self.root + GPU + '.xz')
        self.setup()
        self.assertEqual(self.kernel_sees(), 'vendor_a mali_csffw-r54p3.bin')

    def test_gpu_nowhere(self):
        for f in glob.glob(self.root + '/fs/vendor_a/firmware/mali*'):
            os.unlink(f)
        self.assertEqual(self.setup(), 0, self.said)
        self.put('/log')
        self.setup()
        self.assertEqual(self.log(), '')        # not looked for at every start

    def test_drivers_that_were_too_early(self):
        b = '/sys/bus/'
        for d in '15200000.aoc', '1f000000.gpu', '1000.other':
            self.put(b + f'platform/devices/{d}/x')
        self.put(b + 'platform/devices/1f000000.gpu/driver')    # it runs
        self.put(b + 'pci/devices/0001:01:00.0/vendor', '0x14e4\n')
        self.put(b + 'pci/devices/0001:01:00.0/device', '0x4444\n')
        self.put(b + 'pci/drivers/brcmfmac/uevent')
        self.put(b + 'i2c/drivers/cs40l26/13-0043/x')
        self.setup()
        self.assertEqual(self.get(b + 'platform/drivers_probe'), b'15200000.aoc\n')
        self.assertEqual(self.get(b + 'pci/drivers/brcmfmac/bind'), b'0001:01:00.0\n')
        self.assertIsNone(self.get(b + 'i2c/drivers/cs40l26/unbind'))   # it may just be loading
        self.put('/dmesg', '[ 1.0] cs40l26 13-0043: No firmware file found\n')
        self.setup()
        self.assertEqual(self.get(b + 'i2c/drivers/cs40l26/bind'), b'13-0043\n')

    PATH = '/sys/module/firmware_class/parameters/path'

    def test_system_that_cannot_be_written(self):
        os.rmdir(self.root + '/lib/firmware')
        self.put('/lib/firmware')               # mkdir fails here, also for root
        self.put(self.PATH, '')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual(self.get(VAR + '/firmware/google/zuma/aoc.bin'), b'vendor_a aoc.bin')
        self.assertEqual(self.get(self.PATH), b'/var/lib/pixel8/firmware')
        self.put(self.PATH, '')
        self.setup()                            # and at each start
        self.assertEqual(self.get(self.PATH), b'/var/lib/pixel8/firmware')

    def test_settings_of_the_networks(self):
        self.tables({'vendor_a': [(2048, 100)], 'product_a': [(3000, 100)]}, {})
        self.put('/fs/product_a/etc/CarrierSettings/default.pb', 'x')
        self.tool('carrier-settings-tool', '[ -d "$2" ] && [ -n "$3" ] && echo "$1" > "$4"')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual(self.get(MODEM + '/carrierconfig/ims.db'), b'build-db\n')
        self.assertEqual(self.get('/mounts'), b'')

    def test_no_settings_of_the_networks(self):
        self.tool('carrier-settings-tool', 'exit 1')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertIn('cannot be made', self.said)
        self.put('/log')
        self.setup()
        self.assertEqual(self.log(), '')        # not tried again and again

    def networks_later(self, spoil, repair):
        """All is set up but ims.db, whose tool comes later. Then one start goes wrong, and the next one has to make it."""
        self.tables({'vendor_a': [(2048, 100)], 'product_a': [(3000, 100)]}, {})
        self.put('/fs/product_a/etc/CarrierSettings/default.pb', 'x')
        self.assertEqual(self.setup(), 0, self.said)
        self.tool('carrier-settings-tool', 'echo "$1" > "$4"')
        spoil()
        self.setup()
        self.assertIn('the next start tries again', self.said)
        self.assertIsNone(self.get(VAR + '/ims-failed'))
        repair()
        self.setup()
        self.assertEqual(self.get(MODEM + '/carrierconfig/ims.db'), b'build-db\n', self.said)

    def test_networks_when_super_is_late(self):
        link = self.root + '/dev/disk/by-partlabel/super'
        self.networks_later(lambda: os.rename(link, link + '-'), lambda: os.rename(link + '-', link))
        self.assertEqual(len(self.get('/slept').split()), 20)

    def test_networks_when_super_comes_in_time(self):
        link = self.root + '/dev/disk/by-partlabel/super'
        self.test_first_start()
        self.tables({'vendor_a': [(2048, 100)], 'product_a': [(3000, 100)]}, {})
        self.put('/fs/product_a/etc/CarrierSettings/default.pb', 'x')
        self.tool('carrier-settings-tool', 'echo "$1" > "$4"')
        os.rename(link, link + '-')
        self.put('/bin/on-sleep', f'mv {link}- {link}')
        self.setup()
        self.assertEqual(self.get(MODEM + '/carrierconfig/ims.db'), b'build-db\n', self.said)

    def test_networks_when_product_cannot_be_mounted(self):
        self.networks_later(lambda: self.put('/fs/product_a.type', 'not known'), lambda: self.put('/fs/product_a.type', 'erofs'))


class Modem(Phone):
    NV = b'HEAD' + bytes(range(1, 252)) * 2089                  # 524 343 bytes without an empty block
    RUN = '/run/pixel8/fw/samsung/s5300'
    PATH = '/sys/module/firmware_class/parameters/path'
    SAVED = '/var/lib/exynos-modem'

    def setUp(self):
        super().setUp()
        self.assertEqual(self.NV.count(bytes(4096)), 0)
        self.put('/fs/modem_a/images/default/modem.bin', 'TOC')
        self.put('/fs/modem_a/images/default/hardware_config.json', '[{"platform": 1, "product": 2, "rows": [{"rfid": 7, "hwinfo": 9, "stage": 5}]}]')
        self.put('/fs/efs/nv_normal.bin', self.NV, 1000)
        self.put('/fs/efs/nv_protected.bin', self.NV[::-1], 1000)
        self.put('/fs/modem_userdata/replay/dds.bin', 'android dds', 1000)
        self.put('/fs/persist/modem/cpsha', 'c' * 64)
        for p in 'modem_a', 'efs', 'modem_userdata', 'persist':
            self.partition(p)
        for name, value in dict(platform=1, product=2, stage=5, variant=6, major=1, minor=0, modem_sku=3, modem_hw=4, rf_sub=8).items():
            self.put('/proc/device-tree/chosen/plat/' + name, struct.pack('>I', value))
        for i in '1', '2':      # not real ones
            self.put('/proc/device-tree/chosen/config/imei' + i, b'0' * 14 + i.encode() + b'\0')
        self.partition('devinfo', bytes(4096))
        self.put('/sys/bus/pci/devices/0000:00:00.0/vendor', '0x144d')
        self.put('/sys/bus/pci/devices/0000:00:00.0/class', '0x060400')
        self.put('/sys/bus/pci/devices/0000:01:00.0/vendor', '0x144d')
        self.put('/sys/bus/pci/devices/0000:01:00.0/class', '0x0d4000')
        self.put('/sys/bus/pci/drivers/s5xxx-modem/uevent')
        self.put('/sys/class/wwan/wwan0at0/x')
        self.put(self.PATH, '')

    def setup(self):
        return self.run_it('modem-setup')

    def replay(self):
        import io
        import tarfile
        data = self.get(self.RUN + '/replay_region.bin')
        self.assertEqual(len(data), 512 * 1024)
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            self.assertLess(time.time() - t.getmember('replay/dds.bin').mtime, 100)
            return t.extractfile('replay/dds.bin').read()

    def test_first_start(self):
        self.assertEqual(self.setup(), 0, self.said)
        h = self.get(self.RUN + '/handover.bin')
        self.assertEqual(struct.unpack_from('<16I', h), (1, 1, 9, 1, 0, 3, 4, 0, 0, 0, 8, 7, 2, 5, 6, 0))
        self.assertEqual((len(h), h[64:79], h[80:95], h[96:160]), (161, b'0' * 14 + b'1', b'0' * 14 + b'2', b'c' * 64))
        self.assertEqual((self.get(self.RUN + '/efs/nv_normal.bin'), self.replay()), (self.NV, b'android dds'))
        self.assertEqual(self.get(self.PATH), b'/run/pixel8/fw')
        self.assertEqual(self.get('/sys/bus/pci/drivers/s5xxx-modem/bind'), b'0000:01:00.0\n')
        self.assertEqual(self.get('/mounts').decode().split(), [self.root + '/run/pixel8/modem/img'])   # the driver needs it later
        self.assertNotIn('0000000', self.said)
        # exynos-modem finds the original, as old as Android has it
        self.assertEqual(os.readlink(self.root + MODEM + '/efs'), self.RUN + '/efs')
        self.assertGreater(time.time() - os.stat(self.root + self.RUN + '/efs/nv_normal.bin').st_mtime, 900)
        self.assertEqual(os.stat(self.root + self.RUN + '/handover.bin').st_mode & 0o077, 0)

    def test_what_was_saved_last(self):
        new = self.NV[:-1] + b'\1'
        self.put(self.SAVED + '/efs/nv_normal.bin', new, 10)
        self.put(self.SAVED + '/efs/nv_protected.bin', self.NV, 5000)       # Android was used after that
        self.put(self.SAVED + '/replay/dds.bin', 'linux dds', 10)
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual((self.get(self.RUN + '/efs/nv_normal.bin'), self.replay()), (new, b'linux dds'))
        self.assertEqual(self.get(self.RUN + '/efs/nv_protected.bin'), self.NV[::-1])
        # nothing is taken from exynos-modem, and there is a copy of how it was
        for at in self.SAVED, VAR + '/modem-before':
            self.assertEqual((self.get(at + '/efs/nv_normal.bin'), self.get(at + '/replay/dds.bin')), (new, b'linux dds'))
        self.assertEqual(os.stat(self.root + VAR + '/modem-before').st_mode & 0o077, 0)
        self.put(self.SAVED + '/replay/dds.bin', 'later', 5)
        self.setup()
        self.assertEqual((self.replay(), self.get(VAR + '/modem-before/replay/dds.bin')), (b'later', b'linux dds'))

    FILES = '/efs/nv_normal.bin', '/efs/nv_protected.bin', '/replay/dds.bin'

    def served(self, path):
        """What exynos-modem gives to the modem: the newer one of its own file and the original."""
        have = [self.root + p + path for p in (self.SAVED, self.RUN) if os.path.exists(self.root + p + path)]
        if have:
            with open(max(have, key=os.path.getmtime), 'rb') as f:
                return f.read()

    def crash_after(self, seconds):
        """The driver starts the modem again, so the ports are new ones."""
        self.put('/bin/on-sleep', f'[ "$1" != {seconds} ] || {{ mv $P/sys/class/wwan/wwan0at0 $P/old-port; mkdir $P/sys/class/wwan/wwan0at0; }}')

    def saved(self):
        for f in self.FILES:
            self.put(self.SAVED + f, b'linux dds' if 'dds' in f else self.NV[:-1] + b'\1' if 'normal' in f else self.NV[-1:0:-1] + b'\1', 10)

    def assertAndroid(self):
        """The modem starts with Android's settings, and gets the same from exynos-modem."""
        self.assertEqual((self.get(self.RUN + '/efs/nv_normal.bin'), self.get(self.RUN + '/efs/nv_protected.bin')), (self.NV, self.NV[::-1]))
        self.assertEqual([self.served(f) for f in self.FILES], [self.NV, self.NV[::-1], None])

    def test_trial(self):
        self.setup()
        self.assertIsNone(self.get(VAR + '/modem-trial'))       # Android's own need none
        self.saved()
        self.setup()
        self.assertEqual(self.get(VAR + '/modem-trial'), b'trial\n')
        self.put('/slept')
        self.assertEqual(self.run_it('modem-setup', '--check'), 0, self.said)
        self.assertEqual((self.get('/slept'), self.get(VAR + '/modem-trial'), self.get(VAR + '/modem-android-settings')), (b'90\n', None, None))
        self.assertEqual((self.served(self.FILES[2]), self.replay()), (b'linux dds', b'linux dds'))

    def test_modem_that_crashes_after_it_is_online(self):
        self.saved()
        self.setup()
        self.crash_after(90)
        self.assertEqual(self.run_it('modem-setup', '--check'), 0, self.said)
        self.assertEqual((self.get(VAR + '/modem-trial'), self.get(VAR + '/modem-android-settings')), (None, b''))
        # at once, as the driver goes on trying, and at the next starts
        self.assertAndroid()
        self.assertEqual(self.replay(), b'android dds')
        self.assertEqual(self.get('/mounts').decode().split(), [self.root + '/run/pixel8/modem/img'])
        self.assertEqual(self.get(VAR + '/modem-not-used/replay/dds.bin'), b'linux dds')
        os.unlink(self.root + '/bin/on-sleep')
        for i in 1, 2:
            self.put(self.SAVED + '/replay/dds.bin', f'later {i}')
            self.setup()
            self.assertAndroid()
            self.assertIsNone(self.get(VAR + '/modem-trial'))
        self.assertEqual((self.get(VAR + '/modem-not-used/replay/dds.bin'), self.get(VAR + '/modem-not-used-latest/replay/dds.bin')), (b'linux dds', b'later 2'))
        self.assertEqual(os.stat(self.root + VAR + '/modem-not-used').st_mode & 0o077, 0)

    def test_modem_that_is_gone_at_the_check(self):
        self.saved()
        self.setup()
        self.put('/bin/on-sleep', 'rmdir $P/sys/class/wwan/wwan0at0; rm -rf $P/sys/class/wwan/wwan0at0')
        self.run_it('modem-setup', '--check')
        self.assertAndroid()

    def test_phone_goes_down_before_the_check(self):
        """In order: the modem is up, so nothing speaks against its settings."""
        self.saved()
        self.setup()
        self.tool('sleep', 'touch $P/sleeps; exec /bin/sleep 60')
        env = dict(os.environ, PATH=f'{self.root}/bin:{self.tools}:' + os.environ['PATH'], PIXEL8_ROOT=self.root)
        p = subprocess.Popen([self.shell, f'{FILES}/usr/lib/pixel8/modem-setup', '--check'], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        end = time.time() + 20
        while not os.path.exists(self.root + '/sleeps') and p.poll() is None and time.time() < end:
            time.sleep(.02)
        p.send_signal(signal.SIGTERM)
        self.assertEqual((p.wait(20), self.get(VAR + '/modem-trial'), self.get(VAR + '/modem-android-settings')), (0, None, None))
        p.stdout.close()

    def test_phone_goes_down_hard(self):
        """Once can be the user. Twice in a row, and the settings are not used any more."""
        self.saved()
        for _ in 1, 2:
            self.setup()
            self.assertEqual(self.replay(), b'linux dds')
        self.setup()
        self.assertEqual((self.replay(), self.get(VAR + '/modem-android-settings'), self.get(VAR + '/modem-trial')), (b'android dds', b'', None))
        self.assertAndroid()

    def test_part_of_a_file_never_reaches_the_modem(self):
        hole = self.NV[:99 * 1024] + bytes(100 * 1024) + self.NV[199 * 1024:]
        for bad in self.NV[:99 * 1024], hole, b'XXXX' + self.NV[4:]:
            with self.subTest(len(bad)):
                self.put(self.SAVED + '/efs/nv_normal.bin', bad, 10)
                self.assertEqual(self.setup(), 0, self.said)
                self.assertAndroid()
                self.assertIsNone(self.get(VAR + '/modem-android-settings'))    # what comes later may be good
        self.assertEqual(self.get(VAR + '/modem-incomplete/efs/nv_normal.bin'), self.NV[:99 * 1024])
        self.assertEqual(self.get(VAR + '/modem-incomplete-latest/efs/nv_normal.bin'), b'XXXX' + self.NV[4:])

    def test_wiped_android(self):
        os.unlink(self.root + '/fs/modem_userdata/replay/dds.bin')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertIn('no settings of an earlier session', self.said)
        self.put(self.SAVED + '/replay/dds.bin', 'linux dds')
        self.setup()
        self.assertEqual(self.replay(), b'linux dds')

    def test_the_way_back(self):
        self.saved()
        self.put(VAR + '/modem-android-settings')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual(self.replay(), b'android dds')
        self.assertAndroid()

    def test_modem_that_does_not_start_with_its_saved_settings(self):
        shutil.rmtree(self.root + '/sys/class/wwan/wwan0at0')
        self.put(self.SAVED + '/replay/dds.bin', 'linux dds')
        self.put('/bin/on-sleep', 'grep -q "android dds" $P/run/pixel8/fw/samsung/s5300/replay_region.bin && mkdir -p $P/sys/class/wwan/wwan0at0')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual((self.replay(), self.get(VAR + '/modem-android-settings')), (b'android dds', b''))
        self.assertEqual((self.served('/replay/dds.bin'), self.get(VAR + '/modem-not-used/replay/dds.bin')), (None, b'linux dds'))
        self.assertIsNone(self.get(VAR + '/modem-trial'))
        self.assertLess(len(self.get('/slept').split()), 70)

    def test_second_try_on_a_wiped_android(self):
        """There are no settings then, and those that did not work must not be used again."""
        shutil.rmtree(self.root + '/sys/class/wwan/wwan0at0')
        os.unlink(self.root + '/fs/modem_userdata/replay/dds.bin')
        self.put(self.SAVED + '/replay/dds.bin', 'linux dds')
        self.put('/bin/on-sleep', '[ -e $P/run/pixel8/fw/samsung/s5300/replay_region.bin ] || mkdir -p $P/sys/class/wwan/wwan0at0')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual((self.get(self.RUN + '/replay_region.bin'), self.get(VAR + '/modem-android-settings')), (None, b''))

    def test_modem_that_starts_with_no_settings_at_all(self):
        """It is not their fault, so they stay."""
        shutil.rmtree(self.root + '/sys/class/wwan/wwan0at0')
        self.saved()
        self.assertNotEqual(self.setup(), 0)
        self.assertEqual([self.get(VAR + f) for f in ('/modem-android-settings', '/modem-trial')], [None, None])
        self.assertEqual(self.get(self.SAVED + '/replay/dds.bin'), b'linux dds')
        self.assertEqual(self.get(self.SAVED + '/efs/nv_normal.bin'), self.NV[:-1] + b'\1')

    def test_driver_that_does_not_take_it(self):
        self.saved()
        bind = '/sys/bus/pci/drivers/s5xxx-modem/bind'
        os.makedirs(self.root + bind)
        self.assertNotEqual(self.setup(), 0)
        self.assertEqual([self.get(VAR + f) for f in ('/modem-android-settings', '/modem-trial')], [None, None])
        self.put('/bin/on-sleep', f'rmdir $P{bind}')        # a passing error
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual((self.replay(), self.get(VAR + '/modem-android-settings')), (b'linux dds', None))

    def test_modem_that_does_not_start_at_all(self):
        shutil.rmtree(self.root + '/sys/class/wwan/wwan0at0')
        self.assertNotEqual(self.setup(), 0)
        self.assertEqual(len(self.get('/slept').split()), 60)
        self.assertIsNone(self.get(VAR + '/modem-android-settings'))

    def test_firmware_path_of_somebody_else(self):
        old = '/lib/firmware/postmarketos'
        self.put(old + '/ath10k/board.bin', 'x')
        self.put(self.PATH, old + '\n')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual(self.get(self.PATH), (old + '\n').encode())
        self.assertEqual(self.get(old + '/samsung/s5300/efs/nv_normal.bin'), self.NV)
        self.assertEqual(self.get(old + '/ath10k/board.bin'), b'x')
        self.assertEqual(self.setup(), 0, self.said)

    def test_firmware_path_that_cannot_be_written(self):
        self.put('/nix/firmware/ath10k/board.bin', 'x')
        self.put('/nix/firmware/google/other.bin', 'y')
        self.put(self.PATH, '/nix/firmware')
        self.tool('ln', f'''for a; do last=$a; done
case $last in */nix/*) exit 1;; esac; exec /bin/ln "$@"''')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual(self.get(self.PATH), b'/run/pixel8/fw')
        self.assertEqual((self.get('/run/pixel8/fw/ath10k/board.bin'), self.get('/run/pixel8/fw/google/other.bin')), (b'x', b'y'))
        self.assertEqual(self.get(self.RUN + '/efs/nv_normal.bin'), self.NV)

    def test_slot_b(self):
        self.put('/fs/modem_b/images/default/modem.bin', 'TOC b')
        self.partition('modem_b')
        self.put('/proc/bootconfig', 'androidboot.slot_suffix = "_b"\n')
        self.assertEqual(self.setup(), 0, self.said)
        self.assertEqual(self.get(self.RUN + '/modem/images/default/modem.bin'), b'TOC b')


class Speaker(Phone):
    def setUp(self):
        super().setUp()
        self.phone('shiba')
        self.levels()
        self.put('/card')
        self.put('/firmware-loaded')
        self.put(VAR + '/speaker.cal', bytes(range(48)))

    def levels(self, top=17, bottom=17):
        """A made-up file, with other levels in the paths."""
        self.put(VAR + '/android/mixer_paths_aidl.xml', f"""<?xml version="1.0" encoding="utf-8"?>
<mixer>
  <!-- <ctl name="AMP PCM Gain" value="3" /> -->
  <path name="first"><ctl name="AMP PCM Gain" value="5" /><ctl name="R AMP PCM Gain" value="5" /></path>
  <ctl name="Other" value="On" />
  <ctl name="AMP PCM Gain" value="{top}" />
  <ctl name="R AMP PCM Gain" value="{bottom}" />
  <path name="last"><ctl name="AMP PCM Gain" value="4" /><ctl name="R AMP PCM Gain" value="4" /></path>
</mixer>
""")

    def mixer(self):
        return [line.split('=', 1) for line in (self.get('/mixer') or b'').decode().splitlines()]

    def gains(self):
        """All that was set on the gain of the top speaker and of the bottom one."""
        return [[int(v) for n, v in self.mixer() if n == name] for name in ('Analog PCM Volume', 'R Analog PCM Volume')]

    def test_all_there(self):
        self.assertEqual(self.run_it('speaker-setup'), 0, self.said)
        self.assertEqual(self.gains(), [[0, 17], [0, 17]])
        m = self.mixer()
        self.assertEqual([m[0], m[1]], [['Analog PCM Volume', '0'], ['R Analog PCM Volume', '0']])
        self.assertEqual({n: v for n, v in m if 'CAL_' in n}, {
            'DSP1 Protection cd CAL_R': '0,0,1,0', 'DSP1 Protection cd CAL_STATUS': '0,0,0,1', 'DSP1 Protection cd CAL_CHECKSUM': '0,0,9,8',
            'DSP1 Protection cd CAL_AMBIENT': '0,0,0,12', 'R DSP1 Protection cd CAL_R': '0,0,25,24', 'R DSP1 Protection cd CAL_STATUS': '0,0,0,1',
            'R DSP1 Protection cd CAL_CHECKSUM': '0,0,33,32', 'R DSP1 Protection cd CAL_AMBIENT': '0,0,0,36'})

    def last_gains(self, *args):
        self.put('/mixer')
        self.code = self.run_it('speaker-setup', *args)
        self.assertEqual(self.mixer()[:2], [['Analog PCM Volume', '0'], ['R Analog PCM Volume', '0']])
        return [x[-1] for x in self.gains()]

    def test_level_of_android(self):
        for top, bottom, gain in (17, 17, 17), (15, 15, 15), (15, 12, 12), (20, 20, 17), (0, 17, 0), ('99999999999999999999',) * 2 + (17,):
            with self.subTest((top, bottom)):
                self.levels(top, bottom)
                self.assertEqual(self.last_gains(), [gain] * 2)
                self.assertEqual((self.code, 'not known' in self.said), (0, False), self.said)

    def test_no_level_of_android(self):
        name = VAR + '/android/mixer_paths_aidl.xml'
        for text in None, '', '<mixer>', '<mixer/>', '<mixer><path><ctl name="AMP PCM Gain" value="6"/><ctl name="R AMP PCM Gain" value="6"/></path></mixer>', \
                '<mixer><ctl name="AMP PCM Gain" value="9"/></mixer>', '<mixer><ctl name="AMP PCM Gain" value="x"/><ctl name="R AMP PCM Gain"/></mixer>':
            with self.subTest(text):
                os.unlink(self.root + name)
                if text is not None:
                    self.put(name, text)
                self.assertEqual(self.last_gains(), [17, 17])
                self.assertIn('not known here, so it is 17', self.said)
                self.put(name)

    def test_speakers_that_nobody_has_tried(self):
        for name in 'husky', 'akita', 'gs301-shiba':
            with self.subTest(name):
                self.phone(name)
                self.assertEqual((self.last_gains(), self.code, len(self.mixer())), ([0, 0], 0, 2))
                self.assertIn('they stay quiet', self.said)
                self.assertEqual(self.last_gains('5'), [5, 5])
        os.unlink(self.root + '/proc/device-tree/compatible')
        self.assertEqual(self.last_gains(), [0, 0])
        os.unlink(self.root + VAR + '/speaker.cal')
        self.assertEqual(self.last_gains('5'), [0, 0])

    def test_gain_of_the_user(self):
        for gain, is_set in ('12', 12), ('17', 17), ('18', 0), ('20', 0), ('100', 0), ('-1', 0), ('x', 0), ('99999999999999999999', 0):
            with self.subTest(gain):
                self.assertEqual((self.last_gains(gain), self.code), ([is_set] * 2, 0 if is_set else 1))

    def test_no_card_yet(self):
        os.unlink(self.root + '/card')
        self.assertEqual(self.run_it('speaker-setup'), 0)
        self.assertIn('runs again when it comes', self.said)

    def test_quiet_without_calibration(self):
        good = bytes(range(48))
        for cal in None, b'', bytes(47), bytes(48), b'\xff' * 48, bytes(24) + good[24:], good[:24] + bytes(24):
            with self.subTest(cal):
                os.unlink(self.root + VAR + '/speaker.cal')
                if cal is not None:
                    self.put(VAR + '/speaker.cal', cal)
                self.assertNotEqual(self.run_it('speaker-setup'), 0)
                self.assertEqual(set(sum(self.gains(), [])), {0})
                self.put(VAR + '/speaker.cal', b'')

    def test_quiet_if_anything_fails(self):
        self.run_it('speaker-setup')
        for name in {n for n, _ in self.mixer()}:
            if 'Digital' in name or 'DRE' in name or 'CH_BAL' in name:
                continue
            with self.subTest(name):
                self.put('/mixer')
                self.put('/broken', name + '\n')
                self.run_it('speaker-setup')
                top, bottom = self.gains()
                self.assertTrue(name == 'Analog PCM Volume' or top[-1] == 0, top)
                self.assertTrue(name == 'R Analog PCM Volume' or not bottom or bottom[-1] == 0, bottom)

    def test_firmware_takes_a_while(self):
        os.unlink(self.root + '/firmware-loaded')
        self.put('/bin/on-sleep', '[ $(wc -l < $P/slept) -lt 6 ] || : > $P/firmware-loaded')
        self.assertEqual(self.run_it('speaker-setup'), 0, self.said)
        os.unlink(self.root + '/firmware-loaded')
        os.unlink(self.root + '/bin/on-sleep')
        self.put('/mixer')
        self.assertNotEqual(self.run_it('speaker-setup'), 0)
        self.assertEqual(set(sum(self.gains(), [])), {0})


class Rules(unittest.TestCase):
    def test_only_the_partition_of_linux_can_be_written(self):
        with open(FILES + '/usr/lib/udev/rules.d/60-pixel8-partitions.rules') as f:
            rules = [line for line in f.read().split('\n') if line and line[0] != '#']
        linux = rules.index('ENV{PARTNAME}=="linux", GOTO="pixel8_partitions_end"')
        locks = [i for i, rule in enumerate(rules) if '--setro' in rule]
        self.assertEqual(len(locks), 2)
        self.assertLess(linux, min(locks))
        # A whole disk that is locked takes its partitions along, so never the one with "linux"
        for i in locks:
            self.assertTrue('=="partition"' in rules[i] or 'KERNEL!="sda"' in rules[i], rules[i])

    def test_the_card_starts_the_service_each_time(self):
        with open(FILES + '/usr/lib/udev/rules.d/99-pixel8-speaker.rules') as f:
            rule = f.read()
        with open(FILES + '/usr/lib/systemd/system/pixel8-speaker.service') as f:
            unit = f.read()
        self.assertIn('ATTRS{id}=="aocaudio"', rule)
        self.assertIn('pixel8-speaker.service', rule)
        self.assertNotIn('RemainAfterExit', re.sub('#.*', '', unit))

    def test_the_modem_is_checked_without_a_manual_step(self):
        """A phone that is updated has only the old services enabled."""
        units = {}
        for name in 'pixel8-modem', 'pixel8-modem-check':
            with open(f'{FILES}/usr/lib/systemd/system/{name}.service') as f:
                units[name] = f.read()
        self.assertRegex(units['pixel8-modem'], r'\nWants=.*\bpixel8-modem-check.service')
        for line in 'After=pixel8-modem.service', 'PartOf=pixel8-modem.service', f'ConditionPathExists={VAR}/modem-trial':
            self.assertIn(line + '\n', units['pixel8-modem-check'])


def load_tests(loader, _, pattern):
    """All of it with each shell."""
    suite = unittest.TestSuite()
    for shell in SHELLS:
        for case in Firmware, Modem, Speaker:
            suite.addTests(loader.loadTestsFromTestCase(type(f'{case.__name__}_{shell}', (case,), {'shell': shell})))
    suite.addTests(loader.loadTestsFromTestCase(Rules))
    return suite


if __name__ == '__main__':
    unittest.main()
