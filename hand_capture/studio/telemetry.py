"""Decode raw feedback fields and convert counts to engineering units."""

import math
import struct

CURRENT_COUNTS_PER_AMP = (
    620.606079  # Hardware dependent; PSYONIC Rv gives the hand's value.
)
GEAR_RATIOS = [649.8] * 5 + [162.45]  # Datasheet v2.0 §3.4.3
MOTOR_NM_PER_AMP = 0.00149


def force_from_adc(value):
    return (
        121591.0 / (33000.0 / (value * 3.3 / 4096.0) + 10000.0) + 0.878894
        if value
        else 0.0
    )


def decode_frame(raw):
    if not raw or sum(raw) & 255 or raw[0] & 15 not in (0, 1, 2):
        raise ValueError("Invalid telemetry checksum or reply mode")
    mode = raw[0] & 15
    if len(raw) != (72 if mode in (0, 1) else 39):
        raise ValueError("Invalid telemetry length")
    pairs = struct.unpack_from("<12h", raw, 1)
    position_counts = list(pairs[::2])
    current_counts = list(pairs[1::2]) if mode in (0, 2) else None
    rotor_counts = (
        list(pairs[1::2])
        if mode == 1
        else list(struct.unpack_from("<6h", raw, 25))
        if mode == 2
        else None
    )
    adc = None
    if mode in (0, 1):
        adc = []
        for i in range(25, 70, 3):
            value = int.from_bytes(raw[i : i + 3], "little")
            adc.extend([value & 4095, (value >> 12) & 4095])
    current = (
        [v / CURRENT_COUNTS_PER_AMP for v in current_counts]
        if current_counts is not None
        else None
    )
    rotor = [v / 4.0 for v in rotor_counts] if rotor_counts is not None else None
    return dict(
        reply_mode=mode,
        position_counts=position_counts,
        position_deg=[v * 150.0 / 32767 for v in position_counts],
        current_counts=current_counts,
        current_a=current,
        rotor_velocity_counts=rotor_counts,
        rotor_velocity_rad_s=rotor,
        shaft_velocity_deg_s=[
            v * 180.0 / math.pi / g for v, g in zip(rotor, GEAR_RATIOS)
        ]
        if rotor is not None
        else None,
        motor_torque_estimate_nm=[v * MOTOR_NM_PER_AMP for v in current]
        if current is not None
        else None,
        fsr_adc=adc,
        fsr_present=[v != 0 for v in adc] if adc is not None else None,
        force_estimate_n=[force_from_adc(v) for v in adc] if adc is not None else None,
        status_byte=raw[-2],
    )
