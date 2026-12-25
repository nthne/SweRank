"""Verify GitHub-backed blockers in final_data using GITHUB_TOKEN from .env.

Never prints or stores credential values. Saves intermediate results cleanly
to --state-dir so every phase is resumable.

Phases (run individually or all):
  repos      : GET /repositories/{repo_id} for missing repo metadata
  temporal   : GraphQL userContentEdits + RENAMED_TITLE_EVENT vs cutoff
  patches    : REST PR files + base/head blobs + exact et1 single_root gate
  snapshots  : GET /repos/{owner}/{repo}/tarball/{base_commit}
  apply      : Merge verified results into final_data, rebuild strict views, refresh checksums
"""
import argparse
import ast
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import hashlib
import json
import os
from pathlib import Path
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pyarrow as pa
import pyarrow.parquet as pq

SWERANK_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SWERANK_ROOT / "src/collect"))


def load_token(env_path):
    if os.environ.get("GITHUB_TOKEN"):
        return os.environ["GITHUB_TOKEN"]
    for line in Path(env_path).read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith("GITHUB_TOKEN="):
            return s.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("GITHUB_TOKEN not found in environment or .env")


def read_json(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def write_json(p, value):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


class GitHubClient:
    def __init__(self, token):
        self.token = token
        self.lock = threading.Lock()
        self.last_remaining = None

    def _request(self, url, accept="application/vnd.github+json", data=None, method="GET", raw=False, timeout=45):
        headers = {
            "Authorization": "Bearer " + self.token,
            "Accept": accept,
            "User-Agent": "SweRank-blocker-verifier",
        }
        body = json.dumps(data).encode("utf-8") if data is not None else None
        if body is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(5):
            req = urllib.request.Request(url, data=body, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    rem = resp.headers.get("X-RateLimit-Remaining")
                    if rem is not None:
                        with self.lock:
                            self.last_remaining = int(rem)
                    payload = resp.read()
                    return payload if raw else json.loads(payload.decode("utf-8"))
            except urllib.error.HTTPError as e:
                code = e.code
                rem = e.headers.get("X-RateLimit-Remaining")
                reset = e.headers.get("X-RateLimit-Reset")
                if code in (404, 422, 451):
                    return None
                if code == 403 and rem == "0" and reset:
                    wait = max(int(reset) - int(time.time()) + 2, 5)
                    print(f"Rate limited; sleeping {wait}s...", flush=True)
                    time.sleep(min(wait, 1800))
                    continue
                if code in (429, 500, 502, 503, 504):
                    time.sleep(min(2 ** attempt * 2, 30))
                    continue
                # Try reading body briefly without exposing headers/token
                msg = e.read().decode("utf-8", errors="ignore")[:200]
                raise RuntimeError(f"HTTP {code} for {url}: {msg}")
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt == 4:
                    raise
                time.sleep(min(2 ** attempt * 2, 30))
        return None

    def get_json(self, path):
        url = path if path.startswith("https://") else "https://api.github.com" + path
        return self._request(url)

    def get_raw(self, path, timeout=60):
        url = path if path.startswith("https://") else "https://api.github.com" + path
        return self._request(url, accept="application/vnd.github.raw", raw=True, timeout=timeout)

    def download_tarball(self, repo, commit, dest_path):
        url = f"https://api.github.com/repos/{repo}/tarball/{commit}"
        headers = {
            "Authorization": "Bearer " + self.token,
            "Accept": "application/vnd.github+json",
            "User-Agent": "SweRank-blocker-verifier",
        }
        tmp = Path(dest_path).with_suffix(".tar.gz.part")
        for attempt in range(4):
            req = urllib.request.Request(url, headers=headers)
            try:
                h = hashlib.sha256()
                n = 0
                with urllib.request.urlopen(req, timeout=180) as resp, tmp.open("wb") as dst:
                    for block in iter(lambda: resp.read(1024 * 1024), b""):
                        h.update(block)
                        dst.write(block)
                        n += len(block)
                return tmp, h.hexdigest(), n
            except urllib.error.HTTPError as e:
                tmp.unlink(missing_ok=True)
                if e.code in (404, 422, 451, 403):
                    rem = e.headers.get("X-RateLimit-Remaining")
                    reset = e.headers.get("X-RateLimit-Reset")
                    if e.code == 403 and rem == "0" and reset:
                        wait = max(int(reset) - int(time.time()) + 2, 5)
                        print(f"Rate limited on tarball; sleeping {wait}s...", flush=True)
                        time.sleep(min(wait, 1800))
                        continue
                    return None, None, e.code
                if e.code in (429, 500, 502, 503, 504):
                    time.sleep(2 ** attempt * 2)
                    continue
                return None, None, e.code
            except (urllib.error.URLError, TimeoutError, OSError):
                tmp.unlink(missing_ok=True)
                if attempt == 3:
                    return None, None, -1
                time.sleep(2 ** attempt * 2)
        return None, None, -1

    def graphql(self, query):
        return self._request("https://api.github.com/graphql", data={"query": query}, method="POST", timeout=60)


def phase_repos(root, state_dir, gh):
    out_file = state_dir / "repos_fetched.json"
    fetched = read_json(out_file) if out_file.exists() else {}
    catalog = read_json(root / "audit/catalog.json")
    repos = read_json(root / "raw/repositories.json")
    have = {str(r["id"]) for r in repos}
    missing = sorted({(str(r["repo_id"]), r["repo"]) for r in catalog if "repository_metadata_missing" in r["blockers"] and str(r["repo_id"]) not in have})
    todo = [(rid, name) for rid, name in missing if rid not in fetched]
    print(f"[repos] missing={len(missing)}, cached={len(fetched)}, todo={len(todo)}", flush=True)
    ok, fail = 0, 0
    for i, (rid, name) in enumerate(todo, 1):
        meta = gh.get_json(f"/repositories/{rid}")
        if meta is None:
            meta = gh.get_json(f"/repos/{name}")
        if meta and meta.get("id"):
            fetched[rid] = {"status": "ok", "metadata": meta}
            ok += 1
        else:
            fetched[rid] = {"status": "not_found", "repo": name}
            fail += 1
        if i % 15 == 0 or i == len(todo):
            write_json(out_file, fetched)
            print(f"  [repos] {i}/{len(todo)} ok={ok} fail={fail} rem={gh.last_remaining}", flush=True)
    write_json(out_file, fetched)
    print(f"[repos] done: total_ok={sum(1 for v in fetched.values() if v['status']=='ok')}, total_fail={sum(1 for v in fetched.values() if v['status']!='ok')}", flush=True)


def phase_temporal(root, state_dir, gh, batch_size=15):
    out_file = state_dir / "temporal_checked.json"
    checked = read_json(out_file) if out_file.exists() else {}
    catalog = read_json(root / "audit/catalog.json")
    repo_rename = {}
    rf = state_dir / "repos_fetched.json"
    if rf.exists():
        for rid, rec in read_json(rf).items():
            if rec.get("status") == "ok" and rec["metadata"].get("full_name"):
                repo_rename[str(rid)] = rec["metadata"]["full_name"]
    raw_issues = {}
    with (root / "raw/issues.jsonl").open(encoding="utf-8") as f:
        for line in f:
            item = json.loads(line)
            raw_issues[item["issue_id"]] = item

    targets = [r for r in catalog if "issue_text_cutoff_unverified" in r["blockers"] and r["issue_id"] not in checked]
    print(f"[temporal] cached={len(checked)}, todo={len(targets)}", flush=True)

    def build_query(batch):
        parts = []
        for idx, r in enumerate(batch):
            repo_full = repo_rename.get(str(r["repo_id"]), r["repo"])
            owner, name = repo_full.split("/", 1)
            owner_esc = owner.replace("\\", "\\\\").replace('"', '\\"')
            name_esc = name.replace("\\", "\\\\").replace('"', '\\"')
            num = int(r["issue_number"])
            parts.append(
                f'i{idx}: repository(owner: "{owner_esc}", name: "{name_esc}") {{ '
                f'issue(number: {num}) {{ '
                f'createdAt updatedAt '
                f'userContentEdits(first: 100) {{ totalCount nodes {{ editedAt editor {{ login }} }} }} '
                f'timelineItems(first: 100, itemTypes: [RENAMED_TITLE_EVENT]) {{ totalCount nodes {{ ... on RenamedTitleEvent {{ createdAt previousTitle currentTitle }} }} }} '
                f'}} }}'
            )
        return "query { " + " ".join(parts) + " }"

    verified_safe = 0
    edited_after = 0
    incomplete = 0
    for start in range(0, len(targets), batch_size):
        batch = targets[start : start + batch_size]
        res = gh.graphql(build_query(batch))
        data = (res or {}).get("data") or {}
        for idx, r in enumerate(batch):
            iid = r["issue_id"]
            cutoff = raw_issues[iid].get("cutoff")
            node = (data.get(f"i{idx}") or {}).get("issue")
            if not node or not cutoff:
                checked[iid] = {"status": "unavailable", "temporal_safe": False, "cutoff": cutoff}
                incomplete += 1
                continue
            edits_info = node.get("userContentEdits") or {}
            renames_info = node.get("timelineItems") or {}
            edit_total = edits_info.get("totalCount")
            edit_nodes = edits_info.get("nodes") or []
            rename_total = renames_info.get("totalCount")
            rename_nodes = renames_info.get("nodes") or []
            if edit_total is None or edit_total > len(edit_nodes) or rename_total is None or rename_total > len(rename_nodes):
                checked[iid] = {
                    "status": "truncated_history",
                    "temporal_safe": False,
                    "cutoff": cutoff,
                    "edit_total": edit_total,
                    "rename_total": rename_total,
                }
                incomplete += 1
                continue
            bad_edits = [e["editedAt"] for e in edit_nodes if e and e.get("editedAt") and e["editedAt"] > cutoff]
            bad_renames = [e["createdAt"] for e in rename_nodes if e and e.get("createdAt") and e["createdAt"] > cutoff]
            if bad_edits or bad_renames:
                checked[iid] = {
                    "status": "edited_after_cutoff",
                    "temporal_safe": False,
                    "cutoff": cutoff,
                    "bad_edits": bad_edits,
                    "bad_renames": bad_renames,
                    "edit_total": edit_total,
                    "rename_total": rename_total,
                }
                edited_after += 1
            else:
                checked[iid] = {
                    "status": "verified_pre_cutoff",
                    "temporal_safe": True,
                    "cutoff": cutoff,
                    "edit_total": edit_total,
                    "rename_total": rename_total,
                }
                verified_safe += 1
        done = min(start + batch_size, len(targets))
        if done % 150 == 0 or done == len(targets):
            write_json(out_file, checked)
            print(f"  [temporal] {done}/{len(targets)} safe={verified_safe} edited_after={edited_after} other={incomplete}", flush=True)
    write_json(out_file, checked)
    c = Counter(v["status"] for v in checked.values())
    print(f"[temporal] done: {dict(c)}", flush=True)


def phase_patches(root, state_dir, gh, workers=6):
    from et1_single_root_paths import single_root, is_test, NON_CODE, is_source
    out_file = state_dir / "patches_checked.json"
    checked = read_json(out_file) if out_file.exists() else {}
    catalog = read_json(root / "audit/catalog.json")
    fixes = {r["issue_id"]: r for r in pq.read_table(root / "teacher/fixes.parquet").to_pylist()}
    targets_map = {r["issue_id"]: r["target"] for r in pq.read_table(root / "teacher/targets.parquet").to_pylist()}

    todo = [r for r in catalog if "strict_patch_not_rechecked" in r["blockers"] and r["issue_id"] not in checked]
    repo_rename = {}
    rf = state_dir / "repos_fetched.json"
    if rf.exists():
        for rid, rec in read_json(rf).items():
            if rec.get("status") == "ok" and rec["metadata"].get("full_name"):
                repo_rename[str(rid)] = rec["metadata"]["full_name"]
    print(f"[patches] cached={len(checked)}, todo={len(todo)}", flush=True)

    file_cache = {}
    cache_lock = threading.Lock()

    def fetch_blob(repo, sha, filename):
        key = (repo, sha, filename)
        with cache_lock:
            if key in file_cache:
                val = file_cache[key]
                if val is None:
                    raise FileNotFoundError(filename)
                return val
        encoded_path = urllib.parse.quote(filename, safe="/")
        raw = gh.get_raw(f"/repos/{repo}/contents/{encoded_path}?ref={sha}")
        if raw is None:
            with cache_lock:
                file_cache[key] = None
            raise FileNotFoundError(filename)
        text = raw.decode("utf-8", errors="replace")
        with cache_lock:
            file_cache[key] = text
        return text

    def check_one(row):
        iid = row["issue_id"]
        repo = repo_rename.get(str(row["repo_id"]), row["repo"])
        fix = fixes[iid]
        pr_num = fix["pr_number"]
        base_sha = fix["base_commit"]
        head_sha = fix["head_commit"]
        expected_target = targets_map[iid]
        patches = None
        if fix.get("patches_json") not in (None, "", "[]", "{}", "null"):
            try:
                parsed = json.loads(fix["patches_json"])
                if isinstance(parsed, list) and parsed:
                    patches = parsed
            except json.JSONDecodeError:
                patches = None
        if patches is None:
            files_list = []
            for page in range(1, 5):
                batch = gh.get_json(f"/repos/{repo}/pulls/{pr_num}/files?per_page=100&page={page}")
                if batch is None:
                    return iid, {"status": "pr_files_unavailable", "strict_patch_rechecked": False}
                files_list.extend(batch)
                if len(batch) < 100:
                    break
            if len(files_list) >= 300:
                return iid, {"status": "oversize_pr", "strict_patch_rechecked": False}
            patches = files_list
        try:
            verified_target, reason = single_root(
                patches,
                lambda n: fetch_blob(repo, base_sha, n),
                lambda n: fetch_blob(repo, head_sha, n),
            )
            ok = verified_target == expected_target and reason == "accepted"
            after_file = None
            if ok:
                for f in patches:
                    fn = f["filename"]
                    if not is_test(fn) and not NON_CODE.search(fn) and is_source(fn):
                        after_file = fn
                        break
            return iid, {
                "status": "passed" if ok else "failed_policy",
                "strict_patch_rechecked": ok,
                "reason": reason,
                "verified_target": verified_target,
                "expected_target": expected_target,
                "after_file": after_file,
                "has_fresh_patches": fix.get("patches_json") in (None, "", "[]", "{}", "null"),
                "patches_json": json.dumps(patches, ensure_ascii=False) if fix.get("patches_json") in (None, "", "[]", "{}", "null") else None,
            }
        except FileNotFoundError as e:
            return iid, {"status": "blob_not_found", "strict_patch_rechecked": False, "error": str(e)[:120]}
        except Exception as e:
            return iid, {"status": "error", "strict_patch_rechecked": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}

    lock = threading.Lock()
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(check_one, r) for r in todo]
        for fut in as_completed(futures):
            iid, result = fut.result()
            with lock:
                checked[iid] = result
                done += 1
                if done % 50 == 0 or done == len(todo):
                    write_json(out_file, checked)
                    c = Counter(v["status"] for v in checked.values())
                    print(f"  [patches] {done}/{len(todo)} {dict(c)} rem={gh.last_remaining}", flush=True)
    write_json(out_file, checked)
    c = Counter(v["status"] for v in checked.values())
    print(f"[patches] done: {dict(c)}", flush=True)


def phase_snapshots(root, state_dir, gh, workers=3):
    out_file = state_dir / "snapshots_fetched.json"
    fetched = read_json(out_file) if out_file.exists() else {}
    catalog = read_json(root / "audit/catalog.json")
    snap_dir = root / "raw/snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    unique_missing = sorted({(str(r["repo_id"]), r["repo"], r["base_commit"]) for r in catalog if "base_snapshot_unavailable" in r["blockers"]})
    repo_rename = {}
    rf = state_dir / "repos_fetched.json"
    if rf.exists():
        for rid, rec in read_json(rf).items():
            if rec.get("status") == "ok" and rec["metadata"].get("full_name"):
                repo_rename[str(rid)] = rec["metadata"]["full_name"]
    todo = [x for x in unique_missing if f"{x[0]}:{x[2]}" not in fetched]
    print(f"[snapshots] missing={len(unique_missing)}, cached={len(fetched)}, todo={len(todo)}", flush=True)

    def fetch_one(item):
        rid, repo, commit = item
        repo = repo_rename.get(str(rid), repo)
        k = f"{rid}:{commit}"
        dest_tmp = state_dir / f"snap_{rid}_{commit[:12]}.tar.gz"
        tmp, sha, size = gh.download_tarball(repo, commit, dest_tmp)
        if tmp is None:
            return k, {"status": "failed", "code": size, "repo": repo, "base_commit": commit}
        final_rel = f"raw/snapshots/{sha}.tar.gz"
        final_path = root / final_rel
        if final_path.exists():
            tmp.unlink(missing_ok=True)
        else:
            tmp.replace(final_path)
        return k, {"status": "ok", "path": final_rel, "sha256": sha, "bytes": size, "repo": repo, "base_commit": commit}

    lock = threading.Lock()
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(fetch_one, x) for x in todo]
        for fut in as_completed(futures):
            k, res = fut.result()
            with lock:
                fetched[k] = res
                done += 1
                if done % 20 == 0 or done == len(todo):
                    write_json(out_file, fetched)
                    ok = sum(1 for v in fetched.values() if v["status"] == "ok")
                    print(f"  [snapshots] {done}/{len(todo)} ok={ok} fail={len(fetched)-ok} rem={gh.last_remaining}", flush=True)
    write_json(out_file, fetched)
    ok = sum(1 for v in fetched.values() if v["status"] == "ok")
    print(f"[snapshots] done: ok={ok} fail={len(fetched)-ok}", flush=True)


def rebuild_split_views(root, catalog):
    """Exact mirror of prepare_final_data.py split_views using existing split assignments."""
    cases = ["case1_direct", "case2_forward", "case3_no_topk_path"]
    def sort_key(seed, iid):
        return hashlib.sha256(json.dumps([seed, iid], sort_keys=True).encode()).hexdigest()

    assignments = {}
    for split in ("train", "val", "test"):
        info = read_json(root / f"splits/{split}.json")
        for iid in info["issue_ids"]:
            assignments[iid] = split

    views = read_json(root / "derived/training_views.json")
    for family in ("strict", "provisional"):
        valid = [r for r in catalog if (r["strict_eligible"] if family == "strict" else r["structural_eligible"])]
        for split in ("train", "val", "test"):
            pool = catalog if family == "provisional" and split != "train" else valid
            data = [r for r in pool if assignments[r["issue_id"]] == split]
            a = sorted(r["issue_id"] for r in data if r["case"] in {"case1_direct", "case2_forward"})
            b = sorted(r["issue_id"] for r in data)
            aux = sorted(r["issue_id"] for r in data if r.get("reviewed_auxiliary"))
            entry = {
                "D12-full": a,
                "D123-full": b,
                "D123-aux": b,
                "auxiliary_issue_ids": aux,
                "D123-recovery": {"status": "requires_new_online_rollouts", "issue_ids": b},
            }
            if split != "train":
                entry.update({name: b for name in ("D12-full", "D123-full", "D123-aux", "D12-match", "D123-match")})
                entry["auxiliary_issue_ids"] = []
            else:
                c3 = [r for r in data if r["case"] == "case3_no_topk_path"]
                c12 = [r for r in data if r["case"] in {"case1_direct", "case2_forward"}]
                total = len(c12)
                n3 = min(len(c3), round(total * 0.25))
                by_case = {c: sorted([r for r in c12 if r["case"] == c], key=lambda r: sort_key(17, r["issue_id"])) for c in cases[:2]}
                n1 = round((total - n3) * len(by_case[cases[0]]) / max(1, total))
                chosen = by_case[cases[0]][:n1] + by_case[cases[1]][:total - n3 - n1]
                chosen += sorted(c3, key=lambda r: sort_key(17, r["issue_id"]))[:n3]
                entry["D12-match"] = a
                entry["D123-match"] = sorted(r["issue_id"] for r in chosen)
            views["families"][family][split] = entry
    write_json(root / "derived/training_views.json", views)


def phase_apply(root, state_dir):
    catalog = read_json(root / "audit/catalog.json")
    before_blockers = Counter(b for r in catalog for b in r["blockers"])
    before_strict = sum(bool(r["strict_eligible"]) for r in catalog)

    # 1. Apply repos
    repos_file = state_dir / "repos_fetched.json"
    repos_applied = 0
    if repos_file.exists():
        fetched_repos = read_json(repos_file)
        repos_list = read_json(root / "raw/repositories.json")
        existing_ids = {str(r["id"]) for r in repos_list}
        new_meta_map = {}
        for rid, rec in fetched_repos.items():
            if rec["status"] == "ok":
                meta = rec["metadata"]
                new_meta_map[rid] = meta
                if str(meta["id"]) not in existing_ids:
                    repos_list.append(meta)
                    existing_ids.add(str(meta["id"]))
        write_json(root / "raw/repositories.json", repos_list)
        schema = pa.schema([
            ("repo_id", pa.string()), ("full_name", pa.string()), ("fork", pa.bool_()),
            ("parent_repo_id", pa.string()), ("default_branch", pa.string()), ("metadata_json", pa.string()),
        ])
        pq.write_table(
            pa.Table.from_pylist([
                dict(
                    repo_id=str(r["id"]), full_name=r["full_name"], fork=r.get("fork"),
                    parent_repo_id=str(r["parent"]["id"]) if isinstance(r.get("parent"), dict) and r["parent"].get("id") else None,
                    default_branch=r.get("default_branch"), metadata_json=json.dumps(r, ensure_ascii=False),
                )
                for r in repos_list
            ], schema=schema),
            root / "raw/repositories.parquet", compression="zstd",
        )
        for row in catalog:
            if "repository_metadata_missing" in row["blockers"] and str(row["repo_id"]) in new_meta_map:
                meta = new_meta_map[str(row["repo_id"])]
                row["blockers"] = [b for b in row["blockers"] if b != "repository_metadata_missing"]
                pid = meta.get("parent", {}).get("id") if isinstance(meta.get("parent"), dict) else None
                if pid:
                    row["parent_repo_id"] = str(pid)
                if meta.get("fork") and "fork_repository" not in row["blockers"]:
                    row["blockers"].append("fork_repository")
                repos_applied += 1

    # 2. Apply temporal
    temp_file = state_dir / "temporal_checked.json"
    temporal_applied = 0
    if temp_file.exists():
        temp_data = read_json(temp_file)
        for row in catalog:
            rec = temp_data.get(row["issue_id"])
            if rec and rec.get("temporal_safe"):
                row["temporal_safe"] = True
                row["blockers"] = [b for b in row["blockers"] if b != "issue_text_cutoff_unverified"]
                temporal_applied += 1

    # 3. Apply patches
    patch_file = state_dir / "patches_checked.json"
    patches_applied = 0
    if patch_file.exists():
        patch_data = read_json(patch_file)
        fixes_path = root / "teacher/fixes.parquet"
        pf = pq.ParquetFile(fixes_path)
        fix_schema = pf.schema_arrow
        fix_rows = pf.read().to_pylist()
        del pf
        for fr in fix_rows:
            rec = patch_data.get(fr["issue_id"])
            if rec and rec.get("strict_patch_rechecked"):
                fr["strict_patch_rechecked"] = True
                if rec.get("patches_json"):
                    fr["patches_json"] = rec["patches_json"]
                if rec.get("after_file") and not fr.get("target_after_file"):
                    fr["target_after_file"] = rec["after_file"]
        tmp_fixes = fixes_path.with_suffix(".parquet.tmp")
        pq.write_table(pa.Table.from_pylist(fix_rows, schema=fix_schema), tmp_fixes, compression="zstd")
        tmp_fixes.replace(fixes_path)
        for row in catalog:
            rec = patch_data.get(row["issue_id"])
            if rec and rec.get("strict_patch_rechecked"):
                row["strict_patch_rechecked"] = True
                row["blockers"] = [b for b in row["blockers"] if b != "strict_patch_not_rechecked"]
                patches_applied += 1

    # 4. Apply snapshots
    snap_file = state_dir / "snapshots_fetched.json"
    snaps_applied = 0
    if snap_file.exists():
        snap_data = read_json(snap_file)
        snap_index = {r["sha256"]: r for r in read_json(root / "raw/snapshot_index.json")}
        for k, rec in snap_data.items():
            if rec["status"] == "ok":
                snap_index[rec["sha256"]] = {"path": rec["path"], "bytes": rec["bytes"], "sha256": rec["sha256"]}
        write_json(root / "raw/snapshot_index.json", list(snap_index.values()))
        for row in catalog:
            k = f"{row['repo_id']}:{row['base_commit']}"
            rec = snap_data.get(k)
            if rec and rec["status"] == "ok" and "base_snapshot_unavailable" in row["blockers"]:
                row["snapshot_ref"] = rec["path"]
                row["snapshot_status"] = "checksum_verified"
                row["blockers"] = [b for b in row["blockers"] if b != "base_snapshot_unavailable"]
                snaps_applied += 1

    for row in catalog:
        row["strict_eligible"] = not row["blockers"]

    after_blockers = Counter(b for r in catalog for b in r["blockers"])
    after_strict = sum(bool(r["strict_eligible"]) for r in catalog)

    write_json(root / "audit/catalog.json", catalog)
    rebuild_split_views(root, catalog)

    # Update issues_inventory.csv
    fields = sorted({k for r in catalog for k in r})
    csv_tmp = root / "issues_inventory.csv.tmp"
    with csv_tmp.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in catalog:
            writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in row.items()})
    csv_tmp.replace(root / "issues_inventory.csv")

    # Update manifest, gaps, embedding coverage
    snap_list = read_json(root / "raw/snapshot_index.json")
    strict_rows = [r for r in catalog if r["strict_eligible"]]
    manifest = read_json(root / "manifest.json")
    manifest["strict_eligible_issues"] = after_strict
    manifest["strict_case_counts"] = dict(Counter(r["case"] for r in strict_rows))
    manifest["strict_canonical_navigation_issues"] = sum(bool(r["canonical_path"]) for r in strict_rows)
    manifest["strict_blocker_counts"] = dict(after_blockers)
    manifest["snapshot_count"] = len(snap_list)
    manifest["snapshot_bytes"] = sum(s["bytes"] for s in snap_list)

    emb_idx_rows = pq.read_table(root / "embeddings/index.parquet", columns=["kind", "issue_id", "graph_id", "embedding_index"]).to_pylist()
    fn_null_by_graph = Counter()
    issue_idx = {}
    for r in emb_idx_rows:
        if r["kind"] == "issue":
            issue_idx[r["issue_id"]] = r["embedding_index"]
        elif r["kind"] == "function" and r["embedding_index"] is None:
            fn_null_by_graph[r["graph_id"]] += 1
    coverage = {}
    for family in ("strict", "provisional"):
        subset = strict_rows if family == "strict" else [r for r in catalog if r["structural_eligible"]]
        graphs = {r["graph_id"] for r in subset}
        coverage[family] = {
            "issues": len(subset),
            "missing_query_vectors": sum(issue_idx.get(r["issue_id"]) is None for r in subset),
            "missing_function_vectors": sum(fn_null_by_graph[g] for g in graphs),
            "issues_with_complete_vectors": sum(
                issue_idx.get(r["issue_id"]) is not None and fn_null_by_graph[r["graph_id"]] == 0 for r in subset
            ),
        }
    write_json(root / "embeddings/coverage_by_view.json", coverage)
    manifest["embedding_coverage_by_family"] = coverage
    write_json(root / "manifest.json", manifest)

    gaps = read_json(root / "audit/gaps.json")
    gaps["blockers"] = dict(after_blockers)
    write_json(root / "audit/gaps.json", gaps)

    report = {
        "repos_applied": repos_applied,
        "temporal_applied": temporal_applied,
        "patches_applied": patches_applied,
        "snapshots_applied": snaps_applied,
        "strict_eligible_before": before_strict,
        "strict_eligible_after": after_strict,
        "blockers_before": dict(before_blockers),
        "blockers_after": dict(after_blockers),
    }
    write_json(root / "audit/github_verification_report.json", report)

    # Re-checksum ALL files except checksums.json and audit/validation.json (picks up new snapshots too!)
    checksums = {}
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.name != "checksums.json" and p != root / "audit/validation.json" and "__pycache__" not in p.parts)
    for p in files:
        with p.open("rb") as f:
            checksums[p.relative_to(root).as_posix()] = hashlib.file_digest(f, "sha256").hexdigest()
    write_json(root / "checksums.json", checksums)
    print(json.dumps(report, indent=2))
    print(f"Refreshed checksums.json ({len(checksums)} files).")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path, help="Path to final_data")
    p.add_argument("--phases", nargs="+", choices=["repos", "temporal", "patches", "snapshots", "apply"], default=["repos", "temporal", "patches", "snapshots", "apply"])
    p.add_argument("--env", type=Path, default=SWERANK_ROOT / ".env")
    p.add_argument("--state-dir", type=Path, default=SWERANK_ROOT / "outputs/github-blocker-verify")
    args = p.parse_args()

    root = args.root.resolve()
    args.state_dir.mkdir(parents=True, exist_ok=True)
    need_api = any(ph != "apply" for ph in args.phases)
    gh = GitHubClient(load_token(args.env)) if need_api else None

    for ph in args.phases:
        if ph == "repos":
            phase_repos(root, args.state_dir, gh)
        elif ph == "temporal":
            phase_temporal(root, args.state_dir, gh)
        elif ph == "patches":
            phase_patches(root, args.state_dir, gh)
        elif ph == "snapshots":
            phase_snapshots(root, args.state_dir, gh)
        elif ph == "apply":
            phase_apply(root, args.state_dir)


if __name__ == "__main__":
    main()
