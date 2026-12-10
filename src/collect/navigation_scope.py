"""Match collection targets to the unchanged graph's directory scope."""
from pathlib import PurePosixPath
import tarfile

from navigation_graph import SKIP_DIRS


def excluded_target(target):
    """Inspect only the source path, never a callable name such as build()."""
    if not isinstance(target, str):
        return None
    prefix, separator, callable_name = target.partition(".py/")
    if not separator or not callable_name or "\\" in target:
        return None
    path = PurePosixPath(prefix + ".py")
    if path.is_absolute() or ".." in path.parts:
        return None
    excluded = [part for part in path.parts[:-1] if part in SKIP_DIRS]
    if not excluded:
        return None
    return {"schema": "navigation-graph-scope-v1", "source_path": path.as_posix(),
            "excluded_directories": excluded}


def validate_excluded_source(archive, row):
    """Prove the old target exists in the checked exact-SHA snapshot, without executing it."""
    scope = excluded_target(row["target"])
    if scope is None:
        raise ValueError("target is not excluded by the frozen graph directory scope")
    from collect_all_pr_functions import spans
    with tarfile.open(archive) as snapshot:
        try:
            member = snapshot.getmember(scope["source_path"])
        except KeyError:
            raise ValueError("excluded target source is absent from the frozen snapshot") from None
        if not member.isfile():
            raise ValueError("excluded target source is not a regular snapshot file")
        with snapshot.extractfile(member) as stream:
            source = stream.read().decode("utf8", "replace")
    if row["target"] not in spans(source, scope["source_path"]):
        raise ValueError("excluded target callable is absent from the frozen source")
    return scope
