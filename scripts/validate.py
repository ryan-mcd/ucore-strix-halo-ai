#!/usr/bin/env python3
"""Validate the host image configuration without requiring the documentation checkout."""
import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def validate_image():
    shipped = ROOT / 'system_files'
    errors = [
        f'The host image must not ship the retired inference Quadlet: {path.relative_to(ROOT)}'
        for path in shipped.rglob('ai-box-llama.container')
    ]
    for path in ('usr/bin/ai-toolbox-cockpit', 'usr/share/ai-box/service.py',
                 'usr/share/ai-box/config.example.json'):
        if (shipped / path).exists():
            errors.append(f'The host image must not ship the retired inference integration: {path}')
    result = subprocess.run([sys.executable, str(shipped / 'usr/bin/ai-box'), '--help'],
                            check=True, capture_output=True, text=True)
    if '{doctor}' not in result.stdout:
        errors.append('ai-box should expose only the host preflight')
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docs", type=Path, help="Also validate an explicitly selected documentation checkout (requires its dependencies)")
    args = parser.parse_args()
    errors = validate_image()
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    print("Host image configuration checks passed.")
    if args.docs is not None:
        validator = args.docs.resolve() / "scripts/validate.py"
        if not validator.is_file():
            print(f"Documentation validator not found: {validator}", file=sys.stderr)
            return 1
        return subprocess.run([sys.executable, str(validator)], check=False).returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
