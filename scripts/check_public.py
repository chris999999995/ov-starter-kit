"""Check public documentation, SVGs, and privacy/credential redlines without printing matches."""
from pathlib import Path
import re
import xml.etree.ElementTree as ET

for svg_path in ("docs/cover.svg", "docs/architecture.svg"):
    ET.parse(svg_path)

credential_pattern = re.compile(
    rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    rb"|gh[pousr]_[A-Za-z0-9]{30,}"
    rb"|github_pat_[\w]{40,}"
    rb"|sk-[A-Za-z0-9_-]{30,}"
)

privacy_patterns = (
    (
        "private home path",
        re.compile(
            rb"/(?:Users|home)/(?!YOU\b|owner\b|yourname\b|username\b|example\b|runner\b)[A-Za-z0-9._-]{2,}"
        ),
    ),
    (
        "personal device model",
        re.compile(
            b"\\bmac" + b"\\s*(?:mi" + b"ni|bo" + b"ok(?:\\s+(?:pr" + b"o|ai" + b"r))?|stu" + b"dio)\\b",
            re.IGNORECASE,
        ),
    ),
    (
        "cgnat or private mesh ip",
        re.compile(rb"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"),
    ),
    (
        "mesh dns suffix",
        re.compile(b"\\b[A-Za-z0-9-]+\\." + b"ts" + b"\\.net\\b", re.IGNORECASE),
    ),
)

errors = []
readme = Path("README.md").read_text(encoding="utf-8")
for heading in ("## 非技术用户", "## 技术用户"):
    if heading not in readme.splitlines():
        errors.append(f"Missing README section: {heading}")

text_suffixes = {
    ".md", ".py", ".sh", ".json", ".toml", ".yml", ".yaml",
    ".html", ".example", ".svg", ".command", ".jsonl", ".txt", "",
}

for path in Path(".").rglob("*"):
    if set(path.parts) & {".git", ".venv", "venv", "__pycache__", "node_modules", "my-feedback"}:
        continue
    if path.is_symlink() or not path.is_file():
        continue
    if path.suffix == ".md":
        for link in re.findall(r"\]\(([^ )]+)\)", path.read_text(encoding="utf-8")):
            if ":" not in link and not (path.parent / link.split("#")[0]).exists():
                errors.append(f"Missing local link in {path}: {link}")
    if path.suffix in text_suffixes:
        raw = path.read_bytes()
        if credential_pattern.search(raw):
            errors.append(f"Review credential pattern in {path}")
        for label, pattern in privacy_patterns:
            if pattern.search(raw):
                errors.append(f"Privacy redline ({label}) matched in {path}")

if errors:
    raise SystemExit("\n".join(errors))
print("Documentation, SVGs, and privacy/credential redlines checked")
