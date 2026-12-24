import re

from ..queries import FIELDS as BASE_FIELDS
from . import network, popular, quality, recommend, trend


FILTERS = ('start', 'end', 'genre')
FIELDS = {
    **BASE_FIELDS,
    'start': ('起始上映年', 1888, 2200, None),
    'end': ('截止上映年', 1888, 2200, None),
    'depth': ('最短合作距离', 1, 3, 2),
    'threshold': ('评论数须高于', 0, 100000000, 1000),
    'minimum': ('均分须高于（10 代表一星）', 0, 50, 40),
    'seed': ('完整片名或电影 ID', None, None, ''),
    'limit': ('返回前 N 项', 1, 500, 10),
}
QUERIES = {
    'popular_cast': ('热门演员组合', (*FILTERS, 'size', 'limit'), popular.PLAN,
                     '按共同电影的累计评论数排名。支持与三个单库的基线和优化查询对照。'),
    'actor_network': ('多跳演员合作', ('actor', 'depth', *FILTERS, 'limit'), network.PLAN,
                      '先在完整合作网络中计算最短距离，再按年份和类型筛选参演作品。'),
    'recommendation': ('相似电影推荐', ('seed', 'limit'), recommend.PLAN,
                       '演员重合 35%、共同导演 20%、类型重合 15%、评分 20%、评论热度 10%。'),
    'director_trend': ('导演合作演员口碑趋势', ('director', *FILTERS, 'limit'), trend.PLAN,
                       '取合作电影最多的前 N 位演员，按上映年统计。高分率按有效评分中至少四星的占比计算。'),
    'quality_network': ('高口碑电影合作网络', ('threshold', 'minimum', *FILTERS, 'limit'), quality.PLAN,
                        '按共同参演高口碑电影的数量对演员组合排名，个人电影数覆盖全部入选影片。'),
}


def catalog():
    return [dict(id=key, title=title, note=note, fields=[
        dict(id=k, label=FIELDS[k][0], min=FIELDS[k][1], max=FIELDS[k][2],
             default=FIELDS[k][3], required=k not in ('start', 'end', 'genre'))
        for k in fields]) for key, (title, fields, _, note) in QUERIES.items()]


def parameters(query, supplied):
    if query not in QUERIES or not isinstance(supplied, dict):
        raise ValueError('协作查询或参数格式无效')
    fields = QUERIES[query][1]
    if supplied.keys() - set(fields):
        raise ValueError('包含未知参数')
    result = {}
    for key in fields:
        label, low, high, default = FIELDS[key]
        value = supplied.get(key, default)
        if low is None:
            if not isinstance(value, str) or len(value) > 200 or (not value.strip() and key != 'genre'):
                raise ValueError(f'请填写{label}（最多 200 字）')
            value = value.strip()
        elif default is None and value in (None, ''):
            value = None
        elif not re.fullmatch('[0-9]{1,9}', str(value)) or not low <= int(value) <= high:
            raise ValueError(f'{label}须为 {low} 至 {high} 之间的整数')
        else:
            value = int(value)
        result[key] = value
    if result.get('start') and result.get('end') and result['start'] > result['end']:
        raise ValueError('起始上映年不能晚于截止上映年')
    return result
