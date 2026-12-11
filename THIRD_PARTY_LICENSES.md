# Third-party dependencies

[`requirements.txt`](requirements.txt) records the exact application and test environment installed from the Python Package Index. License identifiers below come from installed package metadata or the bundled license files. Topcoder organizer approval for common libraries remains unverified.

## Application and test dependencies

| Dependency | License | Use |
| --- | --- | --- |
| [FastAPI](https://pypi.org/project/fastapi/0.167.0/) | MIT | HTTP and WebSocket application |
| [Starlette](https://pypi.org/project/starlette/1.10.0/) | BSD-3-Clause | Host validation and ASGI test client |
| [Uvicorn](https://pypi.org/project/uvicorn/0.56.0/) | BSD-3-Clause | Loopback ASGI server |
| [websockets](https://pypi.org/project/websockets/17.4/) | BSD-3-Clause | WebSocket transport |
| [google-genai](https://pypi.org/project/google-genai/3.9.0/) | Apache-2.0 | Gemini Developer API client |
| [python-dotenv](https://pypi.org/project/python-dotenv/1.2.4/) | BSD-3-Clause | Local configuration file parsing |
| [Pillow](https://pypi.org/project/pillow/13.0.0/) | MIT-CMU | JPEG validation, feature extraction, and synthetic scenes |
| [pytest](https://pypi.org/project/pytest/9.2.0/) | MIT | Offline tests |
| [httpx2](https://pypi.org/project/httpx2/2.18.1/) | BSD-3-Clause | HTTP client for the SDK and Starlette tests |

## Transitive dependencies

| License | Packages |
| --- | --- |
| Apache-2.0 | distro, google-auth, opentelemetry-api, requests, tenacity |
| Apache-2.0 OR BSD-2-Clause | packaging |
| Apache-2.0 OR BSD-3-Clause | cryptography |
| Apache-2.0 OR MIT | sniffio |
| BSD-2-Clause | pyasn1, pyasn1-modules, Pygments |
| BSD-3-Clause | click, httpcore2, idna, pycparser |
| MIT | annotated-doc, annotated-types, anyio, charset-normalizer, h11, iniconfig, pluggy, pydantic, pydantic-core, truststore, typing-inspection, urllib3 |
| MIT-0 | cffi |
| MPL-2.0 | certifi |
| PSF-2.0 | typing-extensions |
