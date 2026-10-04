"""Recreate pnpm's intra-node_modules junction graph entirely inside the review copy."""
from pathlib import Path
import json
import os
import shutil
import sys
import _winapi

sys.path.insert(0, str(Path(__file__).parent))
from run_checks import ROOT, SOURCE, WORK, LOGS, frontend
SRC = ROOT / 'frontend/node_modules'
DST = SOURCE / 'frontend/node_modules'

def long(p):
    return '\\\\?\\' + str(p)

links = []
stack = [SRC]
while stack:
    parent = stack.pop()
    for entry in os.scandir(long(parent)):
        name = entry.name
        p = parent / name
        if p.is_symlink() or p.is_junction():
            target = p.resolve()
            assert target.is_relative_to(SRC), f'Unexpected external dependency target: {p}'
            links.append((p.relative_to(SRC), target.relative_to(SRC)))
        elif entry.is_dir(follow_symlinks=False):
            stack.append(p)

# Preserve prior command failures rather than overwrite their evidence.
old = LOGS / 'harness-layout-failure'
old.mkdir(exist_ok=True)
for stem in ('04-types','05-build','06-eslint','06b-eslint-json'):
    for suffix in ('.txt','.json'):
        p = LOGS / (stem + suffix)
        if p.exists():
            shutil.copy2(p, old / p.name)

for relative, to in sorted(links, key=lambda item: len(item[0].parts), reverse=True):
    dest = DST / relative
    target = DST / to
    if dest.is_symlink() or dest.is_junction():
        os.rmdir(long(dest))
    elif dest.is_dir():
        assert dest.resolve().is_relative_to(DST), dest
        shutil.rmtree(long(dest))
    else:
        raise AssertionError(f'Missing copied dependency link slot: {dest}')
    target.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(target), str(dest))

(WORK / 'evidence/frontend-junctions.json').write_text(json.dumps({'count': len(links), 'all_targets_inside_isolated_copy': True, 'links': [[str(a), str(b)] for a,b in links]}, indent=2), encoding='utf-8')
print('Recreated local dependency junctions:', len(links), flush=True)
frontend()
