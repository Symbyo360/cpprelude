"""Review and pin repository admission policies with the runtime."""

from dataclasses import dataclass
import json
from pathlib import Path
import re

REGION = "us-east-2"
MODEL = "global.amazon.ergo-1.0"
ACCOUNT = "396840910942"


@dataclass(frozen=True)
class Profile:
    repository: str
    repository_id: int
    owner_id: int
    default_branch: str
    workflow: str
    role: str
    read_only: tuple[str, ...]
    edit: tuple[str, ...]
    create_pattern: str
    create_prefix: str
    scope: str
    kind: str = "pilot"
    visibility: str = "private"

    @property
    def ref(self):
        return f"refs/heads/{self.default_branch}"

    @property
    def role_arn(self):
        return f"arn:aws:iam::{ACCOUNT}:role/{self.role}"


PUBLIC = Profile(
    repository='Symbyo360/cpprelude',
    repository_id=110427138,
    owner_id=1678410,
    default_branch='master',
    workflow='.github/workflows/ergo-agent.yml',
    role='github-ergo-110427138-invoke',
    read_only=('README.md', 'readme.md', 'README', 'AGENTS.md', 'CLAUDE.md', 'package.json', 'CMakeLists.txt', 'pyproject.toml'),
    edit=(),
    create_pattern='doc/developer-notes/[a-z0-9]+(?:-[a-z0-9]+)*\\.md',
    create_prefix='.',
    scope='Small source changes and nonclinical developer notes; normal independent review and CI apply',
    kind='source',
    visibility='public'
)

PROFILES = {PUBLIC.repository: PUBLIC}
