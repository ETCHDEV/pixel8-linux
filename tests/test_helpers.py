#!/usr/bin/python3
"""Tests of the other helpers with a pretend /sys, sound system and clock. Needs no phone, no root and no gi."""
import contextlib
import glob
import importlib.machinery
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
FILES = os.environ.get('FILES', HERE + '/../files')


class Bus:
    """As much of gi as the helpers touch when they are loaded and tested."""
    class GLib:
        VariantType = str
        class Error(Exception):
            message = 'not there'
        PRIORITY_DEFAULT = 0
        timers = {}

        @classmethod
        def timeout_add(cls, ms, what):
            cls.timers[len(cls.timers) + 1] = what
            return len(cls.timers)

        @classmethod
        def source_remove(cls, n):
            cls.timers.pop(n)

        @staticmethod
        def Variant(_, value):
            return value

        @staticmethod
        def unix_signal_add(*_):
            pass

        class MainLoop:
            def run(self):
                pass

            def quit(self):
                pass

    class Gio:
        class DBusCallFlags:
            NO_AUTO_START = 2

        class DBusSignalFlags:
            NONE = 0

        class BusType:
            SYSTEM, SESSION = 1, 2

        class BusNameOwnerFlags:
            REPLACE, ALLOW_REPLACEMENT = 1, 2

        @staticmethod
        def bus_own_name(*_):
            pass

        @staticmethod
        def bus_get_sync(_):
            return Bus.modem

        class SubprocessFlags:
            STDOUT_PIPE = 1

        class Subprocess:
            @staticmethod
            def new(*_):
                raise Bus.GLib.Error

    class Modem:
        """ModemManager with these calls: {path: state}, None if it does not run. gone is over before one can ask."""
        def __init__(self, calls):
            self.calls = calls

        def signal_subscribe(self, *_):
            pass

        def call_sync(self, name, path, iface, method, args, *_):
            if self.calls is None or method == 'Get' and self.calls[path] == 'gone':
                raise Bus.GLib.Error
            voice = {'/m': {'org.freedesktop.ModemManager1.Modem.Voice': {'Calls': list(self.calls)}}, '/other': {}}
            return mock.Mock(unpack=lambda: (voice if method == 'GetManagedObjects' else self.calls[path],))


def load(name):
    gi = types.ModuleType('gi')
    gi.require_version = lambda *_: None
    gi.repository = types.ModuleType('gi.repository')
    gi.repository.Gio, gi.repository.GLib = Bus.Gio, Bus.GLib
    Bus.GLib.timers = {}
    with mock.patch.dict(sys.modules, {'gi': gi, 'gi.repository': gi.repository}), mock.patch.dict(os.environ):
        loader = importlib.machinery.SourceFileLoader(name.replace('-', '_'), f'{FILES}/usr/lib/pixel8/{name}')
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
    return module


class Test(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.out = io.StringIO()
        redirect = contextlib.redirect_stdout(self.out)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def put(self, path, text=''):
        os.makedirs(os.path.dirname(self.root + path), exist_ok=True)
        with open(self.root + path, 'w') as f:
            f.write(str(text))

    def read(self, path):
        with open(self.root + path) as f:
            return f.read()

    def load(self, name):
        m = load(name)
        m.glob = types.SimpleNamespace(glob=lambda p: glob.glob(self.root + p))
        return m


class CallAudio(Test):
    def setUp(self):
        super().setUp()
        self.m = m = self.load('call-audio')
        self.sinks, self.default, self.mixer = {'speakers': 100, 'earphones': 25}, 'speakers', {}
        self.broken = set()

        def run(*c):
            if c[0] in self.broken:
                return None
            if c[0] == 'amixer':
                if c[-2][5:] in self.broken:
                    return None
                self.mixer[c[-2][5:]] = c[-1]
                return ''
            if c[1] == 'get-default-sink':
                return self.default + '\n'
            if c[2] not in self.sinks:
                return None
            if c[1] == 'get-sink-volume':
                return f'Volume: front-left: 1 /  {self.sinks[c[2]]}% / 0 dB'
            self.sinks[c[2]] = int(c[3][:-1])
            return ''
        m.run = run
        m.stay_awake = lambda on: None

    def call(self, state):
        self.m.calls['/call'] = state
        self.m.update()

    def test_other_output_in_the_middle(self):
        self.call(4)
        self.assertEqual(self.sinks, {'speakers': 60, 'earphones': 25})
        self.default = 'earphones'
        self.sinks['speakers'] = 80         # the volume keys
        self.m.apply_volume()
        self.call(7)
        self.assertEqual((self.sinks, self.m.call_volume), ({'speakers': 100, 'earphones': 25}, .8))
        self.assertEqual(self.mixer['Call Downlink Switch'], 'off')

    def test_output_that_is_gone(self):
        self.call(4)
        del self.sinks['speakers']
        self.default = 'earphones'
        self.call(7)
        self.assertEqual((self.sinks, self.m.in_call, self.m.call_volume), ({'earphones': 25}, False, .6))

    def test_no_sound_system(self):
        self.broken.add('pactl')
        self.call(4)
        self.assertEqual((self.mixer['Call Downlink Switch'], self.m.in_call), ('on', True))
        self.assertEqual(self.mixer['Earpiece Playback Volume'], str(round(817 + 8 * (-14 - 36 * .4))))

    def test_sound_card_comes_later(self):
        self.broken.add('Call Downlink Switch')
        self.call(4)
        self.assertFalse(self.m.in_call)
        self.assertEqual(self.sinks['speakers'], 100)
        self.broken.clear()
        self.m.again()
        self.assertTrue(self.m.in_call)

    def test_it_stops_trying(self):
        self.broken.add('amixer')
        self.call(4)
        for _ in range(30):
            if self.m.retry:
                self.m.again()
        self.assertEqual((self.m.retry, self.m.in_call), (0, False))
        self.call(7)
        self.assertEqual(self.m.failed, 0)

    def main(self, calls):
        """A new run of the program, while ModemManager has these calls."""
        Bus.modem = Bus.Modem(calls)
        self.mixer.clear()
        m = self.m
        m.shutil = mock.Mock()
        # The loop only runs for a moment here, and what comes after it is not the test
        with mock.patch.object(m, 'stop') as stop:
            m.main()
            self.assertEqual(stop.called, m.in_call)
        return self.mixer.get('Call Downlink Switch')

    def test_start_without_a_call(self):
        for calls in None, {}, {'/c': 7}, {'/c': 'gone'}:
            self.m.calls.clear()
            self.assertEqual((self.main(calls), self.m.in_call), ('off', False), calls)

    def test_start_in_the_middle_of_a_call(self):
        """After the sound system was started again, or after a crash: the call has sound, and the end is noticed."""
        self.assertEqual((self.main({'/call': 4}), self.m.in_call), ('on', True))
        self.call(7)
        self.assertEqual((self.mixer['Call Downlink Switch'], self.m.in_call), ('off', False))

    def test_outputs_come_after_the_start_of_the_call(self):
        """WirePlumber was started again in a call, and has made no outputs yet."""
        real, self.sinks = self.sinks, {}
        for self.default in '', 'auto_null', '@DEFAULT_SINK@', 'speakers':
            self.m.in_call = False
            self.call(4)
            self.assertEqual((self.m.in_call, self.m.sink, self.m.media_volume), (True, None, None))
        self.sinks = real

        def event(line):
            self.m.sink_event(mock.Mock(read_line_finish_utf8=lambda _: (line, 0)), None)
        self.m.GLib.PRIORITY_DEFAULT = 0
        event("Event 'new' on sink-input #7")
        self.assertIsNone(self.m.sink)
        event("Event 'new' on sink #5")
        self.assertEqual((self.m.sink, self.m.media_volume, self.sinks['speakers']), ('speakers', 1, 60))
        self.sinks['speakers'] = 80             # the volume keys
        event("Event 'change' on sink #5")
        self.assertEqual(self.mixer['Earpiece Playback Volume'], str(round(817 + 8 * (-14 - 36 * .2))))
        self.call(7)
        self.assertEqual(self.sinks['speakers'], 100)

    def test_start_while_it_rings(self):
        self.assertEqual((self.main({'/call': 3}), self.m.in_call), ('off', False))
        self.call(4)
        self.assertEqual(self.mixer['Call Downlink Switch'], 'on')

    def test_the_mixer_is_only_told_changes(self):
        self.call(4)
        told = []
        run = self.m.run
        self.m.run = lambda *c: (told.append(c), run(*c))[1]
        for _ in range(5):
            self.assertTrue(self.m.apply_volume())
        self.assertEqual([c for c in told if c[0] == 'amixer'], [])
        self.sinks['speakers'] = 40
        self.m.apply_volume()
        self.m.speaker = True
        self.m.apply_volume()
        self.assertEqual([c[-2] for c in told if c[0] == 'amixer'], ['name=Earpiece Playback Volume', 'name=Speaker Playback Volume'])
        self.broken.add('Speaker Playback Volume')
        self.sinks['speakers'] = 50
        self.assertFalse(self.m.apply_volume())
        self.broken.clear()
        self.assertTrue(self.m.apply_volume())      # tried again
        self.assertEqual(self.mixer['Speaker Playback Volume'], '673,673')

    def test_real_run(self):
        m = self.load('call-audio')
        self.assertEqual((m.run('echo', 'a'), m.run('false'), m.run('no-such-program')), ('a\n', None, None))


class Clock:
    """time for a program that runs in a loop. Ends it after a while."""
    def __init__(self, end):
        self.t, self.end, self.at = 0.0, end, {}

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds
        for when in sorted(w for w in self.at if w <= self.t):
            self.at.pop(when)()
        if self.t >= self.end:
            raise SystemExit


class Thermal(Test):
    ZONES = ('north', 'camera', 'soc-board', 'charging', 'display', 'battery', 'neutral', 'skin', 'usb-pwr')

    def setUp(self):
        super().setUp()
        self.m = self.load('thermal')
        self.off = []
        self.m.turn_off = lambda: self.off.append(1)
        for i, n in enumerate(self.ZONES):
            self.put(f'/sys/class/thermal/thermal_zone{i}/type', 'max170xx_battery' if n == 'battery' else n + '-thermal')
        self.heat(30)
        for n in (0, 4, 8):
            d = f'/sys/devices/system/cpu/cpu{n}/cpufreq/'
            self.put(d + 'scaling_available_frequencies', ' '.join(str(x * 100) for x in range(1, 21)))
            self.put(d + 'scaling_max_freq', 2000)

    def heat(self, t, only=None):
        for i, n in enumerate(self.ZONES):
            if only in (None, n):
                self.put(f'/sys/class/thermal/thermal_zone{i}/temp', t if isinstance(t, str) else int(t * 1000))

    def gpu(self):
        self.put('/sys/class/devfreq/1f000000.gpu/available_frequencies', '100 200 300 400 500 600 700 800 900 1000 1100 1200')
        self.put('/sys/class/devfreq/1f000000.gpu/max_freq', 1200)

    def big(self):
        return int(self.read('/sys/devices/system/cpu/cpu8/cpufreq/scaling_max_freq'))

    def go(self, seconds, *args, **at):
        self.clock = Clock(seconds)
        self.clock.at = {int(k[1:]): v for k, v in at.items()}
        self.m.time = self.clock
        with mock.patch.object(sys, 'argv', ['thermal', *args]), mock.patch.object(self.m.signal, 'signal'):
            try:
                self.m.main()
                return 'ended'
            except SystemExit:
                return 'running'

    def test_no_graphics(self):
        seen = []
        self.heat(45)
        self.assertEqual(self.go(300, t60=lambda: seen.append(self.big())), 'running')
        self.assertLess(seen[0], 1000)
        self.assertEqual(self.big(), 2000)          # free again at the end
        self.assertEqual(self.out.getvalue().count('going on without: graphics'), 1)

    def test_graphics_come_later(self):
        self.gpu_seen = []
        self.heat(47)
        self.assertEqual(self.go(400, t130=self.gpu, t390=lambda: self.gpu_seen.append(
            int(self.read('/sys/class/devfreq/1f000000.gpu/max_freq')))), 'running')
        self.assertLess(self.gpu_seen[0], 1200)

    def test_limit_of_a_run_that_was_killed(self):
        self.put('/sys/devices/system/cpu/cpu8/cpufreq/scaling_max_freq', 300)
        seen = []
        self.go(30, t5=lambda: seen.append(self.big()))
        self.assertEqual(seen, [2000])

    def test_a_sensor_fails(self):
        for name in ('neutral', 'battery'):
            with self.subTest(name):
                seen = []
                self.heat(45)
                self.heat('', name)
                self.assertEqual(self.go(300, t200=lambda: seen.append(self.big())), 'running')
                self.assertLess(seen[0], 1000)

    def test_a_sensor_is_busy_for_a_moment(self):
        self.heat(45)
        seen = []
        self.go(100, t50=lambda: self.heat(''), t53=lambda: (seen.append(self.big()), self.heat(45)), t90=lambda: seen.append(self.big()))
        self.assertLess(max(seen), 1000)

    def test_too_hot(self):
        self.heat(56)
        self.go(20)
        self.assertEqual(self.off, [1])
        self.heat(30)
        self.heat(61, 'battery')
        self.off.clear()
        self.go(60)
        self.assertGreater(len(self.off), 1)        # it did not work

    LIMIT = '/sys/class/power_supply/max77759-charger/charge_control_limit'

    def charge(self, seconds, *times, start=2266770, most=2266770, **at):
        """The charge limit at these times and after the end."""
        self.put(self.LIMIT, start)
        self.put(self.LIMIT + '_max', most)
        seen = []
        for t in times:
            before = at.get(f't{t}', lambda: None)
            at[f't{t}'] = lambda before=before: (seen.append(int(self.read(self.LIMIT))), before())
        self.go(seconds, **at)
        return seen + [int(self.read(self.LIMIT))]

    def test_charging_when_cool(self):
        self.assertEqual(self.charge(400, 5, 390), [640000, 2266770, 500000])       # starts low, and stops low

    def test_charging_when_the_case_is_hot(self):
        # 40 °C everywhere is a case of 39.4, 48 everywhere is 47.1
        cool, hot, later, end = self.charge(900, 300, 500, 890, t300=lambda: self.heat(40), t500=lambda: self.heat(30))
        self.assertEqual((cool, later, end), (2266770, 2266770, 500000))
        self.assertTrue(500000 <= hot <= 1500000, hot)      # slower, step by step
        self.assertEqual(self.charge(400, 300, 320, t300=lambda: self.heat(48)), [2266770, 0, 0])

    def test_charging_is_never_raised_above_the_limit_of_the_battery(self):
        seen = []
        self.assertEqual(self.charge(300, 250, start=0, most=1000000, t240=lambda: seen.append(self.read(self.LIMIT))), [1000000, 500000])
        self.assertEqual(seen, ['1000000'])

    def test_charging_without_a_sensor(self):
        for name in ('north', 'neutral', 'usb-pwr', 'battery'):
            with self.subTest(name):
                self.heat(30)
                self.assertEqual(self.charge(600, 300, 590, t300=lambda: self.heat('', name)), [2266770, 500000, 500000])
        self.heat(50)
        self.heat('', 'neutral')
        self.assertEqual(self.charge(300, 290), [0, 0])
        shutil.rmtree(self.root + '/sys/class/thermal')
        self.assertEqual(self.charge(300, 100), [500000, 500000])

    def test_hot_socket(self):
        self.assertEqual(self.charge(900, 300, 320, 420, 890, t300=lambda: self.heat(46, 'usb-pwr'), t320=lambda: self.heat(43, 'usb-pwr'),
                                     t420=lambda: self.heat(41, 'usb-pwr')), [2266770, 0, 0, 2266770, 500000])
        self.assertEqual(self.out.getvalue().count('the USB socket is too hot'), 1)
        self.assertEqual(self.out.getvalue().count('the USB socket is cool again'), 1)

    INPUT = '/sys/class/power_supply/max77759-charger/input_current_limit'

    def test_less_current_through_a_hot_socket(self):
        self.put(self.INPUT, 3000000)
        seen = []
        look = lambda: seen.append(int(self.read(self.INPUT)))
        self.charge(500, t290=look, t300=lambda: self.heat(46, 'usb-pwr'), t320=look, t330=lambda: self.put(self.INPUT, 2200000), t350=look,
                    t360=lambda: self.heat(41, 'usb-pwr'), t380=look)
        self.assertEqual(seen, [3000000, 100000, 100000, 10000000])     # the kernel lowers the last one to what the cable allows
        self.assertEqual(self.charge(300, 5, 290), [640000, 2266770, 500000])

    def test_kernel_that_looks_after_the_socket(self):
        """Only its own part is left to the kernel, and also if the charger driver comes late."""
        self.put('/sys/class/thermal/cooling_device0/type', 'cpufreq-cpu0')
        cools = lambda: self.put('/sys/class/thermal/cooling_device9/type', 'max77759-charger')
        self.heat(46, 'usb-pwr')
        self.assertEqual(self.charge(900, 100, 300, 890, t200=cools), [0, 2266770, 2266770, 500000])
        self.heat(47)
        self.assertEqual(self.charge(300, 290)[0], 0)

    def test_socket_that_was_hot_before_a_restart(self):
        self.heat(43, 'usb-pwr')
        self.assertEqual(self.charge(100, 5, 90, start=0), [0, 0, 0])
        self.assertIn('so not charging', self.out.getvalue())
        self.heat(41, 'usb-pwr')
        self.assertEqual(self.charge(400, 5, 390, start=0), [640000, 2266770, 500000])

    def test_somebody_else_changes_the_limit(self):
        """Like the charger driver, which forgets it when it starts again."""
        self.heat(48)
        reset = lambda: self.put(self.LIMIT, 2266770)
        self.assertEqual(self.charge(400, 290, 310, t300=reset), [0, 0, 0])
        self.heat(30)
        self.assertEqual(self.charge(400, 290, 310, t300=lambda: self.put(self.LIMIT, 500000)), [2266770, 2266770, 500000])
        self.assertEqual(self.charge(400, 290, 390, t295=lambda: os.remove(self.root + self.LIMIT)), [2266770, 2266770, 500000])

    def test_charger_that_is_not_ready(self):
        self.assertEqual(self.charge(400, 5, 390, start=0, most=0, t20=lambda: self.put(self.LIMIT + '_max', 2266770)), [0, 2266770, 500000])

    def test_show_changes_nothing(self):
        self.heat(60)
        self.put(self.LIMIT, 1234567)
        self.put(self.LIMIT + '_max', 2266770)
        self.put(self.INPUT, 3000000)
        self.put('/sys/devices/system/cpu/cpu8/cpufreq/scaling_max_freq', 300)
        self.assertEqual(self.go(300, '--show'), 'running')
        self.assertEqual((self.read(self.LIMIT), self.read(self.INPUT), self.big(), self.off), ('1234567', '3000000', 300, []))
        self.assertIn('case', self.out.getvalue())

    def test_slow_charging_is_said(self):
        self.heat('', 'north')
        self.charge(300)
        self.assertIn('north (charging with at most 0.5 A)', self.out.getvalue().replace('graphics ', ''))
        self.assertIn('not running any more, so charging with at most 0.5 A', self.out.getvalue())

    def test_limit_after_a_kill(self):
        with open(f'{FILES}/usr/lib/pixel8/charge-slow') as f:
            self.put('/charge-slow', f.read().replace('f=/sys', f'f={self.root}/sys'))
        run = lambda: subprocess.run(['sh', self.root + '/charge-slow'], check=True, stderr=subprocess.PIPE).stderr
        self.assertEqual(run(), b'')        # no charger
        for before, after in ((2266770, 500000), (500000, 500000), (0, 0)):
            self.put(self.LIMIT, before)
            self.assertEqual((run(), int(self.read(self.LIMIT))), (b'', after))

    def test_no_sensors(self):
        shutil.rmtree(self.root + '/sys/class/thermal')
        self.assertEqual(self.go(1000), 'ended')
        self.assertEqual(self.out.getvalue().count('\n'), 1)
        self.assertEqual(self.go(1000, '--wait'), 'running')


class PanelGlow(Test):
    REG = '''+/dev/tmd3719/0/als
  histo_weight_r=146\n  histo_weight_g=806\n  histo_weight_b=72
  histo_roi_left=260\n  histo_roi_top=260\n  histo_roi_right=400\n  histo_roi_bottom=400
  histo_luma_eq0=0 4096 0 1e0\n  histo_dbv_eq0=0 4096 0 2e0\n  histo_fallback_luma=128.0
+/dev/tmd3719/0/panel-b/als
  histo_weight_r=216\n  histo_weight_g=736\n  histo_weight_b=72
  histo_roi_left=260\n  histo_roi_top=260\n  histo_roi_right=400\n  histo_roi_bottom=400
  histo_luma_eq0=0 4096 0 1e0\n  histo_dbv_eq0=0 4096 0 3e0\n  histo_fallback_luma=128.0
'''

    def setUp(self):
        super().setUp()
        self.m = self.load('panel-glow')
        self.m.SETTINGS = self.root + '/fw/'

    def parts(self, driver):
        self.put('/sys/devices/usf/iio:device1/name', 'usf_als')
        self.put('/sys/devices/usf/panel_glow', 1)
        os.makedirs(self.root + '/sys/bus/iio/devices')
        os.symlink(self.root + '/sys/devices/usf/iio:device1', self.root + '/sys/bus/iio/devices/iio:device1')
        self.put(f'/sys/bus/mipi-dsi/drivers/{driver}/x')
        d = '/sys/class/backlight/19440000.dsi.0'
        self.put(d + '/actual_brightness', 1000)
        self.put(d + '/max_brightness', 3514)
        self.put(d + '/bl_power', 0)
        os.makedirs(self.root + d + '/device')
        os.symlink(self.root + f'/sys/bus/mipi-dsi/drivers/{driver}', self.root + d + '/device/driver')
        self.put('/sys/class/backlight/00-monitor/actual_brightness', 5)
        self.put('/sys/kernel/debug/dri/1/crtc-0/histogram', '0 0 7')
        self.put('/fw/shiba_dvt.reg', self.REG)

    def go(self, seconds, *args, at=()):
        self.clock = self.m.time = Clock(seconds)
        self.clock.at = dict(at)
        with mock.patch.object(sys, 'argv', ['panel-glow', *args]), mock.patch.object(self.m.signal, 'signal'), mock.patch.dict(os.environ):
            os.environ.pop('PIXEL8_ALS', None)
            self.waits = []
            self.m.Need.sleep = self.announce
            try:
                self.m.main()
                return 'ended'
            except SystemExit:
                return 'running'

    event = False               # whether the kernel announces that a sensor starts

    def announce(self, seconds):
        self.waits.append(seconds)
        before = self.read('/sys/devices/usf/panel_glow')
        self.clock.sleep(seconds)
        return self.event and before != self.read('/sys/devices/usf/panel_glow')

    def test_nobody_needs_it(self):
        for event in False, True:
            with self.subTest(event):
                shutil.rmtree(self.root, ignore_errors=True)
                self.parts('panel-google-shoreline')
                on, off = (lambda: self.put('/sys/devices/usf/panel_glow', 1)), (lambda: self.put('/sys/devices/usf/panel_glow', 0))
                off()
                self.event = event
                self.go(3600, at={1000: on, 1100: off})
                # Only a kernel that has announced it once is trusted to do it again
                self.assertEqual(set(self.waits[:400]), {2})
                self.assertEqual(self.waits[-1], 30 if event else 2)

    def test_first_need_is_seen_soon(self):
        """After the login the light must not run up, whether the kernel announces it or not."""
        for begin in 21, 35, 61:
            with self.subTest(begin):
                shutil.rmtree(self.root, ignore_errors=True)
                self.parts('panel-google-shoreline')
                self.put('/sys/devices/usf/panel_glow', 0)
                seen = []
                real = self.m.Picture.luma
                with mock.patch.object(self.m.Picture, 'luma', lambda p: seen.append(self.clock.t) or real(p)):
                    self.go(100, at={begin: lambda: self.put('/sys/devices/usf/panel_glow', 1)})
                self.assertLessEqual(seen[0] - begin, 2)

    def test_real_file(self):
        """The first look has to clear what poll() reports, or it would never wait."""
        self.put('/f', '1\n')
        need = load('panel-glow').Need(self.root + '/f')
        self.assertTrue(need.read())
        self.put('/f', '0\n')
        self.assertFalse(need.read())

    def test_still_picture(self):
        self.parts('panel-google-shoreline')
        looks = []
        real = self.m.Picture.luma
        self.m.Picture.luma = lambda p: looks.append(self.clock.t) or real(p)
        change = lambda: self.put('/sys/kernel/debug/dri/1/crtc-0/histogram', '0 7 0')
        self.go(60, '--always', at={30: change})
        self.assertLess(len(looks), 70)
        after = [t for t in looks if t >= 30]
        self.assertLessEqual(after[0], 31)
        self.assertAlmostEqual(after[1] - after[0], .25)    # quick again

    def test_both_screens(self):
        for driver, light in (('shoreline', '2000'), ('bigsurf', '3000')):
            with self.subTest(driver):
                shutil.rmtree(self.root, ignore_errors=True)
                self.parts('panel-google-' + driver)
                self.assertEqual(self.go(.2, '--always'), 'running')
                self.assertEqual(self.read('/sys/devices/usf/panel_glow').split()[0], light)

    def test_light_is_off(self):
        self.parts('panel-google-shoreline')
        self.put('/sys/class/backlight/19440000.dsi.0/bl_power', 4)
        self.assertEqual(self.go(20, '--always'), 'running')
        self.assertEqual(self.read('/sys/devices/usf/panel_glow'), '1')

    def test_unknown_screen(self):
        self.parts('panel-other')
        self.assertEqual(self.go(1000, '--always'), 'ended')
        self.assertEqual(self.read('/sys/devices/usf/panel_glow'), '1')
        self.assertEqual(self.out.getvalue().count('\n'), 1)

    def test_nothing_there(self):
        self.assertEqual(self.go(1000), 'ended')
        self.assertIn('usf_als is missing', self.out.getvalue())
        self.assertLess(self.clock.t, 130)
        self.assertEqual(self.go(1000, '--wait'), 'running')

class SpeakerStop(unittest.TestCase):
    def test_stuck_programs(self):
        """One floods its output that nobody reads any more, one does not listen."""
        m = load('speaker-rotate')
        for code in ("import sys\nwhile 1: sys.stdout.write('x' * 9999)",
                     "import signal, time\nsignal.signal(15, signal.SIG_IGN)\ntime.sleep(60)"):
            p = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            time.sleep(.5)
            start = time.monotonic()
            m.end(p)
            self.assertLess(time.monotonic() - start, 5)


class SpeakerRotate(Test):
    """With real processes: pretend programs in a folder of their own."""
    DUMP = '[ { "id": %d, "info": { "state": "running", "props": { "node.name": "pixel8_speakers" } } }\n]\n'

    def setUp(self):
        super().setUp()
        self.programs = []
        self.addCleanup(self.end)
        self.put('/run/wayland-0')
        # Fails the first time, ends the second time, then stays
        self.program('pw-dump', f"""echo x >> {self.root}/starts
case $(wc -l < {self.root}/starts | tr -d ' ') in
1) echo "no sound system" >&2; exit 1;;
2) printf '{self.DUMP % 40}'; sleep 1;;
*) printf '{self.DUMP % 41}'; exec sleep 60;;
esac""")
        self.program('monitor-sensor', 'echo "orientation changed: left-up"; exec sleep 60')
        self.program('pw-cli', f'echo "$2" >> {self.root}/turned')

    def program(self, name, text):
        self.put('/bin/' + name, '#!/bin/sh\n' + text + '\n')
        os.chmod(self.root + '/bin/' + name, 0o755)

    def start(self, *args, wayland='wayland-0'):
        with open(f'{FILES}/usr/lib/pixel8/speaker-rotate') as f:
            text = f.read().replace('AGAIN, MOST = 5, 60 ', 'AGAIN, MOST = .1, .4 ')
        self.put('/speaker-rotate', text)
        env = dict(os.environ, PATH=self.root + '/bin:' + os.environ['PATH'], XDG_RUNTIME_DIR=self.root + '/run', WAYLAND_DISPLAY=wayland)
        p = subprocess.Popen([sys.executable, self.root + '/speaker-rotate', *args], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.programs.append(p)
        return p

    def end(self):
        for p in self.programs:
            p.terminate()
            p.wait()

    def lines(self, name, count, seconds=10):
        """What the pretend programs have written, as soon as it is that much."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if os.path.exists(self.root + name) and len(self.read(name).split()) >= count:
                break
            time.sleep(.05)
        return self.read(name).split() if os.path.exists(self.root + name) else []

    def test_sound_system_comes_later_and_starts_again(self):
        p = self.start('--wait')
        self.assertEqual(self.lines('/turned', 2), ['40', '41'])
        self.assertIsNone(p.poll())

    def test_with_systemd_it_ends(self):
        self.assertEqual(self.start().wait(10), 1)

    def test_it_ends_with_the_desktop(self):
        self.program('pw-dump', 'exit 1')
        p = self.start('--wait')
        time.sleep(.5)
        self.assertIsNone(p.poll())
        os.unlink(self.root + '/run/wayland-0')
        self.assertEqual(p.wait(10), 0)

    def test_it_ends_with_the_session(self):
        """With X11 there is no socket, but the folder of the session goes."""
        self.program('pw-dump', f'echo x >> {self.root}/starts; exit 1')
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        p = self.start('--wait', wayland='')
        time.sleep(2)
        self.assertIsNone(p.poll())
        self.assertLess(len(self.lines('/starts', 1)), 9)       # the pauses get longer
        os.rename(self.root + '/run', self.root + '/run-gone')
        self.assertEqual(p.wait(10), 0)

    def test_second_login(self):
        self.program('pw-dump', f'echo x >> {self.root}/starts; exec sleep 60')
        first = self.start('--wait')
        self.assertEqual(len(self.lines('/starts', 1)), 1)
        second = self.start('--wait')
        self.assertEqual(first.wait(10), 0)     # the sensor belongs to the newest login
        self.assertEqual(len(self.lines('/starts', 2)), 2)
        self.assertIsNone(second.poll())


class Services(Test):
    def text(self, name, kind='system'):
        with open(f'{FILES}/usr/lib/systemd/{kind}/{name}') as f:
            return f.read()

    def test_no_service_starts_for_ever_every_few_seconds(self):
        for name, kind in (('pixel8-thermal', 'system'), ('pixel8-panel-glow', 'system'), ('pixel8-call-audio', 'user')):
            text = self.text(name + '.service', kind)
            seconds = int(re.search(r'RestartSec=(\d+)', text)[1])
            minutes, burst = re.search(r'\[Unit\][^[]*StartLimitIntervalSec=(\d+)min\nStartLimitBurst=(\d+)', text).groups()
            self.assertLess(seconds * int(burst), int(minutes) * 60)

    def test_without_pygobject(self):
        """It says so once and is not started again."""
        self.put('/gi.py', 'raise ImportError("no gi")')
        for name, kind in (('call-audio', 'user'),):
            r = subprocess.run([sys.executable, f'{FILES}/usr/lib/pixel8/{name}'], env=dict(os.environ, PYTHONPATH=self.root),
                               capture_output=True, text=True, timeout=20)
            self.assertEqual((r.returncode, r.stderr), (78, ''))
            self.assertIn('PyGObject is missing', r.stdout)
            self.assertIn('RestartPreventExitStatus=78\n', self.text(f'pixel8-{name}.service', kind))

    def test_slow_charging_after_a_kill(self):
        self.assertIn('ExecStopPost=/usr/lib/pixel8/charge-slow\n', self.text('pixel8-thermal.service'))
        self.assertTrue(os.path.exists(f'{FILES}/usr/lib/pixel8/charge-slow'))

    def test_the_way_back_after_a_kill(self):
        stop = re.findall(r'ExecStopPost=-?(.*)', self.text('systemd-suspend.service.d/pixel8.conf'))
        self.assertIn('suspend --restore', stop[0])
        self.assertEqual(stop[1], 'systemctl thaw user.slice')


if __name__ == '__main__':
    unittest.main()
