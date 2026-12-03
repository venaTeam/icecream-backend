"""Print the OpenAPI document: `python -m icecream.contract > contract/openapi.json`."""

from __future__ import annotations

import json

from icecream.config import Settings
from icecream.main import create_app

# The document depends on the routes only: placeholder settings, nothing is connected.
app = create_app(Settings(grafana_admin_token="unused"))
print(json.dumps(app.openapi(), indent=2, ensure_ascii=False))
