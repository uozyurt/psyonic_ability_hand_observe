"""User-validated physical layout. Raw UART order is never overwritten."""

# Correction is relative to the GUI the user tested, whose physical slots
# already read raw channels (4,5,2,3,0,1). Do not interpret GUI labels as
# raw channel numbers, or apply this permutation again on each restart.
PREVIOUS_PHYSICAL_TO_RAW = (4, 5, 2, 3, 0, 1)
OBSERVED_GUI_SLOT = (5, 3, 0, 4, 1, 2)
PHYSICAL_TO_RAW = tuple(PREVIOUS_PHYSICAL_TO_RAW[slot] for slot in OBSERVED_GUI_SLOT)
POSITION_NAMES = ("Left-up", "Front", "Right-up", "Left-down", "Right-down", "Top")
SHORT_NAMES = ("LU", "Front", "RU", "LD", "RD", "Top")
MAP_VERSION = "press-test-2026-11-16-v3"
SITE_COLORS = ("#c899f2", "#ff787d", "#ffb357", "#d5a78b", "#68b9ff", "#6edea5")


def physical_values(raw):
    if raw is None:
        return None
    if len(raw) != 30:
        raise ValueError("Expected 30 raw sensor channels")
    return [
        raw[finger * 6 + channel] for finger in range(5) for channel in PHYSICAL_TO_RAW
    ]


def mapping_metadata():
    return dict(
        version=MAP_VERSION,
        physical_order=list(POSITION_NAMES),
        physical_to_raw=list(PHYSICAL_TO_RAW),
        scope="all five fingers; physical layout faces front sensor",
        previous_physical_to_raw=list(PREVIOUS_PHYSICAL_TO_RAW),
        observed_gui_slot=list(OBSERVED_GUI_SLOT),
        correction="actual press position -> previously illuminated GUI position; applied once to previous channel assignments",
    )
