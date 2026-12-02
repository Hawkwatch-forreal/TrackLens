# Third-party dependencies and acknowledgements

This ZIP is a source distribution. Python, browser binaries, dependency wheels, upstream extensions and upstream rule catalogs are installed separately or referenced as documentation. Their licenses apply to their respective components.

| Direct dependency | Pinned version | License | Source |
| --- | --- | --- | --- |
| Playwright for Python | 1.65.2 | Apache-2.0 | [Release metadata](https://pypi.org/project/playwright/1.65.2/) · [Upstream license](https://github.com/microsoft/playwright-python/blob/main/LICENSE) |
| pandas | 3.1.2 | BSD-3-Clause | [Release metadata](https://pypi.org/project/pandas/3.1.2/) · [Upstream license](https://github.com/pandas-dev/pandas/blob/main/LICENSE) |
| Streamlit | 1.67.0 | Apache-2.0 | [Release metadata](https://pypi.org/project/streamlit/1.67.0/) · [Upstream license](https://github.com/streamlit/streamlit/blob/develop/LICENSE) |

Python is distributed under the PSF License Version 2 and incorporates components with separate license terms. The SQLite core is dedicated to the public domain. The Playwright browser download includes Chromium and its component notices. [Python licensing](https://docs.python.org/3/license.html) · [SQLite copyright](https://www.sqlite.org/copyright.html) · [Chromium license](https://chromium.googlesource.com/chromium/src/+/main/LICENSE)

## Research references

The existing project README credits these projects as research references. Inspection of the release sources found no vendored copies of their extensions, rule catalogs, data or assets. TrackLens contains its own compact Python selectors and endpoint rules. Confirm provenance and preserve upstream notices for any reused material identified before publication.

- ConsentCrawl informed the Playwright approach and is MIT-licensed. [Project and license](https://github.com/dumkydewilde/consentcrawl)
- Consent-O-Matic and gdpr-cookie-scanner informed the CMP selector and endpoint rule approach. Both list MIT licenses. [Consent-O-Matic](https://github.com/cavi-au/Consent-O-Matic) · [gdpr-cookie-scanner](https://github.com/Slashgear/gdpr-cookie-scanner)
- ConsentTheater is a methodology reference and declares AGPL-3.0-or-later. Its code and assets are outside this source package. [ConsentTheater](https://github.com/ConsentTheater/extension)
- Vendor documentation is a reference for public consent-control names and tag endpoints. [OneTrust](https://developer.onetrust.com/onetrust/docs/common-custom-css) · [Cookiebot](https://support.cookiebot.com/hc/en-us/articles/360003921454-Can-I-build-my-own-fully-customized-cookie-consent-banner-Cookiebot-Admin) · [Google Tag Platform](https://developers.google.com/tag-platform/devguides/existing)

## Installed dependency graph reviewed

The following inventory records the default dependency graph resolved in the Windows validation environment from installed distribution metadata. It describes that environment. Transitive versions can change when pip resolves the direct requirements on another installation or platform. If a future distribution bundles binaries, assets or wheels, inventory and preserve their upstream license and notice files.

| Distribution | Installed version | License expression or metadata label |
| --- | --- | --- |
| altair | 6.3.0 | BSD License |
| anyio | 4.16.0 | MIT |
| attrs | 26.1.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| charset_normalizer | 3.5.3 | MIT |
| click | 8.5.1 | BSD-3-Clause |
| greenlet | 3.5.6 | MIT AND PSF-2.0 |
| h11 | 0.16.0 | MIT |
| idna | 3.20 | BSD-3-Clause |
| itsdangerous | 2.2.0 | BSD License |
| jinja2 | 3.1.6 | BSD License |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| markupsafe | 3.0.4 | BSD-3-Clause |
| narwhals | 2.30.0 | MIT |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| pandas | 3.1.2 | BSD-3-Clause |
| pillow | 13.0.0 | MIT-CMU |
| playwright | 1.65.2 | Apache-2.0 |
| protobuf | 7.36.2 | 3-Clause BSD License |
| pyarrow | 26.0.1 | Apache-2.0 |
| pydeck | 0.9.3 | Apache License 2.0 |
| python-dateutil | 4.0.0 | BSD-3-Clause |
| python-multipart | 0.0.34 | Apache-2.0 |
| referencing | 0.37.0 | MIT |
| requests | 2.34.2 | Apache-2.0 |
| rpds-py | 2026.9.1 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| streamlit | 1.67.0 | Apache-2.0 |
| typing-extensions | 4.16.0 | PSF-2.0 |
| tzdata | 2026.6 | Apache-2.0 |
| urllib3 | 2.8.0 | MIT |
| uvicorn | 0.55.0 | BSD-3-Clause |
| watchdog | 7.1.1 | Apache-2.0 |
| websockets | 17.4 | BSD-3-Clause |
