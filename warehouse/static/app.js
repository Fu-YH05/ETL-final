const federation = location.pathname === '/federation';
const api = federation ? '/api/federation' : '/api';
document.querySelector('nav a[href="' + location.pathname + '"]')?.setAttribute('aria-current', 'page');
if (federation) {
  document.getElementById('strategy').hidden = false;
  document.getElementById('workload-title').textContent = '多数据库协作';
}
const byId = (id) => document.getElementById(id);
const engines = {federated: '多库', python: 'Python', postgres: 'PostgreSQL', spark: 'Spark SQL', neo4j: 'Neo4j'};
const profiles = {serial: '串行', parallel: '并行', baseline: '基线', optimized: '优化'};
const columns = {
  depth: '合作距离', positive_pct: '高分率 (%)', collaborations: '合作总数', shared: '共同演员数',
  same_director: '共同导演', similarity: '类型重合度', recommendation: '推荐指数',
  films_a: 'A 参演数', films_b: 'B 参演数', qualified: '入选电影数',
  movie_id: '电影 ID', title: '片名', product_id: 'ASIN', media_format: '载体', crawl_status: '采集状态',
  release_year: '上映年', publication_date: '商品发售日', publication_precision: '发售日精度',
  release_month: '上映月', release_weekday: '上映星期（周一为 1）', release_quarter: '上映季度',
  date_precision: '日期精度', comparison: '日期关系',
  selection_rows: '口径选择记录数', movies_with_events: '有上映事件的电影数',
  movies_without_events: '无上映事件的电影数',
  movie_count: '电影数', edition_count: '版本数',
  activity_year: '评论年', activity_month: '评论月',
  observed_pages: '有证据的 Amazon 商品页', evidence_url: '外部复核来源页',
  extra_pages: '首个已采集网页之外的网页数（无证据时为空）', genre: '类型', classification: '商品分类',
  review_count: '逻辑评论数', raw_review_count: '原始评论数', product_count: '商品数', positive_count: '高分评论数',
  body_scored_count: '已评分正文数', body_positive_count: '正面正文数',
  avg_score_hundredths: '平均星级', person_id: '人物 ID', person_name: '人物姓名', directed: '执导数', acted: '参演数',
  starred: '主演数', person_a: '人物 A ID', name_a: '人物 A', person_b: '人物 B ID', name_b: '人物 B',
  person_c: '人物 C ID', name_c: '人物 C', named_products: '标题命中商品数', linked_editions: '已关联版本数',
};
let catalog = [];
let currentResults = [];

function element(tag, value = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = value;
  node.className = className;
  return node;
}

function changeQuery() {
  const query = catalog.find((item) => item.id === byId('query').value);
  byId('note').textContent = query.note;
  byId('parameters').replaceChildren(...query.fields.map((field) => {
    const label = element('label', field.label);
    const input = element('input');
    input.name = field.id;
    input.value = field.default ?? '';
    if (field.min !== null) {
      input.type = 'number';
      input.min = field.min;
      input.max = field.max;
      input.required = field.default !== null;
    } else {
      input.maxLength = 200;
      input.required = Boolean(field.required);
    }
    label.append(input);
    return label;
  }));
}

function labelFor(result) {
  if (result.profile === 'parallel' && result.stages?.every(s => !s.parallel_group)) {
    return '多库 · 依赖顺序执行';
  }
  return [engines[result.engine], profiles[result.profile]].filter(Boolean).join(' · ');
}

function svgNode(tag, attrs, value = '') {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, val] of Object.entries(attrs)) node.setAttribute(key, val);
  node.textContent = value;
  return node;
}

function drawTrend(panel, rows) {
  const actors = new Map(rows.map(r => [r.person_id, r.person_name]));
  const picker = element('select');
  picker.setAttribute('aria-label', '查看演员年度评分');
  for (const [id, name] of actors) picker.add(new Option(name, id));
  const chart = svgNode('svg', {viewBox: '0 0 820 230', role: 'img', 'aria-label': '按上映年统计平均星级'});
  panel.append(element('h3', '平均星级随上映年变化'), picker, chart);
  function draw() {
    chart.replaceChildren();
    const points = rows.filter(r => r.person_id === picker.value && r.avg_score_hundredths != null);
    if (!points.length) {
      chart.append(svgNode('text', {x: 40, y: 100}, '没有有效评分'));
      return;
    }
    const first = points[0].release_year;
    const last = points[points.length - 1].release_year;
    const x = year => first === last ? 410 : 50 + (year - first) * 730 / (last - first);
    const y = stars => 195 - stars * 35;
    for (let i = 0; i <= 5; i++) {
      chart.append(svgNode('line', {x1: 50, x2: 780, y1: y(i), y2: y(i), stroke: '#dae5eb'}),
        svgNode('text', {x: 24, y: y(i) + 4}, i));
    }
    const path = points.map(r => [x(r.release_year), y(r.avg_score_hundredths / 100)].join(','));
    chart.append(svgNode('polyline', {points: path.join(' '), stroke: '#087769', 'stroke-width': 2, fill: 'none'}));
    let previous = -100;
    for (const r of points) {
      const cx = x(r.release_year);
      const dot = svgNode('circle', {cx, cy: y(r.avg_score_hundredths / 100), r: 5, fill: '#087769'});
      dot.append(svgNode('title', {}, `${r.release_year} 年 · ${r.avg_score_hundredths / 100} 星 · ${r.review_count} 条评论`));
      chart.append(dot);
      if (cx - previous > 50) {
        chart.append(svgNode('text', {x: cx, y: 219, 'text-anchor': 'middle'}, r.release_year));
        previous = cx;
      }
    }
  }
  picker.onchange = draw;
  draw();
}

function drawNetwork(panel, rows) {
  const people = new Map();
  for (const row of rows) {
    people.set(row.person_a, row.name_a);
    people.set(row.person_b, row.name_b);
  }
  const picker = element('select');
  picker.setAttribute('aria-label', '切换中心演员');
  for (const [id, name] of people) picker.add(new Option(name, id));
  const chart = svgNode('svg', {role: 'img', 'aria-label': '演员及合作伙伴'});
  panel.append(element('h3', '高口碑电影合作网络'), picker,
    element('p', '展示排名结果中该演员合作最多的 12 位伙伴，连线越粗表示共同作品越多。', 'muted'), chart);
  function draw() {
    const key = picker.value;
    const edges = rows.filter(r => r.person_a === key || r.person_b === key).slice(0, 12);
    const height = Math.max(155, edges.length * 36 + 30);
    chart.setAttribute('viewBox', '0 0 820 ' + height);
    chart.replaceChildren();
    const center = height / 2;
    chart.append(svgNode('text', {x: 255, y: center + 4, 'text-anchor': 'end'}, people.get(key)));
    edges.forEach((r, i) => {
      const other = r.person_a === key ? r.person_b : r.person_a;
      const y = (i + 1) * height / (edges.length + 1);
      chart.append(svgNode('line', {x1: 280, y1: center, x2: 485, y2: y,
        stroke: '#70afaa', 'stroke-width': 1 + 6 * r.movie_count / edges[0].movie_count}),
        svgNode('circle', {cx: 485, cy: y, r: 6, fill: '#087769'}),
        svgNode('text', {x: 502, y: y + 4}, people.get(other) + ' · ' + r.movie_count + ' 部'));
    });
    chart.append(svgNode('circle', {cx: 280, cy: center, r: 12, fill: '#132839'}));
  }
  picker.onchange = draw;
  draw();
}

function formatted(key, row, empty = '—') {
  const value = row[key];
  if (key === 'extra_pages' && value === null) return '暂无有效证据';
  if (value === null || value === undefined) return empty;
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (key === 'avg_score_hundredths') return (value / 100).toFixed(2);
  if (key === 'publication_date') {
    if (row.publication_precision === 'year') return String(value).slice(0, 4);
    if (row.publication_precision === 'month') return String(value).slice(0, 7);
  }
  return String(value);
}

function renderRows() {
  const result = currentResults[Number(byId('result-source').value)];
  const insight = byId('insight');
  insight.replaceChildren();
  byId('statement').textContent = result.statement || '当前来源未返回可在界面展示的语句。';
  byId('statement').hidden = true;
  byId('toggle-statement').textContent = '查看实际执行语句';
  if (federation && result.rows.length && result.rows[0].collaborations != null) drawTrend(insight, result.rows);
  if (federation && result.rows.length && result.rows[0].qualified != null) drawNetwork(insight, result.rows);
  insight.hidden = !insight.childElementCount;
  if (!result.rows.length) {
    byId('rows').replaceChildren(element('p', '当前条件匹配 0 行。', 'muted'));
    return;
  }
  const keys = Object.keys(result.rows[0]);
  const table = element('table');
  const header = table.createTHead().insertRow();
  header.append(...keys.map((key) => {
    const title = element('th', columns[key] ?? key);
    title.scope = 'col';
    return title;
  }));
  const body = table.createTBody();
  for (const row of result.rows) {
    const record = body.insertRow();
    for (const key of keys) record.append(element('td', formatted(key, row)));
  }
  byId('rows').replaceChildren(table);
}

function timingTable(results) {
  const table = element('table');
  const header = table.createTHead().insertRow();
  ['引擎 · 模式', '中位数 (ms)', '均值 (ms)', '标准差 (ms)', '返回行数', '状态'].forEach((title) => {
    const cell = element('th', title);
    cell.scope = 'col';
    header.append(cell);
  });
  const body = table.createTBody();
  for (const result of results) {
    const row = body.insertRow();
    row.append(element('td', labelFor(result)));
    if (result.error) {
      const cell = element('td', result.error, 'error');
      cell.colSpan = 5;
      row.append(cell);
      continue;
    }
    const samples = result.samples_ms || [];
    const average = samples.length ? samples.reduce((sum, value) => sum + value, 0) / samples.length : 0;
    const variance = samples.length
      ? samples.reduce((sum, value) => sum + (value - average) ** 2, 0) / samples.length : 0;
    row.append(element('td', result.median_ms.toFixed(3)),
      element('td', average.toFixed(3)),
      element('td', Math.sqrt(variance).toFixed(3)),
      element('td', String(result.row_count)),
      element('td', '正常'));
  }
  return table;
}

function showStages(results) {
  const panel = byId('stages');
  const runs = results.filter((item) => item.stages?.length);
  panel.hidden = !runs.length;
  if (!runs.length) return;
  panel.replaceChildren(element('h2', '协作执行时间线'),
    element('p', '起点和耗时取各阶段中位数。输入为上游行数之和，中间结果大小按预热时的 JSON 估算，不代表网络流量。', 'muted'));
  const scale = Math.max(1, ...runs.flatMap(r => r.stages.map(s => s.start_ms + s.elapsed_ms)));
  for (const run of runs) {
    const title = [labelFor(run)];
    if (run.profile === 'parallel' && !run.stages.some(s => s.parallel_group)) {
      title.push('无可并行阶段');
    }
    if (run.speedup != null) title.push(`相对最快单库 ${run.speedup.toFixed(2)}×`);
    if (run.serial_speedup != null) title.push(`相对串行 ${run.serial_speedup.toFixed(2)}×`);
    if (run.samples_ms?.length === 1 && (run.speedup != null || run.serial_speedup != null)) {
      title.push('单轮样本，仅供排查，不作性能结论');
    }
    panel.append(element('h3', title.join('　')));
    const scroll = element('div', '', 'table-scroll');
    const table = element('table');
    table.createTHead().insertRow().append(...['任务', '引擎', '依赖', '上游行数', '输出行数',
      '中间结果', '时间线', '耗时 (ms)'].map(v => element('th', v)));
    const body = table.createTBody();
    for (const stage of run.stages) {
      const row = body.insertRow();
      const track = element('div', '', 'track');
      const bar = element('div', '', 'bar ' + run.profile);
      bar.style.marginLeft = 100 * stage.start_ms / scale + '%';
      bar.style.width = 100 * stage.elapsed_ms / scale + '%';
      bar.title = `开始于 ${stage.start_ms.toFixed(2)} ms`;
      track.append(bar);
      const cell = element('td');
      cell.append(track);
      row.append(element('td', stage.stage), element('td', engines[stage.engine]),
        element('td', stage.needs.join('、') || '—'), element('td', stage.needs.length ? stage.input_rows : '—'),
        element('td', stage.output_rows), element('td', stage.payload_bytes == null ? '—'
          : (stage.payload_bytes / 1024).toFixed(2) + ' KiB'), cell, element('td', stage.elapsed_ms.toFixed(3)));
    }
    scroll.append(table);
    panel.append(scroll);
  }
}

function render(data) {
  currentResults = data.results.filter((result) => !result.error);
  if (federation) showStages(currentResults);
  const max = Math.max(1, ...currentResults.map((result) => result.median_ms));
  byId('chart').replaceChildren(...data.results.map((result) => {
    const row = element('div', '', 'bar-row');
    row.append(element('span', labelFor(result)));
    if (result.error) {
      row.append(element('span', result.error, 'error'));
    } else {
      const track = element('div', '', 'track');
      const bar = element('div', '', `bar ${result.profile}`);
      bar.style.width = `${100 * result.median_ms / max}%`;
      bar.title = `采样（毫秒） ${result.samples_ms.map((value) => value.toFixed(3)).join(' / ')}`;
      track.append(bar);
      row.append(track, element('span', `${result.median_ms.toFixed(3)} ms`, 'time'));
    }
    return row;
  }));
  const consistency = byId('consistency');
  consistency.textContent = data.consistent === false ? '查询结果不一致，请从下方切换引擎核对结果。'
    : !data.complete ? '部分执行失败，无法完整比对。'
    : federation && currentResults.every(item => item.row_count === 0) ? '没有匹配结果，请更换条件后再验证。'
    : data.consistent === null ? '仅执行一种策略，未进行跨策略比对。'
    : federation ? `已完成 ${currentResults.length} 组查询，结果及顺序一致。`
    : '三种引擎均已完成，六组结果一致。';
  if (data.repeats === 1) consistency.textContent += ' 当前只有 1 轮计时，不能据此判断性能或并行收益。';
  consistency.classList.toggle('error', data.consistent === false);
  byId('timing-table').replaceChildren(timingTable(data.results));
  byId('timing').hidden = false;
  byId('results').hidden = currentResults.length === 0;
  if (currentResults.length) {
    byId('result-source').replaceChildren(...currentResults.map((result, index) => {
      const option = element('option', `${labelFor(result)} · ${result.row_count} 行`);
      option.value = index;
      return option;
    }));
    renderRows();
  }
}

function renderPlan(payload) {
  const panel = byId('plan');
  panel.replaceChildren(element('h2', '执行计划'),
    element('p', (payload.summary || '') + '　（计划采集会额外执行一次分析查询，不计入上方计时）', 'muted'));
  for (const [key, label] of Object.entries(engines)) {
    if (key === 'federated' || key === 'python') continue;
    panel.append(element('h3', label));
    const entry = payload.engines?.[key];
    const error = payload.errors?.[key];
    if (error || !entry) {
      panel.append(element('p', error || '未返回执行计划', 'error'));
      continue;
    }
    panel.append(element('p', entry.method, 'muted'), element('pre', entry.text, 'statement'));
  }
  panel.hidden = false;
}

byId('query').addEventListener('change', changeQuery);
byId('result-source').addEventListener('change', renderRows);

function exportCsv() {
  const result = currentResults[Number(byId('result-source').value)];
  if (!result || !result.rows.length) return;
  const keys = Object.keys(result.rows[0]);
  const escape = (value) => {
    const text = value === null || value === undefined ? '' : String(value);
    const safe = /^[=+\-@]/.test(text) ? "'" + text : text;
    return /[",\n]/.test(safe) ? '"' + safe.replaceAll('"', '""') + '"' : safe;
  };
  const lines = [keys.map((key) => escape(columns[key] ?? key)).join(',')];
  for (const row of result.rows) lines.push(keys.map((key) => escape(formatted(key, row, ''))).join(','));
  const blob = new Blob(['\ufeff' + lines.join('\r\n')], {type: 'text/csv;charset=utf-8'});
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `query-${byId('query').value}-${result.engine}-${result.profile}.csv`;
  link.click();
  URL.revokeObjectURL(link.href);
}

byId('toggle-statement').addEventListener('click', () => {
  const statement = byId('statement');
  statement.hidden = !statement.hidden;
  byId('toggle-statement').textContent = statement.hidden ? '查看实际执行语句' : '收起实际执行语句';
});
byId('copy-statement').addEventListener('click', async () => {
  const button = byId('copy-statement');
  try {
    await navigator.clipboard.writeText(byId('statement').textContent);
    button.textContent = '已复制';
  } catch (error) {
    button.textContent = '复制失败，请手动选择';
  }
  setTimeout(() => { button.textContent = '复制语句'; }, 1500);
});
byId('export-csv').addEventListener('click', exportCsv);
if (federation) byId('show-plan').hidden = true;
byId('show-plan').addEventListener('click', async () => {
  const button = byId('show-plan');
  const status = byId('status');
  const parameters = Object.fromEntries(new FormData(byId('query-form')));
  button.disabled = true;
  status.textContent = '正在采集三引擎执行计划，会额外执行一次分析查询…';
  status.classList.remove('error');
  try {
    const response = await fetch(api + '/plan', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({query: byId('query').value, parameters}),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    renderPlan(data);
    status.textContent = '';
  } catch (error) {
    status.textContent = error.message;
    status.classList.add('error');
  } finally {
    button.disabled = false;
  }
});
byId('query-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const status = byId('status');
  status.textContent = '正在预热并执行计时查询…';
  status.classList.remove('error');
  byId('stages').hidden = true;
  byId('timing').hidden = true;
  byId('results').hidden = true;
  byId('plan').hidden = true;
  byId('run').disabled = true;
  byId('query').disabled = byId('mode').disabled = true;
  const parameters = Object.fromEntries(new FormData(event.currentTarget));
  try {
    const response = await fetch(api + '/run', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({mode: federation ? byId('mode').value : undefined, query: byId('query').value, repeats: Number(byId('repeats').value), parameters}),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    render(data);
    status.textContent = '';
  } catch (error) {
    status.textContent = error.message;
    status.classList.add('error');
  } finally {
    byId('query').disabled = byId('mode').disabled = false;
    byId('run').disabled = false;
  }
});

async function init() {
  try {
    const response = await fetch(api + '/catalog');
    if (!response.ok) throw new Error('查询目录不可用');
    const data = await response.json();
    catalog = data.queries;
    byId('snapshot').textContent = `快照 ${data.snapshot}`;
    byId('query').replaceChildren(...catalog.map((query) => {
      const option = element('option', query.title);
      option.value = query.id;
      return option;
    }));
    changeQuery();
    byId('run').disabled = false;
    const healthNode = document.createElement('span');
    healthNode.id = 'health';
    healthNode.className = 'muted';
    byId('snapshot').after(healthNode);
    fetch('/api/health').then((response) => response.json()).then((report) => {
      const broken = Object.entries(report.checks || {}).filter(([, value]) => !value.ok).map(([name]) => name);
      healthNode.textContent = report.status === 'ok' ? '服务正常' : '部分服务异常';
      healthNode.title = broken.length ? '异常：' + broken.join('、') : '全部服务可用';
      if (broken.length) healthNode.classList.add('error');
    }).catch(() => { healthNode.textContent = '健康检查不可用'; });
  } catch (error) {
    byId('status').textContent = error.message;
  }
}

init();
