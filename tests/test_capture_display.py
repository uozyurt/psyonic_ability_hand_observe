"""Recorder-only display behavior. No serial connection or display needed."""

import unittest
from unittest.mock import MagicMock

import numpy as np

from hand_capture.window import (
    Scope,
    Window,
    arrow_levels,
    signed_levels,
    possible_stalls,
    status_fields,
)

# isort: split
from hand_capture.studio.force_view import adc_color, percent_text, touch_border
from hand_capture.studio.pose_view import render_pose


class CaptureDisplayTests(unittest.TestCase):
    def test_frame_error_does_not_cancel_updates(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            window = MagicMock()
            window.folder = Path(tmp)
            window.frame_times = []
            window.timing = None
            window.fps = 30
            window.finishing = False
            window.winfo_viewable.return_value = True
            window.stats = {"errors": 0, "frames": 0}
            window.draw_frame.side_effect = [ValueError("bad frame"), None]
            Window.tick(window)
            window.after.assert_called_once()
            self.assertIn("bad frame", (window.folder / "gui_errors.log").read_text())
            Window.tick(window)
            self.assertEqual(window.stats, {"errors": 1, "frames": 1})
            self.assertEqual(window.after.call_count, 2)
            window.update_idletasks.assert_called_once()
            self.assertGreaterEqual(window.after.call_args.args[0], 4)

    def test_low_fps_drains_data_between_paints(self):
        import time

        window = MagicMock()
        window.folder.__truediv__.return_value.exists.return_value = False
        due = time.monotonic() + 1
        Window.between_frames(window, due)
        window.read.assert_called_once()
        window.draw_frame.assert_not_called()
        window.after.assert_called_once_with(25, window.between_frames, due)

    def test_pruning_keeps_command_in_effect_and_aligned_samples(self):
        scope = Scope()
        scope.sent = [0., 4., 8.]
        scope.refs = [1, 2, 3]
        scope.times = [1., 3., 6., 9.]
        scope.data = [11, 12, 13, 14]
        scope.masks = [0, 0, 1, 2]
        scope.prune(6.)
        self.assertEqual(scope.sent, [4., 8.])
        self.assertEqual(scope.refs, [2, 3])
        self.assertEqual(scope.times, [6., 9.])
        self.assertEqual(scope.data, [13, 14])
        self.assertEqual(scope.masks, [1, 2])
        scope.prune(30.)
        self.assertEqual(scope.refs, [3])
        self.assertFalse(scope.times)

    def test_color_follows_sensor_fraction(self):
        self.assertEqual(adc_color(None), adc_color(0))
        self.assertEqual(adc_color(0), "#a8b0ba")
        self.assertEqual(adc_color(0.5), "#d4747a")
        self.assertEqual(adc_color(1), "#ff3939")

    def test_individual_adc_ranges(self):
        means = [100 + i * 100 for i in range(30)]
        self.assertEqual(arrow_levels(means, means), [0] * 30)
        self.assertEqual(arrow_levels([v - 1 for v in means], means), [0] * 30)
        halfway = [(v + 4095) / 2 for v in means]
        self.assertEqual(arrow_levels(halfway, means), [0.5] * 30)
        self.assertEqual(arrow_levels([596, 4095], [96, 96], 8), [1, 1])
        self.assertEqual(arrow_levels([97], [96], 8), [8 / 3999])
        self.assertEqual(arrow_levels([4096] * 30, means), [1] * 30)
        self.assertIsNone(arrow_levels(halfway, None))
        self.assertIsNone(arrow_levels(None, means))
        self.assertEqual(arrow_levels([0, 150, 300], [100, None, 4096]), [None] * 3)

    def test_no_marker_at_baseline_and_full_scale_hand_fits(self):
        args = ("right_small", [20] * 5 + [-20], 0.22, 0.15, 1.0, (330, 340))
        base = np.asarray(render_pose(*args))
        neutral = np.asarray(render_pose(*args, force_raw=[0.0] * 30, normalized=True))
        np.testing.assert_array_equal(neutral, base)
        active = np.asarray(render_pose(*args, force_raw=[1.0] * 30, normalized=True))
        self.assertTrue((active != base).any())
        self.assertTrue((active[[0, -1], :] == [18, 30, 48]).all())
        self.assertTrue((active[:, [0, -1]] == [18, 30, 48]).all())

    def test_signed_display_and_touch_contrast(self):
        self.assertEqual(signed_levels([2095, 1095, 3095, 4095], [2095]*4),
                         [0., -.5, .5, 1.])
        self.assertEqual(signed_levels([100, 3500, 0, 4095], [2095, 2095, 33, 4095], 8),
                         [-1., 1., None, None])
        self.assertEqual([percent_text(x) for x in (None, -.0001, -.015, -1., 1.)],
                         ["—", "0%", "-1.5%", "-100%", "100%"])
        self.assertEqual(touch_border(-.2), "")
        red = [int(touch_border(x)[1:3],16) for x in (.01, .10, .91, 1.)]
        self.assertGreater(red[1]-red[0], red[3]-red[2])

    def test_six_aligned_one_line_flags(self):
        window = MagicMock(status_layout=None)
        window.force.finger_layout = (20, 100)
        window.status.winfo_width.return_value = 520
        window.status.winfo_height.return_value = 20
        Window.draw_status(window, 0xff)
        cells = window.status.create_text.call_args_list
        self.assertEqual([c.args for c in cells], [(x,10) for x in (70,170,270,370,445,495)])
        self.assertEqual([c.kwargs['text'] for c in cells], ['1']*4+['F 1','R 1'])

    def test_torque_stall_with_missing_current(self):
        scope = Scope()
        refs = np.full((3,4,6), np.nan)
        refs[2,2] = [0,0,0,0,50,0]
        scope.refs.append(refs)
        scope.sent.append(0.)
        for i in range(40):
            scope.add(dict(monotonic_ns=i*10000000,position_deg=[40]*6),0)
        self.assertEqual(possible_stalls(scope,.4,0x3f),16)
        self.assertEqual(possible_stalls(scope,.4,0),0)
        self.assertEqual(possible_stalls(scope,.6,0x3f),0)

    def test_status_byte(self):
        bits = list(status_fields(0x95))
        self.assertEqual([b[2] for b in bits], [1, 0, 1, 0, 1, 0])
        self.assertEqual(
            [b[1] for b in bits if b[3] == "Limited"], ["Index", "Ring", "Thumb F"]
        )
        self.assertEqual(bits[5], (5, "Thumb R", 0, "Clear"))
        self.assertEqual(bits, list(status_fields(0x15)))
        self.assertTrue(all(b[2] is None for b in status_fields(None)))

    def test_possible_stalls_require_fresh_stationary_position_error(self):
        scope = Scope()
        target = np.full((3, 4, 6), np.nan)
        target[2, 0] = [20, 94, 91, 40, 10, -30]
        scope.refs.append(target)
        scope.sent.append(0.0)
        for i in range(61):
            scope.add(
                {
                    "monotonic_ns": i * 10_000_000,
                    "current_a": [0.12] * 6,
                    "position_deg": [20, 89, 89, 10 + i * 0.3, 10, -30],
                },
                0,
            )
        self.assertEqual(possible_stalls(scope, 0.61), 2)
        self.assertEqual(possible_stalls(scope, 0.8), 0)
        scope.sent[0] = 0.5
        self.assertEqual(possible_stalls(scope, 0.61), 0)
        scope.sent[0] = 0
        for sample in scope.data:
            sample[2] = 5.0
        self.assertEqual(possible_stalls(scope, 0.61), 0)
        self.assertEqual(possible_stalls(scope, 0.61, limited=2), 2)
        self.assertEqual(possible_stalls(scope, 0.8, limited=2), 0)
        target[2, 0] = np.nan
        self.assertEqual(possible_stalls(scope, 0.61), 0)

    def test_passive_display_zero_frozen_until_reset(self):
        view = MagicMock(mean=None, zero_samples=[], stats={})
        for t in (1.0, 1.2, 1.41, 1.6):
            Window.sample_zero(view, [100, 0] if t < 1.5 else [3000, 0], t)
        self.assertEqual(view.mean, [100, None])
        self.assertGreater(arrow_levels([3000, 0], view.mean)[0], 0.7)
        Window.zero_display(view)
        self.assertIsNone(view.mean)
        self.assertEqual(view.zero_samples, [])

    def test_loaded_ramp_requires_a_plateau(self):
        scope = Scope()
        for i in range(50):
            t = i / 100
            scope.sent.append(t)
            goal = np.full((3, 4, 6), np.nan)
            goal[2, 0] = 21.1 + i * 0.005
            scope.refs.append(goal)
            scope.add(
                {
                    "monotonic_ns": i * 10_000_000,
                    "position_deg": [20, 20 + i * 0.008, 20, 20, 20, 20],
                    "current_a": [0.14, 0.14, 0.005, -0.14, 0, 0],
                },
                0,
            )
        self.assertEqual(possible_stalls(scope, 0.49), 1)
        scope.refs[-1][2, 0] = np.nan
        self.assertEqual(possible_stalls(scope, 0.49), 0)

    def test_plot_labels_and_spike_margins(self):
        scope = Scope()
        for i in range(5):
            scope.add(
                {
                    "monotonic_ns": i * 10_000_000,
                    "position_deg": [52, 12, 30, 30, 30, 30] if i == 2 else [30] * 6,
                    "current_a": [0] * 6,
                    "shaft_velocity_deg_s": [0] * 6,
                },
                0,
            )
        canvas, font = MagicMock(), MagicMock()
        canvas.winfo_width.return_value = 1440
        canvas.winfo_height.return_value = 900
        font.metrics.return_value = 24
        font.cget.return_value = -20
        font.measure.side_effect = lambda text: 11 * len(text)
        small = font.copy.return_value
        small.metrics.return_value = 8
        small.measure.side_effect = lambda text: 5 * len(text)
        ref = np.full((3, 4, 6), np.nan)
        ref[2, 0] = [25, 35, 30, 30, 30, 30]
        scope.refs.append(ref)
        scope.sent.append(0.0)
        scope.draw(canvas, font, 0.04, edge_labels=True)
        small.configure.assert_called_once_with(size=-6)
        texts = canvas.create_text.call_args_list
        self.assertIn("(-5.0°)", [c.kwargs["text"] for c in texts])
        self.assertIn("(+5.0°)", [c.kwargs["text"] for c in texts])
        center = next(c.args for c in texts if c.kwargs["text"] == "30.0")
        for row, expected in [(1, "(+2.0)"), (2, "(+2.0)"), (3, "(+2.0000)")]:
            canvas.reset_mock()
            ref.fill(np.nan)
            ref[2, row] = 2.0
            scope.draw(canvas, font, 0.04, edge_labels=True)
            calls = canvas.create_text.call_args_list
            self.assertEqual(
                center, next(c.args for c in calls if c.kwargs["text"] == "30.0")
            )
            deltas = [c for c in calls if c.kwargs.get("tags") == "delta"]
            self.assertEqual([c.kwargs["text"] for c in deltas], [expected] * 6)
            self.assertGreater(deltas[0].args[0], center[0])
            self.assertGreater(deltas[0].args[1], center[1])
        metrics = [
            c.args[0]
            for c in texts
            if c.kwargs["text"] in ("Angle", "Speed", "Cur-\nrent", "Est.\nTorq.")
        ]
        self.assertEqual(len(metrics), 4)
        self.assertTrue(all(x < 80 for x in metrics))
        labels = [c for c in texts if c.kwargs.get("tags") == "spike_value"]
        dots = [
            c.args
            for c in canvas.create_oval.call_args_list
            if c.kwargs.get("tags") == "spike"
        ]
        self.assertEqual([c.kwargs["text"] for c in labels], ["52", "12"])
        self.assertLess(labels[0].args[1], dots[0][1])
        self.assertGreater(labels[1].args[1], dots[1][3])
