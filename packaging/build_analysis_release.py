"""Build the public analysis ZIP and wheel from one Reviewer commit."""

import argparse
from pathlib import Path

from sync_public_release import build_analysis_assets, git


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ref', default='HEAD')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    commit = git(source, 'rev-parse', '--verify', '--end-of-options', args.ref + '^{commit}').stdout.decode().strip()
    for path in build_analysis_assets(source, commit, args.output):
        print(path)


if __name__ == '__main__':
    main()
