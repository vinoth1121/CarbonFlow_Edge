"""Hardened local application with controlled execution previews."""

import os

from backend.app.local_auth import load_credentials

from backend.app.local_rbac import (
    create_gateway as create_rbac_gateway,
)

from backend.app.local_security import (
    create_gateway as create_security_gateway,
)

from backend.app.controlled_execution import (
    ControlledCore,
    Ledger,
    LEDGER_PATH,
    PreviewAdapter,
)


if os.environ.get(
    "CARBONFLOW_ENABLE_EXPERIMENTAL_BENCHMARKS"
) != "0":
    raise RuntimeError(
        "Experimental execution must remain disabled"
    )


if os.environ.get(
    "CARBONFLOW_CONTROLLED_MODE", "preview"
) != "preview":
    raise RuntimeError(
        "Live execution requires separate provisioning"
    )


administrator_credentials = load_credentials()

from backend.app.main import app as core_application

core_application.state.edge_history_enabled = True


execution_ledger = Ledger(
    LEDGER_PATH,
    PreviewAdapter(),
)

controlled_application = ControlledCore(
    core_application,
    execution_ledger,
)

rbac_application = create_rbac_gateway(
    controlled_application,
    administrator_credentials,
)

app = create_security_gateway(
    rbac_application
)
