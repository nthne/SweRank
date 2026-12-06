"""Fail closed on a missing/invalid crawl PAT. Emit only non-secret quota metadata."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def validate(token, opener=urlopen):
    if not token:
        raise ValueError("SWERANK_CRAWL_TOKEN is missing; add it as a repository Actions secret")
    request = Request("https://api.github.com/rate_limit", headers={
        "Accept": "application/vnd.github+json", "Authorization": "Bearer " + token,
        "User-Agent": "SweRank-token-preflight"})
    try:
        with opener(request, timeout=35) as response:
            core = json.load(response)["resources"]["core"]
    except (HTTPError, URLError, TimeoutError, KeyError, ValueError) as exc:
        raise ValueError("Crawl token preflight failed; verify secret and GitHub API access") from None
    quota = {k: int(core[k]) for k in ("limit", "remaining", "reset")}
    if quota["limit"] < 5000:
        raise ValueError("Crawl token has less than 5000 core requests/hour; refusing slow fallback")
    if quota["remaining"] < 100:
        raise ValueError("Crawl token quota is nearly exhausted; wait for reset before resuming")
    return quota


if __name__ == "__main__":
    try:
        print(json.dumps(validate(os.getenv("GITHUB_TOKEN")), sort_keys=True), flush=True)
    except ValueError as exc:
        raise SystemExit(str(exc))
