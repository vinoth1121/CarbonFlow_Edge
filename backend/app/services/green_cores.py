"""Green Cores placement research, adapted from Hewage et al., IEEE TC 74(8).

Axes are explicitly (renewable free fraction, regular free fraction). The paper's
section VII uses (1, .5) and (.2, 0). This implementation deliberately treats a
zero-capacity pool as zero opportunity and never authorizes execution.
"""
from dataclasses import dataclass, asdict
from math import hypot, sqrt, isfinite
from decimal import Decimal
from backend.app.services.scheduling_constraints import (
    WorkloadConstraints, ExecutionCandidate, evaluate_candidate, require_timestamp,
)
from backend.app.services.carbon_emissions import calculate_carbon_emissions
from backend.app.services.carbon_intensity import normalize_intensity


def count(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f'{name} must be an integer >= {minimum}')
    return value


def number(value, name, lo=0, hi=None):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError(f'{name} must be numeric')
    value = float(value)
    if not isfinite(value) or value < lo or (hi is not None and value > hi):
        raise ValueError(f'{name} out of range')
    return value


@dataclass(frozen=True)
class CoreInventory:
    regular_active: int
    regular_used: int
    green_active: int
    green_used: int

    def __post_init__(self):
        for name, value in asdict(self).items():
            count(value, name)
        if self.regular_used > self.regular_active or self.green_used > self.green_active:
            raise ValueError('used cores exceed active capacity')

    @property
    def regular_free(self):
        return self.regular_active - self.regular_used

    @property
    def green_free(self):
        return self.green_active - self.green_used

    @property
    def vector(self):
        return (self.green_free / self.green_active if self.green_active else 0.,
                self.regular_free / self.regular_active if self.regular_active else 0.)


def ideal_point(criticality):
    if criticality == 'critical':
        return (1., .5)
    if criticality == 'flexible':
        return (.2, 0.)
    raise ValueError('criticality must be critical or flexible')


def score(inventory, criticality):
    x, y = inventory.vector
    a, b = ideal_point(criticality)
    return 1 - hypot(x-a, y-b)/sqrt(2)


def renewable_active_cores(total_green_cores, available_renewable_w, active_core_w):
    """Conservative explicit capacity approximation, not measured per-core power."""
    count(total_green_cores, 'total_green_cores')
    power = number(available_renewable_w, 'available_renewable_w')
    watts = number(active_core_w, 'active_core_w')
    if watts == 0:
        raise ValueError('active_core_w must be positive')
    return min(total_green_cores, int(power // watts))


def power_model(*, base_w, active_cores, idle_cores, deep_idle_cores,
                active_core_w, idle_core_w, deep_idle_core_w):
    """Additive illustrative model; parameters require hardware calibration."""
    for v in (active_cores, idle_cores, deep_idle_cores):
        count(v, 'cores')
    base, a, i, d = [number(v, 'watts') for v in (base_w, active_core_w, idle_core_w, deep_idle_core_w)]
    if not d <= i <= a:
        raise ValueError('expected deep idle <= idle <= active power')
    return base + active_cores*a + idle_cores*i + deep_idle_cores*d


def renewable_energy_wh(renewable_w, demand_w, duration_seconds):
    return min(number(renewable_w, 'renewable_w'), number(demand_w, 'demand_w')) * number(duration_seconds, 'duration_seconds') / 3600


def rank_candidates(workload: WorkloadConstraints, options, as_of, *, strategy='green_cores'):
    """Joint candidate preview using the EXISTING constraint and carbon engines.

    options are (ExecutionCandidate, CoreInventory, battery policy state,
                 energy joules, carbon intensity). All facts are caller scenarios;
    never treated as measured evidence or used to override unified_scheduler.
    """
    if strategy not in ('green_cores', 'carbon', 'performance'):
        raise ValueError('unknown strategy')
    now = require_timestamp(as_of)
    out = []
    seen = set()
    for candidate, cores, battery_state, joules, intensity in options:
        if candidate.candidate_id in seen:
            raise ValueError('duplicate candidate ID')
        seen.add(candidate.candidate_id)
        if battery_state not in ('normal', 'conserve', 'unknown'):
            raise ValueError('invalid battery state')
        feasibility = evaluate_candidate(workload, candidate, now)
        reasons = list(feasibility.rejection_reasons)
        required = (workload.cpu_millicores + 999)//1000
        if workload.criticality == 'critical':
            if cores.regular_free < required:
                reasons.append('insufficient_stable_cores')
        else:
            if cores.regular_free + cores.green_free < required:
                reasons.append('insufficient_active_cores')
            if battery_state != 'normal':
                reasons.append('battery_policy_blocks_flexible_placement')
        carbon = calculate_carbon_emissions(joules, normalize_intensity(intensity)).estimated_emissions_gco2e
        out.append({'candidate_id':candidate.candidate_id, 'node':candidate.node.node_name,
            'profile':candidate.execution_profile, 'start_at':candidate.planned_start_at.isoformat(),
            'finish_at':candidate.estimated_finish_at.isoformat(), 'runtime_seconds':candidate.estimated_runtime_seconds,
            'vector':dict(zip(('renewable_free_fraction','regular_free_fraction'),cores.vector)),
            'green_score':score(cores, workload.criticality), 'energy_joules':str(joules),
            'estimated_carbon_gco2e':str(carbon), 'battery_state':battery_state,
            'eligible':not reasons, 'reasons':reasons})
    eligible = [r for r in out if r['eligible']]
    def key(r):
        tail = (r['finish_at'], r['candidate_id'])
        if workload.criticality == 'critical' or strategy == 'performance':
            return tail
        if strategy == 'carbon':
            return (Decimal(r['estimated_carbon_gco2e']), -r['green_score'], *tail)
        return (-r['green_score'], Decimal(r['estimated_carbon_gco2e']), *tail)
    ranked = sorted(eligible,key=key)
    return {'mode':'scenario_advice', 'provenance':'caller_supplied_assumptions',
            'execution_authorized':False, 'strategy':strategy,
            'effective_strategy':'performance' if workload.criticality=='critical' else strategy,
            'ideal_point':dict(zip(('renewable_free_fraction','regular_free_fraction'),ideal_point(workload.criticality))),
            'ranked_ids':[r['candidate_id'] for r in ranked],
            'recommended':ranked[0] if ranked else None,'candidates':out}
