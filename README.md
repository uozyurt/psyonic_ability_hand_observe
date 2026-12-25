# PSYONIC Ability Hand Observe

Run your existing **Python + pySerial** hand controller with a live, read-only dashboard and a timestamped recording. No controller edits or separate SDK checkout are required by Observe. Keep using the SDK and serial settings your controller already uses.

![Observe showing synthetic joint trajectories, motor flags, fingertip ADC readings and the 3D hand](docs/observe.png)

*The screenshot comes from the hardware-free demo. All sensor traces and limit bits shown here are synthetic.*

## Install and try it

Use Linux and Python 3.10 or later. Activate the **same environment as your controller**. For the GUI you need a display and Tk. On Ubuntu with system Python, install `python3-tk` if `python -m tkinter` fails.

```bash
python -m pip install git+https://github.com/uozyurt/psyonic_ability_hand_observe.git
python -m hand_capture.demo --gui
```

The demo creates a private pseudo-terminal, collects one second of baseline readings, then sends 800 simulated position commands. Expect **800 commands and 800 replies** plus a separate baseline. It never uses a physical hand. Omit `--gui` to test headless recording.

## Wrap your controller

In your usual working directory, replace the initial `python` with `ability-hand-observe` and put recorder options **before** the script name. Leave everything after the script name unchanged.

```bash
# Your usual command
python controller.py --port /dev/ttyUSB0 --trial 7

# The same controller, with a live window and recording
ability-hand-observe --gui --port /dev/ttyUSB0 --no-baseline --no-health controller.py --port /dev/ttyUSB0 --trial 7
```

The first `--port` selects traffic for the observer. The second belongs to the example controller. If your controller sets its own port internally, omit the second one. With one USB/ACM serial port, Observe can usually select it automatically.

**Running the wrapper runs your controller**, including any motion it commands. The GUI has no motor controls. Closing it leaves the controller and recording running. Use your controller's usual shutdown procedure and let the terminal finish exporting.

| Use case | Command |
| --- | --- |
| Record with no window | `ability-hand-observe controller.py` |
| Record a module | `ability-hand-observe --gui -m my_package.controller --trial 7` |
| Choose the output directory and hand model | `ability-hand-observe --gui -o ~/runs --model left_large controller.py` |
| Collect an idle baseline for tactile arrows | `ability-hand-observe --gui --port /dev/ttyUSB0 --baseline-baud 460800 controller.py` |

For the last example, use the **actual baud rate** and an idle hand on a free port. This option sends status requests for one second and releases the port before your script starts. Without a baseline, the GUI still shows the raw tactile readings when available. The normalized arrows require a baseline. Automatic baseline sampling applies only to recognized Studio setups. Use `--no-baseline --no-health` to skip both pre-script polling and the optional Bluetooth connection.

## What you get

Open `ability_hand_recordings/<timestamp>_<script>/report.pdf` under the directory where you launched the command. Each run also saves raw serial operations, decoded commands and replies, joint telemetry, motor flags, available FSR readings and session diagnostics. See the [field guide](docs/recording.md) for CSV schemas, command deltas, stall warnings, baseline behavior and Bluetooth support.

- The controller remains the serial owner during execution. The recorder observes pySerial reads and writes through a child-only startup hook. The GUI reads the growing file in a separate process. Logging adds some processing and disk I/O.
- Feedback depends on the reply mode your controller requests. Estimated motor torque comes from current. Temperature and battery require a configured Studio Bluetooth association.
- Native C++ serial drivers, direct file descriptor I/O, remote controllers and Python invocations that skip the startup hook are outside this capture path. An optional C++ extension accelerates logging for Python controllers.
- Review recordings before sharing them. They contain raw traffic, file paths and potentially device details. Nothing is uploaded by Observe.

## Develop from source

```bash
git clone https://github.com/uozyurt/psyonic_ability_hand_observe.git
cd psyonic_ability_hand_observe
python -m pip install -e .
python -m unittest discover -v
```

For optional GPU rendering, install `python -m pip install -e '.[gpu]'` on a machine with EGL. CPU rendering is included. To exercise the full GUI test on a headless Linux machine with Tk, Xvfb and xauth installed, run `OBSERVE_GUI_TEST=1 xvfb-run -a python -m unittest tests.test_demo`.

The source checkout also supports `python /path/to/psyonic_ability_hand_observe/record.py --gui controller.py`. Run it from the controller's working directory.

## Credits

Independent project for use with the [PSYONIC Ability Hand API](https://github.com/psyonicinc/ability-hand-api). Hand models and meshes are from [PSYONIC's URDF directory](https://github.com/psyonicinc/ability-hand-api/tree/34c9a9324d3739d976e6de441e56ccefafd0000b/URDF). The fingertip illustrations are derived from those models. See [LICENSE](LICENSE).
