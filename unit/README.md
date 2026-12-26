# Unit tests for the product repos

The specs in `tests/` run against the live deployment. These run offline,
against a local checkout of each product repo, and cover the code itself.

| folder | product repo | runner |
| --- | --- | --- |
| `unit/backend` | Orizon-Agents-BE-Stellar | pytest |
| `unit/frontend` | Orizon-Agents-FE-Stellar | vitest |
| `unit/contracts` | Orizon-Agents-Smart-Contract-Stellar | pytest, cargo |

Clone the product repos beside this one and install their dependencies. A
checkout elsewhere is named with `ORIZON_BE_DIR`, `ORIZON_FE_DIR` or
`ORIZON_SC_DIR`. Nothing is written to the product repos.

```bash
# backend, with the backend's own virtualenv
<BE>/.venv/bin/python -m pytest -c unit/backend/pytest.ini unit/backend

# frontend, with the frontend's own vitest
node unit/frontend/run.mjs
```

A test that shows a product defect is marked as an expected failure and names
the issue in its reason, so the run turns red when the defect is fixed and the
marker has to be removed.
