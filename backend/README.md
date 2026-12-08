# Backend — Code Factory foundation

Python 3.13 / FastAPI modular-monolith skeleton.

## Module boundaries

| Package | Responsibility |
|---|---|
| `code_factory/api/` | HTTP surface: route modules and centralized error responses. Depends on `core` and `storage`. |
| `code_factory/core/` | Cross-cutting configuration (`config.py`) and structured logging/redaction (`logging.py`). No HTTP imports. |
| `code_factory/storage/` | Persistence contract (`base.py`) and the MVP filesystem JSON adapter (`filesystem.py`). Business logic must depend on the contract, not the JSON layout. |
| `code_factory/main.py` | Application factory: wires settings, logging, storage, middleware, error handlers, and routes. |

## Commands

```powershell
uv sync
uv run uvicorn --factory code_factory.main:create_app --reload --port 8000
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest
uv run pytest tests/test_storage.py::test_path_traversal_is_rejected
```

Configuration uses the `CODE_FACTORY_` environment-variable prefix; see
`../README.md` and `.env.example`.
