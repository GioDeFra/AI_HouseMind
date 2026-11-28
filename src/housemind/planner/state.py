"""Where each plan starts from: the measured state of the battery and of the tank, or the estimate (HOUSE-108).

A plan starts from the battery's charge and the tank's stored heat. When the home has their sensors and the reading
is recent and plausible, the measured value is used; otherwise the estimate the previous plan left. When the two
differ by more than a little, the measured one wins and the gap is logged, so a drifting estimate shows up.

The tank's temperature becomes stored heat with the tank model: the band goes from TANK_BELOW_C under the setpoint
(empty) to TANK_ABOVE_C over it (full), and each °C is ``tank_litres`` × 4.186 / 3600 kWh.
"""

import logging
from datetime import timedelta

from housemind.common.config import DeviceKind
from housemind.planner.device_models import TANK_BELOW_C

log = logging.getLogger(__name__)
RECENT = timedelta(minutes=20)  # a reading older than this is stale: the estimate is used
SOC_GAP_KWH = 0.5
HEAT_GAP_KWH = 0.3


def tank_heat(temperature_c, params, setpoint_c):
    """Heat stored above the bottom of the band, kWh, clipped to the band; None out of a plausible range."""
    if setpoint_c is None or not 0.0 <= temperature_c <= 100.0:
        return None
    heat = (temperature_c - (setpoint_c - TANK_BELOW_C)) * params["heat_per_c_kwh"]
    return min(max(heat, 0.0), params["e_max_kwh"])


def setpoint_of(device, model):
    """The tank's setpoint: the one learned from its temperature, else the one declared."""
    learned = (model or {}).get("params", {}).get("setpoint_c")
    return learned if learned is not None else device.setpoint_c


def start_state(known, measured, now):
    """Put the measured state into ``known.state`` where it can be trusted; return {device: {source, age_s, ...}}.

    ``measured`` maps (device, quantity) to (value, measured_at), as the connector last sent it."""
    shown = {}
    for device in known.config.devices:
        if device.kind == DeviceKind.BATTERY:
            key, estimate = "soc_kwh", known.state.get("soc_kwh")
            read = measured.get((device.id, "soc_kwh"))
            value = read[0] if read and now - read[1] <= RECENT else None
            if value is not None and not -1e-6 <= value <= device.capacity_kwh * 1.05:
                value = None
        elif device.kind == DeviceKind.WATER_HEATER and device.temperature:
            key, estimate = f"heat:{device.id}", known.state.get(f"heat:{device.id}")
            model = known.models.get(device.id)
            read = measured.get((device.id, "tank_c"))
            value = None
            if read and now - read[1] <= RECENT and model and model.get("ready"):
                value = tank_heat(read[0], model["params"], setpoint_of(device, model))
        else:
            continue
        age = (now - read[1]).total_seconds() if read else None
        if value is None:
            shown[device.id] = {"source": "estimated", "age_s": age}
            continue
        gap = value - estimate if estimate is not None else 0.0
        if abs(gap) > (SOC_GAP_KWH if device.kind == DeviceKind.BATTERY else HEAT_GAP_KWH):
            log.warning(
                "%s: measured %.2f kWh, estimated %.2f kWh: the measured state is used", device.id, value, estimate
            )
        known.state[key] = value
        shown[device.id] = {"source": "measured", "age_s": age, "gap_kwh": gap}
    return shown
