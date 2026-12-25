"""Read-only PSYONIC BLE health telemetry shared by local Studio windows.

The physical hand is selected in a machine-local JSON file. This module never
scans for or connects to an arbitrary nearby Ability Hand.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import hashlib
from pathlib import Path

SERVICE_UUID = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
RX_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
TX_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
BATTERY_LEVEL_UUID = "00002a19-0000-1000-8000-00805f9b34fb"
SAMPLE_INTERVAL_S = 5.0
STALE_AFTER_S = 15.0
IDLE_EXIT_S = 30.0


def health_idle_action(client_count: int, idle_s: float) -> str:
    if client_count:
        return "sample"
    return "stop" if idle_s > IDLE_EXIT_S else "idle"


def stop_ble_resources(
    tx_api,
    device_api,
    connection_started_here: bool,
    adapter_api,
    discovery_started: bool,
):
    """Stop only BLE resources this process owns."""
    if connection_started_here:
        if tx_api is not None:
            try:
                tx_api.StopNotify(timeout=5)
            except Exception:
                pass
        if device_api is not None:
            try:
                device_api.Disconnect(timeout=5)
            except Exception:
                pass
    if discovery_started and adapter_api is not None:
        try:
            adapter_api.StopDiscovery(timeout=3)
        except Exception:
            pass


def runtime_directory() -> Path:
    return (
        Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
        / "ability-hand-studio-health"
    )


def default_device_config() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "ability-hand-studio" / "health_device.json"


def uart_adapter_key(port: str) -> str:
    """Match Studio's adapter association, including a serial number when present."""
    sysfs_device = Path("/sys/class/tty") / Path(str(port)).name / "device"
    for parent in sysfs_device.resolve().parents:
        try:
            vendor = (parent / "idVendor").read_text().strip()
            product = (parent / "idProduct").read_text().strip()
            try:
                serial = (parent / "serial").read_text().strip()
            except OSError:
                serial = ""
            return f"{int(vendor, 16)}:{int(product, 16)}:{serial or port}"
        except (OSError, ValueError):
            continue
    try:
        from serial.tools import list_ports

        for device in list_ports.comports():
            if device.device == port:
                return (
                    f"{device.vid}:{device.pid}:{device.serial_number or device.device}"
                )
    except Exception:
        pass
    return str(port)


def association_path(port: str, model: str) -> Path:
    identity = f"{uart_adapter_key(port)}:{model}"
    digest = hashlib.sha256(identity.encode()).hexdigest()[:20]
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "ability-hand-studio" / "health" / f"{digest}.json"


def save_device_association(
    port: str, model: str, address: str, name: str, auto_resume: bool = False
) -> Path:
    address = str(address).upper()
    config = normalize_device_config(
        {
            "address": address,
            "name": name,
            "uart_adapter_key": uart_adapter_key(port),
            "model": model,
            "auto_resume": bool(auto_resume),
        }
    )
    path = association_path(port, model)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temp.write_text(json.dumps(config, indent=2) + "\n")
    temp.chmod(0o600)
    temp.replace(path)
    return path


def load_device_association(port: str, model: str) -> dict:
    """Load only the health pairing saved for this UART adapter and hand model."""
    path = association_path(port, model)
    return normalize_device_config(json.loads(path.read_text()), port, model)


def normalize_device_config(config: dict, port=None, model=None) -> dict:
    address = str(config.get("address", "")).upper()
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address):
        raise ValueError("The selected BLE device address is missing or invalid.")
    name = str(config.get("name", "")).strip()
    if not name:
        raise ValueError(
            "Choose the confirmed PSYONIC hand in the local health-device settings."
        )
    stored_port = str(config.get("uart_adapter_key", ""))
    stored_model = str(config.get("model", ""))
    if port is not None and stored_port != uart_adapter_key(port):
        raise ValueError("The saved hand does not match the selected UART adapter.")
    if model is not None and stored_model != str(model):
        raise ValueError("The saved hand does not match the selected hand model.")
    return {
        "address": address,
        "name": name,
        "uart_adapter_key": stored_port,
        "model": stored_model,
        "auto_resume": bool(config.get("auto_resume", False)),
    }


def empty_snapshot(name=None, error="Waiting for hand health"):
    return {
        "device_name": name or "PSYONIC hand",
        "timestamp_monotonic_ns": time.monotonic_ns(),
        "timestamp_utc": "",
        "available": False,
        "temperatures_c": None,
        "battery_voltage_v": None,
        "battery_percent": None,
        "battery_source": "Bluetooth Battery Service (2A19)",
        "error": error,
    }


def battery_percent_from_gatt(value) -> int | None:
    """Decode the SIG Battery Level characteristic, whose value is 0–100 %."""
    try:
        data = bytes(value)
        if len(data) != 1:
            return None
        raw = int(data[0])
    except (TypeError, ValueError, IndexError):
        return None
    return raw if 0 <= raw <= 100 else None


def battery_percent_from_bluez(value) -> int | None:
    """Validate BlueZ Battery1.Percentage without coercing invalid data."""
    try:
        # Reject fractional values and booleans; BlueZ exposes an integer byte.
        if isinstance(value, bool):
            return None
        percentage = int(value)
        if float(value) != percentage or not 0 <= percentage <= 100:
            return None
        return percentage
    except (TypeError, ValueError, OverflowError):
        return None


def parse_console_samples(kind: str, notifications) -> list:
    import struct

    parsed = []
    for raw in notifications:
        raw = bytes(raw)
        try:
            text = raw.decode("ascii").strip("\x00\r\n ")
        except UnicodeDecodeError:
            if kind == "temperature" and len(raw) == 24:
                values = list(struct.unpack("<6f", raw))
                if all(-20 <= value <= 150 for value in values):
                    parsed.append(values)
            continue
        if kind == "voltage":
            match = re.search(r"bv\s*=:?\s*([0-9]+(?:\.[0-9]+)?)", text, re.I)
            if match:
                value = float(match.group(1))
                if 0.0 <= value <= 15.0:
                    parsed.append(value)
        elif kind == "temperature":
            match = re.fullmatch(
                r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*"
                r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*"
                r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*",
                text,
            )
            if match:
                values = [float(x) for x in match.groups()]
            else:
                continue
            if all(-20 <= value <= 150 for value in values):
                parsed.append(values)
    return parsed


class HealthClient:
    """Background subscriber. Its callback runs on a worker thread."""

    def __init__(self, callback, config_path=None, port=None, model=None):
        self.callback = callback
        self.port = port
        self.model = model
        self.config_path = (
            Path(config_path)
            if config_path
            else (
                association_path(port, model)
                if port is not None and model is not None
                else default_device_config()
            )
        )
        self.stop_event = threading.Event()
        self.thread = None
        self.connection = None
        self.service_process = None
        self._last_received = 0.0

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(
            target=self._listen, name="hand-health-client", daemon=True
        )
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        connection = self.connection
        if connection is not None:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _listen(self):
        while not self.stop_event.is_set():
            try:
                config = normalize_device_config(
                    json.loads(self.config_path.read_text()), self.port, self.model
                )
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                self._emit(empty_snapshot(error=str(exc)))
                self.stop_event.wait(3)
                continue

            runtime = runtime_directory()
            address_key = config["address"].replace(":", "").lower()
            endpoint = runtime / f"{address_key}.sock"
            connection = None
            try:
                runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
                connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.connection = connection
                connection.settimeout(2)
                connection.connect(str(endpoint))
                connection.settimeout(1)
            except OSError:
                if connection is not None:
                    connection.close()
                self.connection = None
                if not self.stop_event.is_set():
                    self._launch_service(config)
                self.stop_event.wait(0.7)
                continue

            buffer = bytearray()
            try:
                while not self.stop_event.is_set():
                    try:
                        chunk = connection.recv(4096)
                    except socket.timeout:
                        if (
                            self._last_received
                            and time.monotonic() - self._last_received > STALE_AFTER_S
                        ):
                            stale = empty_snapshot(
                                config["name"], "BLE health reading is stale."
                            )
                            self._emit(stale)
                            self._last_received = 0.0
                        continue
                    if not chunk:
                        break
                    buffer.extend(chunk)
                    while b"\n" in buffer:
                        line, _, rest = buffer.partition(b"\n")
                        buffer[:] = rest
                        self._last_received = time.monotonic()
                        try:
                            self._emit(json.loads(line))
                        except (json.JSONDecodeError, TypeError):
                            continue
            except OSError:
                pass
            finally:
                connection.close()
                self.connection = None
            self.stop_event.wait(0.5)

    def _launch_service(self, config):
        if self.service_process and self.service_process.poll() is None:
            return
        interpreter = "/usr/bin/python3"
        if not Path(interpreter).exists():
            interpreter = shutil.which("python3") or sys.executable
        script = Path(__file__).resolve()
        try:
            self.service_process = subprocess.Popen(
                [
                    interpreter,
                    str(script),
                    "--serve",
                    "--config",
                    str(self.config_path),
                    "--port",
                    str(self.port or ""),
                    "--model",
                    str(self.model or ""),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except OSError:
            self.service_process = None

    def _emit(self, snapshot):
        if self.stop_event.is_set():
            return
        try:
            self.callback(snapshot)
        except Exception:
            pass


class HealthService:
    def __init__(self, config_path, port=None, model=None):
        self.config_path = Path(config_path)
        self.device = normalize_device_config(
            json.loads(self.config_path.read_text()), port, model
        )
        runtime_directory().mkdir(mode=0o700, parents=True, exist_ok=True)
        key = self.device["address"].replace(":", "").lower()
        self.socket_path = runtime_directory() / f"{key}.sock"
        self.lock_file = runtime_directory() / f"{key}.lock"
        self.lock_handle = self.lock_file.open("w")
        fcntl.flock(self.lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.snapshot = empty_snapshot(self.device["name"])
        self.snapshot_revision = 0
        self.condition = threading.Condition()
        self.clients = 0
        self.last_client_time = time.monotonic()
        self.stopping = threading.Event()
        self._notification_lock = threading.Lock()
        self._notifications = []
        self._health_thread = None

    def publish(self, snapshot):
        with self.condition:
            self.snapshot = snapshot
            self.snapshot_revision += 1
            self.condition.notify_all()

    def serve(self):
        server = None
        try:
            self.socket_path.unlink(missing_ok=True)
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(self.socket_path))
            os.chmod(self.socket_path, 0o600)
            server.listen(8)
            server.settimeout(0.5)
            self._health_thread = threading.Thread(
                target=self._health_worker, daemon=False, name="hand-health-ble"
            )
            self._health_thread.start()
            while not self.stopping.is_set():
                try:
                    client, _ = server.accept()
                except socket.timeout:
                    if (
                        not self.clients
                        and time.monotonic() - self.last_client_time > IDLE_EXIT_S
                    ):
                        break
                    continue
                threading.Thread(
                    target=self._client, args=(client,), daemon=True
                ).start()
        finally:
            self.stopping.set()
            self.publish(empty_snapshot(self.device["name"], "Health reader stopped."))
            with self.condition:
                self.condition.notify_all()
            if server is not None:
                server.close()
            if self._health_thread is not None:
                self._health_thread.join(timeout=40)
                if self._health_thread.is_alive():
                    self.publish(
                        empty_snapshot(
                            self.device["name"],
                            "Waiting for the BLE connection to close.",
                        )
                    )
                    # Keep the singleton lock held until the bounded BLE calls
                    # finish and the reader has stopped notifications/disconnected.
                    self._health_thread.join()
            self.socket_path.unlink(missing_ok=True)
            self.lock_handle.close()

    def _health_worker(self):
        while not self.stopping.is_set():
            try:
                self._health_loop()
                return
            except Exception as exc:
                self.publish(
                    empty_snapshot(
                        self.device["name"], f"BLE health reader error: {exc}"
                    )
                )
                self.stopping.wait(5)

    def _client(self, client):
        with self.condition:
            self.clients += 1
            self.last_client_time = time.monotonic()
            version = -1
        try:
            client.settimeout(1)
            while not self.stopping.is_set():
                with self.condition:
                    changed = self.condition.wait_for(
                        lambda: (
                            version != self.snapshot_revision or self.stopping.is_set()
                        ),
                        timeout=1,
                    )
                    if not changed:
                        continue
                    snapshot = self.snapshot
                    version = self.snapshot_revision
                    self.last_client_time = time.monotonic()
                try:
                    client.sendall(
                        json.dumps(snapshot, separators=(",", ":")).encode() + b"\n"
                    )
                except OSError:
                    return
        finally:
            client.close()
            with self.condition:
                self.clients -= 1
                self.last_client_time = time.monotonic()

    def _health_loop(self):
        import dbus
        from dbus.mainloop.glib import DBusGMainLoop
        from gi.repository import GLib

        DBusGMainLoop(set_as_default=True)
        bus = dbus.SystemBus()
        root = bus.get_object("org.bluez", "/")
        object_manager = dbus.Interface(root, "org.freedesktop.DBus.ObjectManager")
        adapter = bus.get_object("org.bluez", "/org/bluez/hci0")
        adapter_properties = dbus.Interface(adapter, "org.freedesktop.DBus.Properties")
        adapter_api = dbus.Interface(adapter, "org.bluez.Adapter1")
        discovery_started = False
        connection = None
        connection_started_here = False
        tx_api = None
        rx_api = None
        battery_api = None
        active_tx_path = None
        latest = empty_snapshot(self.device["name"])
        last_sample = 0.0

        signal_match = None
        loop = GLib.MainLoop()

        def fail(message):
            nonlocal latest
            latest = empty_snapshot(self.device["name"], str(message))
            self.publish(latest)

        def connect():
            nonlocal connection, tx_api, rx_api, battery_api, discovery_started
            nonlocal signal_match, connection_started_here, active_tx_path
            try:
                if connection is not None:
                    old_props = dbus.Interface(
                        connection, "org.freedesktop.DBus.Properties"
                    )
                    if (
                        bool(old_props.Get("org.bluez.Device1", "Connected", timeout=3))
                        and bool(
                            old_props.Get(
                                "org.bluez.Device1", "ServicesResolved", timeout=3
                            )
                        )
                        and rx_api is not None
                    ):
                        return rx_api, not connection_started_here
                    if signal_match is not None:
                        signal_match.remove()
                        signal_match = None
                    if tx_api is not None and connection_started_here:
                        try:
                            tx_api.StopNotify(timeout=5)
                        except Exception:
                            pass
                    connection = None
                    tx_api = rx_api = battery_api = None
                    active_tx_path = None
                objects = object_manager.GetManagedObjects(timeout=3)
                target_path, properties = next(
                    (str(path), item["org.bluez.Device1"])
                    for path, item in objects.items()
                    if "org.bluez.Device1" in item
                    and str(item["org.bluez.Device1"].get("Address", "")).upper()
                    == self.device["address"]
                )
                advertised = str(
                    properties.get("Name") or properties.get("Alias") or ""
                )
                if advertised != self.device["name"]:
                    raise RuntimeError(
                        f"Configured hand identity changed ({advertised or 'unnamed'})."
                    )
                if discovery_started:
                    try:
                        adapter_api.StopDiscovery(timeout=3)
                    except Exception:
                        pass
                    discovery_started = False
                connection = bus.get_object("org.bluez", target_path)
                props = dbus.Interface(connection, "org.freedesktop.DBus.Properties")
                api = dbus.Interface(connection, "org.bluez.Device1")
                connected = bool(props.Get("org.bluez.Device1", "Connected", timeout=3))
                was_already_connected = connected and not connection_started_here
                if not connected:
                    api.Connect(timeout=8)
                    connection_started_here = True
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline and not self.stopping.is_set():
                    managed = object_manager.GetManagedObjects(timeout=3)
                    chars = []
                    for path, item in managed.items():
                        char = item.get("org.bluez.GattCharacteristic1")
                        if char and str(char.get("Service", "")).startswith(
                            target_path + "/"
                        ):
                            chars.append(
                                (
                                    str(char.get("UUID", "")).lower(),
                                    str(path),
                                    list(char.get("Flags", [])),
                                )
                            )
                    tx = next(
                        (path for uuid, path, _ in chars if uuid == TX_UUID), None
                    )
                    rx = next(
                        (path for uuid, path, _ in chars if uuid == RX_UUID), None
                    )
                    level = next(
                        (
                            path
                            for uuid, path, flags in chars
                            if uuid == BATTERY_LEVEL_UUID and "read" in flags
                        ),
                        None,
                    )
                    if (
                        tx
                        and rx
                        and bool(
                            props.Get(
                                "org.bluez.Device1", "ServicesResolved", timeout=3
                            )
                        )
                    ):
                        tx_obj = bus.get_object("org.bluez", tx)
                        tx_api = dbus.Interface(tx_obj, "org.bluez.GattCharacteristic1")
                        rx_api = dbus.Interface(
                            bus.get_object("org.bluez", rx),
                            "org.bluez.GattCharacteristic1",
                        )
                        if level:
                            battery_api = dbus.Interface(
                                bus.get_object("org.bluez", level),
                                "org.bluez.GattCharacteristic1",
                            )
                        if not was_already_connected:
                            tx_api.StartNotify(timeout=5)

                        active_tx_path = tx
                        if signal_match is None:

                            def on_change(interface, changed, invalidated, path=None):
                                if (
                                    interface == "org.bluez.GattCharacteristic1"
                                    and path == active_tx_path
                                ):
                                    self._notification(bytes(changed.get("Value", [])))

                            signal_match = bus.add_signal_receiver(
                                on_change,
                                dbus_interface="org.freedesktop.DBus.Properties",
                                signal_name="PropertiesChanged",
                                path_keyword="path",
                            )
                        return rx_api, was_already_connected
                    time.sleep(0.2)
                raise RuntimeError(
                    "BLE services did not resolve for the confirmed hand."
                )
            except StopIteration:
                if not discovery_started and not bool(
                    adapter_properties.Get(
                        "org.bluez.Adapter1", "Discovering", timeout=3
                    )
                ):
                    adapter_api.StartDiscovery(timeout=3)
                    discovery_started = True
                raise RuntimeError("Scanning for the configured PSYONIC hand.")

        def gather(rx_api, allow_plot_commands):
            nonlocal latest
            temperatures = None
            voltage = None
            percentage = None
            errors = []
            source = "Bluetooth Battery Service (2A19)"
            try:
                if battery_api is None:
                    raise RuntimeError(
                        "The confirmed device did not expose Battery Service 2A19."
                    )
                value = battery_api.ReadValue({}, timeout=3)
                percentage = battery_percent_from_gatt(value)
                if percentage is None:
                    raise RuntimeError(
                        "Battery Service returned an invalid percentage."
                    )
            except Exception as exc:
                errors.append(f"Battery Service unavailable: {exc}")
                try:
                    raw_percentage = dbus.Interface(
                        connection, "org.freedesktop.DBus.Properties"
                    ).Get("org.bluez.Battery1", "Percentage", timeout=3)
                    percentage = battery_percent_from_bluez(raw_percentage)
                    if percentage is not None:
                        source = "BlueZ Battery1 for the confirmed device"
                        errors.pop()
                except Exception:
                    percentage = None

            with self._notification_lock:
                self._notifications = []
            commands = (
                [
                    ("PH1", 0.35, "voltage"),
                    ("P1", 0.12, "stop"),
                    ("PI", 0.45, "temperature"),
                    ("P1", 0.12, "stop"),
                ]
                if allow_plot_commands
                else []
            )
            if not allow_plot_commands:
                errors.append(
                    "Another BLE session is active. Temperature and voltage plots are paused."
                )
            for command, wait_s, parser in commands:
                try:
                    rx_api.WriteValue(
                        list(command.encode("ascii")), {"type": "command"}, timeout=3
                    )
                    if parser != "stop":
                        self._collect_glib_notifications(wait_s)
                        values = self._parse_notifications(parser)
                        if parser == "voltage" and values:
                            voltage = values[-1]
                        if parser == "temperature" and values:
                            temperatures = values[-1]
                except Exception as exc:
                    errors.append(f"{command} read failed: {exc}")
            if allow_plot_commands and voltage is None:
                errors.append("PH1 did not report battery voltage.")
            if allow_plot_commands and temperatures is None:
                errors.append("PI did not report the six motor-driver temperatures.")
            timestamp = time.monotonic_ns()
            import datetime as dt

            utc = dt.datetime.now(dt.timezone.utc).isoformat()
            latest = {
                "device_name": self.device["name"],
                "timestamp_monotonic_ns": timestamp,
                "timestamp_utc": utc,
                "available": percentage is not None
                or voltage is not None
                or temperatures is not None,
                "temperatures_c": temperatures,
                "battery_voltage_v": voltage,
                "battery_percent": percentage,
                "battery_source": source
                if percentage is not None
                else "Bluetooth Battery Service (2A19)",
                "error": "; ".join(errors) if errors else None,
            }
            self.publish(latest)

        def tick():
            nonlocal last_sample
            if self.stopping.is_set():
                loop.quit()
                return GLib.SOURCE_REMOVE
            now = time.monotonic()
            if not self.clients:
                idle_action = health_idle_action(0, now - self.last_client_time)
                if idle_action == "stop":
                    self.stopping.set()
                    loop.quit()
                    return GLib.SOURCE_REMOVE
                return GLib.SOURCE_CONTINUE
            if now - last_sample >= SAMPLE_INTERVAL_S:
                last_sample = now
                try:
                    rx_api, was_already_connected = connect()
                    if rx_api is not None:
                        gather(rx_api, not was_already_connected)
                    else:
                        fail("BLE hand connection is not ready.")
                except Exception as exc:
                    fail(exc)
            return GLib.SOURCE_CONTINUE

        def cleanup():
            nonlocal signal_match
            if signal_match is not None:
                signal_match.remove()
                signal_match = None
            device_api = (
                dbus.Interface(connection, "org.bluez.Device1")
                if connection is not None
                else None
            )
            stop_ble_resources(
                tx_api,
                device_api,
                connection_started_here,
                adapter_api,
                discovery_started,
            )

        GLib.timeout_add(250, tick)
        try:
            loop.run()
        finally:
            cleanup()

    def _notification(self, value):
        if not hasattr(self, "_notification_lock"):
            self._notification_lock = threading.Lock()
        with self._notification_lock:
            self._notifications.append(bytes(value))

    def _collect_glib_notifications(self, duration):
        from gi.repository import GLib

        deadline = time.monotonic() + duration
        context = GLib.MainContext.default()
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            time.sleep(0.01)

    def _parse_notifications(self, kind):
        notifications = getattr(self, "_notifications", [])
        with getattr(self, "_notification_lock", threading.Lock()):
            return parse_console_samples(kind, notifications)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--config", type=Path, default=default_device_config())
    parser.add_argument("--port")
    parser.add_argument("--model")
    args = parser.parse_args()
    if not args.serve:
        parser.error(
            "Health reader is launched by Studio. Use --serve only for diagnostics."
        )
    service = HealthService(args.config, args.port or None, args.model or None)
    service.serve()


if __name__ == "__main__":
    main()
