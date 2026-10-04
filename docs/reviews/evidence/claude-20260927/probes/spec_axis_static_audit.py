"""Static evidence audit. Reads only allowlisted frozen source/report files; imports no product code."""
from pathlib import Path
import hashlib
import json
import re
import difflib
from collections import Counter, defaultdict

ROOT = Path('C:/Users/ytz/AppData/Local/Temp/deepseek-python-review-20260924-7e39')
FINAL = ROOT / 'final'
BASE = ROOT / 'baseline'
OUT = ROOT / 'probes/evidence'
OUT.mkdir(parents=True, exist_ok=True)

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None

def text(path):
    return path.read_text(encoding='utf-8-sig')

manifest = json.loads(text(ROOT / 'evidence/snapshot-manifest.json'))
manifest_checks = []
for rel, meta in manifest['files'].items():
    h = digest(FINAL / rel)
    manifest_checks.append({'path': rel, 'tracked': meta['tracked'], 'expected': meta['sha256'], 'actual': h, 'matches': h == meta['sha256']})

spec_checks = []
for p in sorted((ROOT / 'original-spec').rglob('*')):
    if p.is_file():
        rel = p.relative_to(ROOT / 'original-spec').as_posix()
        spec_checks.append({'path': rel, 'original_sha256': digest(p), 'final_sha256': digest(FINAL / rel), 'matches': p.read_bytes() == (FINAL / rel).read_bytes()})

# Every complete hash mention in every report, with line numbers. Flat digest/path
# lines and inline report bullet hashes get a concrete target. JSON digest maps
# are evidence observations, not always source-file claims, so keep separately.
hash_claims = []
inline_hashes = []
for rel in sorted(manifest['files']):
    if not rel.startswith('docs/reports/') or not rel.endswith(('.md', '.txt', '.json', '.py')):
        continue
    for n, line in enumerate(text(FINAL / rel).splitlines(), 1):
        all_hashes = re.findall(r'(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])', line)
        if not all_hashes:
            continue
        flat = re.match(r'^\s*([0-9a-f]{64})\s+\*?([^\s]+)\s*$', line)
        reverse = re.match(r'^\s*([^\s]+\.(?:py|md|txt|json|mjs|tsx?|css))\s+([0-9a-f]{64})(?:\s+\d+\s+行)?\s*$', line)
        inline = re.search(r'^\s*-\s*`((?:backend/|tests/|balance_server\.py)[^`]*?)`[：: ]*sha256\s*`([0-9a-f]{64})`', line)
        if flat:
            value, target = flat.groups()
        elif reverse:
            target, value = reverse.groups()
        elif inline:
            target, value = inline.groups()
        else:
            inline_hashes.append({'source': rel, 'line': n, 'hashes': all_hashes, 'context': line})
            continue
        p = FINAL / target
        if not p.is_file() and '/' not in target and ((FINAL / rel).parent / target).is_file():
            target = ((FINAL / rel).parent / target).relative_to(FINAL).as_posix()
            p = FINAL / target
        current = digest(p)
        baseline = digest(BASE / target)
        raw = p.read_bytes() if p.is_file() else b''
        lf = raw.replace(b'\r\n', b'\n')
        eol_match = value in {hashlib.sha256(lf).hexdigest(), hashlib.sha256(lf.replace(b'\n', b'\r\n')).hexdigest()} if p.is_file() else False
        hash_claims.append({'source': rel, 'line': n, 'target': target, 'claimed': value, 'final': current, 'baseline': baseline,
                            'final_match': value == current, 'final_eol_variant_match': eol_match, 'baseline_match': value == baseline})

# Resolve remaining full-hash mentions without treating rollback hashes as final claims.
for row in inline_hashes:
    context = row['context']
    pairs = re.findall(r'`([^`]+\.(?:py|json|txt|md))`\s+`([0-9a-f]{64})`', context)
    if pairs:
        row['interpretation'] = 'inline file/hash pairs'
        row['checks'] = [{'target': target, 'claimed': value, 'actual': digest(FINAL / target), 'matches_final': digest(FINAL / target) == value} for target, value in pairs]
    elif '回退' in context:
        row['interpretation'] = 'historical rollback version, not a final-source hash claim'
        row['earlier_reports_with_same_hash'] = sorted({x['source'] for x in hash_claims if x['claimed'] in row['hashes']})
    elif 'probe_file_hash' in context or 'probe_self_hash' in context:
        script = 'py08_py00a_probe.py' if 'probe_file_hash' in context else 'py08_contract_probe.py'
        target = 'docs/reports/PY-08-2026-09-24/' + script
        row['interpretation'] = 'probe self-hash'
        row['checks'] = [{'target': target, 'claimed': row['hashes'][0], 'actual': digest(FINAL / target), 'matches_final': digest(FINAL / target) == row['hashes'][0]}]
    else:
        row['interpretation'] = 'unresolved'

per_stage = {}
for stage in range(9):
    prefix = f'docs/reports/PY-{stage:02}-2026-09-24/'
    claims = [x for x in hash_claims if x['source'].startswith(prefix)]
    per_stage[f'PY-{stage:02}'] = {'hash_claims': len(claims), 'matches_final': sum(x['final_match'] for x in claims),
                                  'different_from_final': sum(x['final'] is not None and not x['final_match'] for x in claims),
                                  'missing_targets': [x for x in claims if x['final'] is None]}

baseline_tests = sorted(p.relative_to(BASE).as_posix() for p in (BASE / 'tests').rglob('*') if p.is_file())
test_diffs = []
for rel in baseline_tests:
    p = FINAL / rel
    before = (BASE / rel).read_bytes()
    after = p.read_bytes() if p.exists() else None
    # Ignore platform EOL for behavioral diff.
    normalized_before = before.replace(b'\r\n', b'\n')
    normalized_after = after.replace(b'\r\n', b'\n') if after is not None else None
    if normalized_before != normalized_after:
        lines_before = before.decode('utf-8-sig').splitlines()
        lines_after = after.decode('utf-8-sig').splitlines() if after else []
        diff = list(difflib.unified_diff(lines_before, lines_after, fromfile='baseline/'+rel, tofile='final/'+rel, lineterm=''))
        test_diffs.append({'path': rel, 'deleted': not p.exists(), 'diff': diff,
                           'added': sum(x.startswith('+') and not x.startswith('+++') for x in diff),
                           'removed': sum(x.startswith('-') and not x.startswith('---') for x in diff)})

new_tests = [rel for rel in manifest['files'] if rel.startswith('tests/') and rel not in baseline_tests]
frontend_checks = []
for rel in manifest['files']:
    if rel.startswith('frontend/') and (BASE / rel).is_file():
        frontend_checks.append({'path': rel, 'same_normalized': (BASE / rel).read_bytes().replace(b'\r\n', b'\n') == (FINAL / rel).read_bytes().replace(b'\r\n', b'\n')})

report_attachments = []
for rel in manifest['files']:
    if rel.startswith('docs/reports/') and rel.endswith('/report.md'):
        for n, line in enumerate(text(FINAL / rel).splitlines(), 1):
            for name in re.findall(r'`([A-Za-z0-9_-]+\.(?:json|txt|py))`', line):
                p = (FINAL / rel).parent / name
                if not p.exists():
                    report_attachments.append({'report': rel, 'line': n, 'reference': name, 'exists_in_report_directory': False,
                                               'note': 'May refer to product data, not attachment; review context manually.'})

# Command result summaries are transcriptions, not proof that these executions happened.
command_summaries = []
for rel in manifest['files']:
    if rel.startswith('docs/reports/') and rel.endswith('.txt') and '/cmd-' in rel:
        content = text(FINAL / rel)
        evidence = []
        for n, line in enumerate(content.splitlines(), 1):
            if re.search(r'\b\d+ passed\b|EXIT(?:_CODE)?\s*[=:]|exit_code|All checks passed|\b(?:failed|skipped)\b|problems \(', line, re.I):
                evidence.append({'line': n, 'text': line})
        command_summaries.append({'path': rel, 'observations': evidence})

summary = {
    'snapshot': {'head': manifest['head'], 'baseline': manifest['baseline'], 'files': len(manifest_checks),
                 'mismatches': [x for x in manifest_checks if not x['matches']],
                 'tracked_count': sum(x['tracked'] for x in manifest_checks),
                 'untracked_count': sum(not x['tracked'] for x in manifest_checks)},
    'specification_checks': spec_checks,
    'report_hash_summary': per_stage,
    'report_hash_claims': hash_claims,
    'other_hash_mentions': inline_hashes,
    'baseline_test_diff': test_diffs,
    'baseline_test_file_count': len(baseline_tests),
    'new_tests': new_tests,
    'pytest_configuration_same': digest(FINAL / 'pyproject.toml') == digest(BASE / 'pyproject.toml'),
    'frontend': {'files_compared': len(frontend_checks), 'differences': [x for x in frontend_checks if not x['same_normalized']]},
    'unresolved_report_references': report_attachments,
    'command_summaries': command_summaries,
}
(OUT / 'spec-axis-static-audit.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
(OUT / 'baseline-tests.diff').write_text('\n'.join('\n'.join(x['diff']) for x in test_diffs)+'\n', encoding='utf-8')
print(json.dumps({k: summary[k] for k in ('snapshot','specification_checks','report_hash_summary','baseline_test_file_count','new_tests','pytest_configuration_same','frontend')}, ensure_ascii=False, indent=2))
print('Baseline test diffs:', [(x['path'], x['added'], x['removed']) for x in test_diffs])
print('PY08 differing hash claims:', json.dumps([x for x in hash_claims if '/PY-08-' in x['source'] and not x['final_match']], ensure_ascii=False, indent=2))
