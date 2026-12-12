from decimal import Decimal, InvalidOperation, localcontext
import re

from backend.app.services.cnsi_r10_engine import respond, withhold

ENGINE_SHA256 = (
    "a93df066e9e316a97af1cd63a90cbde62cffdd5df95fffbfe83e4e880759c7f9"
)

def measurement(value):
    n = Decimal(str(value))

    if not n.is_finite():
        raise ValueError("Invalid measurement")

    if not 0 <= n < Decimal("1000000000"):
        raise ValueError("Measurement outside range")

    if n.as_tuple().exponent < -6:
        raise ValueError("Unsupported precision")

    return format(n, "f")


def advise_r10(data):

    payload = data.model_dump()

    try:
        text = payload["text"]
        nodes = payload["nodes"]

        if nodes and len(text.splitlines()) != 1:
            raise ValueError("Use a single instruction")

        lines = [text]

        for n in nodes:

            if not re.fullmatch(
                r"[A-Za-z][A-Za-z0-9_-]{0,40}", n["id"]
            ):
                raise ValueError("Invalid node identifier")

            ready = "ready" if n["ready"] else "not ready"

            lines.append(
                f"{n['id']}: energy {measurement(n['wh'])} Wh, "
                f"intensity {measurement(n['intensity'])} gCO2e/kWh, "
                f"runtime {measurement(n['seconds'])} s, {ready}"
            )

        with localcontext() as context:
            context.prec = 50
            result = respond("\n".join(lines))

    except (ValueError, InvalidOperation) as exc:
        result = withhold(str(exc))

    if "plan" in result:
        steps = list(dict.fromkeys(
            step["tool"] for step in result["plan"]
        ))

        result["plan"] = [
            {
                "id": i,
                "tool": tool,
                "depends_on": [i - 1] if i else []
            }
            for i, tool in enumerate(steps)
        ]

    result["research_only"] = True
    result["execution_authorized"] = False

    return {
        "checkpoint": "CNSI-R1.0-candidate",
        "research_only": True,
        "execution_authorized": False,
        "engine_sha256": ENGINE_SHA256,
        "model_output": result
    }
