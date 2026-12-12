import re

from fastapi import HTTPException

from backend.app.services.cnsi_r10_engine import semantic_frame

from backend.app.services.cnsi_r10_advisory import (
    advise_r10,
    ENGINE_SHA256,
)

VERSION = "CNSI-R1.1-candidate"

# Compositional vocabulary.
# Objectives remain separate from grammatical structures.

ENERGY = (
    r"(?:energy(?: consumption| demand| usage| requirements?)?"
    r"|electricity(?: usage| consumption)?"
    r"|electrical consumption|watt-hours)"
)

CARBON = (
    r"(?:(?:total |estimated )?"
    r"(?:carbon emissions|operational emissions"
    r"|operational carbon emissions|carbon footprint"
    r"|operational carbon footprint|carbon dioxide equivalent"
    r"|co2e emissions|co2e|emissions"
    r"|grams of co2e|emitted co2e)"
    r"|energy-related(?: carbon)? emissions"
    r"|emitted carbon dioxide equivalent"
    r"|total emissions in grams of co2e"
    r"|node emissions)"
)

RUNTIME = (
    r"(?:runtime|execution time|execution duration"
    r"|completion times?|processing time|time)"
)

INTENSITY = (
    r"(?:grid carbon intensity|grid intensity"
    r"|carbon intensity|grid emission factors"
    r"|emissions per kilowatt-hour"
    r"|gco2e/kwh(?: value)?"
    r"|grams of co2e per kilowatt-hour)"
)

DUAL = (
    rf"(?:{ENERGY} (?:and|alongside) {CARBON}"
    rf"|{CARBON} (?:and|alongside) {ENERGY})"
)

METRICS = {
    "energy": ENERGY,
    "carbon": CARBON,
    "runtime": RUNTIME,
    "intensity": INTENSITY,
    "carbon_energy": DUAL
}

ENTITY = (
    r"(?:node|machine|host|site|location|candidate"
    r"|option|execution option|execution"
    r"|workload placement|grid)"
)

ACTION = r"(?:choose|select|find|identify|pick)"

MINIMUM = (
    r"(?:lowest|least|minimum|smallest"
    r"|fewest|shortest)"
)

CANONICAL = {
    "energy": "energy consumption",
    "carbon": "operational emissions",
    "runtime": "runtime",
    "intensity": "grid carbon intensity",
    "carbon_energy": "energy and carbon emissions"
}


def normalize(text):

    return " ".join(
        text.lower()
        .replace("’", "'")
        .replace("₂", "2")
        .replace("‑", "-")
        .replace("–", "-")
        .split()
    ).strip(" .?!")


def infer(text):

    if not isinstance(text, str):
        return None

    if len(text) > 1500:
        return None

    if len(text.splitlines()) != 1:
        return None

    # Preserve established R1.0 interpretation.
    old = semantic_frame(text)

    if old is not None:
        return old

    s = normalize(text)

    found = set()

    # Every pattern must consume the entire instruction.
    # Additional or unknown constraints are not ignored.

    for objective, metric in METRICS.items():

        selection = [

            rf"(?:minimize|minimise) {metric}",

            rf"{ACTION} (?:the )?{MINIMUM} {metric}",

            rf"{ACTION} (?:a |the )?{ENTITY} "
            rf"(?:with|using|requiring|emitting|consuming) "
            rf"(?:the )?{MINIMUM} {metric}",

            rf"{ACTION} (?:the )?{MINIMUM} "
            rf"{metric} {ENTITY}",

            rf"which {ENTITY} "
            rf"(?:has|uses|consumes|requires|produces"
            rf"|releases|emits) "
            rf"(?:the )?{MINIMUM} {metric}",

            rf"{ACTION} (?:a |the )?{ENTITY} "
            rf"by {metric}",
        ]

        comparison = [

            rf"(?:compare|calculate|show|list|report"
            rf"|evaluate|display|give) "
            rf"(?:the |both )?{metric}"
            rf"(?: for (?:each|every|all) "
            rf"(?:node|nodes|candidate|candidates|hosts))?",

            rf"(?:compare|evaluate) "
            rf"(?:the )?(?:nodes|candidates|hosts) "
            rf"by {metric}",

            rf"report {metric} without choosing a winner",

            rf"(?:list|show|report) each "
            rf"(?:node|candidate|host)'s {metric}",
        ]

        planning = [

            rf"(?:create|describe|outline|design"
            rf"|explain|provide|prepare|draft) "
            rf"(?:a |the )?"
            rf"(?:plan|procedure|method|workflow"
            rf"|checklist) "
            rf"(?:to|for) "
            rf"(?:assess|assessing|compare|comparing"
            rf"|calculate|calculating|evaluate|evaluating"
            rf"|estimate|estimating|measure|measuring"
            rf"|determine|determining) {metric}",

            rf"plan the evaluation of {metric}",

            rf"outline the steps needed to "
            rf"(?:compare|calculate|evaluate) {metric}",

            rf"describe how to "
            rf"(?:calculate and compare|calculate"
            rf"|compare|evaluate) {metric}",

            rf"explain the workflow for "
            rf"{metric} comparison",

            rf"outline (?:a |the )?{metric} "
            rf"assessment procedure",
        ]

        if objective == "runtime":

            selection += [

                rf"{ACTION} (?:a |the )?"
                rf"fastest {ENTITY}",

                rf"which {ENTITY} "
                rf"(?:finishes first|"
                rf"completes the workload fastest)",

                rf"{ACTION} (?:the )?best "
                rf"{ENTITY} for speed",
            ]

        if objective == "energy":

            selection += [

                rf"{ACTION} (?:the )?"
                rf"most energy-efficient {ENTITY}",

                rf"{ACTION} (?:the )?"
                rf"lowest-energy {ENTITY}",
            ]

        if objective == "carbon":

            selection += [

                rf"{ACTION} (?:the )?"
                rf"lowest-emission {ENTITY}",

                rf"{ACTION} (?:the )?{ENTITY} "
                rf"minimizing energy multiplied "
                rf"by grid intensity",
            ]

        if objective == "intensity":

            selection += [

                rf"{ACTION} (?:the )?{ENTITY} "
                rf"supplied by the least "
                rf"carbon-intensive grid",
            ]

        if objective == "carbon_energy":

            comparison += [

                r"show the energy and emissions tradeoff",

                rf"(?:compare|evaluate) "
                rf"(?:the )?(?:nodes|candidates) "
                rf"by {DUAL}",
            ]

            # New joint selection rules are intentionally
            # withheld unless the old engine recognizes
            # an explicit common-winner instruction.
            selection = []

        for mode, patterns in (
            ("select", selection),
            ("compare", comparison),
            ("plan", planning),
        ):

            if any(
                re.fullmatch(pattern, s)
                for pattern in patterns
            ):
                found.add((objective, mode))

    if len(found) != 1:
        return None

    return next(iter(found))


def reject(reason):

    return {
        "checkpoint": VERSION,
        "research_only": True,
        "execution_authorized": False,
        "engine_sha256": ENGINE_SHA256,
        "model_output": {
            "version": VERSION,
            "status": "clarification_required",
            "reason": reason,
            "winners": {},
            "research_only": True,
            "execution_authorized": False
        }
    }


def advise_r11(data):

    payload = data.model_dump()
    nodes = payload["nodes"]

    # Preserve existing API duplicate-identity protection.

    ids = [n["id"].lower() for n in nodes]

    if len(set(ids)) != len(ids):
        raise HTTPException(
            422,
            "Duplicate node identity"
        )

    if not nodes:
        return reject(
            "Structured measurements required"
        )

    frame = infer(payload["text"])

    if frame is None:
        return reject(
            "Unresolved semantic intent or constraint"
        )

    objective, mode = frame
    metric = CANONICAL[objective]

    if mode == "compare":
        canonical = f"Compare {metric}"

    elif mode == "plan":
        canonical = f"Outline a method to assess {metric}"

    elif mode == "select":

        if objective == "carbon_energy":
            canonical = (
                "If the same host wins on energy "
                "and carbon emissions, recommend it"
            )

        else:
            canonical = f"Choose a node by {metric}"

    else:
        return reject("Unsupported operation")

    # Confirm the translation with the original grammar.

    if semantic_frame(canonical) != frame:
        return reject("Semantic verification failed")

    translated = data.model_copy(
        update={"text": canonical}
    )

    # Reuse the frozen mathematical engine.
    # No model weights or application files are changed.

    result = advise_r10(translated)

    result["checkpoint"] = VERSION
    result["model_output"]["version"] = VERSION

    result["semantic_translation"] = {
        "original": payload["text"],
        "canonical": canonical,
        "objective": objective,
        "mode": mode
    }

    return result
