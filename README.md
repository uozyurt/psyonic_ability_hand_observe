# PSYONIC Ability Hand Observe

Run your existing **Python + pySerial** hand controller with a live, read-only dashboard and a timestamped recording. No controller edits or separate SDK checkout are required by Observe. Keep using the SDK and serial settings your controller already uses.

![Observe showing synthetic joint trajectories, motor flags, fingertip ADC readings and the 3D hand](docs/observe.png)

*The screenshot comes from the hardware-free demo. All sensor traces and limit bits shown here are synthetic.*

## Install and try it

Use Python 3.10 or later on Linux or macOS. Activate the **same environment as your controller**. For the GUI you need a display and Tk. On Ubuntu with system Python, install `python3-tk` if `python -m tkinter` fails.

```bash
python -m pip install git+https://github.com/uozyurt/psyonic_ability_hand_observe.git
python -m hand_capture.demo --gui
```

The demo creates a private pseudo-terminal, collects one second of baseline readings, then sends 800 simulated position commands. Expect **800 commands and 800 replies** plus a separate baseline. It never uses a physical hand. Omit `--gui` to test headless recording.

### macOS

Install in the same Python environment as your controller. Check the Tk window with
`python -m tkinter` and close it before the demo. If Tk is missing, use a Python
distribution with Tk support. The serial recorder also runs without the GUI.

```bash
python -m serial.tools.list_ports -v
python -m hand_capture.demo --gui
```

Use your adapter’s callout path, such as `/dev/cu.SLAB_USBtoUART` or
`/dev/cu.usbserial-0001`. If multiple USB serial devices are present, choose
the hand explicitly. A controller opening the paired `/dev/tty.*` path is
recorded too. The wrapper never changes the controller's own port argument.

```bash
PORT=/dev/cu.SLAB_USBtoUART
ability-hand-observe --gui --port "$PORT" --no-baseline controller.py --port "$PORT"
```

The private demo uses a virtual serial port. The default renderer works without
EGL. The optional BlueZ battery and temperature service is Linux-only. On a Mac,
telemetry comes from the serial packets. To enable the one-second tactile
baseline on an idle device, specify the actual baud with `--baseline-baud`.

## Wrap your controller

In your usual working directory, replace the initial `python` with `ability-hand-observe` and put recorder options **before** the script name. Leave everything after the script name unchanged.

```bash
# Your usual command
python controller.py --port /dev/ttyUSB0 --trial 7

# The same controller, with a live window and recording
ability-hand-observe --gui --port /dev/ttyUSB0 --no-baseline --no-health controller.py --port /dev/ttyUSB0 --trial 7
```

The first `--port` selects traffic for the observer. The second belongs to the example controller. If your controller sets its own port internally, omit the second one. With one USB/ACM serial port, Observe can usually select it automatically.

**Running the wrapper runs your controller**, including any motion it commands. The GUI has no motor controls. Closing it leaves the controller and recording running. Use your controller's usual shutdown procedure and let the recorder finish closing the log.

| Use case | Command |
| --- | --- |
| Record with no window | `ability-hand-observe controller.py` |
| Lower display load | `ability-hand-observe --gui --fps 20 controller.py` |
| Record a module | `ability-hand-observe --gui -m my_package.controller --trial 7` |
| Choose the output directory and hand model | `ability-hand-observe --gui -o ~/runs --model left_large controller.py` |
| Collect an idle baseline for tactile arrows | `ability-hand-observe --gui --port /dev/ttyUSB0 --baseline-baud 460800 controller.py` |

For the last example, use the **actual baud rate** and an idle hand on a free port. This option sends status requests for one second and releases the port before your script starts. Without a separate baseline, the GUI uses the first 0.4 seconds of incoming tactile samples as a display zero. Start with unloaded fingertips or press **Z** in Observe while unloaded to reset the relative colors and arrows. Press **G** to switch display gain between 8× (default for weak responses) and 1×. Raw ADC recordings stay unchanged. A possible stall is an inference from tracking history. The limit bitmap reports firmware torque limiting. Automatic baseline sampling applies only to recognized Studio setups. Use `--no-baseline --no-health` to skip both pre-script polling and the optional Bluetooth connection.

## Reading the tactile display

Each sensor shows its raw ADC count and a signed percentage. The percentage is
`100 × gain × (reading − idle mean) / (4095 − idle mean)`, clipped to ±100%.
**G** switches between 8× and 1×. **Z** starts a new unloaded baseline.
Zero ADCs and missing or saturated baselines have no percentage. A negative
value indicates a reading below the baseline. Red outlines follow the square
root of positive pressure change so that light touches are easier to spot.
These numbers describe ADC changes and do not measure force in newtons.

The row below the fingertips shows just six limit bits. The thumb column splits
into flexion (F) and rotation (R). A 1 indicates firmware limiting. A possible
stall warning during torque control requires a limit bit, a stationary encoder
and sustained current commands in the same direction. Observe never sends
recovery commands.

## What you get

Each session in `ability_hand_recordings/<timestamp>_<script>/` keeps timestamped serial traffic, session details and any measured baseline, Bluetooth events or GUI performance data. The dashboard renders live. Observe saves no webcam footage, screenshots, plots or decoded tables by default.

To decode an existing recording into a new directory, run the following with your session path. Add `--report` for a PDF.

```bash
ability-hand-observe --export ./ability_hand_recordings/RUN_NAME -o ./decoded
```

See the [field guide](docs/recording.md) for the CSV schemas and available measurements.

- The controller remains the serial owner during execution. The recorder observes pySerial reads and writes through a child-only startup hook. The GUI reads the growing file in a separate process. Logging adds some processing and disk I/O.
- The live window defaults to a 30 fps ceiling. Use `--fps 1` through `--fps 60` before the controller name. This controls rendering only. Raw capture and exports retain the full stream. The viewer keeps a rolling five-second plot with a short history margin and lets Tk paint before scheduling the next frame.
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

### Measuring viewer performance

Set `AH_OBSERVE_TIMING=1` with `--gui` to log each viewer update to `gui_frames.csv` in the run directory. The columns are monotonic time and viewer process CPU time in nanoseconds, displayed TX and RX counts, and visibility. Divide the change in CPU time by elapsed monotonic time to get utilization in cores. Use the first and last serial writes to exclude startup and export. Measure communication from the captured traffic. The displayed counters can lag behind it.

**Gaps in live data** — During the handoff from baseline capture to the
wrapped process, Observe shows script startup time and GUI frame rate.
After an API exit, the controller may intentionally stop requesting feedback.
The dashboard reports the wait and keeps scrolling until replies resume.
Observe does not send keepalives to fill these gaps. Compare timestamps
in `gui_frames.csv` (with timing enabled) and `io.csv` to distinguish
a delayed repaint from a period without serial traffic.
