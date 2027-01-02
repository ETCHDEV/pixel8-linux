#!/usr/bin/python3
"""Tests of install.sh: what it does to the files of a system, also if it is interrupted. In a pretend system, no root."""
import os
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = os.path.dirname(os.path.abspath(__file__)) + '/../install.sh'


class Files(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.write('/sys/usr/lib/theirs.conf', 'theirs')
        self.write('/sys/usr/lib/same.conf', 'ours')
        self.write('/sys/usr/lib/other.conf', 'not our business')
        self.begin = self.tree()
        self.offer(theirs='ours', same='ours', new='ours')

    def write(self, path, text):
        os.makedirs(os.path.dirname(self.root + path), exist_ok=True)
        with open(self.root + path, 'w') as f:
            f.write(text)

    def offer(self, **files):
        shutil.rmtree(self.root + '/repo', ignore_errors=True)
        for name, text in files.items():
            self.write(f'/repo/usr/lib/{name}.conf', text)

    def tree(self):
        out = {}
        for d, _, names in os.walk(self.root + '/sys/usr'):
            for n in names:
                with open(d + '/' + n) as f:
                    out[n] = f.read()
        return out

    def run_(self, command, *before):
        """Run functions of the script. The words before it can put something in the place of a program."""
        env = dict(os.environ, PIXEL8_ROOT=self.root + '/sys')
        script = '\n'.join(['. "$1"', 'restorecon() { :; }', *before, command])
        return subprocess.run(['sh', '-c', script, 'sh', SCRIPT, self.root + '/repo'], env=env, capture_output=True, text=True)

    def put(self, *before):
        return self.run_('put "$2" files', *before)

    def undo(self, *before):
        return self.run_('undo_files', *before)

    def break_off(self, program, after):
        """This program ends the script at the call number after + 1, like a phone that goes off."""
        count = self.root + '/count'
        if os.path.exists(count):
            os.unlink(count)
        return f'{program}() {{ echo x >> {count}; [ "$(wc -l < {count})" -le {after} ] || exit 9; command {program} "$@"; }}'

    def test_there_and_back(self):
        self.assertEqual(self.put().returncode, 0)
        self.assertEqual(self.tree(), {'theirs.conf': 'ours', 'same.conf': 'ours', 'new.conf': 'ours', 'other.conf': 'not our business'})
        self.assertEqual(self.undo().returncode, 0)
        self.assertEqual(self.tree(), self.begin)       # also the one with the same content

    def test_newer_version(self):
        self.put()
        self.offer(theirs='ours 2', later='ours 2')
        self.assertEqual(self.put().returncode, 0)
        # What is no longer part of it is gone, or the one from before is back
        self.assertEqual(self.tree(), {'theirs.conf': 'ours 2', 'same.conf': 'ours', 'later.conf': 'ours 2', 'other.conf': 'not our business'})
        self.undo()
        self.assertEqual(self.tree(), self.begin)

    def test_interrupted_everywhere(self):
        """Wherever it breaks off, and also with a newer version after that, undo brings back the begin."""
        for program in 'cp', 'mv', 'install', 'rm':
            for after in range(9):
                for then in 'undo', 'newer', 'undo is interrupted':
                    with self.subTest(program=program, after=after, then=then):
                        self.tearDown()
                        self.setUp()
                        if then == 'undo is interrupted':
                            self.put()
                            self.undo(self.break_off(program, after))
                        else:
                            self.put(self.break_off(program, after))
                        if then == 'newer':
                            self.offer(theirs='ours 2', later='ours 2')
                            self.assertEqual(self.put().returncode, 0)
                            self.assertEqual(self.tree()['theirs.conf'], 'ours 2')
                        self.assertEqual(self.undo().returncode, 0)
                        left = {n: t for n, t in self.tree().items() if not n.endswith('.part')}
                        self.assertEqual(left, self.begin)

    def test_undo_without_anything(self):
        self.assertEqual(self.undo().returncode, 0)
        self.assertEqual(self.tree(), self.begin)

    def test_only_files_below_usr(self):
        self.write('/sys/etc/passwd', 'x')
        self.write('/sys/var/lib/pixel8/setup/files.files', '/etc/passwd\n/usr/../etc/passwd\n\n/usr/\n')
        self.assertEqual(self.undo().returncode, 0)
        self.assertTrue(os.path.exists(self.root + '/sys/etc/passwd'))
        self.assertEqual(self.tree(), self.begin)

    def test_file_for_the_linker(self):
        conf = '/etc/ld.so.conf.d/00-pixel8-camera.conf'
        self.write('/sys/etc/ld.so.conf.d/libc.conf', '/usr/local/lib\n')
        self.write('/repo' + conf, '/opt/pixel8/lib/camera\n')
        self.assertEqual(self.put().returncode, 0)
        self.assertTrue(os.path.exists(self.root + '/sys' + conf))
        self.assertEqual(self.undo().returncode, 0)
        self.assertEqual(os.listdir(self.root + '/sys/etc/ld.so.conf.d'), ['libc.conf'])

    def test_speakers_are_quiet_after_undo(self):
        state = """state.aocaudio {
	control.1 {
		iface MIXER
		name 'Digital PCM Volume'
		value 817
	}
	control.2 {
		iface MIXER
		name 'Analog PCM Volume'
		value 17
		comment {
			access 'read write'
			range '0 - 20'
		}
	}
	control.3 {
		iface MIXER
		name 'R Analog PCM Volume'
		value 17
	}
}
"""
        self.write('/sys/var/lib/alsa/asound.state', state)
        self.assertEqual(self.run_('quiet_state /var/lib/alsa/asound.state; quiet_state /not/there').returncode, 0)
        with open(self.root + '/sys/var/lib/alsa/asound.state') as f:
            self.assertEqual(f.read(), state.replace('value 17', 'value 0'))


if __name__ == '__main__':
    unittest.main()
