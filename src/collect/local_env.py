"""Load the repository's local .env without replacing shell or Actions secrets."""
from pathlib import Path


def load_local_env(path=None):
    path = Path(path) if path is not None else Path(__file__).resolve().parents[2] / ".env"
    if not path.is_file():
        return False
    try:
        from dotenv import load_dotenv
    except ImportError:
        raise RuntimeError(
            "Reading .env requires python-dotenv; install it with: "
            "python -m pip install python-dotenv==1.1.0"
        ) from None
    return load_dotenv(path, override=False, interpolate=False, encoding="utf-8-sig")
