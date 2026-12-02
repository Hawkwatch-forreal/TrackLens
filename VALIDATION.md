# Release candidate validation

Validation used Windows with the existing Python 3.15.2 environment and the three pinned runtime dependencies. The source copy was tested independently of the working project data.

- **22 of 22 tests passed** with Playwright Chromium sandboxing enabled. The suite exercised local browser fixtures, consent handling, isolation, lookup and export, evidence filtering, dashboard rendering, and the reviewed queue with mocked targets.
- The packaged synthetic pilot CSV imported three sessions and a second import added zero duplicates. Streamlit rendered the three sessions. A standalone Streamlit check succeeded and emitted a temporary-directory cleanup error under the Windows execution sandbox.
- The packaged experiment CSV and JSON each describe 14 synthetic stages. The JSON reconciles 70 checkout events and 43 analytics events.
- Both CLI help entry points started from the release source. This validation used installed dependencies. Fresh installation and operation on macOS and Linux were outside this check.

The archive uses an explicit inclusion list and contains source, Markdown documentation, the blank manual template, synthetic examples and tests. Release review checked member paths and content for private paths and common credential patterns. Test strings marked private or secret are synthetic sentinels.
