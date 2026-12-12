"""Dependency-aware release intervals for a serial workload lane."""
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    runtime_seconds: int = Field(gt=0, le=86400, strict=True)
    dependencies: list[str] = Field(default_factory=list, max_length=128)
    criticality: Literal["critical", "best_effort"]


class Window(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: AwareDatetime
    end: AwareDatetime
    issued: AwareDatetime
    intensity: Decimal = Field(ge=0, le=10000)
    source: str = Field(min_length=1, max_length=128)


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tasks: list[Task] = Field(min_length=1, max_length=128)
    forecasts: list[Window] = Field(default_factory=list, max_length=512)
    deadline: AwareDatetime


def plan(schedule: Schedule, now: datetime):
    """Keep 20% of serial-lane slack and release critical work as soon as ready.

    A forecast changes the planned time only when it covers the entire task
    and improves on an equally covered immediate start.
    """
    remaining = {task.name: task for task in schedule.tasks}
    if len(remaining) != len(schedule.tasks):
        raise ValueError("Duplicate task name")
    if any(set(task.dependencies) - remaining.keys() for task in schedule.tasks):
        raise ValueError("Unknown task dependency")

    # Critical ancestors must also remain on the earliest feasible path.
    protected = {task.name for task in schedule.tasks if task.criticality == "critical"}
    frontier = list(protected)
    while frontier:
        for name in remaining[frontier.pop()].dependencies:
            if name not in protected:
                protected.add(name)
                frontier.append(name)

    order = []
    completed = set()
    while remaining:
        ready = [task for task in remaining.values() if set(task.dependencies) <= completed]
        if not ready:
            raise ValueError("Dependency cycle")
        task = min(ready, key=lambda item: (item.name not in protected, item.name))
        order.append(task)
        completed.add(task.name)
        del remaining[task.name]

    total = timedelta(seconds=sum(task.runtime_seconds for task in order))
    slack = schedule.deadline - now - total
    if slack < timedelta(0):
        return {"feasible": False, "reason": "deadline", "tasks": [], "execution_authorized": False}
    reserve = slack / 5
    windows = [
        window for window in schedule.forecasts
        if window.issued <= now < window.issued + timedelta(hours=1) and window.start < window.end
    ]

    def signal(start, duration):
        covering = [window for window in windows if window.start <= start and start + duration <= window.end]
        # Conflicting signals cannot drive release timing.
        if len({(window.intensity, window.source) for window in covering}) == 1:
            return covering[0]
        return None

    tail = total
    cursor = now
    result = []
    for task in order:
        duration = timedelta(seconds=task.runtime_seconds)
        latest = schedule.deadline - tail
        earliest = cursor
        baseline = signal(earliest, duration)
        selected = baseline
        if task.name not in protected and baseline:
            for start in sorted({window.start for window in windows if earliest < window.start <= latest - reserve}):
                candidate = signal(start, duration)
                if candidate and candidate.source == baseline.source and candidate.intensity < selected.intensity:
                    cursor, selected = start, candidate
        result.append({
            "name": task.name, "dependencies": task.dependencies,
            "earliest_start": earliest, "latest_start": latest, "planned_start": cursor,
            "slack_seconds": (latest - earliest).total_seconds(),
            "protected": task.name in protected,
            "forecast_source": selected.source if selected else None,
            "intensity": str(selected.intensity) if selected else None,
        })
        cursor += duration
        tail -= duration
    return {"feasible": True, "reserve_seconds": reserve.total_seconds(), "tasks": result,
            "execution_authorized": False}
