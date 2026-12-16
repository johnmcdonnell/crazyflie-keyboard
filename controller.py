#!/usr/bin/env python3
"""Keyboard attitude/thrust control for a stock, brushed Crazyflie 2.1.

Starts in practice mode. --live controls; --monitor reads telemetry only. No position commands.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import threading
import time

os.environ.setdefault('PYGAME_HIDE_SUPPORT_PROMPT', '1')
WORK_DIR = Path(__file__).resolve().parent / "work"
ZERO = (0.0, 0.0, 0.0, 0)
CONTROL_KEYS = {'w', 'a', 's', 'd', 'q', 'e', 'up', 'down', 'space'}


class StreamRecorder:
    """Bounded, nonblocking producer; separate writer persists JSONL every 0.5s."""
    def __init__(self, path, metadata):
        self.path = path
        self.queue = queue.Queue(maxsize=4096)
        self.finished = threading.Event()
        self.error = ''
        self.saved = 0
        self.last_flush = 0.0
        self.file = path.open('x')
        self.file.write(json.dumps({'stream': 'session', **metadata}) + '\n')
        self.file.flush()
        os.fsync(self.file.fileno())
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def append(self, sample):
        if self.finished.is_set():
            return
        try:
            self.queue.put_nowait(sample)
        except queue.Full:
            self.error = 'Recording queue full; samples lost'

    def run(self):
        written = 0
        deadline = time.monotonic() + 0.5
        try:
            while not self.finished.is_set() or not self.queue.empty():
                try:
                    sample = self.queue.get(timeout=0.05)
                    self.file.write(json.dumps(sample) + '\n')
                    written += 1
                except queue.Empty:
                    pass
                if time.monotonic() >= deadline:
                    self.file.flush()
                    os.fsync(self.file.fileno())
                    self.saved = written
                    self.last_flush = time.monotonic()
                    deadline = self.last_flush + 0.5
            self.file.flush()
            os.fsync(self.file.fileno())
            self.saved = written
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.file.close()

    def close(self):
        self.finished.set()
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            self.error = 'Recording writer did not finish; previously flushed data remains on disk'


def flight_status(info):
    if info is None:
        return False, 'Waiting for drone flight status'
    if info & 0x40:
        return False, 'DRONE LOCKED — inspect and place level before reset'
    if info & 0x80:
        return False, 'Crash detected — inspect drone and restart it before retrying'
    if info & 0x20:
        return False, 'Drone is tilted / upside down — place it level'
    if not info & 0x08:
        return False, 'Drone not ready to fly — motor output inhibited'
    return True, 'Drone permits flight'


def battery_text(voltage, percent):
    volts = f'{voltage:.2f} V'
    return volts if percent is None else f'{percent}%  {volts}'


@dataclass
class BatteryWarning:
    # Warn on sustained low voltage or any critical sample. Keep the warning
    # through voltage rebound on landing, until a new radio session starts.
    low_since: float | None = None
    last: float | None = None
    level: int = 0

    def update(self, now, volts):
        if self.last is None or now - self.last > .25 or volts > 3.2:
            self.low_since = None
        self.last = now
        if volts <= 3.0:
            self.level = 2
        elif volts <= 3.2:
            if self.low_since is None:
                self.low_since = now
            elif now - self.low_since >= 1.0:
                self.level = max(self.level, 1)


@dataclass
class Controls:
    enabled: bool = False
    running: bool = False
    throttle: float = 0.0
    message: str = 'Release controls, then press Enter to enable.'

    def stop(self, reason):
        self.enabled = self.running = False
        self.throttle = 0.0
        self.message = reason

    def enable(self, keys, focused, ready):
        if focused and ready and not (keys & CONTROL_KEYS):
            self.enabled = True
            self.running = False
            self.throttle = 0.0
            self.message = 'Hold Space, then use UP to increase throttle.'

    def step(self, keys, focused, ready, dt):
        if not focused or not ready or dt > 0.2 or 'escape' in keys:
            self.stop('Stopped. Release controls and press Enter to re-enable.')
        if not self.enabled:
            return ZERO
        if 'space' not in keys:
            if self.running:
                self.stop('Space released: motor cut. Enter to re-enable.')
            return ZERO
        if not self.running:
            self.running = True
            self.message = 'Manual control. Hold Space. ESC cuts motors.'
            return ZERO
        self.throttle = max(0.0, min(65.0, self.throttle +
                            (('up' in keys) - ('down' in keys)) * 12.0 * dt))
        if self.throttle == 0:
            return ZERO
        return (8.0 * (('d' in keys) - ('a' in keys)),
                8.0 * (('w' in keys) - ('s' in keys)),
                60.0 * (('e' in keys) - ('q' in keys)),
                int(self.throttle / 100.0 * 65535))


class OutputGate:
    """Independent sender-side latch, also exercised using a fake commander."""
    def __init__(self, cf, observe=None):
        self.cf = cf
        self.observe = observe
        self.active = False
        self.ever_active = False
        self.fault = ''

    def setpoint(self, target):
        self.cf.commander.send_setpoint(*target)
        if self.observe:
            self.observe(None, {'setpoint': target}, 'sent_setpoint')

    def stop(self):
        if self.active:
            # Mark inactive only after attempts, so finally can retry on failure.
            self.cf.commander.send_stop_setpoint()
            if self.observe:
                self.observe(None, {}, 'sent_stop')
            self.active = False
        if self.ever_active:
            # On firmware 2024.10, disarming while its two-second flying flag
            # remains set causes a latched lock. Stock CF2.1 auto-arms already.
            # Keep thrust at zero without sending an airborne disarm request.
            self.setpoint(ZERO)

    def tick(self, requested, target, age, healthy):
        if self.fault:
            self.stop()
            return
        if self.active and (age > 0.2 or not healthy):
            self.fault = 'Input or telemetry timed out. Restart the controller.'
        if self.fault or not requested or age > 0.2 or not healthy:
            self.stop()
            return
        if not self.active:
            self.setpoint(ZERO)
            self.active = True
            self.ever_active = True
            return
        self.setpoint(target)


class Radio:
    def __init__(self, uri, monitor=False):
        self.uri = uri
        self.monitor = monitor
        self.ready = False
        self.error = ''
        self.status = 'Connecting; motors disabled...'
        self.battery = None
        self.battery_percent = None
        self.warning = BatteryWarning()
        self.attitude = (0.0, 0.0)
        self.telemetry_at = 0.0
        self.supervisor_info = None
        self.grounded = False
        self.motors = None
        self.motors_at = 0.0
        self.snapshot = (False, ZERO, 0.0)
        self.records = deque(maxlen=24000)
        self.lock = threading.Lock()
        self.closed = threading.Event()
        WORK_DIR.mkdir(exist_ok=True)
        path = WORK_DIR / f'flight-stream-{time.time_ns()}.jsonl'
        self.recorder = StreamRecorder(path, {'uri': uri, 'monitor': monitor,
                                             'started_unix': time.time(), 'telemetry_period_ms': 50})
        print('Streaming recording: ' + str(path), flush=True)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def publish(self, running, target):
        with self.lock:
            self.snapshot = (running, target, time.monotonic())

    def healthy(self):
        return self.ready and not self.error and time.monotonic() - self.telemetry_at < 1.0

    def controls_ready(self):
        return self.healthy() and flight_status(self.supervisor_info)[0]

    def fail(self, *args):
        if not self.closed.is_set():
            # Closing the link emits disconnected too; preserve the root cause.
            if not self.error:
                self.error = str(args[-1]) if args else 'Radio disconnected'
                print('Controller stopped: ' + self.error, flush=True)
            self.ready = False

    def telemetry(self, timestamp, data, logconf):
        self.battery = data['pm.vbat']
        self.battery_percent = data.get('pm.batteryLevel')
        self.attitude = (data['stabilizer.roll'], data['stabilizer.pitch'])
        self.supervisor_info = int(data['supervisor.info'])
        self.grounded = data['sys.isFlying'] == 0 and data['stabilizer.thrust'] == 0
        self.telemetry_at = time.monotonic()
        self.warning.update(self.telemetry_at, self.battery)
        self.record(timestamp, data, 'attitude')

    def motor_telemetry(self, timestamp, data, logconf):
        self.motors = tuple(int(data[f'motor.m{i}']) for i in range(1, 5))
        self.motors_at = time.monotonic()
        self.record(timestamp, data, 'motors')

    def record(self, timestamp, data, stream):
        # RAM-only recording in callbacks: no disk writes on the control path.
        now = time.monotonic()
        with self.lock:
            enabled, requested, updated = self.snapshot
        sample = {
            'host_monotonic': now, 'drone_timestamp_ms': timestamp,
            'stream': stream, 'data': dict(data),
            'requested_setpoint': requested, 'output_requested': enabled,
            'input_age_s': now - updated if updated else None,
        }
        self.records.append(sample)
        if getattr(self, 'recorder', None):
            self.recorder.append(sample)

    def run(self):
        cf = gate = log = None
        logs = []
        try:
            import cflib.crtp
            from cflib.crazyflie import Crazyflie
            from cflib.crazyflie.log import LogConfig
            cflib.crtp.init_drivers()
            cache = WORK_DIR / 'crazyflie-cache'
            cf = Crazyflie(rw_cache=str(cache))
            connected = threading.Event()
            cf.fully_connected.add_callback(lambda uri: connected.set())
            cf.connection_failed.add_callback(self.fail)
            cf.connection_lost.add_callback(self.fail)
            cf.disconnected.add_callback(lambda uri: self.fail('Radio disconnected'))
            cf.open_link(self.uri)
            deadline = time.monotonic() + 20
            while not connected.wait(0.05):
                if self.closed.is_set():
                    return
                if self.error or time.monotonic() > deadline:
                    raise RuntimeError(self.error or 'Connection timed out. Check drone power and radio.')
            self.record(None, {name: dict(cf.param.values.get(name, {}))
                               for name in ['firmware', 'stabilizer', 'flightmode', 'motorPowerSet']}, 'configuration')
            if int(cf.param.get_value('motorPowerSet.enable')):
                raise RuntimeError('Motor override is enabled; refusing to start controls.')
            # This application assumes stock attitude mode, not angular-rate roll/pitch.
            for name, expected in [('stabModeRoll', 1), ('stabModePitch', 1), ('stabModeYaw', 0)]:
                value = int(cf.param.get_value('flightmode.' + name))
                if value != expected:
                    raise RuntimeError(f'Unsupported flightmode.{name}={value}; expected {expected}.')
            for name in ['althold', 'poshold', 'posSet', 'carefree']:
                if name in cf.param.values.get('flightmode', {}):
                    value = int(cf.param.get_value('flightmode.' + name))
                    if value:
                        raise RuntimeError(f'flightmode.{name} is enabled; manual thrust mode is required.')
            log = LogConfig(name='Keyboard telemetry', period_in_ms=50)
            for name in ['pm.vbat', 'stabilizer.roll', 'stabilizer.pitch', 'stabilizer.yaw', 'stabilizer.thrust']:
                log.add_variable(name, 'float')
            if 'batteryLevel' in cf.log.toc.toc.get('pm', {}):
                log.add_variable('pm.batteryLevel')
            log.add_variable('supervisor.info', 'uint16_t')
            log.add_variable('sys.isFlying', cf.log.toc.toc['sys']['isFlying'].ctype)
            cf.log.add_config(log)
            log.data_received_cb.add_callback(self.telemetry)
            log.error_cb.add_callback(lambda config, message: self.fail(message))
            log.start()
            logs.append(log)
            motor_log = LogConfig(name='Motor feedback', period_in_ms=50)
            for i in range(1, 5):
                motor_log.add_variable(f'motor.m{i}', cf.log.toc.toc['motor'][f'm{i}'].ctype)
            cf.log.add_config(motor_log)
            motor_log.data_received_cb.add_callback(self.motor_telemetry)
            motor_log.error_cb.add_callback(lambda config, message: self.fail(message))
            motor_log.start()
            logs.append(motor_log)
            for name, variables in [
                ('targets', ['ctrltarget.roll', 'ctrltarget.pitch', 'ctrltarget.yaw', 'ctrltarget.thrust']),
                ('controller', ['controller.roll', 'controller.pitch', 'controller.yaw', 'controller.cmd_thrust']),
            ]:
                extra = LogConfig(name=name, period_in_ms=50)
                for variable in variables:
                    group, field = variable.split('.')
                    extra.add_variable(variable, cf.log.toc.toc[group][field].ctype)
                cf.log.add_config(extra)
                extra.data_received_cb.add_callback(lambda ts, data, config: self.record(ts, data, config.name))
                extra.error_cb.add_callback(lambda config, message: self.fail(message))
                extra.start()
                logs.append(extra)
            gate = None if self.monitor else OutputGate(cf, self.record)
            self.ready = True
            self.status = 'Radio connected; waiting for telemetry'
            while not self.closed.wait(0.02):
                if self.monitor:
                    self.status = 'Read-only telemetry; no flight commands sent'
                    if self.error:
                        break
                    continue
                with self.lock:
                    requested, target, updated = self.snapshot
                if gate.active and self.healthy() and not flight_status(self.supervisor_info)[0]:
                    gate.stop()
                    self.fail(flight_status(self.supervisor_info)[1])
                    break
                gate.tick(requested, target, time.monotonic() - updated, self.controls_ready())
                if gate.fault:
                    self.fail(gate.fault)
                if self.error:
                    break
                status = flight_status(self.supervisor_info)[1]
                if status != self.status:
                    print(status, flush=True)
                self.status = status
        except Exception as exc:
            self.fail(str(exc))
        finally:
            self.ready = False
            if gate:
                # Firmware marks motors as flying for two seconds after thrust
                # reaches zero. Maintain zero setpoints beyond that interval so
                # closing a healthy radio does not trip its commander watchdog.
                deadline = time.monotonic() + (2.5 if gate.ever_active else 0)
                while True:
                    try:
                        gate.stop()
                    except Exception:
                        break
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.02)
            if cf:
                for entry in logs:
                    try:
                        entry.stop()
                    except Exception:
                        pass
                cf.close_link()

    def save_recording(self, path=None):
        # Called by the main thread after requesting stop. A slow radio close
        # must not let interpreter exit discard the daemon's RAM recording.
        if self.records:
            try:
                path = path or WORK_DIR / f'keyboard-trace-{time.time_ns()}.json'
                path.write_text(json.dumps({'uri': self.uri, 'error': self.error,
                                            'shutdown_complete': not self.thread.is_alive(),
                                            'samples': list(self.records)}, indent=2))
                print('Diagnostic recording saved: ' + str(path), flush=True)
            except OSError as exc:
                print('Could not save diagnostic recording: ' + str(exc), flush=True)

    def close(self):
        self.publish(False, ZERO)
        self.closed.set()
        self.thread.join(timeout=10)
        if self.thread.is_alive():
            print('Radio shutdown timed out; saving available telemetry. Motor stop is unconfirmed.', flush=True)
        self.save_recording()
        if getattr(self, 'recorder', None):
            self.recorder.close()
            print(f'Stream saved: {self.recorder.saved} records; error={self.recorder.error or "none"}', flush=True)


def reset_action(radio, controls):
    if radio is None or radio.monitor or controls.enabled or controls.running or controls.throttle:
        return None
    if radio.error or (radio.ready and radio.telemetry_at and not radio.healthy()):
        return 'Reconnect'
    now = time.monotonic()
    if (radio.healthy() and now - radio.telemetry_at < .4 and now - radio.motors_at < .4
            and radio.grounded and radio.motors == ZERO
            and all(abs(angle) <= 10 for angle in radio.attitude)):
        return 'Reset drone'
    return None


def restart_link(radio, action, cancelled):
    # The UI has latched output off and no longer publishes to this session.
    permitted = reset_action(radio, Controls()) == action
    radio.close()
    if radio.thread.is_alive():
        raise RuntimeError('Radio still busy. Close the app and retry.')
    if action != 'Reset drone' or cancelled.is_set():
        return ''
    if not permitted or radio.error:
        return 'Reset cancelled. Checking link.'
    from cflib.utils.power_switch import PowerSwitch
    switch = None
    try:
        switch = PowerSwitch(radio.uri)
        switch.reboot_to_fw()
    except Exception as exc:
        print('Reset unconfirmed:', exc, flush=True)
        return 'Reset unconfirmed. Check drone.'
    finally:
        if switch is not None:
            switch.close()
    cancelled.wait(3)
    return 'Reset sent. Check flight status.'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='Connect to the drone; Enter + held Space enables output')
    parser.add_argument('--monitor', action='store_true', help='Read-only live attitude; flight controls unavailable')
    parser.add_argument('--uri', default='radio://0/80/2M/E7E7E7E7E7')
    parser.add_argument('--screenshot', type=Path, help='Render practice UI once, without connecting')
    args = parser.parse_args()
    if args.screenshot and (args.live or args.monitor):
        parser.error('--screenshot cannot be combined with a live radio mode')
    if args.monitor and args.live:
        parser.error('Choose --monitor or --live')
    import pygame
    pygame.display.init()
    pygame.font.init()
    screen = pygame.display.set_mode((920, 690))
    pygame.display.set_caption('Crazyflie — ' + ('READ ONLY' if args.monitor else 'LIVE' if args.live else 'PRACTICE'))
    font = pygame.font.SysFont('Helvetica', 23)
    small = pygame.font.SysFont('Helvetica', 18)
    title = pygame.font.SysFont('Helvetica', 36, bold=True)
    clock = pygame.time.Clock()
    controls = Controls()
    radio = Radio(args.uri, monitor=args.monitor) if (args.live or args.monitor) else None
    keymap = {pygame.K_w: 'w', pygame.K_a: 'a', pygame.K_s: 's', pygame.K_d: 'd',
              pygame.K_q: 'q', pygame.K_e: 'e', pygame.K_UP: 'up', pygame.K_DOWN: 'down',
              pygame.K_SPACE: 'space', pygame.K_ESCAPE: 'escape'}
    button = pygame.Rect(682, 28, 202, 46)
    confirm = pygame.Rect(460, 28, 202, 46)
    until = 0
    notice = ''
    worker = ThreadPoolExecutor(max_workers=1)
    pending = None
    cancelled = threading.Event()
    running = True
    try:
        while running:
            dt = clock.tick(60) / 1000.0
            events = pygame.event.get()
            state = pygame.key.get_pressed()
            keys = {name for key, name in keymap.items() if state[key]}
            focused = pygame.key.get_focused()
            if pending and pending.done():
                try:
                    notice = pending.result()
                    radio = Radio(args.uri)
                except Exception as exc:
                    notice = str(exc)
                pending = None
            ready = radio.controls_ready() if args.live and radio else not (args.live or args.monitor)
            action = reset_action(radio, controls) if args.live else None
            if time.monotonic() >= until or action != 'Reset drone' or keys or not focused:
                until = 0
            click = None
            blocked = False
            enter = False
            for event in events:
                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    click = event.pos
                if event.type == pygame.QUIT:
                    running = False
                    blocked = True
                if event.type in (pygame.WINDOWFOCUSLOST, pygame.WINDOWMINIMIZED):
                    blocked = True
                if event.type == pygame.KEYUP and event.key == pygame.K_SPACE and controls.running:
                    blocked = True
                if event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_ESCAPE:
                        blocked = True
                    if event.key == pygame.K_RETURN and not getattr(event, 'repeat', False):
                        enter = True
            if until and enter:
                blocked = True
            if blocked or enter:
                until = 0
            elif action and click and focused and not keys and not state[pygame.K_RETURN]:
                if (until and confirm.collidepoint(click)) or (action == 'Reconnect' and button.collidepoint(click)):
                    until = 0
                    blocked = True
                    controls.stop('Output disabled')
                    radio.publish(False, ZERO)
                    notice = 'Resetting drone…' if action == 'Reset drone' else 'Reconnecting…'
                    pending = worker.submit(restart_link, radio, action, cancelled)
                    radio = None
                elif button.collidepoint(click) and not until:
                    until = time.monotonic() + 8
                else:
                    until = 0
            if blocked:
                controls.stop('Stopped. Release controls, then Enter to re-enable.')
            elif enter:
                controls.enable(keys, focused, ready)
            target = controls.step(keys, focused and not blocked, ready, dt)
            if radio:
                radio.publish(controls.running, target)
            screen.fill('#111a29')
            def text(value, y, color='#dbe6f5', face=font, x=36):
                screen.blit(face.render(value, True, color), (x, y))
            if args.monitor:
                text('Crazyflie / attitude check', 30, face=title)
                text('READ ONLY — flight keys disabled', 90, '#64dcb7')
                text('Remove props before handling. Start level and still.', 145)
                text('1. Rest level: roll and pitch should be near zero.', 205)
                text('2. Tilt nose up/down: watch pitch change smoothly.', 250)
                text('3. Tilt side to side: watch roll change smoothly.', 295)
                text('4. Return level: both should return near zero.', 340)
                if radio.battery is not None:
                    text(f'ROLL   {radio.attitude[0]:+6.1f}°', 410, face=title)
                    text(f'PITCH  {radio.attitude[1]:+6.1f}°', 465, face=title)
                    text(f'Battery {battery_text(radio.battery, radio.battery_percent)}', 525)
                fresh = radio.healthy()
                text(radio.error or ('Telemetry fresh' if fresh else 'Waiting for fresh telemetry — do not interpret readings'), 575,
                     '#64dcb7' if fresh else '#ffb86b', small)
                if radio.motors is not None:
                    text('Motor drive: ' + ' / '.join(str(v) for v in radio.motors), 615, face=small)
                text('No flight commands or parameter changes. Close window to finish.', 660, face=small)
                pygame.display.flip()
                continue
            text('Crazyflie / keyboard', 30, face=title)
            text('LIVE RADIO' if args.live else 'PRACTICE  /  no radio connection', 80, '#ffb86b' if args.live else '#64dcb7')
            if args.live:
                if controls.enabled:
                    action = None
                    notice = ''
                def draw_button(rect, label, color):
                    pygame.draw.rect(screen, color, rect, border_radius=9)
                    surface = small.render(label, True, '#ffffff')
                    screen.blit(surface, surface.get_rect(center=rect.center))
                if until:
                    draw_button(confirm, 'Confirm reset', '#a04425')
                label = 'Cancel' if until else 'Please wait…' if pending else action or 'Reset drone'
                draw_button(button, label, '#255f86' if action else '#354153')
                hint = notice
                if until:
                    hint = 'Keep level and clear of props. Motors may twitch.'
                elif radio and radio.warning.level and not radio.grounded:
                    hint = ''
                elif radio and not action:
                    hint = 'Press Esc to disable output' if controls.enabled else 'Waiting for level, grounded, zero motor readings'
                text(hint[:54], 88, '#ffb86b', small, x=416)
            text('OUTPUT ENABLED' if controls.running else ('READY — hold Space' if controls.enabled else 'OUTPUT DISABLED'), 128,
                 '#ffb86b' if controls.running else '#64dcb7')
            message_face = small.render(controls.message, True, '#dbe6f5')
            if args.live and message_face.get_width() > 405:
                message_face = pygame.transform.smoothscale(message_face, (405, message_face.get_height()))
            screen.blit(message_face, (36, 163))
            if args.live and radio:
                level = radio.warning.level
                fresh = radio.healthy()
                value = battery_text(radio.battery, radio.battery_percent) if fresh and radio.battery is not None else 'NO LIVE DATA'
                if level:
                    critical = level == 2
                    bg, fg = ('#b62037', '#ffffff') if critical else ('#ffbe56', '#111a29')
                    heading = 'CRITICAL BATTERY' if critical else 'LOW BATTERY'
                    message = 'Do not take off. Check battery.' if fresh and radio.grounded else 'LAND NOW'
                else:
                    bg, fg = '#203047', '#dbe6f5'
                    heading, message = 'BATTERY', 'Live telemetry' if fresh else 'Waiting for telemetry'
                pygame.draw.rect(screen, bg, (455, 117, 429, 78), border_radius=10)
                text(heading, 126, fg, font, x=470)
                reading = small.render(value, True, fg)
                screen.blit(reading, (868 - reading.get_width(), 126))
                text(message, 159, fg, font, x=470)
            pygame.draw.rect(screen, '#26354b', (36, 207, 848, 32), border_radius=8)
            if controls.throttle:
                pygame.draw.rect(screen, '#ffb86b', (36, 207, int(848 * controls.throttle / 100), 32), border_radius=8)
            text(f'Throttle {controls.throttle:4.1f}%   /   cap 65%   /   tilt limit 8 degrees', 254)
            text(f'Roll {target[0]:+.0f}°       Pitch {target[1]:+.0f}°       Turn {target[2]:+.0f}°/s', 289)
            for y, left, right in [(347, 'ENTER', 'Enable, with all control keys released'),
                                   (384, 'HOLD SPACE', 'Keep held while flying; release = motor cut'),
                                   (421, 'UP / DOWN', 'Increase / decrease throttle; release holds value'),
                                   (458, 'W A S D', 'Tilt forward / left / backward / right'),
                                   (495, 'Q / E', 'Turn left / right'),
                                   (532, 'ESC', 'Cut motors and disable output')]:
                text(left, y, '#64dcb7', small)
                text(right, y, face=small, x=220)
            status = radio.error or radio.status if radio else 'Practice changes indicators only. Close this window to finish.'
            if args.live and radio is None:
                status = notice
            if radio:
                recording = radio.recorder.error or f'REC: {radio.recorder.saved} saved'
                status = recording + ' / ' + status
            text(status[:100], 582, '#ffb86b' if radio and (radio.error or radio.recorder.error) else '#9badc5', small)
            if radio and radio.battery is not None:
                freshness = 'fresh' if time.monotonic() - radio.telemetry_at < 1 else 'STALE'
                text(f'Battery {battery_text(radio.battery, radio.battery_percent)}  /  attitude {radio.attitude[0]:+.1f}°, {radio.attitude[1]:+.1f}°  /  {freshness}', 610, face=small)
            if radio and radio.motors is not None:
                freshness = '' if time.monotonic() - radio.motors_at < 1 else ' (STALE)'
                text('Motor feedback: ' + ' / '.join(str(v) for v in radio.motors) + freshness, 636, face=small)
            text('Space release / focus loss CUTS motors. No automatic landing. First test: propellers removed.', 667, '#ffb86b', small)
            pygame.display.flip()
            if args.screenshot:
                pygame.image.save(screen, str(args.screenshot))
                running = False
    finally:
        cancelled.set()
        worker.shutdown(wait=True)
        if radio:
            radio.close()
        pygame.quit()


if __name__ == '__main__':
    main()
