"""Read frozen input and publish an Ergo proposal using the GitHub REST API."""

import base64
import os
import re
import subprocess
from pathlib import Path
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from urllib.error import HTTPError

from agent_common import (
    MAX_ARTIFACT, MAX_REVIEW_FILES, MAX_SUBJECT, SHA,
    AgentFailure, PullRequestCreationDisabled, allowed_path, compact, decode, digest, dispatch, exact_keys,
    aws_configuration, load_json, matches, proposed_files, repository, live_repository, require, review_findings,
    safe_text, save_json, verify_profile,
)

API_LIMIT = 4 * 1024 * 1024
MAX_PATCH = 12 * 1024
HUNK = re.compile(r"@@ -[0-9]+(?:,([0-9]{1,9}))? \+[0-9]+(?:,([0-9]{1,9}))? @@.*")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class GitHub:
    def __init__(self, profile, token):
        require(token and "\n" not in token and "\r" not in token, "missing_github_token")
        self.repository = profile.repository
        self.token = token
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, route, value=None):
        # Only fixed routes and validated ref, hash, login or number components reach here.
        url = f"https://api.github.com/repos/{self.repository}"
        if route:
            url += f"/{route}"
        data = compact(value).encode() if value is not None else None
        request = Request(url, data=data, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "User-Agent": "engineering-ergo-agent",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        try:
            with self.opener.open(request, timeout=12) as response:
                body = response.read(API_LIMIT + 1)
        except HTTPError as error:
            if route == "pulls" and value is not None and error.code == 403:
                try:
                    rejected = decode(error.read(4097))
                except Exception:
                    rejected = {}
                if isinstance(rejected, dict) and rejected.get("message") == "GitHub Actions is not permitted to create or approve pull requests.":
                    raise PullRequestCreationDisabled("pull_request_creation_disabled") from None
            raise AgentFailure("github_request_failed") from None
        except Exception:
            raise AgentFailure("github_request_failed") from None
        require(len(body) <= API_LIMIT, "github_response_too_large")
        return decode(body)


def tree_entries(profile, root, expected_sha):
    try:
        revision = subprocess.check_output(
            ["/usr/bin/git", "rev-parse", "HEAD"], cwd=root, timeout=5, stderr=subprocess.DEVNULL
        ).decode().strip()
        require(revision == expected_sha, "wrong_checkout")
        listing = subprocess.check_output(
            ["/usr/bin/git", "ls-tree", "-r", "-z", "HEAD", "--",
             *profile.read_only, *profile.edit, profile.create_prefix.rstrip("/")],
            cwd=root, timeout=5, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        raise AgentFailure("tree_read_failed") from None
    require(len(listing) <= 8 * 1024 * 1024, "tree_too_large")
    entries = {}
    for entry in listing.split(b"\0"):
        if entry:
            metadata, path = entry.split(b"\t", 1)
            mode = metadata.split(b" ", 1)[0].decode()
            entries[path.decode("utf-8")] = mode
    return entries


def authorize(api, request):
    permission = api.request(f"collaborators/{request['actor']}/permission")
    user = permission.get("user", {})
    require(
        user.get("login") == request["actor"] and user.get("type") == "User"
        and user.get("id") == request["actor_id"]
        and permission.get("permission") in ("write", "maintain", "admin"),
        "requester_not_writer",
    )


def assert_default_branch(profile, api, request):
    require(
        api.request(f"git/ref/heads/{profile.default_branch}").get("object", {}).get("sha") == request["workflow"],
        "stale_master",
    )


def subject_text(obj):
    title = safe_text(obj.get("title"), 512, multiline=False)
    body = safe_text(obj["body"] if obj.get("body") is not None else "", MAX_SUBJECT)
    require(title.strip(), "invalid_subject")
    return {"title": title, "body": body}


def validate_pr(profile, pr, request):
    base = pr.get("base", {})
    head = pr.get("head", {})
    require(
        pr.get("number") == request["number"]
        and pr.get("state") == "open"
        and base.get("ref") == profile.default_branch
        and base.get("sha") == request["workflow"]
        and repository(profile, base.get("repo") or {})
        and repository(profile, head.get("repo") or {})
        and matches(SHA, head.get("sha"))
        and head["sha"] != base["sha"]
        and type(pr.get("changed_files")) is int
        and 1 <= pr["changed_files"] <= MAX_REVIEW_FILES,
        "unsupported_or_stale_pull_request",
    )
    return base["sha"], head["sha"]


def complete_patch(file):
    patch = safe_text(file.get("patch"), MAX_PATCH)
    lines = patch.split("\n")
    if lines[-1] == "":
        lines.pop()
    additions = deletions = old_left = new_left = hunks = 0
    previous_is_content = False
    for line in lines:
        hunk = HUNK.fullmatch(line)
        if hunk:
            require(old_left == new_left == 0, "incomplete_review_patch")
            old_left = int(hunk[1]) if hunk[1] is not None else 1
            new_left = int(hunk[2]) if hunk[2] is not None else 1
            require(old_left or new_left, "invalid_review_patch")
            hunks += 1
            previous_is_content = False
            continue
        if line == r"\ No newline at end of file":
            require(previous_is_content, "invalid_review_patch")
            previous_is_content = False
            continue
        prefix = line[:1]
        require(hunks and prefix in ("+", "-", " "), "invalid_review_patch")
        old_left -= int(prefix != "+")
        new_left -= int(prefix != "-")
        additions += int(prefix == "+")
        deletions += int(prefix == "-")
        require(old_left >= 0 and new_left >= 0, "invalid_review_patch")
        previous_is_content = True
    require(
        old_left == new_left == 0
        and additions + deletions > 0
        and additions == file.get("additions") and deletions == file.get("deletions"),
        "incomplete_review_patch",
    )
    return patch


def review_tree(api, sha):
    tree_sha = api.request(f"git/commits/{sha}").get("tree", {}).get("sha")
    require(matches(SHA, tree_sha), "invalid_review_tree")
    tree = api.request(f"git/trees/{tree_sha}?recursive=1")
    require(
        tree.get("sha") == tree_sha and tree.get("truncated") is False
        and isinstance(tree.get("tree"), list),
        "incomplete_review_tree",
    )
    return {entry["path"]: entry["mode"] for entry in tree["tree"]}


def review_input(profile, api, request):
    pr = api.request(f"pulls/{request['number']}")
    base, head = validate_pr(profile, pr, request)
    compare = api.request(f"compare/{base}...{head}?per_page=1")
    files = compare.get("files")
    require(
        compare.get("base_commit", {}).get("sha") == base
        and matches(SHA, compare.get("merge_base_commit", {}).get("sha"))
        and isinstance(files, list) and len(files) == pr["changed_files"],
        "incomplete_review_diff",
    )
    old_tree = review_tree(api, compare["merge_base_commit"]["sha"])
    new_tree = review_tree(api, head)
    expected_modes = {
        "added": (None, "100644"),
        "modified": ("100644", "100644"),
        "removed": ("100644", None),
    }
    patches = {}
    for file in files:
        path = file.get("filename")
        status = file.get("status")
        require(
            allowed_path(profile, path, access="write") and path not in patches
            and isinstance(status, str) and status in expected_modes
            and (status != "added" or allowed_path(profile, path, access="create"))
            and (old_tree.get(path), new_tree.get(path)) == expected_modes[status]
            and "previous_filename" not in file,
            "review_path_out_of_scope",
        )
        patches[path] = complete_patch(file)
    require(len(compact(patches).encode()) <= MAX_PATCH, "review_diff_too_large")
    latest = api.request(f"pulls/{request['number']}")
    text = subject_text(pr)
    require(
        validate_pr(profile, latest, request) == (base, head) and subject_text(latest) == text,
        "stale_pull_request",
    )
    return {"head": head, "base": base, "patches": patches, **text}


def frozen_subject(profile, api, request):
    verify_profile(profile, request)
    require(live_repository(profile, api.request("")), "unexpected_repository")
    authorize(api, request)
    assert_default_branch(profile, api, request)
    if request["mode"] == "verify":
        return {"availability_check": True}
    number = request["number"]
    if request["mode"] == "review":
        return review_input(profile, api, request)
    issue = api.request(f"issues/{number}")
    require(
        issue.get("state") == "open" and issue.get("number") == number and "pull_request" not in issue,
        "unsupported_issue",
    )
    return subject_text(issue)


def prepare(profile, api, request, root, output):
    snapshot = frozen_subject(profile, api, request)
    if request["mode"] == "verify":
        return
    entries = tree_entries(profile, root, request["workflow"])
    paths = {p: mode for p, mode in entries.items() if allowed_path(profile, p)}
    require(len(paths) <= 10000, "tree_too_large")
    tree = paths if profile.kind == "pilot" else {"digest": digest(paths), "count": len(paths)}
    save_json(output, {"request": request, "subject": snapshot, "tree": tree})


def publish_review(profile, api, request, snapshot, result):
    findings = review_findings(result, snapshot["patches"])
    lines = [
        "### Supplemental Ergo review",
        "",
        f"Head `{snapshot['head']}` · Base `{snapshot['base']}`",
        "",
        "Read-only suggestions from Amazon Ergo. Repository review and CI gates still apply.",
        "",
    ]
    for finding in findings:
        # Inline code prevents model text from creating mentions, links, or Markdown commands.
        message = finding["message"].replace("`", "'").replace("@", "＠")
        lines.append(f"- **{finding['severity'].title()}** `{finding['path']}` · `{message}`")
    if not findings:
        lines.append("Ergo reported no findings in the bounded diff.")
    lines.extend(["", f"[Ergo workflow run](https://github.com/{profile.repository}/actions/runs/{request['run']})"])
    return api.request(f"issues/{request['number']}/comments", {"body": "\n".join(lines)})


def publish_draft(profile, api, request, root, result, subject_digest):
    sha = request["workflow"]
    files = proposed_files(profile, result, root, tree_entries(profile, root, sha))
    base_commit = api.request(f"git/commits/{sha}")
    base_tree = base_commit.get("tree", {}).get("sha")
    require(matches(SHA, base_tree), "invalid_base_tree")
    entries = []
    for path, content in sorted(files.items()):
        blob = api.request("git/blobs", {
            "content": base64.b64encode(content.encode()).decode("ascii"), "encoding": "base64",
        })
        require(matches(SHA, blob.get("sha")), "invalid_blob")
        entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    new_tree = api.request("git/trees", {"base_tree": base_tree, "tree": entries})
    require(matches(SHA, new_tree.get("sha")) and new_tree["sha"] != base_tree, "invalid_new_tree")
    commit = api.request("git/commits", {
        "message": f"Propose changes for issue #{request['number']} with Ergo",
        "tree": new_tree["sha"], "parents": [sha],
    })
    require(matches(SHA, commit.get("sha")), "invalid_commit")
    require(digest(frozen_subject(profile, api, request)) == subject_digest, "stale_subject")
    branch = f"ergo/run-{request['run']}"
    # Create-only API: an existing ref fails, so no branch is ever updated or reused.
    api.request("git/refs", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
    payload = {
        "base": profile.default_branch, "head": branch, "draft": True, "maintainer_can_modify": False,
        "title": f"Ergo draft for #{request['number']}",
        "body": (
            f"Proposed by Amazon Ergo for #{request['number']} from `{profile.default_branch}` at `{sha}`.\n\n"
            "Generated changes have no test or required review verdict. Inspect the patch and follow the "
            "normal ready-for-review and merge process.\n\n"
            f"[Ergo workflow run](https://github.com/{profile.repository}/actions/runs/{request['run']})"
        ),
    }
    try:
        return api.request("pulls", payload)
    except PullRequestCreationDisabled:
        # Keep repository approval policy intact. A writer can open the PR from this branch.
        return {"html_url": f"https://github.com/{profile.repository}/compare/{profile.default_branch}...{branch}?expand=1",
                "ergo_branch_only": True}


def publish(profile, api, request, root, artifact):
    verify_profile(profile, request)
    require(request["mode"] in ("implement", "review"), "verification_cannot_publish")
    exact_keys(artifact, ("request", "subject_digest", "result"), "invalid_artifact")
    require(artifact["request"] == request, "untrusted_artifact")
    snapshot = frozen_subject(profile, api, request)
    require(artifact["subject_digest"] == digest(snapshot), "stale_subject")
    if request["mode"] == "review":
        result = publish_review(profile, api, request, snapshot, artifact["result"])
    else:
        result = publish_draft(profile, api, request, root, artifact["result"], artifact["subject_digest"])
    url = result.get("html_url", "")
    suffix = (
        rf"/pull/{request['number']}#issuecomment-[1-9][0-9]*"
        if request["mode"] == "review" else r"/pull/[1-9][0-9]*"
    )
    if result.get("ergo_branch_only") is True:
        require(request["mode"] == "implement", "unexpected_publication")
        suffix = re.escape(f"/compare/{profile.default_branch}...ergo/run-{request['run']}?expand=1")
    require(re.fullmatch(rf"https://github\.com/{re.escape(profile.repository)}{suffix}", url), "unexpected_publication")
    return url


def main(action, path):
    event = load_json(os.environ["GITHUB_EVENT_PATH"], 256 * 1024)
    profile, request = dispatch(os.environ, event)
    require(not any(os.environ.get(key) for key in (
        "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_URL",
    )), "aws_credentials_in_github_step")
    api = GitHub(profile, os.environ.get("GH_TOKEN"))
    root = Path(os.environ["GITHUB_WORKSPACE"]) / "ergo-target"
    if action == "prepare":
        aws_configuration(profile, os.environ)
        prepare(profile, api, request, root, path)
        # The assume-role step consumes only canonical values after authorization.
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"role={profile.role_arn}\n")
        return
    require(action == "publish", "invalid_action")
    url = publish(profile, api, request, root, load_json(path, MAX_ARTIFACT))
    print(f"Published {request['mode']} result: {url}")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        if "/compare/" in url:
            summary.write(f"GitHub policy requires a writer to create the PR. [Open the proposed branch and create a draft PR]({url}). No PR or approval was created.\n")
        else:
            summary.write(f"[Published Ergo result]({url})\n")
