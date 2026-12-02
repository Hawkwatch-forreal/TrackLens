# TrackLens

TrackLens is a local research tool for inspecting browser-visible marketing requests, cookie metadata and consent flows. It includes a Streamlit dashboard, a reviewed Playwright research queue, a privacy-minimized manual importer and a synthetic checkout lab.

TrackLens auditor **4.0.0** is an independent research project by Abdelbasset Ghenam. The original code and synthetic examples are distributed under the [Apache License 2.0](LICENSE). See [licensing](LICENSING.md), [third-party notices](THIRD_PARTY_NOTICES.md) and [limitations](PROJECT_LIMITATIONS.md).

[Read the portfolio case study](https://hawkwatch-forreal.github.io/portfolio-projects/tracklens/).

## Install

Open a terminal in the extracted `TrackLens` folder. This package was validated on Windows with Python 3.15.2 and the versions in [requirements.txt](requirements.txt). Install Python and make it available as `python`.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

On macOS or Linux, use `./.venv/bin/python` in place of the Windows executable. For browser system prerequisites, see the [Playwright installation guide](https://playwright.dev/python/docs/intro) and [browser guide](https://playwright.dev/python/docs/browsers).

## Open the dashboard and view sample data

Double-click `Start_TrackLens.bat` on Windows or run the following command using the virtual environment. The dashboard is local at `http://127.0.0.1:8501`.

```powershell
.\.venv\Scripts\python.exe -m streamlit run dashboard.py --server.address 127.0.0.1 --server.headless true --server.showEmailPrompt false --browser.gatherUsageStats false
```

In the dashboard, open **Import audit results from CSV**, upload [synthetic_pilot.csv](examples/synthetic_pilot.csv) and select **Import sessions**. The **Real-world pilot** section then shows three illustrative sessions with a loopback origin and fictitious signals. Import reads local data without launching a browser audit. The same section exports CSV and JSON.

By default, the dashboard reads and writes local databases under `data/`. Set `TRACKLENS_DB` to point the dashboard at a different single-audit or pilot database. The reviewed research queue uses its own database at `data/research/tracklens.sqlite3`.

## Run the synthetic checkout lab

```powershell
.\.venv\Scripts\python.exe .\experiments\run_lab.py --serve
```

Open the printed loopback URL. Select **Tout accepter** or **Tout refuser**, then click **Simuler la commande**. Use a fresh browser session and restart the local server when repeating the same fixture order.

Run the same command without `--serve` to execute seven synthetic scenarios before and after each correction and write fresh CSV and JSON under `data/experiments/`. [Bundled CSV](examples/experiment_results.csv) and [bundled JSON](examples/experiment_results.json) are a completed synthetic run. The JSON includes mock checkout ground truth, mock measurement payloads and browser evidence. All purchases, spend, values and campaign data are fictitious.

## Capture passive manual evidence

In a dedicated signed-out Chrome session, start the **Network** panel and enable **Preserve log**. Browse manually and record the actual consent choice separately. Stop recording and use **Copy → Copy all as HAR (sanitized)**. On Windows, turn off clipboard history and device synchronization for this workflow. The copied HAR can still contain URLs and request content.

```powershell
.\.venv\Scripts\python.exe .\experiments\import_manual_capture.py --site https://www.example.test --scenario reject_optional
```

Use the approved origin, without paths or queries, and one scenario per capture. The labels are `no_interaction`, `reject_optional` and `accept_optional`. The offline importer reads the clipboard in memory, writes allowlisted observations to `data/manual/`, and clears the clipboard after a successful save. Use the existing [CSV template](data/experiments/manual_audit_template.csv) for observed access, banner and saved-choice notes. Use `--demo` with the exact loopback origin to recognize the mock checkout analytics endpoint. The importer supports `--stdin` for controlled fixtures.

## Use the CLI

```powershell
.\.venv\Scripts\python.exe -m tracklens --help
.\.venv\Scripts\python.exe -m tracklens.research --help
```

The basic `tracklens audit` command accepts loopback fixtures. The live research CLI requires reviewed public HTTPS homepages. Stage a CSV with `url,access,policy_url,reviewed_on`. Access decisions are `permitted`, `denied` and `unresolved`. Supply a first-party policy or permission source and review date for decided entries. The queue checks robots rules separately and respects applicable denials and delays.

```powershell
.\.venv\Scripts\python.exe -m tracklens.research import .\reviewed-targets.csv
.\.venv\Scripts\python.exe -m tracklens.research run --level A --limit 5
.\.venv\Scripts\python.exe -m tracklens.research export .\data\research\results
```

Level A records an untouched session. Level B shares that baseline and adds fresh refusal and acceptance sessions when a usable baseline exists. Repeating the reviewed run resumes pending work. Use ordinary authorized access and stop at denial, authentication, rate limiting or a challenge.

## Run the tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

Tests use local fixtures or mocks. Playwright Chromium must be installed for integration tests. See [release validation](VALIDATION.md) for what was exercised in this package.
