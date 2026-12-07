"""Test-only emulation of memtest_vulkan v0.5.0 console output and control:
runs until Ctrl+Break (Ctrl+C), then prints its verdict."""

import os
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu  # noqa: E402

stopped = False


def stop(*_args):
    global stopped
    stopped = True


def main():
    for name in ("SIGBREAK", "SIGINT"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)
    path = os.environ["FAKE_GPU_STATE"]
    print("https://github.com/GpuZelenograd/memtest_vulkan v0.5.0 by GpuZelenograd")
    print("To finish testing use Ctrl+C\n")
    devices = os.environ.get("FAKE_MEMTEST_DEVICES", "NVIDIA GeForce RTX 3070").split(";")
    for index, name in enumerate(devices, 1):
        print(f"{index}: Bus=0x0{index}:00 DevId=0x2484   8GB {name}")
    print("\n    ...testing default device confirmed")
    print(f"Standard 5-minute test of 1: Bus=0x01:00 DevId=0x2484   8GB {devices[0]}", flush=True)
    with gpu.State(path) as state:
        state["load"] = {"kind": "memtest", "until": time.time() + 3600, "pid": os.getpid()}
    failure = None
    iteration = 0
    while not stopped:
        time.sleep(.05)
        iteration += 1150
        with gpu.State(path) as state:
            failure = failure or gpu.unstable(state)
            memory = state["offsets"]["memory"]
            edc_start = state["memory_max"] - state["memory_edc_window"]
        rate = 360.0 * (1 + memory / 7000)
        if memory > edc_start:
            rate *= 1 - (memory - edc_start) * .0004
        if failure:
            print(f"Error found. Mode NEXT_RE_READ, total errors 0x1 out of 0x80000000 (0.0000000%)", flush=True)
        else:
            print(f"   {iteration:5d} iteration. Passed 30.0041 seconds  written: 3770.0GB {rate:5.1f}GB/sec"
                  f"        checked: 7540.0GB {rate * 1.062:5.1f}GB/sec", flush=True)
    with gpu.State(path) as state:
        state["load"] = None
    print("\nmemtest_vulkan: memory/gpu ERRORS FOUND, testing finished." if failure
          else "\nmemtest_vulkan: no any errors, testing PASSed.", flush=True)
    sys.exit(88)


if __name__ == "__main__":
    main()
