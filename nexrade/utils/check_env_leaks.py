"""
Scan an env.py file for non-empty API_KEY / API_SECRET / PASSPHRASE / etc.
values. Used by the pre-commit hook to block accidental credential commits.

Usage:
    python check_env_leaks.py <path-to-env.py>

Exits with code 0 if no leaks found, code 1 if leaks found.
Outputs "LEAKS_FOUND" + "line N: KEY has non-empty value: <truncated>" lines
on stderr for the parent hook to parse.
"""
import re
import sys
from pathlib import Path

if len(sys.argv) != 2:
    print("Usage: python check_env_leaks.py <path>", file=sys.stderr)
    sys.exit(2)

target = Path(sys.argv[1])
if not target.exists():
    # File staged for commit but not yet committed — read from index
    print(f"NO_FILE: {target}")
    sys.exit(0)

text = target.read_text(encoding="utf-8", errors="replace")

# Match dict-key assignments where the value is a non-empty string literal.
# e.g.  'API_KEY': 'something',  "SECRET": "value"
# Captures: 1=opening quote, 2=key name, 3=opening value quote, 4=value
pattern = re.compile(
    r"""(['"])(API_KEY|API_SECRET|API_PASSPHRASE|PASSPHRASE|SECRET_KEY|ACCESS_KEY)\1"""
    r"""\s*:\s*(['"])([^'"]*)\3"""
)
issues = []
for m in pattern.finditer(text):
    key = m.group(2)
    value = m.group(4)
    if value.strip():
        line_no = text[: m.start()].count("\n") + 1
        issues.append(f"line {line_no}: {key} has non-empty value: {value[:30]}...")

if issues:
    print("LEAKS_FOUND")
    for issue in issues:
        print(issue)
    sys.exit(1)
sys.exit(0)
