"""电影上映日期证据：采集、规范化、口径选择与质量检查。"""

RULE_VERSION = 'release-normalize-v3'
US = 'Q30'
PRECISIONS = ('day', 'month', 'year', 'decade')
RULES = ('verified_us_wide', 'us_release_day', 'earliest_known_day',
         'month_only', 'year_only', 'decade_only', 'no_event')
# 统计默认口径的优先级，越靠前越优先。
PRIMARY_ORDER = ('verified_us_wide', 'us_release_day', 'earliest_known_day',
                 'month_only', 'year_only', 'decade_only')
CONFIDENCE = {'day': 0.9, 'month': 0.7, 'year': 0.6, 'decade': 0.4}