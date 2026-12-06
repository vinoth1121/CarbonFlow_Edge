"""Immutable resource configurations for V2 energy experiments."""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping


BASELINE_ENERGY_PROFILE = "energy-benchmark"

CPU250_ENERGY_PROFILE = "energy-benchmark-cpu250"

CPU1000_ENERGY_PROFILE = "energy-benchmark-cpu1000"


@dataclass(frozen=True, slots=True)
class BenchmarkResourceProfile:
    """A deterministic and immutable benchmark configuration."""

    profile_id: str

    cpu_request_millicores: int

    cpu_limit_millicores: int

    memory_request_mib: int

    memory_limit_mib: int

    duration_seconds: int

    def __post_init__(self) -> None:

        numeric_fields = (
            "cpu_request_millicores",
            "cpu_limit_millicores",
            "memory_request_mib",
            "memory_limit_mib",
            "duration_seconds",
        )

        if (
            type(self.profile_id) is not str
            or not self.profile_id
        ):
            raise ValueError("Invalid resource profile identifier.")

        for field in numeric_fields:

            value = getattr(self, field)

            if type(value) is not int or value <= 0:

                raise ValueError(
                    f"{field} must be a positive integer."
                )

        if (
            self.cpu_request_millicores
            > self.cpu_limit_millicores
        ):

            raise ValueError(
                "CPU request must not exceed CPU limit."
            )

        if (
            self.memory_request_mib
            > self.memory_limit_mib
        ):

            raise ValueError(
                "Memory request must not exceed memory limit."
            )

        if self.cpu_limit_millicores > 1000:

            raise ValueError(
                "CPU limit exceeds the experimental maximum."
            )

        if self.memory_limit_mib > 128:

            raise ValueError(
                "Memory limit exceeds the experimental maximum."
            )

        if self.duration_seconds != 120:

            raise ValueError(
                "V2 resource experiments require 120 seconds."
            )

    def kubernetes_resources(self) -> dict:
        """Return a fresh Kubernetes resource configuration."""

        return {
            "requests": {
                "cpu": f"{self.cpu_request_millicores}m",
                "memory": f"{self.memory_request_mib}Mi",
            },
            "limits": {
                "cpu": f"{self.cpu_limit_millicores}m",
                "memory": f"{self.memory_limit_mib}Mi",
            },
        }


BENCHMARK_RESOURCE_PROFILES: Mapping[
    str, BenchmarkResourceProfile
] = MappingProxyType({
    CPU250_ENERGY_PROFILE: BenchmarkResourceProfile(
        profile_id=CPU250_ENERGY_PROFILE,
        cpu_request_millicores=250,
        cpu_limit_millicores=250,
        memory_request_mib=64,
        memory_limit_mib=128,
        duration_seconds=120,
    ),

    BASELINE_ENERGY_PROFILE: BenchmarkResourceProfile(
        profile_id=BASELINE_ENERGY_PROFILE,
        cpu_request_millicores=250,
        cpu_limit_millicores=500,
        memory_request_mib=64,
        memory_limit_mib=128,
        duration_seconds=120,
    ),

    CPU1000_ENERGY_PROFILE: BenchmarkResourceProfile(
        profile_id=CPU1000_ENERGY_PROFILE,
        cpu_request_millicores=250,
        cpu_limit_millicores=1000,
        memory_request_mib=64,
        memory_limit_mib=128,
        duration_seconds=120,
    ),
})


def get_benchmark_resource_profile(
    profile_id: str,
) -> BenchmarkResourceProfile:
    """Resolve an explicitly registered benchmark profile."""

    if type(profile_id) is not str:

        raise ValueError(
            "Benchmark profile identifier must be a string."
        )

    try:

        return BENCHMARK_RESOURCE_PROFILES[profile_id]

    except KeyError as error:

        raise ValueError(
            f"Unknown benchmark resource profile: {profile_id}"
        ) from error


def is_benchmark_resource_profile(
    profile_id: object,
) -> bool:
    """Return whether an identifier is explicitly registered."""

    return (
        type(profile_id) is str
        and profile_id in BENCHMARK_RESOURCE_PROFILES
    )


def list_benchmark_resource_profiles() -> tuple[
    BenchmarkResourceProfile, ...
]:
    """Return the registered immutable configurations."""

    return tuple(
        BENCHMARK_RESOURCE_PROFILES.values()
    )
