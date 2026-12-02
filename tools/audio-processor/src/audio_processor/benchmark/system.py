"""System probes for resource safety and reproducibility (macOS).

Memory pressure is read from the kernel, not inferred from free memory:

- ``kern.memorystatus_vm_pressure_level``: the kernel's own pressure state, ``1`` normal,
  ``2`` warning, ``4`` critical (the levels ``memory_pressure`` and Activity Monitor use).
  Only **critical** aborts a run.
- ``kern.memorystatus_level``: the "System-wide memory free percentage" printed by
  ``memory_pressure`` (verified equal on the benchmark Mac). macOS keeps memory in use for
  caches and compression, so a low value alone is **not** evidence of pressure; it is
  recorded and only raises a warning.
- ``vm.swapusage``: swap in use. Growth beyond a limit, measured both from the start of each
  worker and from the start of the whole benchmark session, aborts the run. Swap is
  **system-wide**: macOS may page out other applications to make room, so growth cannot be
  attributed to the benchmark process alone.

Thermal state comes from ``NSProcessInfo.thermalState`` (nominal, fair, serious, critical),
read through the Objective-C runtime with :mod:`ctypes` (no extra dependency), and from the
thermal and performance warning levels printed by ``pmset -g therm``. Anything that cannot be
read is reported as unavailable, never assumed to be normal.

All commands are fixed argument lists with absolute paths and a timeout. On other systems
(or if a command fails) values are ``None`` and reported as unavailable. No host names, user
names or local paths are collected.
"""

import ctypes
import ctypes.util
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import IntEnum
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveFloat

from audio_processor.ffmpeg import FfmpegTools

GIB = 1024**3
SYSCTL = "/usr/sbin/sysctl"
PMSET = "/usr/bin/pmset"
_COMMAND_TIMEOUT_SECONDS = 5
_SWAP_USED = re.compile(r"used\s*=\s*([0-9.]+)([KMGT])", re.IGNORECASE)
_UNIT = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
_POWER_SOURCE = re.compile(r"drawing from '([^']+)'")
_FOUNDATION = "/System/Library/Frameworks/Foundation.framework/Foundation"
NOT_RECORDED = "none recorded"
PACKAGES = (
    "danish-audio-processor",
    "mlx",
    "mlx-metal",
    "mlx-whisper",
    "huggingface-hub",
    "numpy",
    "pydantic",
)

CommandRunner = Callable[[Sequence[str]], str | None]


class PressureLevel(IntEnum):
    """Kernel memory pressure levels (``kern.memorystatus_vm_pressure_level``)."""

    NORMAL = 1
    WARNING = 2
    CRITICAL = 4


def run_command(arguments: Sequence[str]) -> str | None:
    """Run a fixed command; return stdout, or ``None`` if it is missing or fails."""
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            list(arguments),
            capture_output=True,
            text=True,
            timeout=_COMMAND_TIMEOUT_SECONDS,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def parse_int(text: str | None) -> int | None:
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def parse_swap_used(text: str | None) -> int | None:
    """Bytes of swap in use from ``sysctl vm.swapusage`` (``used = 250.31M``)."""
    match = _SWAP_USED.search(text or "")
    if match is None:
        return None
    return round(float(match.group(1)) * _UNIT[match.group(2).upper()])


def parse_power_source(text: str | None) -> str | None:
    """``AC Power`` or ``Battery Power`` from ``pmset -g batt``."""
    match = _POWER_SOURCE.search(text or "")
    return match.group(1) if match else None


@dataclass(frozen=True, slots=True)
class MemorySample:
    """One system-wide memory observation. ``None`` means unavailable."""

    pressure_level: int | None
    free_percent: int | None
    swap_used_bytes: int | None

    @property
    def available(self) -> bool:
        return self.pressure_level is not None and self.swap_used_bytes is not None


class ThermalState(IntEnum):
    """``NSProcessInfo.thermalState`` values."""

    NOMINAL = 0
    FAIR = 1
    SERIOUS = 2
    CRITICAL = 3


def thermal_state_name(state: int | None) -> str:
    return "unavailable" if state is None else ThermalState(state).name.lower()


@dataclass(frozen=True, slots=True)
class ThermalSample:
    """Thermal state and ``pmset`` warning levels. ``None`` means unavailable."""

    state: int | None
    thermal_warning: str | None
    performance_warning: str | None


def _ns_process_info_thermal_state() -> int:  # pragma: no cover - macOS-only FFI, see tests
    """``[[NSProcessInfo processInfo] thermalState]`` through the Objective-C runtime."""
    library = ctypes.util.find_library("objc")
    if library is None:
        raise OSError("Objective-C runtime not found")
    objc = ctypes.cdll.LoadLibrary(library)
    ctypes.cdll.LoadLibrary(_FOUNDATION)
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    objc.class_getInstanceMethod.restype = ctypes.c_void_p
    objc.class_getInstanceMethod.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    cls = objc.objc_getClass(b"NSProcessInfo")
    selector = objc.sel_registerName(b"thermalState")
    if not cls or not objc.class_getInstanceMethod(cls, selector):
        raise OSError("NSProcessInfo.thermalState is not available")
    send_object = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
        ("objc_msgSend", objc)
    )
    send_integer = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(
        ("objc_msgSend", objc)
    )
    info = send_object(cls, objc.sel_registerName(b"processInfo"))
    if not info:
        raise OSError("NSProcessInfo.processInfo returned nothing")
    return int(send_integer(info, selector))


def read_thermal_state(
    reader: Callable[[], int] = _ns_process_info_thermal_state,
    platform_name: str = sys.platform,
) -> int | None:
    """The system thermal state (0-3), or ``None`` if it cannot be read reliably."""
    if platform_name != "darwin":
        return None
    try:
        value = reader()
    except (OSError, AttributeError, TypeError, ValueError):
        return None
    return value if value in {state.value for state in ThermalState} else None


def parse_pmset_therm(text: str | None) -> tuple[str | None, str | None]:
    """Thermal and performance warning levels from ``pmset -g therm``.

    ``"none recorded"`` when macOS says no warning level has been recorded, ``"level N"``
    when one is reported, ``None`` when the output is missing or not understood.
    """
    if text is None:
        return None, None
    results: list[str | None] = []
    for kind in ("thermal", "performance"):
        if re.search(rf"no {kind} warning level has been recorded", text, re.IGNORECASE):
            results.append(NOT_RECORDED)
            continue
        match = re.search(rf"{kind} warning level\D*?(\d+)", text, re.IGNORECASE)
        results.append(f"level {match.group(1)}" if match else None)
    return results[0], results[1]


class SystemProbe(Protocol):
    def memory_sample(self) -> MemorySample: ...

    def free_disk_bytes(self, path: Path) -> int: ...

    def thermal_state(self) -> int | None: ...

    def thermal_sample(self) -> ThermalSample: ...


class MacSystemProbe:
    """Reads system-wide memory state with ``sysctl`` and disk space with ``statvfs``."""

    def __init__(self, runner: CommandRunner = run_command) -> None:
        self._run = runner

    def sysctl(self, name: str) -> str | None:
        return self._run([SYSCTL, "-n", name])

    def memory_sample(self) -> MemorySample:
        return MemorySample(
            pressure_level=parse_int(self.sysctl("kern.memorystatus_vm_pressure_level")),
            free_percent=parse_int(self.sysctl("kern.memorystatus_level")),
            swap_used_bytes=parse_swap_used(self.sysctl("vm.swapusage")),
        )

    def free_disk_bytes(self, path: Path) -> int:
        return shutil.disk_usage(path).free

    def thermal_state(self) -> int | None:
        return read_thermal_state()

    def thermal_sample(self) -> ThermalSample:
        thermal, performance = parse_pmset_therm(self._run([PMSET, "-g", "therm"]))
        return ThermalSample(self.thermal_state(), thermal, performance)


class ResourceLimits(BaseModel):
    """Safety thresholds. The disk minimum cannot be set below 20 GiB."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_free_disk_bytes: int = Field(default=20 * GIB, ge=20 * GIB)
    abort_pressure_level: PressureLevel = PressureLevel.CRITICAL
    max_swap_growth_bytes: NonNegativeInt = int(1.5 * GIB)
    warn_free_percent: int = Field(default=15, ge=0, le=100)
    require_memory_monitoring: bool = True
    sample_interval_seconds: PositiveFloat = 1.0


def pressure_abort_reason(sample: MemorySample, limits: ResourceLimits) -> str | None:
    """Critical kernel memory pressure, or ``None``. Free percentage alone never aborts."""
    if sample.pressure_level is not None and sample.pressure_level >= limits.abort_pressure_level:
        return f"kernel memory pressure level {sample.pressure_level} (critical)"
    return None


def swap_growth(sample: MemorySample, baseline: MemorySample) -> int | None:
    """System-wide swap growth since ``baseline`` in bytes, or ``None`` if unavailable."""
    if sample.swap_used_bytes is None or baseline.swap_used_bytes is None:
        return None
    return sample.swap_used_bytes - baseline.swap_used_bytes


def swap_abort_reason(
    sample: MemorySample, baseline: MemorySample, limits: ResourceLimits, scope: str
) -> str | None:
    """Swap growth beyond the limit since ``baseline`` (``scope``: worker or session)."""
    growth = swap_growth(sample, baseline)
    if growth is not None and growth > limits.max_swap_growth_bytes:
        return (
            f"{scope} swap grew by {growth / GIB:.2f} GiB (limit "
            f"{limits.max_swap_growth_bytes / GIB:.2f} GiB; system-wide)"
        )
    return None


def memory_warnings(sample: MemorySample, limits: ResourceLimits) -> list[str]:
    warnings = []
    if sample.pressure_level == PressureLevel.WARNING:
        warnings.append("kernel memory pressure level 2 (warning)")
    if sample.free_percent is not None and sample.free_percent < limits.warn_free_percent:
        warnings.append(f"system-wide free memory below {limits.warn_free_percent}%")
    return warnings


class EnvironmentInfo(BaseModel):
    """Hardware, operating system and toolchain. ``None`` means unavailable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hardware_model: str | None
    chip: str | None
    memory_bytes: int | None
    logical_cpus: int | None
    os_name: str
    os_version: str | None
    os_build: str | None
    machine: str
    python_version: str
    python_implementation: str
    ffmpeg_version: str | None
    packages: dict[str, str | None]
    power_source: str | None


def package_versions(names: Sequence[str] = PACKAGES) -> dict[str, str | None]:
    versions: dict[str, str | None] = {}
    for name in names:
        try:
            versions[name] = version(name)
        except PackageNotFoundError:
            versions[name] = None
    return versions


def ffmpeg_version(runner: CommandRunner = run_command) -> str | None:
    """First line of ``ffmpeg -version`` (it names the version, not a path)."""
    try:
        tools = FfmpegTools.discover()
    except Exception:  # absence is reported as unavailable
        return None
    output = runner([str(tools.ffmpeg), "-hide_banner", "-version"])
    return output.splitlines()[0] if output else None


def collect_environment(runner: CommandRunner = run_command) -> EnvironmentInfo:
    probe = MacSystemProbe(runner)
    return EnvironmentInfo(
        hardware_model=probe.sysctl("hw.model"),
        chip=probe.sysctl("machdep.cpu.brand_string"),
        memory_bytes=parse_int(probe.sysctl("hw.memsize")),
        logical_cpus=os.cpu_count(),
        os_name=platform.system(),
        os_version=platform.mac_ver()[0] or None,
        os_build=probe.sysctl("kern.osversion"),
        machine=platform.machine(),
        python_version=platform.python_version(),
        python_implementation=sys.implementation.name,
        ffmpeg_version=ffmpeg_version(runner),
        packages=package_versions(),
        power_source=parse_power_source(runner([PMSET, "-g", "batt"])),
    )
