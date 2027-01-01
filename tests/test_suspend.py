#!/usr/bin/python3
"""Tests of files/usr/lib/pixel8/suspend with a pretend /sys, /proc, /dev/input and clock.

python3 tests/test_suspend.py, or make check. Needs no phone and no root.
"""
import errno
import importlib.machinery
import importlib.util
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.environ.get('SUSPEND', HERE + '/../files/usr/lib/pixel8/suspend')
loader = importlib.machinery.SourceFileLoader('suspend', FILE)
s = importlib.util.module_from_spec(importlib.util.spec_from_loader('suspend', loader))
loader.exec_module(s)

PANEL = '/sys/class/backlight/19440000.dsi.0/brightness'
MONITOR = '/sys/class/backlight/ddcci5/brightness'
TOUCH = '/sys/class/input/input3/inhibited'
KEYS = '/sys/class/input/input1/inhibited'
RTC = '/sys/class/rtc/rtc0'
BATTERY = '/sys/class/power_supply/max170xx_battery'
MODEM = 's5xxx-wakeup'
EPOCH = 1700000000


class Pretend(s.Phone):
    """The files are real ones in a folder. Time only passes in wait() and enter()."""
    def __init__(self, root):
        super().__init__()
        self.root = root
        self.t, self.off = 1000.0, 0.0
        self.wakes, self.later, self.log = [], [], []
        self.events, self.expected = 7, None
        self.calls = self.no_bus = False
        self.lit = 0            # seconds awake with light, from the freeze on
        self.frozen = False
        self.commands_work = True
        for path, text in {
                '/sys/power/state': 'freeze mem', '/sys/power/wake_lock': '', '/sys/power/wakeup_count': '7',
                '/sys/power/pm_wakeup_irq': '', PANEL: '900', MONITOR: '50',
                RTC + '/wakealarm': '', RTC + '/since_epoch': EPOCH,
                BATTERY + '/type': 'Battery', BATTERY + '/capacity': '80', BATTERY + '/status': 'Discharging',
                '/sys/class/power_supply/usb/type': 'USB', '/sys/class/power_supply/usb/online': '0',
                '/sys/class/input/input3/capabilities/abs': '260800000000003', '/sys/class/input/input3/properties': '2',
                TOUCH: '0', '/sys/class/input/input1/capabilities/abs': '0', '/sys/class/input/input1/properties': '0',
                KEYS: '0', '/proc/timer_list': 'Timer List Version: v0.10', '/run/systemd/system/x': ''}.items():
            self.put(path, text)
        os.makedirs(root + '/dev/input')

    # what the tests do

    def put(self, path, text):
        os.makedirs(os.path.dirname(self.root + path), exist_ok=True)
        with open(self.root + path, 'w') as f:
            f.write(str(text))

    def at(self, seconds, what):
        self.later.append((self.t + seconds, what))
        self.later.sort(key=lambda x: x[0])

    def wake(self, after, irq=MODEM, then=None, error=0, abort=False):
        """The next sleep: how long, the interrupt that ends it, what happens at that moment."""
        self.wakes.append((after, irq, then, error, abort))

    def alarm(self, pid, due=None, clock=8, ticks=0):
        self.put(f'/proc/{pid}/fdinfo/5', f'pos:\t0\nflags:\t02\nmnt_id:\t15\nino:\t1\nclockid: {clock}\nticks: {ticks}\n'
                 'settime flags: 01\nit_value: ({}, {})\nit_interval: (0, 0)\n'.format(
                     *divmod(max(int((due - self.t) * 1e9), 1) if due else 0, 10 ** 9)))
        fd = f'{self.root}/proc/{pid}/fd'
        os.makedirs(fd, exist_ok=True)
        if not os.path.islink(fd + '/5'):
            os.symlink('anon_inode:[timerfd]', fd + '/5')

    def running_alarm(self, pid, due):
        """One whose program is frozen: its file follows the clock."""
        def tick():
            self.alarm(pid, due if due > self.t else None, ticks=int(due <= self.t))
        self.ticking = tick
        tick()

    ticking = on_freeze = staticmethod(lambda: None)

    def event_now(self):
        self.events += 1
        self.put('/sys/power/wakeup_count', self.events)

    def pressed(self, code, kind=1, value=1):
        os.write(self.writer, s.EVENT.pack(0, 0, kind, code, value))

    def add_input(self):
        path = self.root + '/dev/input/event1'
        os.mkfifo(path)
        self.put('/sys/class/input/event1/device/name', 'power key')
        self.reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        self.writer = os.open(path, os.O_WRONLY)

    # in place of the system

    def now(self):
        return self.t

    def asleep(self):
        return self.off

    def pass_time(self, seconds, awake):
        end = self.t + seconds
        while self.later and self.later[0][0] <= end:
            when, what = self.later.pop(0)
            self.t = max(self.t, when)
            what()
        if awake and self.frozen and self.read(PANEL) != '0':
            self.lit += seconds
        self.t = end
        self.put(RTC + '/since_epoch', EPOCH + int(self.t - 1000))
        self.ticking()

    def wait(self, seconds):
        self.pass_time(seconds, True)

    def listen(self):
        self.message = lambda: self.heard
        self.open_inputs()
        return not self.no_bus

    def ringing(self):
        return self.calls

    def expect_no_event(self, count):
        self.expected = int(count) if int(count) == self.events else None
        return self.expected is not None

    def allow_events(self):
        self.expected = None

    def enter(self):
        assert self.can_sleep() and not self.locks(), 'must not sleep now'
        assert self.read(PANEL) == '0' and self.read(TOUCH) == '1', 'the screen is on'
        self.log.append('sleep')
        assert len(self.log) < 60, 'does not end'
        if not self.wakes:
            raise AssertionError('nothing more to wake it')
        after, irq, then, error, abort = self.wakes.pop(0)
        if error or abort and self.expected is not None:
            return error or errno.EBUSY
        self.off += after
        self.pass_time(after, False)
        self.put('/sys/power/pm_wakeup_irq', '209' if irq else '')
        self.put('/sys/kernel/irq/209/actions', irq)
        if then:
            then()
        self.allow_events()
        return 0

    def command(self, *args, limit=30):
        self.log.append(' '.join(args).replace(self.root, ''))
        if 'freeze' in args:
            self.frozen = True
            self.on_freeze()
        if 'thaw' in args and self.commands_work:
            self.frozen = False
        return self.commands_work

    def systemd(self):
        return os.path.isdir(self.root + '/run/systemd/system')


class Test(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.p = Pretend(self.root)

    def go(self, why=None, sleeps=None, code=0, **kw):
        out = io.StringIO()
        with redirect_stdout(out):
            got = s.go(self.p)
        self.out = out.getvalue()
        if why:
            self.assertIn('awake because of: ' + why, self.out)
        if sleeps is not None:
            self.assertEqual(self.p.log.count('sleep'), sleeps, self.out)
        self.assertEqual(got, code, self.out)
        # However it ends: light, touch and programs are back
        self.assertEqual(self.p.read(PANEL), kw.get('level', '900'))
        self.assertEqual(self.p.read(TOUCH), '0')
        self.assertEqual((self.p.read(MONITOR), self.p.read(KEYS)), ('50', '0'))
        self.assertFalse(self.p.frozen)
        self.assertFalse(os.path.exists(self.root + s.SAVED))
        self.assertEqual(self.p.lit, 0, 'light during a background wake')
        return self.out

    # the ones that worked before

    def test_modem_wakes_without_a_reason(self):
        for _ in range(9):
            self.p.wake(40)
        self.p.wake(5, 'power-key')
        self.go('power-key', 10)
        self.assertIn('slept 365 s in 10 parts', self.out)

    def test_rtcwake(self):
        self.p.put(RTC + '/wakealarm', EPOCH + 60)
        self.p.wake(20)
        self.p.wake(38.5, 's2mpg-rtc', lambda: self.p.put(RTC + '/wakealarm', ''))
        self.go('alarm', 2)

    def test_cable(self):
        def plug():
            self.p.put('/sys/class/typec/port0-partner/x', '')
        self.p.wake(20, '7-0025', lambda: self.p.at(.7, plug))
        self.go('usb cable', 1)

    def test_cable_taken_out(self):
        self.p.put('/sys/class/typec/port0-partner/x', '')
        self.p.wake(20, '7-0066-topsys', lambda: shutil.rmtree(self.root + '/sys/class/typec/port0-partner'))
        self.go('usb cable', 1)

    def test_usb_chip_without_a_cable(self):
        self.p.wake(20, '7-0025')
        self.p.wake(20, 'power-key')
        self.go('power-key', 2)

    def test_cable_next_to_a_modem_wake(self):
        self.p.wake(20, MODEM, lambda: self.p.put('/sys/class/power_supply/usb/online', '1'))
        self.go('usb cable', 1)

    def test_power_flickers(self):
        online = '/sys/class/power_supply/usb/online'
        self.p.wake(20, MODEM, lambda: (self.p.at(1.4, lambda: self.p.put(online, '1')), self.p.at(1.8, lambda: self.p.put(online, '0'))))
        self.p.wake(20, 'power-key')
        self.go('power-key', 2)

    def test_kernel_that_does_not_name_the_interrupt(self):
        self.p.wake(20, 'power-key')
        self.assertNotIn('PM_DEBUG', self.go('power-key', 1))
        os.unlink(self.root + '/sys/power/pm_wakeup_irq')
        self.p.put(RTC + '/wakealarm', EPOCH + 60)
        self.p.wake(40)
        self.assertEqual(self.go('alarm').count('PM_DEBUG'), 1)

    def test_unknown_interrupt(self):
        self.p.wake(20, 'something-new')
        self.go('something-new', 1)

    # calls and texts

    def test_call_after_a_wake(self):
        for kind in ('call', 'text'):
            with self.subTest(kind):
                self.setUp()
                self.p.wake(20, MODEM, lambda: self.p.at(1.2, lambda: setattr(self.p, 'heard', kind)))
                self.go(kind, 1)

    def test_call_between_the_wait_and_the_sleep(self):
        # The kernel has counted the message, but the program that reads it was not done yet
        def call():
            self.p.event_now()
            self.p.at(.2, lambda: setattr(self.p, 'heard', 'call'))
        real = self.p.can_sleep
        def last_moment():
            if self.p.log.count('sleep') == 1 and self.p.events == 7:
                call()
            return real()
        self.p.can_sleep = last_moment
        self.p.wake(20)
        self.go('call', 1)

    def test_event_while_going_to_sleep(self):
        self.p.wake(20)
        self.p.wake(0, abort=True)
        self.p.wake(30, 'power-key')
        self.go('power-key', 3)

    def test_it_already_rings(self):
        self.p.calls = True
        self.go('call', 0)

    def test_nobody_to_tell_about_calls(self):
        self.p.no_bus = True
        self.p.wake(20)
        self.go(MODEM, 1)

    # alarms

    def test_alarm_of_a_program_while_awake_in_between(self):
        self.p.running_alarm(50, 1060.5)
        self.p.wake(59.5)       # the modem, one second before it rings
        self.go('alarm', 1)

    def test_alarm_all_around_a_wake(self):
        for n in range(-10, 60):
            with self.subTest(n):
                self.setUp()
                due = 1060 + n / 10
                self.p.running_alarm(50, due)
                self.p.wake(60)
                # the kernel sets the clock chip for it
                self.p.wake(max(due - 1061.7, 0), 's2mpg-rtc')
                self.go('alarm')
                self.assertLess(abs(self.p.t - due), 4)

    def test_wake_by_the_clock_without_a_name(self):
        self.p.running_alarm(50, 1060)
        self.p.wake(60, '')
        self.go('alarm', 1)

    def test_alarm_set_at_the_last_moment(self):
        self.p.on_freeze = lambda: self.p.running_alarm(50, 1060.5)
        self.p.wake(59.5)
        self.go('alarm', 1)

    def test_alarm_soon_after_the_start(self):
        self.p.running_alarm(50, 1001.5)
        self.go('alarm', 0)

    def test_alarm_of_a_posix_timer(self):
        def line():
            left = int((1070 - self.p.t) * 1e9)
            self.p.put('/proc/timer_list', 'active timers:\n #0: <00000000a1b2c3d4>, hrtimer_wakeup, S:01\n # expires at 1-2 nsecs [in 5 to 5 nsecs]\n'
                       f' #1: <00000000deadbeef>, alarmtimer_fired, S:01\n # expires at 99-99 nsecs [in {left} to {left} nsecs]\n' if left > 0 else '')
        self.p.ticking = line
        line()
        self.p.wake(30)
        self.p.wake(37.5)
        self.go('alarm', 2)

    def test_alarm_that_was_switched_off(self):
        self.p.alarm(50, 1060)
        self.p.wake(30, MODEM, lambda: self.p.alarm(50))
        self.p.wake(100, 'power-key')
        self.go('power-key', 2)

    def test_program_that_never_reads_its_timer(self):
        self.p.alarm(50, ticks=3)
        self.p.wake(20)
        self.p.wake(20, MODEM, lambda: self.p.alarm(50, ticks=4))
        self.go('alarm', 2)

    def test_old_alarm_of_the_clock_chip(self):
        self.p.put(RTC + '/wakealarm', EPOCH - 5000)
        self.p.wake(20, 'power-key')
        self.go('power-key', 1)

    def test_other_timers_do_not_count(self):
        self.p.alarm(50, 1010, clock=1)
        self.p.wake(20)
        self.p.wake(20, 'power-key')
        self.go('power-key', 2)

    # keys

    def test_key_while_awake_in_between(self):
        self.p.add_input()
        self.p.wake(20, MODEM, lambda: self.p.at(1, lambda: self.p.pressed(114)))
        self.go('power key', 1)

    def test_double_tap(self):
        self.p.add_input()
        self.p.wake(20, 'aoc-mbox', lambda: self.p.pressed(143))
        self.go('power key', 1)

    def test_touch_release_and_old_keys_do_not_count(self):
        self.p.add_input()
        self.p.pressed(116)     # the key that sent the phone to sleep
        self.p.wake(20, MODEM, lambda: (self.p.pressed(116, value=0), self.p.pressed(330), self.p.pressed(53, kind=3, value=700)))
        self.p.wake(20, 'power-key')
        self.go('power-key', 2)

    def test_device_that_goes_away(self):
        self.p.add_input()
        self.p.wake(20, MODEM, lambda: (os.close(self.p.writer), os.close(self.p.reader)))
        self.p.wake(20, 'power-key')
        self.go('power-key', 2)
        self.assertEqual(self.p.inputs, {})

    # battery

    def battery(self, start, levels):
        self.p.put(BATTERY + '/capacity', start)
        for level in levels:
            self.p.wake(20, 'max170xx_battery', lambda level=level: self.p.put(BATTERY + '/capacity', level))

    def test_battery_falls_below_a_mark(self):
        self.battery(7, [6, 5])
        self.go('low battery', 2)

    def test_battery_is_low_already(self):
        self.battery(5, [5, 4, 3, 2])
        self.go('low battery', 4)

    def test_weak_port(self):
        # The cable stays in, but the port gives less than the phone needs
        for status in ('Charging', 'Not charging', 'Full'):
            with self.subTest(status):
                self.setUp()
                self.p.put(BATTERY + '/status', status)
                self.p.put('/sys/class/power_supply/usb/online', '1')
                self.battery(30, [28, 10, 5, 3])
                self.p.at(30, lambda: self.p.put(BATTERY + '/status', 'Discharging'))
                self.go('low battery', 3)

    def test_mark_is_passed_while_it_says_charging(self):
        self.p.put(BATTERY + '/status', 'Charging')
        self.battery(6, [4, 4])
        self.p.at(30, lambda: self.p.put(BATTERY + '/status', 'Discharging'))
        self.go('low battery', 2)

    def test_battery_is_charged_in_between(self):
        self.p.put(BATTERY + '/status', 'Charging')
        self.battery(4, [20, 40, 6, 5])
        self.p.at(50, lambda: self.p.put(BATTERY + '/status', 'Discharging'))
        self.go('low battery', 4)

    def test_low_while_it_is_charged(self):
        self.p.put(BATTERY + '/status', 'Charging')
        self.battery(6, [5, 4, 5, 6])
        self.p.wake(20, 'power-key')
        self.go('power-key', 5)

    def test_level_goes_up_and_down_by_itself(self):
        self.battery(5, [6, 5, 6, 5])
        self.p.wake(20, 'power-key')
        self.go('power-key', 5)

    def test_battery_cannot_be_read_at_the_start(self):
        self.battery('', [7, 6, 5])
        self.go('low battery', 3)

    def test_battery_cannot_be_read_for_a_moment(self):
        self.battery(7, ['', 5])
        self.go('low battery', 2)

    def test_battery_of_a_keyboard(self):
        d = '/sys/class/power_supply/hid-kbd'
        for name, value in (('type', 'Battery'), ('scope', 'Device'), ('capacity', '9'), ('status', 'Discharging'), ('online', '1')):
            self.p.put(f'{d}/{name}', value)
        self.p.wake(20, MODEM, lambda: (self.p.put(d + '/capacity', 3), self.p.put(d + '/online', 0)))
        self.p.wake(20, 'power-key')
        self.go('power-key', 2)

    # who keeps the phone awake

    def lock(self, name):
        self.p.put('/sys/power/wake_lock', name)
        self.p.event_now()

    def test_lock_is_released(self):
        # Pretend.enter() stops the test if one is held
        self.p.wake(20, MODEM, lambda: (self.lock('exynos-modem-rfs'), self.p.at(8, lambda: self.lock(''))))
        self.p.wake(20, 'power-key')
        self.go('power-key', 2)
        self.assertGreater(self.p.t, 1048)

    def test_lock_at_the_start(self):
        self.lock('exynos-modem-rfs')
        self.p.at(4, lambda: self.lock(''))
        self.p.wake(20, 'power-key')
        self.go('power-key', 1)
        self.assertGreater(self.p.t, 1024)

    def test_lock_for_good(self):
        self.lock('a b')
        self.go('kept awake by a, b', 0, code=1)
        self.assertNotIn('systemctl freeze user.slice', self.p.log)
        self.assertLess(self.p.t, 1035)

    def test_lock_for_good_after_a_sleep(self):
        self.p.wake(20, MODEM, lambda: self.lock('a'))
        self.go('kept awake by a', 1)

    def test_key_while_a_lock_is_held(self):
        self.p.add_input()
        self.p.wake(20, MODEM, lambda: (self.lock('a'), self.p.at(6, lambda: self.p.pressed(116))))
        self.go('power key', 1)
        self.assertLess(self.p.t, 1027)

    def test_driver_that_never_ends(self):
        # As before there was a count: it may not stop the phone from sleeping, and not cost much time in each round
        self.p.wakeup_count = lambda: None
        self.p.put('/sys/class/wakeup/wakeup4/name', 'stuck')
        self.p.put('/sys/class/wakeup/wakeup4/active_time_ms', '5000')
        for _ in range(5):
            self.p.wake(20)
        self.p.wake(20, 'power-key')
        self.go('power-key', 6)
        self.assertLess(self.p.t, 1000 + 120 + 6 + 5 * 2)

    def test_kernel_without_a_count(self):
        self.p.wakeup_count = lambda: ''
        self.p.wake(20)
        self.p.wake(20, 'power-key')
        self.go('power-key', 2)
        self.assertLess(self.p.t, 1043)

    def test_events_all_the_time(self):
        # A driver that reports something every moment may not stop it either
        for _ in range(s.MAX_STRICT):
            self.p.wake(0, abort=True)
        self.p.wake(20, 'power-key', abort=True)
        self.go('power-key', s.MAX_STRICT + 1)

    # the phone can not sleep

    def test_sleep_is_switched_off(self):
        os.unlink(self.root + '/sys/power/state')
        os.symlink('/dev/null', self.root + '/sys/power/state')
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(s.go(self.p), 1)
        self.assertIn('switched off', out.getvalue())
        self.assertEqual((self.p.log, self.p.t, self.p.read(PANEL)), ([], 1000, '900'))

    def test_kernel_without_sleep(self):
        self.p.put('/sys/power/state', '')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(s.go(self.p), 1)
        self.assertEqual(self.p.log, [])

    def test_sleep_is_switched_off_later(self):
        def off():
            os.unlink(self.root + '/sys/power/state')
            os.symlink('/dev/null', self.root + '/sys/power/state')
        self.p.wake(20, MODEM, off)
        self.go('sleep is switched off', 1)

    def test_driver_refuses(self):
        for _ in range(3):
            self.p.wake(0, error=errno.EIO)
        self.go('the phone does not sleep', 3, code=1)
        self.assertLess(self.p.t, 1010)

    def test_driver_is_busy_for_a_while(self):
        for _ in range(6):
            self.p.wake(0, error=errno.EBUSY)
        self.p.wake(20, 'power-key')
        self.go('power-key', 7)

    def test_always_busy(self):
        for _ in range(20):
            self.p.wake(0, error=errno.EBUSY)
        self.go('the phone does not sleep', s.MAX_BUSY, code=1)

    def test_woken_at_once(self):
        for _ in range(20):
            self.p.wake(.1)
        self.go('the phone does not sleep (woken at once)', s.MAX_BUSY)

    # screen, touch, programs

    def test_somebody_sets_the_brightness(self):
        self.p.wake(20, MODEM, lambda: self.p.put(PANEL, '300'))
        self.p.wake(20, 'power-key')
        self.go('power-key', 2, level='300')

    def test_screen_was_off_already(self):
        self.p.put(PANEL, '0')
        self.p.wake(20, 'power-key')
        self.go('power-key', 1, level='0')

    def test_killed(self):
        def die():
            raise MemoryError
        self.p.wake(20, MODEM, die)
        self.p.restore = self.p.thaw = lambda: None     # nothing of it runs after a SIGKILL
        with self.assertRaises(MemoryError), redirect_stdout(io.StringIO()):
            s.go(self.p)
        self.assertEqual((self.p.read(PANEL), self.p.read(TOUCH)), ('0', '1'))
        # and then what systemd starts, or the next sleep
        s.Phone.restore(self.other())
        self.assertEqual((self.p.read(PANEL), self.p.read(TOUCH)), ('900', '0'))
        self.assertFalse(os.path.exists(self.root + s.SAVED))

    def other(self):
        p = s.Phone()
        p.root = self.root
        return p

    # without systemd nobody else cleans up. With real processes

    def start(self, enter):
        shutil.rmtree(self.root + '/run/systemd')
        code = f'''
import importlib.machinery, importlib.util, os, signal, sys, time
sys.dont_write_bytecode = True
time.CLOCK_BOOTTIME = getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC)    # not on every computer
loader = importlib.machinery.SourceFileLoader('suspend', {FILE!r})
s = importlib.util.module_from_spec(importlib.util.spec_from_loader('suspend', loader))
loader.exec_module(s)
s.Phone.root = {self.root!r}
s.Phone.listen = lambda self: True
def enter(self):
    print('dark', self.read({PANEL!r}), self.read({TOUCH!r}), flush=True)
    {enter}
s.Phone.enter = enter
sys.argv = ['suspend']
sys.exit(s.main())
'''
        p = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.assertEqual(p.stdout.readline(), 'dark 0 1\n')
        return p

    def is_back(self):
        self.assertEqual((self.p.read(PANEL), self.p.read(TOUCH)), ('900', '0'))
        self.assertFalse(os.path.exists(self.root + s.SAVED))

    def test_killed_without_systemd(self):
        p = self.start('os.kill(os.getpid(), signal.SIGKILL)')
        self.assertIn('killed by signal 9', p.stdout.read())
        self.assertEqual(p.wait(10), 1)
        self.is_back()

    def test_told_to_stop_without_systemd(self):
        p = self.start('time.sleep(1); return 0')
        p.send_signal(signal.SIGTERM)
        self.assertIn('told to stop', p.stdout.read())
        self.assertEqual(p.wait(10), 0)
        self.is_back()

    def test_the_one_that_waits_is_killed(self):
        p = self.start('time.sleep(1); return 0')
        p.kill()
        self.assertIn('told to stop', p.stdout.read())      # ends when the other one has
        self.is_back()

    def test_an_error_inside(self):
        def fail():
            raise RuntimeError
        self.p.wake(20, MODEM, fail)
        with self.assertRaises(RuntimeError):
            s.go(self.p)
        self.assertEqual((self.p.read(PANEL), self.p.read(TOUCH), self.p.frozen), ('900', '0', False))

    def test_told_to_stop(self):
        self.p.wake(20, MODEM, self.p.stop)
        self.go('told to stop', 1)

    def test_systemd_does_not_thaw(self):
        self.p.put('/sys/fs/cgroup/user.slice/cgroup.freeze', '1')
        self.p.wake(20, 'power-key', lambda: setattr(self.p, 'commands_work', False))
        with redirect_stdout(io.StringIO()):
            s.go(self.p)
        self.assertEqual(self.p.read('/sys/fs/cgroup/user.slice/cgroup.freeze'), '0')

    def test_without_systemd(self):
        shutil.rmtree(self.root + '/run/systemd')
        self.p.wake(20)
        self.p.wake(20, 'power-key')
        self.go('power-key', 2)
        self.assertEqual(self.p.log, ['sleep', 'sleep'])

    def test_hooks_of_packages(self):
        hook = '/usr/lib/systemd/system-sleep/kepler'
        self.p.put(hook, '#!/bin/sh')
        os.chmod(self.root + hook, 0o755)
        self.p.put('/usr/lib/systemd/system-sleep/readme', '')
        self.p.wake(20)
        self.p.wake(20, 'power-key')
        self.go('power-key', 2)
        self.assertEqual(self.p.log, [hook + ' pre suspend', 'systemctl freeze user.slice', 'sleep', 'sleep',
                               'systemctl thaw user.slice', hook + ' post suspend'])

    # the parts that talk to the kernel

    def test_count_is_not_waited_for_without_a_limit(self):
        p = self.other()
        self.assertEqual(p.wakeup_count(), '7')
        os.unlink(self.root + '/sys/power/wakeup_count')
        self.assertEqual(p.wakeup_count(), '')
        os.mkfifo(self.root + '/sys/power/wakeup_count')    # blocks, like the kernel while a lock is held
        self.assertIsNone(p.wakeup_count(.1))

    def test_real_write(self):
        p = self.other()
        self.assertEqual(p.enter(), 0)
        self.assertEqual(p.read('/sys/power/state')[:3], 'mem')
        self.p.put('/sys/power/state', '')
        self.assertEqual(p.enter(), errno.EPERM)


if __name__ == '__main__':
    unittest.main()
