# AGENTS.md — kmoe-manga-downloader

## Project overview

`kmdr` is a Python application for Kmoe. It supports login, search, downloading (including multipart transfer, resume and credential failover), credential pool management and persistent configuration. Use the foreground CLI or the in-process Python API. See [migration and rollback](docs/migration-2.0.md).

- Entry point: `kmdr.main:entry_point` (registered as `kmdr`)
- Python: `>=3.9,<3.15`; package layout: `src/kmdr/`
- Build: Poetry + `poetry-dynamic-versioning` (PEP 517 backend)
- Version: dynamic from Git tags, placeholder in `src/kmdr/_version.py`

## Architecture and command flow

- `kmdr.kmoe` is the independent protocol layer. `KmoeClient` borrows a caller-owned session. It does not manage application configuration, account state or UI. `BookInfo`, `VolInfo` and `VolumeType` live in `kmoe.models`; the old `core.structure` import is a compatibility path.
- `kmdr.engine` exports the asynchronous `KmdrEngine` scope, typed contracts, requests, immutable views, business errors and concrete components. Use `async with KmdrEngine() as engine` and `engine.get(cls)`. Keep internal resources private. Instances are reusable within the same scope, so do not store per-call inputs on components. Use cooperative `super()` initialization where applicable.
- Keep the engine root for the public API. Group implementations by capability: `_runtime` (scope and exclusivity), `_accounts`, `_config`, `_site`, `_downloads` (plans and strategies), `_scheduling` (batches and progress), `_transfer` (file requests and I/O). Keep package initializers free of eager imports. Extend via concrete `@component` classes, not strategy-name switches in the engine. See [the extension test](tests/download_execution/test_strategies.py).
- `kmdr.frontend.terminal` owns argparse, registry matching, interactive input, Rich display and foreground text output. Register implementations via the terminal registries, not by modifying `main.py`. Matching selects a class; the current engine constructs it. Do not access the site or internal services directly from the frontend.
- `entry_point()` loads the terminal lazily. Help and version do not open user configuration. `login` and `status` use authentication; `search` uses the catalog; `config` and `pool` (`profile`) use configuration and account management. Download shares authentication, selects a book and volumes, calls `plan`, and then either returns the preview (`--explain`) or submits, observes and waits for the batch.
- `ReferViaDownloader` and `DirectDownloader` implement the two source strategies; `FailoverReferViaDownloader` and `FailoverDirectDownloader` use the same strategies with the pool. The engine owns scheduling, progress, quota reservations, settlement and cleanup. Keep the confirmed-usage and rollback paths distinct. An accepted batch is not a successful download.
- `skill/kmdr/` documents foreground commands, errors and the migration from the removed background and machine-output protocols. Do not parse terminal text as a stable machine interface. See [the independent caller](examples/engine_preview.py).

## Development

```bash
poetry install --with dev
poetry run python -B -m tests.offline --collect-only -q tests
poetry run python -B -m tests.offline -q -rs tests
poetry run python -B -m tests.offline -q tests/integration/check_headless.py
poetry run ruff check src/
poetry run ruff format --check src/
poetry build
```

Use the isolated offline entry point with current source and fictional fixtures. Keep cold-start nodes in separate interpreters. Historical comparisons and installed-wheel tests supplement, not replace, current-source regression. See [installation verification](tests/packaging/README.md). Do not load personal site credentials or run live downloads for offline tests.

Ruff: Python 3.9, line length 150, E/W/F/I/UP/B, double quotes. Keep comments, docstrings, error messages and UI text in Chinese. Prefer `asyncio`, `aiohttp`, `aiofiles` and `asyncio.to_thread()` for blocking work. Account for in-flight writes on cancellation.

## Configuration and sensitive data

The engine manages `~/.kmdr` as JSON. It persists login cookies, download options (dest, proxy, retry, callback, num_workers, format), mirror and credential pool. Do not run old and new writers against the same configuration. Shell callback templates are executable commands. An arbitrary book URL or legacy mirror preference is not permission to send credentials.

Pass identities explicitly, not through ambient session state. Mark sensitive dataclass fields with `metadata={"sensitive": True}` and exclude them from repr. Keep credentials, raw proxy settings, download sources and response bodies out of public views, logs, diagnostics and progress. Business codes are defined in `engine/errors.py`.
