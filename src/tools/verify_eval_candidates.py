"""평가 후보 모델 배포 검증(모델 선정 계획서 5장 '배포 검증'). 아무것도 받거나 설치하지 않는다.

    python -m tools.verify_eval_candidates                      # Hugging Face 메타데이터 확인
    python -m tools.verify_eval_candidates --local              # + 이 PC Ollama에 받아 둔 파일의 해시 대조
    python -m tools.verify_eval_candidates --report verify.json

후보마다 확인한다.
  * Hugging Face GGUF(hf.co/...): 저장소·정확한 파일 존재, 실제 크기(추정치와 15% 넘게 다르면 경고),
    SHA256, 라이선스, 게이트 여부, 다운로드 수, 마지막 수정일, 기반 모델.
  * --local: Ollama가 받아 둔 모델 blob의 SHA256이 Hugging Face 파일과 같은지(같은 파일인지).
    Ollama 공식/커뮤니티 태그(hf.co가 아닌 것)는 이 PC에서 받은 digest만 기록한다.
  * 현행 기준 모델(role=baseline)은 카탈로그(launcher.models.model_catalog)에 있어야 한다.
다운로드 수·라이선스는 안전성이나 품질을 보증하지 않는다. 판단 자료로만 쓴다.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

from tools.evaluate_restoration import CANDIDATES, candidates

HF_API = 'https://huggingface.co/api/models/'
SIZE_TOLERANCE = .15


def hf_metadata(repo, opener=None, timeout=30):
    """Hugging Face 모델 메타데이터(파일 크기·LFS 해시 포함)."""
    request = urllib.request.Request(HF_API + repo + '?blobs=true', headers={'Accept': 'application/json'})
    with (opener or urllib.request.build_opener()).open(request, timeout=timeout) as response:
        return json.loads(response.read(8 * 1024 * 1024).decode('utf-8'))


def check_hf(entry, meta):
    """메타데이터에서 후보 파일을 찾아 확인 결과(dict)를 만든다."""
    card = meta.get('cardData') or {}
    files = {item['rfilename']: item for item in meta.get('siblings', ())}
    found = files.get(entry['file'])
    out = {'id': entry['id'], 'tag': entry['tag'], 'repo': entry['repo'], 'file': entry['file'],
           'exists': found is not None, 'license': card.get('license'), 'gated': meta.get('gated'),
           'downloads': meta.get('downloads'), 'last_modified': (meta.get('lastModified') or '')[:10],
           'base_model': card.get('base_model'), 'warnings': []}
    if found is None:
        out['warnings'].append('file not in repository')
        return out
    size = found.get('size') or (found.get('lfs') or {}).get('size')
    out['size_gb'] = round(size / 1e9, 2) if size else None
    out['sha256'] = (found.get('lfs') or {}).get('sha256')
    if out['size_gb'] and abs(out['size_gb'] - entry['est_gb']) / entry['est_gb'] > SIZE_TOLERANCE:
        out['warnings'].append('size %.2f GB differs from estimate %.1f GB' % (out['size_gb'], entry['est_gb']))
    if meta.get('gated'):
        out['warnings'].append('gated repository')
    if not out['license']:
        out['warnings'].append('no license in model card')
    tag_quant = entry['tag'].rsplit(':', 1)[-1]
    if tag_quant.lower() not in entry['file'].lower():
        out['warnings'].append('tag quantization %s not in file name' % tag_quant)
    return out


_BLOB = re.compile(r'sha256[-:]([0-9a-f]{64})')


def local_digest(client, tag):
    """이 PC Ollama에 받아 둔 모델의 가중치 blob SHA256(없으면 None)."""
    try:
        shown = client.show(tag)
    except Exception:
        return None
    found = _BLOB.search(shown.get('modelfile') or '')
    return found.group(1) if found else None


def check_catalog(entries):
    """현행 기준(baseline)·대조군 태그가 카탈로그에 있는가. 없는 태그 목록."""
    from launcher.models import model_catalog
    known = model_catalog.catalog_tags()
    return [entry['tag'] for entry in entries if entry['role'] == 'baseline' and entry['tag'] not in known]


def main(argv=None):
    parser = argparse.ArgumentParser(description='Verify evaluation candidate model files')
    parser.add_argument('--candidates', default=str(CANDIDATES))
    parser.add_argument('--local', action='store_true', help='이 PC Ollama의 blob 해시와 대조')
    parser.add_argument('--endpoint', default='http://127.0.0.1:11434')
    parser.add_argument('--report')
    args = parser.parse_args(argv)
    entries = candidates(args.candidates)
    client = None
    if args.local:
        from integrations.ollama.client import OllamaClient
        client = OllamaClient(args.endpoint)
    results, cache = [], {}
    for entry in entries:
        if entry.get('repo'):
            try:
                if entry['repo'] not in cache:
                    cache[entry['repo']] = hf_metadata(entry['repo'])
                result = check_hf(entry, cache[entry['repo']])
            except Exception as exc:
                result = {'id': entry['id'], 'tag': entry['tag'], 'warnings': ['metadata: %s' % exc]}
        else:
            result = {'id': entry['id'], 'tag': entry['tag'], 'warnings': [],
                      'note': 'Ollama 태그: 이 PC에서 --local로 digest 확인'}
        if client is not None:
            digest = local_digest(client, entry['tag'])
            result['local_sha256'] = digest
            if digest and result.get('sha256'):
                result['local_match'] = digest == result['sha256']
                if not result['local_match']:
                    result['warnings'].append('local file differs from Hugging Face file')
        results.append(result)
        print('%-18s %-6s %7s  %-14s %9s  %s' % (
            entry['id'], 'OK' if not result['warnings'] else 'CHECK',
            ('%.2fGB' % result['size_gb']) if result.get('size_gb') else '-',
            str(result.get('license') or '-')[:14], result.get('downloads') or '-',
            '; '.join(result['warnings']) or result.get('note', '') or (result.get('sha256') or '')[:16]))
    missing = check_catalog(entries)
    if missing:
        print('카탈로그에 없는 현행 기준 태그: ' + ', '.join(missing))
    if args.report:
        Path(args.report).write_text(json.dumps({'results': results, 'catalog_missing': missing},
                                                ensure_ascii=False, indent=1), encoding='utf-8')
    return 1 if missing else 0


if __name__ == '__main__':
    sys.exit(main())
