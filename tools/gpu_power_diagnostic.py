"""Sample one GPU's NVML power and energy counters without changing device configuration."""
import argparse
import ctypes
import json
import math
import time

UINT = ctypes.c_uint
ULL = ctypes.c_ulonglong
HANDLE = ctypes.c_void_p


def read(lib, name, handle, kind):
    function = getattr(lib, name, None)
    if function is None:
        return None
    function.argtypes = [HANDLE, ctypes.POINTER(kind)]
    function.restype = ctypes.c_int
    value = kind()
    return value.value if function(handle, ctypes.byref(value)) == 0 else None


def diagnose(lib, index, samples, interval):
    if lib.nvmlInit_v2() != 0:
        raise RuntimeError("NVML unavailable")
    try:
        handle = HANDLE()
        get_handle = lib.nvmlDeviceGetHandleByIndex_v2
        get_handle.argtypes = [UINT, ctypes.POINTER(HANDLE)]
        if get_handle(index, ctypes.byref(handle)) != 0:
            raise RuntimeError("GPU index unavailable")
        ceiling = read(lib, "nvmlDeviceGetEnforcedPowerLimit", handle, UINT)
        readings = []
        start = time.monotonic()
        for sample in range(samples):
            if sample:
                time.sleep(interval)
            readings.append({
                "elapsed_seconds": time.monotonic() - start,
                "power_mw": read(lib, "nvmlDeviceGetPowerUsage", handle, UINT),
                "counter_mj": read(lib, "nvmlDeviceGetTotalEnergyConsumption", handle, ULL),
            })
        counter_watts = []
        for first, last in zip(readings, readings[1:]):
            if first["counter_mj"] is None or last["counter_mj"] is None:
                break
            counter_watts.append(
                (last["counter_mj"] - first["counter_mj"]) /
                (last["elapsed_seconds"] - first["elapsed_seconds"]) / 1000
            )
        power = [row["power_mw"] / 1000 for row in readings if row["power_mw"] is not None]
        limit = ceiling / 1000 if ceiling else None
        return {
            "scope": "GPU telemetry diagnostic",
            "enforced_limit_watts": limit,
            "samples": readings,
            "counter_interval_average_watts": counter_watts,
            "power_sanity_passed": bool(
                limit and len(power) == samples and all(0 <= watts <= 1.25 * limit for watts in power)
            ),
            "counter_sanity_passed": bool(
                limit and len(counter_watts) == samples - 1
                and all(math.isfinite(watts) and 0 <= watts <= 1.25 * limit for watts in counter_watts)
                and any(counter_watts)
            ),
            "workload_energy_qualified": False,
        }
    finally:
        lib.nvmlShutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=int, default=0)
    parser.add_argument("--samples", type=int, choices=range(3, 21), default=5)
    parser.add_argument("--interval", type=float, default=1)
    args = parser.parse_args()
    if not 0.25 <= args.interval <= 2 or args.index < 0:
        parser.error("Use a valid index and a sample interval between 0.25 and 2 seconds")
    print(json.dumps(diagnose(ctypes.CDLL("libnvidia-ml.so.1"), args.index, args.samples, args.interval), indent=2))


if __name__ == "__main__":
    main()
