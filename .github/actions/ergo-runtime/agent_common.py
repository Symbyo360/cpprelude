"""Trust and proposal checks shared by the Ergo workflow's isolated steps."""

import hashlib
import json
import os
import re
import stat
import unicodedata
from dataclasses import asdict
from pathlib import Path

from profiles import ACCOUNT, MODEL, PROFILES, REGION

MAX_FILE = 128 * 1024
MAX_ARTIFACT = 32 * 1024
MAX_SUBJECT = 12 * 1024
MAX_REVIEW_FILES = 12
SHA = re.compile(r"[a-f0-9]{40}")
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
NUMBER = re.compile(r"[1-9][0-9]{0,11}")
RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
SOURCE_SUFFIXES = frozenset((".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".cs", ".py", ".js", ".jsx", ".ts", ".tsx", ".qml", ".css", ".scss", ".html", ".md", ".rs", ".go", ".java", ".kt", ".swift", ".m", ".mm", ".glsl", ".vert", ".frag"))
PROTECTED_PARTS = frozenset((
    "protected", "protected-evaluator", "private-evaluator", "evaluator", "evaluators", "acceptance",
    "fixtures", "test-data", "testdata", "patient-data", "credentials", "secrets", "keys", "contracts",
    "task-allowance", "accounting", "infra", "infrastructure", "node-modules", "vendor", "thirdparty",
    "third-party", "external", "deps", "qualification",
))
CONTROL_BASENAMES = frozenset(("setup.py", "conftest.py", "noxfile.py", "fabfile.py", "dodo.py", "gulpfile.js", "gruntfile.js"))

SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|"
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b|"
    r"\bsk-(?:proj-|svcacct-|ant-)[A-Za-z0-9_-]{16,}\b|\bxox[baprs]-[A-Za-z0-9-]{16,}\b|"
    r"\bAIza[A-Za-z0-9_-]{30,}\b|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b|"
    r"[?&](?:sig|token|access_token|x-amz-signature|x-amz-credential)=[A-Za-z0-9%+/_=-]{12,}|"
    r"(?:api[_-]?key|refresh_token|signing[_-]?secret|webhook[_-]?secret)[\x22']?\s*[:=]\s*[\x22'][^\s\x22']{12,}[\x22']|"
    r"(?:aws_secret_access_key|client_secret|password|access_token)\s*[:=]\s*[\x22']?[^\s\x22']{12,}",
    re.IGNORECASE,
)
# Compare literal authorities conservatively. The repository's reserved-area
# check normalizes URL origins and supports Unicode hosts, userinfo and IPv6.
AUTHORITY_TEXT = r"[^\s\x00-\x1f\x7f-\x9f/\x22'\x60<>\\?#()[\]{},;]"
EXTERNAL_ORIGIN = re.compile(
    rf"(?:https?:)?//(?:(?:{AUTHORITY_TEXT}*@)?\[[^\]\s\x00-\x1f\x7f-\x9f]+\](?::[0-9]+)?|{AUTHORITY_TEXT}+)",
    re.IGNORECASE,
)


class AgentFailure(Exception):
    """A fixed error code without operator, repository or model text."""


class PullRequestCreationDisabled(AgentFailure):
    """GitHub explicitly denies Actions-created PRs under the existing repository policy."""


def require(condition, code):
    if not condition:
        raise AgentFailure(code)


def compact(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True, allow_nan=False)


def _unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate_json_key")
    return result


def _invalid_constant(_value):
    raise AgentFailure("invalid_json_constant")


def decode(data):
    return json.loads(data, object_pairs_hook=_unique, parse_constant=_invalid_constant)


def load_json(path, limit):
    with Path(path).open("rb") as source:
        data = source.read(limit + 1)
    require(len(data) <= limit, "input_too_large")
    return decode(data)


def save_json(path, value, limit=MAX_ARTIFACT):
    data = compact(value).encode()
    require(len(data) <= limit, "artifact_too_large")
    with Path(path).open("xb") as target:
        target.write(data)


def digest(value):
    return hashlib.sha256(compact(value).encode()).hexdigest()


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def exact_keys(value, keys, code):
    require(isinstance(value, dict) and set(value) == set(keys), code)


def repository(profile, value):
    return (
        value.get("full_name") == profile.repository
        and value.get("id") == profile.repository_id
        and value.get("owner", {}).get("id") == profile.owner_id
        and value.get("default_branch") == profile.default_branch
    )


def live_repository(profile, value):
    # Optional webhook/PR fields are not authoritative lifecycle evidence.
    return repository(profile, value) and (profile.kind == "pilot" or (
        value.get("archived") is False and value.get("disabled") is False and value.get("fork") is False
        and value.get("private") is (profile.visibility == "private")
        and value.get("visibility") == profile.visibility
    ))


def dispatch(env, event):
    profile = PROFILES.get(env.get("GITHUB_REPOSITORY"))
    require(profile is not None, "untrusted_dispatch")
    sha = env.get("GITHUB_WORKFLOW_SHA")
    run = env.get("GITHUB_RUN_ID")
    actor = env.get("GITHUB_ACTOR")
    actor_id = env.get("GITHUB_ACTOR_ID")
    require(
        env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and env.get("GITHUB_REPOSITORY_ID") == str(profile.repository_id)
        and env.get("GITHUB_REF") == profile.ref
        and env.get("GITHUB_WORKFLOW_REF") == f"{profile.repository}/{profile.workflow}@{profile.ref}"
        and matches(SHA, sha)
        and env.get("GITHUB_SHA") == sha
        and matches(RUN_ID, run)
        and env.get("GITHUB_RUN_ATTEMPT") == "1"
        and env.get("RUNNER_DEBUG", "0") == "0"
        and matches(LOGIN, actor)
        and matches(RUN_ID, actor_id)
        and env.get("GITHUB_TRIGGERING_ACTOR") == actor
        and str(event.get("sender", {}).get("id")) == actor_id
        and event.get("ref") in (profile.default_branch, profile.ref)
        and event.get("sender", {}).get("login") == actor
        and repository(profile, event.get("repository", {})),
        "untrusted_dispatch",
    )
    inputs = event.get("inputs", {})
    if profile.kind != "pilot" and isinstance(inputs, dict) and inputs.get("mode") == "verify":
        require(set(inputs) in ({"mode"}, {"mode", "number"}), "invalid_inputs")
        inputs = {"number": "", **inputs}
    exact_keys(inputs, ("mode", "number"), "invalid_inputs")
    verification = profile.kind != "pilot" and inputs["mode"] == "verify" and inputs["number"] in ("", "0")
    require(verification or (inputs["mode"] in ("implement", "review") and matches(NUMBER, inputs["number"])), "invalid_inputs")
    return profile, {
        "actor": actor, "actor_id": int(actor_id), "run": run, "workflow": sha, "mode": inputs["mode"],
        "number": 0 if verification else int(inputs["number"]), "repository": profile.repository,
        "policy": policy_digest(profile),
    }


def policy_digest(profile):
    return digest({"profile": asdict(profile), "account": ACCOUNT, "model": MODEL, "region": REGION})


def verify_profile(profile, request):
    require(
        PROFILES.get(profile.repository) == profile
        and request.get("repository") == profile.repository
        and request.get("policy") == policy_digest(profile),
        "profile_mismatch",
    )


def aws_configuration(profile, env):
    role = env.get("ERGO_ROLE_ARN", "")
    if profile.kind != "pilot":
        # New callers need no role variable. Only the reviewed registry chooses a role.
        require(role in ("", profile.role_arn), "invalid_aws_configuration")
        role = profile.role_arn
    require(
        (role, env.get("ERGO_REGION"), env.get("ERGO_MODEL_ID"))
        == (profile.role_arn, REGION, MODEL),
        "invalid_aws_configuration",
    )


def allowed_path(profile, path, *, access="read"):
    if not isinstance(path, str) or len(path) > 180 or not all(matches(SEGMENT, part) for part in path.split("/")):
        return False
    notes = re.fullmatch(profile.create_pattern, path) is not None
    if profile.kind != "pilot":
        parts = path.split("/")
        if any(part.lower().replace("_", "-") in PROTECTED_PARTS for part in parts):
            return False
        basename = parts[-1].lower()
        guidance = re.fullmatch(r"(?:agents|claude)(?:[._-][a-z0-9_.-]+)?\.md", basename) is not None
        control = basename in CONTROL_BASENAMES or ".config." in basename or basename.startswith("config.")
        readonly = path in profile.read_only or guidance or control
        source = profile.kind == "source" and Path(path).suffix.lower() in SOURCE_SUFFIXES
        if access in ("create", "write"):
            return (source or notes) and not readonly
        return readonly or source or notes
    if access == "create":
        return notes
    if access == "write":
        return path in profile.edit or notes
    return path in profile.read_only or path in profile.edit or notes


def safe_text(value, size, *, multiline=True):
    require(isinstance(value, str), "invalid_text")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError:
        raise AgentFailure("invalid_text") from None
    allowed_controls = "\n\r\t" if multiline else ""
    require(
        len(encoded) <= size
        and not any(unicodedata.category(char) in ("Cc", "Cf") and char not in allowed_controls for char in value)
        and not SECRET.search(value),
        "unsafe_text",
    )
    return value


def read_file(profile, root, path):
    require(allowed_path(profile, path), "path_out_of_scope")
    parent = root
    parts = path.split("/")
    for part in parts[:-1]:
        parent /= part
        require(stat.S_ISDIR(parent.lstat().st_mode), "unsafe_tree_entry")
    target = parent / parts[-1]
    info = target.lstat()
    require(stat.S_ISREG(info.st_mode) and not (info.st_mode & 0o111) and info.st_size <= MAX_FILE, "unsafe_tree_entry")
    with target.open("rb") as source:
        data = source.read(MAX_FILE + 1)
    require(len(data) <= MAX_FILE, "unsafe_tree_entry")
    return safe_text(data.decode("utf-8"), MAX_FILE)


def proposed_files(profile, result, root, tree):
    exact_keys(result, ("changes",), "invalid_proposal")
    changes = result["changes"]
    require(isinstance(changes, list) and 1 <= len(changes) <= 5, "invalid_proposal")
    files = {}
    for change in changes:
        exact_keys(change, ("path", "edits"), "invalid_change")
        path = change["path"]
        require(allowed_path(profile, path, access="write") and path not in files, "invalid_write_path")
        edits = change["edits"]
        require(isinstance(edits, list) and 1 <= len(edits) <= 8, "invalid_edits")
        existing = path in tree
        if existing:
            require(tree[path] == "100644", "unsafe_tree_entry")
            original = read_file(profile, root, path)
        else:
            require(allowed_path(profile, path, access="create") and len(edits) == 1, "invalid_create_path")
            ancestors = path.split("/")[:-1]
            for i in range(1, len(ancestors) + 1):
                prefix = "/".join(ancestors[:i])
                require(prefix not in tree, "unsafe_tree_entry")
                local_dir = root / prefix
                require(not local_dir.is_symlink() and (not local_dir.exists() or local_dir.is_dir()), "unsafe_tree_entry")
            require(not os.path.lexists(root / path), "unsafe_tree_entry")
            original = ""
        updated = original
        for edit in edits:
            exact_keys(edit, ("old", "new"), "invalid_edit")
            old = safe_text(edit["old"], 8 * 1024)
            new = safe_text(edit["new"], 12 * 1024)
            if existing:
                require(old and old != new and updated.count(old) == 1, "edit_context_mismatch")
            else:
                require(not old and new, "invalid_create_edit")
            updated = updated.replace(old, new, 1) if existing else new
        require(updated.strip() and updated != original and updated.endswith("\n"), "empty_or_invalid_change")
        require(
            set(EXTERNAL_ORIGIN.findall(updated)) <= set(EXTERNAL_ORIGIN.findall(original)),
            "new_network_origin",
        )
        files[path] = safe_text(updated, MAX_FILE)
    return files


def review_findings(result, paths):
    exact_keys(result, ("findings",), "invalid_review")
    findings = result["findings"]
    require(isinstance(findings, list) and len(findings) <= 8, "invalid_findings")
    for finding in findings:
        exact_keys(finding, ("path", "severity", "message"), "invalid_finding")
        require(
            isinstance(finding["path"], str) and finding["path"] in paths
            and finding["severity"] in ("high", "medium", "low")
            and safe_text(finding["message"], 700, multiline=False).strip(),
            "invalid_finding",
        )
    return findings
