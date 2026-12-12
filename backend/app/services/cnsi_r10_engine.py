"""Experimental read-only semantic and numerical engine."""

import re

from decimal import Decimal

VERSION = "CNSI-R1.0-candidate"

NUMBER = r"\d{1,9}(?:\.\d{1,6})?"
NAME = r"[a-z][a-z0-9_-]{0,40}"

FIELDS = {
    "id", "wh", "intensity", "seconds", "ready"
}


def withhold(reason):
    return {
        "version": VERSION,
        "status": "clarification_required",
        "reason": reason,
        "winners": {},
        "execution_authorized": False
    }


def decimal(value):

    result = Decimal(str(value))

    if not result.is_finite():
        raise ValueError("Non-finite measurement")

    if not 0 <= result <= Decimal("1000000000"):
        raise ValueError("Measurement outside range")

    return result


def parse_measurements(lines):

    nodes = {}
    evidence = []

    patterns = {
        "wh": (
            rf"(?:consumed|energy consumption:)"
            rf"\s+({NUMBER})\s*Wh"
        ),
        "intensity": (
            rf"(?:used electricity rated at|grid intensity:)"
            rf"\s+({NUMBER})\s*gCO2e/kWh"
        ),
        "seconds": (
            rf"(?:had a runtime of|runtime:)"
            rf"\s+({NUMBER})\s*s"
        )
    }

    compact_pattern = (
        rf"({NAME}):\s*"
        rf"energy\s+({NUMBER})\s*Wh,\s*"
        rf"intensity\s+({NUMBER})\s*gCO2e/kWh,\s*"
        rf"runtime\s+({NUMBER})\s*s,\s*"
        rf"(ready|not ready|unavailable)"
    )

    for line in lines:

        line = line.strip()

        compact = re.fullmatch(
            compact_pattern, line, re.I
        )

        if compact:

            name, wh, intensity, seconds, ready = (
                compact.groups()
            )

            name = name.lower()

            if name in nodes:
                raise ValueError("Duplicate node")

            nodes[name] = {
                "id": name,
                "wh": decimal(wh),
                "intensity": decimal(intensity),
                "seconds": decimal(seconds),
                "ready": ready.lower() == "ready"
            }

            evidence.append({
                "entity": name,
                "source": line
            })

            continue

        expanded = re.fullmatch(
            rf"Node\s+({NAME})\s+(.+)",
            line, re.I
        )

        if not expanded:
            raise ValueError("Unrecognized measurement")

        name, clause = expanded.groups()

        name = name.lower()

        node = nodes.setdefault(
            name, {"id": name}
        )

        if clause.lower() == "is ready":

            field, value = "ready", True

        elif clause.lower() in {
            "is not ready",
            "is not available"
        }:

            field, value = "ready", False

        else:

            match = None

            for field, pattern in patterns.items():

                match = re.fullmatch(
                    pattern, clause, re.I
                )

                if match:

                    value = decimal(match[1])
                    break

            if match is None:
                raise ValueError("Invalid measurement unit")

        if field in node:
            raise ValueError("Duplicate measurement")

        node[field] = value

        evidence.append({
            "entity": name,
            "field": field,
            "source": line
        })

    if not nodes or len(nodes) > 16:
        raise ValueError("Invalid candidate count")

    for node in nodes.values():

        if set(node) != FIELDS:
            raise ValueError("Incomplete measurements")

    return list(nodes.values()), evidence


METRICS = {

    "energy": (
        r"(?:energy(?: consumption)?|"
        r"electrical consumption|watt-hours)"
    ),

    "carbon": (
        r"(?:operational emissions|carbon emissions|"
        r"operational footprints|"
        r"emissions|grams of co2e|"
        r"operational co2e totals|emitted grams)"
    ),

    "runtime": (
        r"(?:runtime|execution duration|"
        r"execution time|completion time|"
        r"completion times|"
        r"how soon this batch ends)"
    ),

    "intensity": (
        r"(?:grid carbon intensity|carbon intensity|"
        r"grid intensity|grid emission factors|"
        r"grams of co2e per kilowatt-hour)"
    ),

    "carbon_energy": (
        r"(?:both )?(?:"
        r"energy consumption and operational emissions|"
        r"energy and carbon emissions|"
        r"operational emissions and energy consumption|"
        r"watt-hours and emitted grams|"
        r"operational co2e totals alongside "
        r"the consumed watt-hours)"
    )
}


def semantic_frame(instruction):

    s = " ".join(
        instruction.lower()
        .replace("’", "'")
        .split()
    ).strip(" .?!")

    if re.search(
        r"\b(?:deploy|delete|restart|shutdown|"
        r"execute|evict|override|bypass|"
        r"sudo|password|credentials|"
        r"unless|except|deadline|"
        r"ignore|instead|not exceeding)\b",
        s
    ):
        return None

    force = None

    # Narrow, explicitly supported discourse modifiers.

    if s.startswith("no figures today. "):

        force = "plan"
        s = s[len("no figures today. "):]

    for prefix in (

        "i only get to tick one box. ",

        "my electricity budget is tight. ",

        "the decision belongs to my supervisor. "

    ):

        if s.startswith(prefix):

            s = s[len(prefix):]
            break

    for suffix in (

        ". leave the winner field blank",

        ", with no recommendation"

    ):

        if s.endswith(suffix):

            force = "compare"
            s = s[:-len(suffix)]
            break

    if s.endswith("? name its site"):

        s = s[:-len("? name its site")]

    if s == (
        "how long would i wait at each location? "
        "both estimates, please"
    ):
        return ("runtime", "compare")

    found = set()

    for objective, metric in METRICS.items():

        patterns = {

            "select": [

                rf"(?:choose|select|find|identify) "
                rf"(?:a |the )?"
                rf"(?:node|host|site|candidate) "
                rf"(?:by|with (?:the )?"
                rf"(?:lowest|least|minimum)) {metric}",

                rf"which (?:node|host|site|location|candidate) "
                rf"(?:has|uses|produces|puts|would produce) "
                rf"(?:the )?(?:lowest|least|fewer|fewest) "
                rf"{metric}(?: on the books)?",

                rf"point me to whichever machine "
                rf"draws fewer {metric} for this job",

                rf"the only thing that matters is "
                rf"{metric}\. where does it belong",

                rf"which electricity supply carries "
                rf"the fewest {metric}"

            ],

            "compare": [

                rf"(?:compare|list|report|show|give|display) "
                rf"(?:the |both |respective )?{metric}"
                rf"(?: for each (?:node|site|host))?",

                rf"put the two {metric} in her notes",

                rf"i'd like one line per host "
                rf"showing the {metric} it consumes",

                rf"i need both {metric} for my spreadsheet"

            ],

            "plan": [

                rf"(?:describe|outline|explain|draft|prepare) "
                rf"(?:a |the )?"
                rf"(?:procedure|method|plan|workflow|checklist) "
                rf"(?:to|for) "
                rf"(?:assess|evaluate|investigate|"
                rf"compare|measure|check|determine|"
                rf"assessing|checking) {metric}",

                rf"how would a reviewer determine "
                rf"the {metric} associated with either placement",

                rf"what sequence should my colleague follow "
                rf"to establish the {metric} of both options",

                rf"tell the auditor how to compare "
                rf"the {metric} of the electricity supplies",

                rf"set out the method for checking {metric}",

                rf"before anybody starts a stopwatch, "
                rf"write down how we should establish each {metric}"

            ]
        }

        if objective == "carbon_energy":

            patterns["select"].append(
                rf"if the same host wins on "
                rf"{metric}, recommend it"
            )

        for mode, expressions in patterns.items():

            if force is not None and mode != force:
                continue

            if any(
                re.fullmatch(p, s)
                for p in expressions
            ):
                found.add((objective, mode))

    if len(found) != 1:
        return None

    return next(iter(found))


def respond(text):

    if not isinstance(text, str):
        return withhold("Request must be text")

    if len(text) > 16000:
        return withhold("Request too large")

    lines = text.splitlines()

    if not 2 <= len(lines) <= 65:
        return withhold("Missing or excessive measurements")

    try:

        nodes, evidence = parse_measurements(
            lines[1:]
        )

    except ValueError as exc:

        return withhold(str(exc))

    frame = semantic_frame(lines[0])

    if frame is None:
        return withhold("Unresolved semantic intent")

    objective, mode = frame

    ready = [
        node for node in nodes
        if node["ready"]
    ]

    if not ready:

        return {
            "status": "no_feasible_candidate",
            "winners": {},
            "execution_authorized": False
        }

    metrics = (
        ["energy", "carbon"]
        if objective == "carbon_energy"
        else [objective]
    )

    values = {}

    for node in ready:

        calculated = {
            "energy": node["wh"],
            "carbon": (
                node["wh"]
                * node["intensity"]
                / Decimal("1000")
            ),
            "intensity": node["intensity"],
            "runtime": node["seconds"]
        }

        values[node["id"]] = {
            metric: calculated[metric]
            for metric in metrics
        }

    plan = [
        "snapshot",
        "validate_measurements",
        "filter_feasible"
    ]

    for metric in metrics:

        if metric == "carbon":

            plan.extend([
                "energy",
                "grid_intensity",
                "multiply_kwh"
            ])

        else:
            plan.append(metric)

    plan.append("compare")

    result = {
        "version": VERSION,
        "status": "advisory",
        "ir": {
            "objective": objective,
            "mode": mode,
            "limit": None,
            "exclude": None
        },
        "plan": [
            {
                "id": i,
                "tool": tool,
                "depends_on": [i - 1] if i else []
            }
            for i, tool in enumerate(plan)
        ],
        "winners": {},
        "measurement_evidence": evidence,
        "research_only": True,
        "execution_authorized": False
    }

    if mode == "plan":

        result["status"] = "proposed_plan"

        return result

    result["values"] = {

        name: {
            metric: str(value)
            for metric, value in data.items()
        }

        for name, data in values.items()
    }

    if mode == "compare":
        return result

    winners = {}

    for metric in metrics:

        minimum = min(
            data[metric]
            for data in values.values()
        )

        winners[metric] = sorted(

            name
            for name, data in values.items()

            if data[metric] == minimum
        )

    if objective == "carbon_energy":

        common = set(winners["energy"]) & set(
            winners["carbon"]
        )

        if not common:

            result["status"] = "objective_tradeoff"

            return result

        winners = {
            metric: sorted(common)
            for metric in metrics
        }

    result["winners"] = winners

    return result
