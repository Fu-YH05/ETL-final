"""Prepare assignments and import returned blind-review workbooks."""
import argparse
import json
import random
from pathlib import Path
from zipfile import ZipFile
from xml.etree import ElementTree as ET
from . import audit

ROOT = Path('data/reports')
TASKS = ('classification', 'sentiment')
NAMES = ('商品分类', '评论情感')


def assignments():
    result = {person: [] for person in 'ABC'}
    for task in TASKS:
        rows = audit.read_csv(ROOT / f'{task}-audit-v4.csv')
        ids = {r['sample_id'] for r in rows}
        keys = audit.read_csv(ROOT / f'{task}-audit-v4-key.csv')
        if len(ids) != len(rows) or ids != {r['sample_id'] for r in keys}:
            raise ValueError('样本与答案键不匹配')
        rng = random.Random(f'{audit.SEED}-{task}')
        rng.shuffle(rows)
        # Rotate the extra record between A and B.
        groups = [rows[i::3] for i in range(3)]
        if task == 'sentiment':
            groups = groups[2:] + groups[:2]
        for i, person in enumerate('ABC'):
            data = groups[i] + groups[(i+1)%3][:30]
            rng.shuffle(data)
            out = []
            for r in data:
                if task == 'classification':
                    title = ' '.join(filter(None, [r['product_id'],r['title_raw'],r['media_format']]))
                    evidence = '；'.join(x for x in r['evidence'].split('；')
                                        if not x.startswith(('IMDb 类型','匹配置信度')))
                else:
                    title, evidence = r['movie_title'], r['review_text']
                out.append([r['sample_id'],title,evidence])
            result[person].append(out)
    return result


def records(book, index):
    with ZipFile(book) as z:
        ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
        def strings(node):
            return ''.join(t.text or '' for t in node.iter(ns+'t'))
        shared = [strings(si) for si in ET.fromstring(z.read('xl/sharedStrings.xml'))] if 'xl/sharedStrings.xml' in z.namelist() else []
        root = ET.fromstring(z.read(f'xl/worksheets/sheet{index+1}.xml'))
        for row in root.iter(ns+'row'):
            if int(row.get('r')) < 4:
                continue
            cells = {}
            for cell in row.findall(ns+'c'):
                col = cell.get('r').rstrip('0123456789')
                if col not in ('A','B','C','D','E','F'):
                    continue
                if cell.find(ns+'f') is not None:
                    raise ValueError('标注区不能使用公式')
                val = cell.findtext(ns+'v') or ''
                if cell.get('t') == 's':
                    val = shared[int(val)]
                elif cell.get('t') == 'inlineStr':
                    val = strings(cell)
                cells[col] = val
            if any(cells.values()):
                yield [cells.get(c,'') for c in 'ABCDEF']


def collect(folder, output, check=False):
    output.mkdir(parents=True, exist_ok=False)
    jobs = assignments()
    for index,task in enumerate(TASKS):
        paths = []
        allowed = (audit.CLASS_LABELS,audit.SENTIMENT_LABELS)[index]
        for person, sheets in jobs.items():
            expected = {r[0]:r for r in sheets[index]}
            labels = []
            for key,title,body,label,confidence,note in records(folder/f'blind-{person}.xlsx',index):
                if expected.pop(key,None) != [key,title,body]:
                    raise ValueError(f'{task} {person} 编号或原文不匹配 {key}')
                if check:
                    if label or confidence or note:
                        raise ValueError('模板已有填写内容')
                elif label not in allowed or confidence not in ('high','medium','low'):
                    raise ValueError(f'{task} {person} 缺少或非法标注 {key}')
                labels.append(dict(sample_id=key,human_label=label,human_confidence=confidence,
                                   notes=note,labeler=person,adjudication=''))
            if expected:
                raise ValueError(f'{person} 缺少样本 {list(expected)}')
            path = output / f'{task}-{person}.csv'
            audit.write_csv(path,list(labels[0]),labels)
            paths.append(path)
        scorer = (audit.score_classification,audit.score_sentiment)[index]
        report = scorer(paths,ROOT/f'{task}-audit-v4-key.csv')
        if not check:
            audit.write_csv(output/f'{task}-adjudication.csv',['sample_id','adjudication','notes','labeler'],
                            [dict(sample_id=k) for k in report['conflicts']])
        (output/f'{task}.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
        print(task, report['samples'],report['labeled'],len(report['conflicts']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['prepare','check','collect'])
    parser.add_argument('folder',type=Path)
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    if args.action=='prepare':
        args.folder.mkdir(parents=True,exist_ok=True)
        (args.folder/'jobs.json').write_text(json.dumps(assignments(),ensure_ascii=False),encoding='utf8')
    elif args.output:
        collect(args.folder,args.output,args.action=='check')
    else:
        parser.error('需提供 --output 新目录')
