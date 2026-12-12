# Crazyflie keyboard controller

A macOS keyboard controller for the brushed Crazyflie 2.1 with Crazyradio 2.0. Practice mode works without hardware. Live mode includes voltage alerts, flight status, motor feedback, a guarded reset and local recording.

## Setup

From the repository root with [uv](https://docs.astral.sh/uv/) installed, run

```sh
uv venv --python 3.14
uv pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests
.venv/bin/python controller.py
```

The tests use simulated hardware. The last command opens practice mode. After setup, either macOS launcher works from Finder. Recordings and radio caches stay in the ignored local `work/` directory.

## Before flying

For the motors-off sensor check, close any flight controller and double-click **Check Attitude.command**. This connects in read-only mode: flight keys cannot enable output, no nonzero flight commands are sent, and no parameters are changed. The radio library sends zero thrust when closing the link. Remove props before handling; start the drone still on a level surface. Watch the large roll/pitch readings while gently tilting nose up/down and then side to side, returning level between movements. Interpret readings only while telemetry is fresh. Motor drive should remain zero. Close the window when done; telemetry is saved under `work/`. This tests attitude reporting, not lift or position hold.

For your stock brushed Crazyflie 2.1 and Crazyradio 2.0. Double-click **Start Keyboard Controller.command** and select P for practice or L for live radio. Practice never opens the radio. Close other Crazyflie clients before live use.

First exercise the controls in practice, then check live motor response with the propellers removed. In live mode, wait for fresh battery telemetry. Press Enter with all control keys released, then hold Space. Only then can UP increase thrust. The front of the drone must point away from you for the WASD directions to match your view.

| Key | Action |
| --- | --- |
| Enter | Enable output, with all flight keys released |
| Hold Space | Allow motor output |
| Up / Down | Increase / decrease thrust, 12 percentage points per second |
| W / S | Tilt forward / backward, 8 degrees |
| A / D | Tilt left / right, 8 degrees |
| Q / E | Turn left / right, 60 degrees per second |
| Release Space / Escape | Cut motors and disable output |

Releasing the throttle keys holds the current thrust. Releasing WASD or Q/E commands level attitude or zero yaw rate, which does **not** stop horizontal drift. Thrust is capped at 65% of the 16-bit command scale; this is not a measurement of motor power or lift. There is no automatic takeoff, hover, or landing. Lower thrust gradually to descend; release Space after touching down. Emergency cut in the air causes a fall.

Focus loss, window closing, UI input older than 200 ms, or telemetry older than 1 second disables output. A sender-side timeout requires restarting the app. A broken radio link can prevent stop commands from reaching the drone; firmware link-loss behavior still applies. Do not rely on a Mac application as a hard real-time safety system.

The connection checks stock attitude/rate modes without changing firmware parameters. An unsupported configuration is refused. The app does not flash firmware or configure autonomous positioning.

The app now reads the drone's actual flight-permission flags and inhibits controls while locked, crashed, tumbled, or not ready to fly. A locked drone needs a power-cycle while stationary and level, followed by restarting the controller. The bottom of the window shows motor feedback from the drone; the throttle bar shows your requested thrust, not proof that motors are turning. Physical inspection is still needed after a collision.

This controller uses the stock brushed 2.1's automatic firmware arming. Enter enables output in the application; it does not change firmware arming. Motor cut sends a stop followed by zero-thrust commands. After any active control, quitting maintains zero thrust for 2.5 seconds before closing the link, allowing the firmware's flying-state timer to expire. It does not send a disarm request while the firmware may still consider itself airborne. Original diagnostic errors are preserved when cleanup closes the radio.

Live sessions continuously save a timestamped `work/flight-stream-*.jsonl` file through a separate writer thread, flushed and synced every 0.5 seconds. An abrupt exit can lose the last unflushed samples, but earlier samples remain readable; a partial final line can be ignored. The UI displays the persisted record count and any recording error. Queue overflow is explicitly reported. Disk work never runs in the radio/control loop.

Four timestamped telemetry blocks arrive at 20 Hz: attitude/battery/flight flags/stabilizer thrust, motor drive, onboard targets, and controller outputs. Blocks are not perfectly simultaneous. Each successfully submitted commander call is recorded separately; this proves local submission, not reception by the drone. Configuration is recorded at connection. No position/height estimate is treated as measured floor clearance on this deckless drone. Motor-drive values are commands, not measured motor speed. Recording does not enable motor output.

On close, the main thread also saves the recent in-memory samples as `work/keyboard-trace-*.json`, after waiting up to 10 seconds for stop and radio cleanup. `shutdown_complete` records whether the radio thread exited. This is a supplementary snapshot; use the continuous JSONL file for the complete session.

Run directly from this directory:

```sh
.venv/bin/python controller.py          # practice
.venv/bin/python controller.py --live   # radio
```

Default URI: `radio://0/80/2M/E7E7E7E7E7`. Override with `--uri` if needed. Dependencies in the local environment: cflib 0.1.34 and pygame-ce 2.5.8.

For short scripted indoor flights, start with the [Flow deck V2](https://www.bitcraze.io/products/flow-deck-v2/). It senses floor-relative motion and height; it is not an obstacle detector or an absolute room-position reference. A separate camera is unnecessary for this first step. Use a well-lit, textured, matt floor. Future scripts should run locally with the user supervising.

### Reset after a fall

In live mode, press Esc to disable output. Inspect the drone, set it upright on a level surface, and stand clear of the props. Select **Reset drone** at the top right, then **Confirm reset** within eight seconds. Startup may briefly spin the motors. The controller closes the current log, requests a firmware reboot and opens a new radio session with output disabled. Wait for fresh telemetry and check flight status. A reset request does not prove the reboot succeeded.

Reset requires fresh grounded, level and zero motor readings. **Reconnect** restores a lost link without sending a reboot. If the drone is unreachable or remains locked, use its physical power button and reconnect. Practice and read-only modes cannot reset the drone.

### Battery warning

In live mode the battery panel turns amber after one continuous second at or below 3.2 V, or red immediately at or below 3.0 V. Land promptly on the first warning. The highest alert stays visible for the rest of the radio session even if the voltage rebounds. Reconnecting starts a new session and clears the alert history. NO LIVE DATA means the current voltage is unknown. These visual alerts do not change throttle, land the drone, or prevent takeoff.
