#!/usr/bin/python3
"""Tests of camera/build.sh: which way it takes, and that a library which does not fit is never put in front. No compiler."""
import glob
import os
import re
import shutil
import subprocess
import tempfile
import unittest

CAMERA = os.path.dirname(os.path.abspath(__file__)) + '/../camera'

# The distribution's library is a text file here: the symbols, one in each line. nm and the compiler only read it
SYMBOLS = '0001 T _ZN9libcamera6CameraC1Ev\n0002 W _ZN9libcamera4weakEv\n'
TOOLS = {
    'ldconfig': 'echo "	libcamera.so.0.7 (libc6,AArch64) => $SYS/usr/lib/libcamera.so.0.7"\n'
                'echo "	libcamera.so.0.9 (libc6,AArch64) => /opt/pixel8/lib/camera/libcamera.so.0.9"',
    'nproc': 'echo 2',
    'sed': 'case $1 in -i) exit 0 ;; esac; PATH=/usr/bin:/bin exec sed "$@"',   # -i is another thing on a Mac
    'curl': 'for url; do :; done; echo "$url" >> "$LOG"; cat "$SYS/source.tar.gz"',
    'git': 'echo "git $*" >> "$LOG"',
    'dpkg': 'exit 1',
    'pkg-config': 'exit 0',
    'pipewire': 'echo "Linked with libpipewire 1.6.8"',
    'ninja': 'mkdir -p build/spa/plugins/libcamera; echo plugin > build/spa/plugins/libcamera/libspa-libcamera.so',
    'install': 'mkdir -p "$(dirname "$5")"; cp "$4" "$5"',
    'nm': 'for f; do :; done; cat "$f"',
    'g++': 'while [ "$1" != -o ]; do shift; done; echo \'#!/bin/sh\ncat "$LD_LIBRARY_PATH/numbers"\' > "$2"; chmod +x "$2"',
    'meson': '''echo "meson $*" >> "$LOG"
[ "$1" = install ] || exit 0
case "$*" in *--destdir*) for to; do :; done ;; *) exit 0 ;; esac
new=$to$TO/lib/camera
mkdir -p "$new/include" "$new/bin"
cp "$SYS"/new/* "$new/"''',
}


class Build(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        for name, text in TOOLS.items():
            self.write('/bin/' + name, '#!/bin/sh\n' + text + '\n')
            os.chmod(self.root + '/bin/' + name, 0o755)
        self.write('/etc/ld.so.conf', 'include /etc/ld.so.conf.d/*.conf\n')
        self.write('/fork/spa/plugins/libcamera/libcamera-source.cpp', '')
        for f in re.findall(r'(?:src|include)/\S+', self.part('tar -cf', '\tcd')):
            self.write('/fork/' + f + '/file', '')
        subprocess.run(['tar', '-czf', self.root + '/source.tar.gz', '-C', self.root, 'fork'], check=True)
        self.release('0.7.0')
        # What an older version of the setup had put there
        self.write('/opt/lib/libcamera.so.0.8', 'old')
        self.write('/opt/lib/spa-0.2/libcamera/libspa-libcamera.so', 'old')

    @staticmethod
    def part(begin, end):
        with open(CAMERA + '/build.sh') as f:
            text = f.read()
        text = text[text.index(begin):]
        return text[:text.index(end)]

    def write(self, path, text):
        os.makedirs(os.path.dirname(self.root + path), exist_ok=True)
        with open(self.root + path, 'w') as f:
            f.write(text)

    def release(self, release, words='18PipelineHandlerUVC 21SimplePipelineHandler libyuv.so.0'):
        shutil.rmtree(self.root + '/usr', ignore_errors=True)
        for side in '/usr/lib/', '/new/':
            self.write(side + 'libcamera-base.so.' + release, SYMBOLS)
            self.write(side + 'libcamera.so.' + release, SYMBOLS)
            self.write(side + 'numbers', '1 AeEnable 1\n2 AeState 3\n')
        self.write('/usr/lib/libcamera.so.' + release, SYMBOLS + words)
        self.write('/new/libcamera.so.' + release, SYMBOLS + words + '\nours')
        os.symlink('libcamera.so.' + release, self.root + '/usr/lib/libcamera.so.0.7')

    def build(self, *args):
        work = tempfile.mkdtemp(dir=self.root)
        env = dict(os.environ, PATH=self.root + '/bin:' + os.environ['PATH'], PIXEL8_ROOT=self.root, SYS=self.root,
                   TO=self.root + '/opt', LOG=self.root + '/log')
        self.write('/log', '')
        r = subprocess.run(['sh', CAMERA + '/build.sh', *(args or (self.root + '/opt', work))], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.root + '/log') as f:
            self.log = f.read()
        return r.stdout

    def there(self, path):
        return os.path.exists(self.root + '/opt/' + path)

    def in_front(self):
        self.assertTrue(self.there('lib/camera/libcamera.so.0.7.0'))
        self.assertFalse(self.there('lib/libcamera.so.0.8'))
        self.assertFalse(self.there('lib/spa-0.2'))

    def only_pipewire(self, why):
        # Also one that was there before must not stay in front of the distribution's library
        self.write('/opt/lib/camera/libcamera.so.0.7.0', 'old')
        self.assertIn(why, self.build())
        self.assertFalse(self.there('lib/camera'))
        self.assertTrue(self.there('lib/spa-0.2/libcamera/libspa-libcamera.so'))

    def test_same_release(self):
        self.build()
        self.in_front()
        self.assertIn('/v0.7.0/', self.log)
        self.assertIn('/patches/0.7.0/', self.log)

    def test_no_other_camera_is_lost(self):
        self.build()
        self.assertIn('-Dpipelines=exynos-becore,simple,uvcvideo ', self.log)

    def test_needs(self):
        self.assertEqual(self.build('needs').split(), ['libyuv-devel'])

    def test_unknown_release(self):
        self.release('0.9.1')
        self.only_pipewire('no patches for libcamera 0.9.1')

    def test_no_libcamera(self):
        self.write('/bin/ldconfig', '#!/bin/sh\nexit 1\n')
        self.only_pipewire('no patches')

    def test_linker_that_reads_no_folder(self):
        self.write('/etc/ld.so.conf', '/usr/local/lib\n')
        self.only_pipewire('the linker of this system')

    def test_missing_symbol(self):
        for library in 'libcamera', 'libcamera-base':
            with self.subTest(library):
                self.release('0.7.0')
                self.write(f'/new/{library}.so.0.7.0', '0002 W _ZN9libcamera4weakEv\n')
                self.only_pipewire('would not fit')

    def test_symbol_that_programs_bring_themselves(self):
        self.write('/new/libcamera.so.0.7.0', '0001 T _ZN9libcamera6CameraC1Ev\n')
        self.build()
        self.in_front()

    def test_other_numbers_of_controls(self):
        self.write('/new/numbers', '1 AeEnable 1\n2 New 3\n3 AeState 3\n')
        self.only_pipewire('would not fit')

    def test_more_controls(self):
        self.write('/new/numbers', '1 AeEnable 1\n2 AeState 3\n40001 Ours 1\n')
        self.build()
        self.in_front()

    def test_symbols_that_cannot_be_read(self):
        self.write('/bin/nm', '#!/bin/sh\nexit 1\n')
        self.only_pipewire('would not fit')


class Patches(unittest.TestCase):
    def test_each_has_its_author(self):
        patches = glob.glob(CAMERA + '/patches/*/*.patch')
        self.assertTrue(patches)
        for p in patches:
            with open(p) as f:
                head = f.read(2000)
            self.assertRegex(head, r'(?m)^From: .+ <.+@.+>$', p)
            self.assertRegex(head, r'(?m)^Subject: \[PATCH\] ', p)

    def test_releases(self):
        names = sorted(os.listdir(CAMERA + '/patches'))
        self.assertEqual([n for n in names if not re.fullmatch(r'\d+\.\d+\.\d+|all', n)], [])
        self.assertIn(re.search(r'NEWEST=(\S+)', Build.part('NEWEST=', '\n\n')).group(1), names)


if __name__ == '__main__':
    unittest.main()
