"""Check the Git publication set without printing credential values or private content."""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRIVATE_PARTS = {
    ".local",
    ".venv",
    "node_modules",
    "__pycache__",
    "codex_documents",
    ".agents",
    ".codex",
    ".aws",
}
PRIVATE_FILES = {
    "AGENTS.md",
    "docs/validation.md",
    "docs/acceptance-results.md",
    "docs/checklist.md",
}
PRIVATE_SUFFIXES = {
    ".pdf",
    ".csv",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".dump",
    ".sql",
    ".zip",
    ".pem",
    ".key",
    ".log",
}
SECRET_PATTERNS = {
    "possible OpenAI key": re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"),
    "possible GitHub token": re.compile(
        r"\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}"
    ),
    "possible AWS access key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "private key": re.compile(r"-----BEGIN (?:RSA |DSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "personal machine path": re.compile(r"/Users" + r"/[^/\s]+/"),
}


def main():
    output = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT
    )
    names = sorted(set(output.decode().rstrip("\0").split("\0")) - {""})
    issues = []
    total_bytes = 0
    for name in names:
        path = ROOT / name
        if (
            any(part.lower() in PRIVATE_PARTS for part in Path(name).parts)
            or Path(name).parts[0].lower() in {"uploads", "storage", "backups"}
            or name in PRIVATE_FILES
            or (path.name.startswith(".env") and name != ".env.example")
            or path.suffix.lower() in PRIVATE_SUFFIXES
        ):
            issues.append(f"{name}: private file must not be published")
            continue
        if path.is_symlink():
            issues.append(f"{name}: review symlink before publication")
            continue
        if not path.is_file():
            continue
        content = path.read_bytes()
        total_bytes += len(content)
        if len(content) > 2 * 1024 * 1024:
            issues.append(f"{name}: exceeds the 2 MiB source-file limit")
        text = content.decode("utf-8", errors="replace")
        for label, pattern in SECRET_PATTERNS.items():
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                issues.append(f"{name}:{line}: {label}")
    example = (ROOT / ".env.example").read_text()
    defaults = dict(re.findall(r"^([A-Z_]+)=(.*)$", example, re.MULTILINE))
    for option, expected in {
        "OPENAI_API_KEY": "",
        "LLM_PROVIDER": "fake",
        "LIVE_API_ENABLED": "false",
        "VISION_TRANSCRIPTION_ENABLED": "false",
        "CODING_RUNNER_ENABLED": "false",
    }.items():
        if defaults.get(option) != expected:
            issues.append(f".env.example: {option} must use its safe offline default")
    if issues:
        print("Repository check failed (values omitted):")
        print("\n".join(issues))
        return 1
    print(
        f"Repository check passed: {len(names)} files, {total_bytes:,} bytes; "
        "offline defaults verified."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
