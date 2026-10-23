"""Send a fictional email to the standalone FastAPI exercise."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def main():
    request = Request(
        "http://127.0.0.1:8002/summarize",
        data=json.dumps({
            "subject": "Project check-in", "body": "Can we meet tomorrow at two?",
        }).encode(),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            print(json.dumps(json.load(response), indent=2))
    except HTTPError as exc:
        raise SystemExit(f"The exercise returned HTTP {exc.code}.") from None
    except URLError:
        raise SystemExit("Start the exercise server on port 8002 first.") from None


if __name__ == "__main__":
    main()
