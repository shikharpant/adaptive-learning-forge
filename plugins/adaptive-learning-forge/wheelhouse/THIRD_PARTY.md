# Bundled runtime dependencies

The macOS Apple Silicon CPython 3.11 wheelhouse is redistributed only to make
the plugin installable without network access. Each wheel retains its upstream
metadata and bundled licence files. `checksums.sha256` authenticates the exact
files, and `requirements.lock` records the resolved versions.

| Package | Version | Declared licence |
|---|---:|---|
| annotated-doc | 0.0.4 | MIT |
| annotated-types | 0.7.0 | MIT |
| anyio | 4.14.2 | MIT |
| attrs | 26.1.0 | MIT |
| certifi | 2026.6.17 | MPL-2.0 |
| cffi | 2.1.0 | MIT-0 |
| click | 8.4.2 | BSD-3-Clause |
| cryptography | 49.0.0 | Apache-2.0 OR BSD-3-Clause |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.28.1 | BSD-3-Clause |
| httpx-sse | 0.4.3 | MIT |
| idna | 3.18 | BSD-3-Clause |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| lxml | 6.1.1 | BSD-3-Clause |
| markdown-it-py | 4.2.0 | MIT |
| mcp | 1.28.1 | MIT |
| mdurl | 0.1.2 | MIT |
| pycparser | 3.0 | BSD-3-Clause |
| pydantic | 2.13.4 | MIT |
| pydantic-core | 2.46.4 | MIT |
| pydantic-settings | 2.14.2 | MIT |
| Pygments | 2.20.0 | BSD-2-Clause |
| PyJWT | 2.13.0 | MIT |
| pypdf | 6.14.2 | BSD-3-Clause |
| python-dotenv | 1.2.2 | BSD-3-Clause |
| python-multipart | 0.0.32 | Apache-2.0 |
| referencing | 0.37.0 | MIT |
| rich | 15.0.0 | MIT |
| rpds-py | 2026.6.3 | MIT |
| shellingham | 1.5.4 | ISC |
| sse-starlette | 3.4.5 | BSD-3-Clause |
| starlette | 1.3.1 | BSD-3-Clause |
| typer | 0.27.0 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.2 | MIT |
| uvicorn | 0.51.0 | BSD-3-Clause |

This notice is informational and does not replace the licence text distributed
inside each upstream wheel.
