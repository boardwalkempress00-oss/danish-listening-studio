"""System probes and resource thresholds (scripted command output plus a macOS check)."""

import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from pydantic import ValidationError

from audio_processor.benchmark import system
from audio_processor.benchmark.system import (
    GIB,
    PMSET,
    SYSCTL,
    MacSystemProbe,
    MemorySample,
    PressureLevel,
    ResourceLimits,
    collect_environment,
    ffmpeg_version,
    memory_warnings,
    parse_int,
    parse_pmset_therm,
    parse_power_source,
    parse_swap_used,
    pressure_abort_reason,
    read_thermal_state,
    run_command,
    swap_abort_reason,
    swap_growth,
    thermal_state_name,
)

SYSCTL_OUTPUT = {
    "kern.memorystatus_vm_pressure_level": "1",
    "kern.memorystatus_level": "48",
    "vm.swapusage": "total = 1024.00M  used = 250.31M  free = 773.69M  (encrypted)",
    "hw.model": "Mac15,5",
    "machdep.cpu.brand_string": "Apple M3",
    "hw.memsize": "17179869184",
    "kern.osversion": "24G517",
}


def scripted(outputs: dict[str, str]) -> system.CommandRunner:
    def runner(arguments: Sequence[str]) -> str | None:
        if arguments[0] == SYSCTL:
            return outputs.get(arguments[2])
        if arguments[0] == PMSET:
            return outputs.get("pmset")
        return outputs.get("ffmpeg")

    return runner


def test_swap_usage_is_parsed_in_bytes() -> None:
    assert parse_swap_used(SYSCTL_OUTPUT["vm.swapusage"]) == round(250.31 * 1024**2)
    assert parse_swap_used("total = 2.00G  used = 1.50G  free = 0.50G") == int(1.5 * GIB)
    assert parse_swap_used("used = 512.00K") == 512 * 1024
    assert parse_swap_used("garbage") is None
    assert parse_swap_used(None) is None


def test_integers_and_power_source_are_parsed_defensively() -> None:
    assert parse_int("42") == 42
    assert parse_int("4x") is None
    assert parse_int(None) is None
    assert parse_power_source("Now drawing from 'AC Power'\n -InternalBattery") == "AC Power"
    assert parse_power_source("no battery information") is None


def test_probe_reads_kernel_pressure_free_percentage_and_swap(tmp_path: Path) -> None:
    sample = MacSystemProbe(scripted(SYSCTL_OUTPUT)).memory_sample()

    assert sample == MemorySample(
        pressure_level=1, free_percent=48, swap_used_bytes=round(250.31 * 1024**2)
    )
    assert sample.available
    assert MacSystemProbe().free_disk_bytes(tmp_path) > 0


def test_probe_reports_unavailable_values_when_commands_fail() -> None:
    sample = MacSystemProbe(lambda arguments: None).memory_sample()

    assert sample == MemorySample(None, None, None)
    assert not sample.available


@pytest.mark.subprocess
def test_run_command_returns_output_or_none(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_command([sys.executable, "-c", "print(' ok ')"]) == "ok"
    assert run_command([sys.executable, "-c", "raise SystemExit(3)"]) is None
    assert run_command(["/nonexistent/command"]) is None
    monkeypatch.setattr(system, "_COMMAND_TIMEOUT_SECONDS", 0.2)
    assert run_command([sys.executable, "-c", "import time; time.sleep(5)"]) is None


LIMITS = ResourceLimits()
BASE = MemorySample(pressure_level=1, free_percent=50, swap_used_bytes=GIB)


def test_only_critical_kernel_pressure_aborts() -> None:
    critical = MemorySample(PressureLevel.CRITICAL, 30, GIB)
    warning = MemorySample(PressureLevel.WARNING, 30, GIB)

    assert pressure_abort_reason(critical, LIMITS) == "kernel memory pressure level 4 (critical)"
    assert pressure_abort_reason(warning, LIMITS) is None
    assert memory_warnings(warning, LIMITS) == ["kernel memory pressure level 2 (warning)"]


def test_low_free_percentage_alone_only_warns() -> None:
    low = MemorySample(PressureLevel.NORMAL, 5, GIB)

    assert pressure_abort_reason(low, LIMITS) is None
    assert swap_abort_reason(low, BASE, LIMITS, "worker") is None
    assert memory_warnings(low, LIMITS) == ["system-wide free memory below 15%"]


def test_swap_growth_beyond_the_limit_aborts() -> None:
    grown = MemorySample(PressureLevel.NORMAL, 40, BASE.swap_used_bytes + int(1.6 * GIB))  # type: ignore[operator]
    within = MemorySample(PressureLevel.NORMAL, 40, BASE.swap_used_bytes + GIB)  # type: ignore[operator]
    unknown_baseline = MemorySample(1, 50, None)

    assert swap_abort_reason(grown, BASE, LIMITS, "worker") == (
        "worker swap grew by 1.60 GiB (limit 1.50 GiB; system-wide)"
    )
    assert swap_abort_reason(grown, BASE, LIMITS, "session") is not None
    assert swap_abort_reason(within, BASE, LIMITS, "worker") is None
    assert swap_abort_reason(grown, unknown_baseline, LIMITS, "worker") is None
    assert swap_growth(grown, unknown_baseline) is None
    assert swap_growth(within, BASE) == GIB


def test_disk_minimum_cannot_be_lowered_below_20_gib() -> None:
    assert ResourceLimits().min_free_disk_bytes == 20 * GIB
    assert ResourceLimits(min_free_disk_bytes=50 * GIB).min_free_disk_bytes == 50 * GIB
    with pytest.raises(ValidationError):
        ResourceLimits(min_free_disk_bytes=19 * GIB)


def test_environment_is_collected_without_personal_details() -> None:
    outputs = {
        **SYSCTL_OUTPUT,
        "pmset": "Now drawing from 'AC Power'",
        "ffmpeg": "ffmpeg version 9.1 Copyright (c) 2000-2026\nbuilt with clang",
    }
    environment = collect_environment(scripted(outputs))

    assert environment.hardware_model == "Mac15,5"
    assert environment.chip == "Apple M3"
    assert environment.memory_bytes == 17179869184
    assert environment.os_build == "24G517"
    assert environment.power_source == "AC Power"
    assert environment.packages["pydantic"] is not None
    assert environment.packages["danish-audio-processor"] is not None
    assert environment.python_version.startswith("3.12")
    dumped = environment.model_dump_json()
    assert str(Path.home()) not in dumped


def test_unavailable_environment_values_are_none() -> None:
    environment = collect_environment(lambda arguments: None)

    assert environment.hardware_model is None
    assert environment.power_source is None
    assert environment.ffmpeg_version is None


def test_ffmpeg_version_is_unavailable_without_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")

    assert ffmpeg_version(lambda arguments: "ffmpeg version x") is None


def test_package_versions_report_missing_packages() -> None:
    assert system.package_versions(["definitely-not-installed-package"]) == {
        "definitely-not-installed-package": None
    }


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS kernel memory interfaces")
def test_real_macos_memory_readings_match_the_memory_pressure_tool() -> None:
    sample = MacSystemProbe().memory_sample()

    assert sample.pressure_level in {level.value for level in PressureLevel}
    assert sample.free_percent is not None
    assert 0 <= sample.free_percent <= 100
    assert sample.swap_used_bytes is not None
    assert sample.swap_used_bytes >= 0
    tool = subprocess.run(
        ["/usr/bin/memory_pressure"], capture_output=True, text=True, timeout=30, check=True
    ).stdout
    reported = re.search(r"free percentage: (\d+)%", tool)
    assert reported is not None
    assert abs(int(reported.group(1)) - sample.free_percent) <= 5  # sampled moments apart


# --- Thermal state ---------------------------------------------------------------------------


def test_thermal_state_is_unavailable_off_macos_or_on_errors() -> None:
    def broken() -> int:
        raise OSError("no Objective-C runtime")

    assert read_thermal_state(lambda: 1, platform_name="linux") is None
    assert read_thermal_state(broken, platform_name="darwin") is None
    assert read_thermal_state(lambda: 7, platform_name="darwin") is None  # unknown value
    assert read_thermal_state(lambda: 2, platform_name="darwin") == 2
    assert thermal_state_name(None) == "unavailable"
    assert thermal_state_name(3) == "critical"


def test_pmset_warning_levels_are_parsed_or_unavailable() -> None:
    quiet = (
        "Note: No thermal warning level has been recorded\n"
        "Note: No performance warning level has been recorded\n"
        "Note: No CPU power status has been recorded"
    )

    assert parse_pmset_therm(quiet) == ("none recorded", "none recorded")
    assert parse_pmset_therm("Thermal warning level: 2\nPerformance warning level = 1") == (
        "level 2",
        "level 1",
    )
    assert parse_pmset_therm("unexpected output") == (None, None)
    assert parse_pmset_therm(None) == (None, None)


def test_probe_reads_thermal_warnings_through_pmset() -> None:
    outputs = {"pmset": "Note: No thermal warning level has been recorded"}
    sample = MacSystemProbe(scripted(outputs)).thermal_sample()

    assert sample.thermal_warning == "none recorded"
    assert sample.performance_warning is None  # not in the output: unavailable


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS NSProcessInfo thermal state")
def test_real_macos_thermal_state_is_read() -> None:
    assert MacSystemProbe().thermal_state() in {0, 1, 2, 3}
