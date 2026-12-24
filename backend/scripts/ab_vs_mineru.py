# 离线 A/B：系统 Python 全管线解析本文档 vs MinerU basic 探测产物（.tmp/mineru-probe/5200-full-basic.json）
import sys, time, json, re
sys.path.insert(0, '.')
from pathlib import Path
from collections import Counter
from app.core.config import Settings
from app.parsing.router import ParseRouter

t0 = time.perf_counter()
settings = Settings()
router = ParseRouter(settings)
data = router.parse(Path(sorted((Path('data/uploads')).glob('*.pdf'))[-1]))
elapsed = time.perf_counter() - t0

def metrics(blocks):
    heads = [b for b in blocks if b.get('type') == 'heading']
    numbered = re.compile(r'^(\d{1,2}(?:\.\d{1,2}){0,3})\s*[\u4e00-\u9fffA-Za-z]')
    clean = [b for b in heads if numbered.match(b.get('text') or '') and len(b.get('text') or '') <= 40]
    runon = [b for b in heads if numbered.match(b.get('text') or '') and len(b.get('text') or '') > 40]
    tables = [b for b in blocks if b.get('type') == 'table']
    matrices = [b for b in tables if isinstance(b.get('table'), list) and len(b['table']) > 1
                and isinstance(b['table'][0], list) and len(b['table'][0]) > 1]
    chars = sum(len(re.sub(r'\s', '', b.get('text') or '')) for b in blocks)
    tpages = {b.get('page_no') for b in tables}
    return {
        'blocks': len(blocks), 'headings': len(heads), 'headings_clean_numbered': len(clean),
        'headings_runon': len(runon),
        'levels': dict(Counter(b.get('level') for b in heads)),
        'tables': len(tables), 'real_matrices': len(matrices), 'table_pages': len(tpages),
        'chars': chars,
        'matrix_shapes': [f"{len(b['table'])}x{len(b['table'][0])}" for b in matrices[:10]],
    }

local = metrics(data['blocks'])
m = json.load(open('../.tmp/mineru-probe/5200-full-basic.json', encoding='utf-8'))
mineru = metrics(m['blocks'])
print(json.dumps({
    'elapsed_s': round(elapsed, 1),
    'engine': (data.get('metadata') or {}).get('parser'),
    'table_rec_pages': (data.get('metadata') or {}).get('table_rec_pages'),
    'local': local, 'mineru_basic': mineru,
}, ensure_ascii=False, indent=1))
