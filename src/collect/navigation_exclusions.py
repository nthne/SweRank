"""Fail-closed benchmark manifests and repository rename/ID matching."""
from build_benchmark_exclusions import BENCHMARKS, canonical


def validate_manifest(manifest):
    if manifest.get("policy") != "fail_closed_repository_level_exclusion" or not manifest.get("excluded_repos"):
        raise ValueError("invalid exclusions")
    sources = {s.get("dataset") for s in manifest.get("sources", [])
               if s.get("revision") and s.get("rows", 0) > 0 and s.get("repositories", 0) > 0}
    if not set(BENCHMARKS) <= sources:
        raise ValueError("missing required benchmark sources")
    names = {canonical(n) for n in manifest["excluded_repos"]}
    if None in names:
        raise ValueError("invalid benchmark repository name")
    for identity in manifest.get("repository_identities", []):
        names.update(canonical(n) for n in [identity["full_name"], *identity.get("aliases", [])])
    if None in names:
        raise ValueError("invalid benchmark alias")
    return names


class Exclusions(set):
    def __init__(self, manifests):
        self.ids = set()
        super().__init__()
        for manifest in manifests:
            self.update(validate_manifest(manifest))
            self.ids.update(str(i) for i in manifest.get("excluded_repo_ids", []))
            self.ids.update(str(r["id"]) for r in manifest.get("repository_identities", []))

    def matches(self, repo_id, *names):
        return str(repo_id) in self.ids or any(canonical(n) in self for n in names if n)


def require_resolved(manifest):
    names = validate_manifest(manifest)
    covered = {canonical(name) for row in manifest.get("repository_identities", []) if row.get("id")
               for name in [row["full_name"], *row.get("aliases", [])]}
    if not manifest.get("identities_resolved") or not names <= covered:
        raise ValueError("resolve every benchmark repository name/alias to a stable GitHub ID before expansion")
