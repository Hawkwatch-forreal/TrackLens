"""Audit one scenario in a disposable process."""

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error

from .evidence import PilotSession
from .model import Scenario
from .research import audit_session, fail_session
from .research_evidence import ResearchSession


def main():
    job = Path(sys.argv[1])
    task = json.loads(job.read_text(encoding="utf-8"))
    url = task["url"]
    args = (urlsplit(url).hostname, Scenario(task["scenario"]), url, None)
    if task.get("strict"):
        session = ResearchSession(*args, folder=Path(task["folder"]), rules=task["rules"])
    else:
        session = PilotSession(*args, folder=Path(task["folder"]))
    session.base["session_id"] = task["session_id"]
    session.started_at = task["started_at"]
    try:
        audit_session(session)
    except Error:
        fail_session(session, "browser_worker_error")
    result = job.with_name("result.json")
    result.write_text(json.dumps(session.rows, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
