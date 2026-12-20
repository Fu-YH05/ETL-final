"""解析 P291 地点实体：名称、ISO 代码与实体类型，区分国家、城市、地区与电影节。"""
import json
import urllib.parse
import urllib.request
from pathlib import Path

from .collect import ENDPOINT, USER_AGENT

QUERY = '''SELECT ?item ?itemLabel ?iso ?type ?typeLabel WHERE {
  VALUES ?item { %s }
  OPTIONAL { ?item wdt:P297 ?iso . }
  OPTIONAL { ?item wdt:P31 ?type . }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en,zh". }
}'''
HISTORICAL = ('historical country', 'former country', 'historical region', 'empire', 'duchy',
              'protectorate', 'colony', 'historical state')
REGION = ('province', 'region', 'territory', 'county', 'district', 'canton', 'prefecture',
          'u.s. state', 'state of the united states', 'state of ')


def classify(labels, iso):
    """按 P31 类型名判定地点类别，顺序体现优先级：电影节 > 城市 > 历史政体 > 国家 > 地区。"""
    names = {label.lower() for label in labels if label}
    if any('film festival' in name for name in names):
        return 'film_festival'
    if 'q515' in names or any('city' in name or 'municipality' in name for name in names):
        return 'city'
    if any(word in name for name in names for word in HISTORICAL):
        return 'historical_state'
    if iso or any('country' in name or 'sovereign state' in name for name in names):
        return 'country'
    if any(word in name for name in names for word in REGION):
        return 'region'
    return 'other'


def resolve(qids, cache_path, offline=False):
    """返回 qid → {label, iso, types, location_type}；结果写入 cache_path 供离线复算。"""
    cache_path = Path(cache_path)
    cache = json.loads(cache_path.read_text(encoding='utf-8')) if cache_path.exists() else {}
    missing = sorted(set(qids) - set(cache))
    if missing and offline:
        raise RuntimeError(f'离线模式缺少 {len(missing)} 个地点实体的缓存：{cache_path}')
    for start in range(0, len(missing), 60):
        chunk = missing[start:start + 60]
        query = QUERY % ' '.join(f'wd:{qid}' for qid in chunk)
        data = urllib.parse.urlencode({'query': query, 'format': 'json'}).encode()
        request = urllib.request.Request(ENDPOINT, data=data, headers={
            'User-Agent': USER_AGENT, 'Accept': 'application/sparql-results+json',
            'Content-Type': 'application/x-www-form-urlencoded'})
        with urllib.request.urlopen(request, timeout=180) as response:
            payload = json.load(response)
        grouped = {}
        for binding in payload['results']['bindings']:
            qid = binding['item']['value'].rsplit('/', 1)[-1]
            entry = grouped.setdefault(qid, dict(label=binding.get('itemLabel', {}).get('value'),
                                                 iso=None, types=[]))
            if binding.get('iso'):
                entry['iso'] = binding['iso']['value']
            kind = binding.get('type', {}).get('value', '').rsplit('/', 1)[-1]
            label = binding.get('typeLabel', {}).get('value')
            if kind and kind not in entry['types']:
                entry['types'].append(kind)
            if label and label not in entry['types']:
                entry['types'].append(label)
        for qid in chunk:
            entry = grouped.get(qid, dict(label=None, iso=None, types=[]))
            entry['location_type'] = classify(entry['types'], entry['iso'])
            cache[qid] = entry
    if missing:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    return cache