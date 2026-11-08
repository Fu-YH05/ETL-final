"""Local, source-only annotation UI for the movie/person evaluation CSVs.

The server binds to localhost by default, never sends model scores to the
browser, and writes annotations back atomically after creating a session
backup.  It intentionally uses only Python's standard library.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import webbrowser
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


ROOT = Path(__file__).resolve().parents[1]
LABELS = {"match", "not_match", "uncertain"}
ANNOTATION_FIELDS = ("gold_label", "annotator", "annotation_rationale")
VISIBLE_FIELDS = {
    "movie": (
        "evaluation_id", "asin", "amazon_title", "candidate_tconst",
        "candidate_title", "candidate_year", "candidate_type",
    ),
    "person": (
        "evaluation_id", "asin", "amazon_title", "role", "amazon_raw_name",
        "candidate_nconst", "candidate_name", "candidate_profession",
        "candidate_birth_year",
    ),
}


@dataclass(frozen=True)
class DatasetSpec:
    key: str
    label: str
    kind: str
    relative_path: str


DATASETS = {
    spec.key: spec
    for spec in (
        DatasetSpec("calibration_movie", "电影校准（10 条）", "movie", "data/evaluation/calibration_movie_v1.csv"),
        DatasetSpec("calibration_person", "人物校准（10 条）", "person", "data/evaluation/calibration_person_v1.csv"),
        DatasetSpec("formal_movie", "电影正式集（100 对）", "movie", "data/evaluation/movie_pairs_v1.csv"),
        DatasetSpec("formal_person", "人物正式集（100 对）", "person", "data/evaluation/person_pairs_v1.csv"),
        DatasetSpec("round2_calibration_movie", "第二轮电影校准（10 条）", "movie", "data/evaluation/round2/calibration_movie_v1.csv"),
        DatasetSpec("round2_calibration_person", "第二轮人物校准（10 条）", "person", "data/evaluation/round2/calibration_person_v1.csv"),
        DatasetSpec("round2_formal_movie", "第二轮电影复标（10 条）", "movie", "data/evaluation/round2/formal_movie_v1.csv"),
        DatasetSpec("round2_formal_person", "第二轮人物复标（10 条）", "person", "data/evaluation/round2/formal_person_v1.csv"),
        DatasetSpec("delayed_calibration_movie", "延迟复核：电影校准（10 条）", "movie", "data/evaluation/round2_delayed/calibration_movie_v1.csv"),
        DatasetSpec("delayed_calibration_person", "延迟复核：人物校准（10 条）", "person", "data/evaluation/round2_delayed/calibration_person_v1.csv"),
        DatasetSpec("delayed_formal_movie", "延迟复核：电影正式（10 条）", "movie", "data/evaluation/round2_delayed/formal_movie_v1.csv"),
        DatasetSpec("delayed_formal_person", "延迟复核：人物正式（10 条）", "person", "data/evaluation/round2_delayed/formal_person_v1.csv"),
    )
}


def clean_amazon_search_title(title: str) -> str:
    """Remove carrier-only wording while preserving edition/bundle semantics."""
    value = str(title or "").strip()
    carrier = r"(?:vhs|dvd|blu[ -]?ray|4k\s*(?:uhd)?|uhd|laserdisc)"
    value = re.sub(rf"\[\s*{carrier}(?:\s*[/,+-]\s*{carrier})*\s*\]", " ", value, flags=re.I)
    value = re.sub(rf"\(\s*{carrier}(?:\s*[/,+-]\s*{carrier})*\s*\)", " ", value, flags=re.I)
    value = re.sub(rf"\s*[-–—:]?\s*{carrier}\s*$", "", value, flags=re.I)
    return re.sub(r"\s+", " ", value).strip(" -–—:") or str(title or "").strip()


class AnnotationError(ValueError):
    pass


class AnnotationStore:
    def __init__(self, root: Path = ROOT):
        self.root = Path(root)
        self.lock = threading.RLock()
        self._backed_up: set[str] = set()
        self.session_id = time.strftime("%Y%m%d-%H%M%S")

    def path_for(self, dataset: str) -> Path:
        try:
            spec = DATASETS[dataset]
        except KeyError as exc:
            raise AnnotationError(f"未知数据集：{dataset}") from exc
        return self.root / spec.relative_path

    def read(self, dataset: str) -> tuple[list[str], list[dict[str, str]]]:
        path = self.path_for(dataset)
        if not path.exists():
            raise AnnotationError(f"找不到文件：{path}")
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fieldnames = list(reader.fieldnames or [])
            rows = [dict(row) for row in reader]
        missing = [name for name in ANNOTATION_FIELDS if name not in fieldnames]
        if missing:
            raise AnnotationError(f"{path.name} 缺少标注列：{', '.join(missing)}")
        return fieldnames, rows

    def public_payload(self, dataset: str) -> dict:
        spec = DATASETS.get(dataset)
        if not spec:
            raise AnnotationError(f"未知数据集：{dataset}")
        _, rows = self.read(dataset)
        allowed = VISIBLE_FIELDS[spec.kind] + ANNOTATION_FIELDS
        public_rows = []
        for row in rows:
            public_row = {key: row.get(key, "") for key in allowed}
            public_row["amazon_search_title"] = clean_amazon_search_title(row.get("amazon_title", ""))
            public_rows.append(public_row)
        return {
            "key": dataset,
            "label": spec.label,
            "kind": spec.kind,
            "rows": public_rows,
            "total": len(public_rows),
            "completed": sum(bool(row.get("gold_label", "").strip()) for row in rows),
        }

    def summaries(self) -> list[dict]:
        result = []
        for key, spec in DATASETS.items():
            _, rows = self.read(key)
            result.append({
                "key": key,
                "label": spec.label,
                "kind": spec.kind,
                "total": len(rows),
                "completed": sum(bool(row.get("gold_label", "").strip()) for row in rows),
            })
        return result

    def update(self, dataset: str, index: int, evaluation_id: str, label: str,
               annotator: str, rationale: str) -> dict:
        label = label.strip().lower()
        annotator = annotator.strip()
        rationale = rationale.strip()
        if label not in LABELS:
            raise AnnotationError("标签只能是 match、not_match 或 uncertain")
        if not annotator:
            raise AnnotationError("请填写标注者姓名或缩写")
        if len(rationale) < 6:
            raise AnnotationError("请填写至少 6 个字符的判断理由")

        with self.lock:
            fieldnames, rows = self.read(dataset)
            if index < 0 or index >= len(rows):
                raise AnnotationError("行号已经变化，请刷新页面后重试")
            if rows[index].get("evaluation_id") != evaluation_id:
                raise AnnotationError("记录标识已经变化，请刷新页面后重试")
            self._backup_once(dataset)
            rows[index]["gold_label"] = label
            rows[index]["annotator"] = annotator
            rows[index]["annotation_rationale"] = rationale
            self._atomic_write(self.path_for(dataset), fieldnames, rows)
            return {
                "index": index,
                "evaluation_id": evaluation_id,
                "gold_label": label,
                "annotator": annotator,
                "annotation_rationale": rationale,
                "completed": sum(bool(row.get("gold_label", "").strip()) for row in rows),
                "total": len(rows),
            }

    def _backup_once(self, dataset: str) -> None:
        if dataset in self._backed_up:
            return
        source = self.path_for(dataset)
        backup_dir = source.parent / ".annotation_backups" / self.session_id
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, backup_dir / source.name)
        self._backed_up.add(dataset)

    @staticmethod
    def _atomic_write(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
        temp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", newline="", delete=False,
                dir=path.parent, prefix=f".{path.name}.", suffix=".tmp",
            ) as handle:
                temp_name = handle.name
                writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore", lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
        finally:
            if temp_name and os.path.exists(temp_name):
                os.unlink(temp_name)


HTML = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ETL 实体匹配人工标注</title>
<style>
:root{--bg:#f4f6f9;--card:#fff;--ink:#172033;--muted:#667085;--line:#d9deea;--blue:#3157d5;--green:#18864b;--red:#bf3232;--amber:#a56800}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:"Microsoft YaHei",system-ui,sans-serif}
header{height:64px;background:#15213d;color:#fff;display:flex;align-items:center;padding:0 28px;justify-content:space-between}
header h1{font-size:19px;margin:0}.layout{display:grid;grid-template-columns:270px minmax(0,1fr);min-height:calc(100vh - 64px)}
aside{background:#fff;border-right:1px solid var(--line);padding:20px 14px}.dataset{width:100%;text-align:left;border:1px solid transparent;background:transparent;border-radius:10px;padding:12px;margin:4px 0;cursor:pointer}.dataset:hover{background:#f2f5ff}.dataset.active{border-color:#9ab0ff;background:#edf1ff}.dataset b,.dataset small{display:block}.dataset small{color:var(--muted);margin-top:4px}
main{padding:26px;max-width:1150px;width:100%;margin:0 auto}.toolbar,.nav{display:flex;gap:10px;align-items:center;flex-wrap:wrap}.toolbar{justify-content:space-between;margin-bottom:14px}.progress{font-weight:700}.bar{height:8px;background:#dfe4ee;border-radius:9px;overflow:hidden;margin:10px 0 20px}.bar i{display:block;height:100%;background:var(--green);width:0}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:24px;box-shadow:0 6px 24px rgba(25,39,76,.06)}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:18px}.panel{border:1px solid var(--line);border-radius:12px;padding:18px;background:#fafbfe}.panel h2{font-size:15px;color:var(--muted);margin:0 0 14px}.field{margin:12px 0}.field label{display:block;font-size:12px;color:var(--muted);margin-bottom:4px}.field strong{font-size:18px;line-height:1.45;overflow-wrap:anywhere}.field span{overflow-wrap:anywhere}
.searchbox{border:1px solid #cbd6f6;background:#f6f8ff;border-radius:12px;padding:13px 15px;margin:16px 0}.searchbox b{display:block;margin-bottom:8px}.searchbox small{display:block;color:var(--muted);margin-top:8px;line-height:1.5}.links{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}.links a{color:var(--blue);text-decoration:none;border:1px solid #b9c7fa;border-radius:8px;padding:7px 10px;background:#fff;font-size:13px}.searchbox .links{margin:0}
.rule{background:#fff8e8;border-left:4px solid #e0a126;padding:11px 14px;margin:18px 0;font-size:14px;line-height:1.6}.formrow{display:grid;grid-template-columns:220px 1fr;gap:14px;margin-top:18px}input,textarea{width:100%;border:1px solid #bfc7d7;border-radius:9px;padding:11px;font:inherit}textarea{min-height:90px;resize:vertical}.labels{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:18px 0}.labelbtn{padding:14px;border:2px solid var(--line);background:#fff;border-radius:10px;font-weight:700;cursor:pointer}.labelbtn.selected[data-label=match]{border-color:var(--green);background:#eaf8f0;color:var(--green)}.labelbtn.selected[data-label=not_match]{border-color:var(--red);background:#fff0f0;color:var(--red)}.labelbtn.selected[data-label=uncertain]{border-color:var(--amber);background:#fff7e6;color:var(--amber)}
button{font:inherit}.primary,.secondary{border:0;border-radius:9px;padding:10px 15px;cursor:pointer}.primary{background:var(--blue);color:#fff;font-weight:700}.secondary{background:#e9edf5;color:var(--ink)}button:disabled{opacity:.45;cursor:not-allowed}.status{min-height:24px;margin-top:10px;color:var(--green)}.status.error{color:var(--red)}.kbd{font-size:12px;color:var(--muted)}
@media(max-width:780px){.layout{display:block}aside{border-right:0;border-bottom:1px solid var(--line)}.pair,.formrow{grid-template-columns:1fr}main{padding:14px}.labels{grid-template-columns:1fr}}
</style></head>
<body><header><h1>ETL 实体匹配人工标注</h1><span id="sessionHint">仅在本机运行 · 自动备份</span></header>
<div class="layout"><aside><div id="datasets"></div><hr style="border:0;border-top:1px solid var(--line);margin:18px 8px"><label><input id="pendingOnly" type="checkbox" style="width:auto"> 只浏览未标注项</label><p class="kbd">快捷键：1 / 2 / 3 选择标签，Ctrl + Enter 保存，← / → 切换。</p></aside>
<main><div class="toolbar"><div><b id="datasetTitle"></b><div id="position" class="kbd"></div></div><div class="nav"><button id="prev" class="secondary">← 上一条</button><button id="next" class="secondary">下一条 →</button></div></div><div class="progress" id="progressText"></div><div class="bar"><i id="progressBar"></i></div>
<section class="card"><div class="pair"><div class="panel" id="amazonPanel"><h2>Amazon 来源证据</h2></div><div class="panel" id="candidatePanel"><h2>IMDb 候选证据</h2></div></div><div class="searchbox"><b>Amazon 商品核对</b><div class="links" id="amazonLinks"></div><small>优先按 ASIN 精确检索；Amazon 商品页若出现验证页，就使用“跨地区精确查 ASIN”。只有 ASIN 没有结果时，才按清洗后的标题查发行版本。</small></div><div class="links" id="links"></div><div class="rule" id="rule"></div>
<div class="labels"><button class="labelbtn" data-label="match">1　match<br><small>确认同一实体</small></button><button class="labelbtn" data-label="not_match">2　not_match<br><small>有正面反证</small></button><button class="labelbtn" data-label="uncertain">3　uncertain<br><small>证据不足</small></button></div>
<div class="formrow"><div><label for="annotator">标注者姓名或缩写</label><input id="annotator" autocomplete="name"></div><div><label for="rationale">判断理由（必填）</label><textarea id="rationale" placeholder="写明核对的标题/年份，或 tconst、nconst、演职员关系及反证……"></textarea></div></div>
<div class="toolbar" style="margin-top:16px;margin-bottom:0"><span id="status" class="status"></span><button id="save" class="primary">保存并到下一条　Ctrl+Enter</button></div></section></main></div>
<script>
const TOKEN=__TOKEN__; let datasets=[], currentKey='', payload=null, index=0, selected='', dirty=false;
const $=id=>document.getElementById(id); const esc=s=>String(s??'');
async function api(url, options={}){options.headers={...(options.headers||{}),'X-Annotation-Token':TOKEN};const r=await fetch(url,options);const body=await r.json();if(!r.ok)throw new Error(body.error||'请求失败');return body}
function field(parent,label,value,big=false){const d=document.createElement('div');d.className='field';const l=document.createElement('label');l.textContent=label;const v=document.createElement(big?'strong':'span');v.textContent=value||'—';d.append(l,v);parent.append(d)}
function addLink(text,url,parent='links'){const a=document.createElement('a');a.textContent=text;a.href=url;a.target='_blank';a.rel='noopener noreferrer';$(parent).append(a)}
function visibleIndices(){if(!$('pendingOnly').checked)return payload.rows.map((_,i)=>i);return payload.rows.map((r,i)=>[r,i]).filter(([r])=>!r.gold_label).map(([,i])=>i)}
function move(delta){const ids=visibleIndices();if(!ids.length)return;let p=ids.indexOf(index);if(p<0)p=delta>0?-1:0;p=Math.max(0,Math.min(ids.length-1,p+delta));show(ids[p])}
function nextPending(){const p=payload.rows.findIndex((r,i)=>i>index&&!r.gold_label);if(p>=0)show(p);else move(1)}
function renderDatasets(){const box=$('datasets');box.textContent='';datasets.forEach(d=>{const b=document.createElement('button');b.className='dataset'+(d.key===currentKey?' active':'');b.innerHTML=`<b>${d.label}</b><small>${d.completed} / ${d.total} 已完成</small>`;b.onclick=()=>loadDataset(d.key);box.append(b)})}
async function refreshSummaries(){datasets=await api('/api/datasets');renderDatasets()}
async function loadDataset(key){if(dirty&&!confirm('当前修改尚未保存，确定切换吗？'))return;currentKey=key;payload=await api('/api/rows?dataset='+encodeURIComponent(key));await refreshSummaries();const saved=Number(localStorage.getItem('annotation-index-'+key));let first=payload.rows.findIndex(r=>!r.gold_label);show(Number.isInteger(saved)&&saved>=0&&saved<payload.rows.length?saved:(first>=0?first:0))}
function show(i){if(!payload||!payload.rows.length)return;index=Math.max(0,Math.min(payload.rows.length-1,i));localStorage.setItem('annotation-index-'+currentKey,index);const r=payload.rows[index];selected=r.gold_label||'';dirty=false;$('datasetTitle').textContent=payload.label;$('position').textContent=`第 ${index+1} / ${payload.total} 个候选对 · ID ${r.evaluation_id}`;$('progressText').textContent=`已标注 ${payload.completed} / ${payload.total}`;$('progressBar').style.width=(payload.completed/payload.total*100)+'%';
for(const id of ['amazonPanel','candidatePanel','amazonLinks','links'])$(id).replaceChildren();const ap=$('amazonPanel'),cp=$('candidatePanel');let h=document.createElement('h2');h.textContent='Amazon 来源证据';ap.append(h);h=document.createElement('h2');h.textContent='IMDb 候选证据';cp.append(h);field(ap,'ASIN',r.asin);field(ap,'商品标题',r.amazon_title,true);field(ap,'检索用标题（仅去除载体词）',r.amazon_search_title);
const asin=encodeURIComponent(r.asin),searchTitle=r.amazon_search_title||r.amazon_title;addLink('Amazon.com 商品页',`https://www.amazon.com/dp/${asin}`,'amazonLinks');addLink('Amazon 站内搜 ASIN',`https://www.amazon.com/s?k=${asin}&i=movies-tv`,'amazonLinks');addLink('跨地区精确查 ASIN',`https://www.google.com/search?q=${encodeURIComponent('"'+r.asin+'" (site:amazon.com OR site:amazon.co.uk OR site:amazon.de)')}`,'amazonLinks');addLink('Bing 精确查 ASIN',`https://www.bing.com/search?q=${encodeURIComponent('"'+r.asin+'" Amazon')}`,'amazonLinks');addLink('按清洗标题查发行版本',`https://www.google.com/search?q=${encodeURIComponent('"'+searchTitle+'" Amazon VHS DVD Blu-ray')}`,'amazonLinks');
if(payload.kind==='movie'){field(cp,'IMDb ID',r.candidate_tconst);field(cp,'候选作品',r.candidate_title,true);field(cp,'年份 / 类型',[r.candidate_year,r.candidate_type].filter(Boolean).join(' · '));addLink('打开 IMDb 候选',`https://www.imdb.com/title/${encodeURIComponent(r.candidate_tconst)}/`);addLink('搜索商品标题',`https://www.google.com/search?q=${encodeURIComponent('"'+r.amazon_title+'" film')}`);$('rule').textContent='先确认是否为同一作品。VHS/DVD/蓝光等载体差异不影响 match；翻拍、续集、合集与单片、作品类型冲突属于反证。'}else{field(ap,'角色',r.role);field(ap,'Amazon 原始署名',r.amazon_raw_name,true);field(cp,'IMDb ID',r.candidate_nconst);field(cp,'候选人物',r.candidate_name,true);field(cp,'主要职业',r.candidate_profession);field(cp,'出生年',r.candidate_birth_year);addLink('打开 IMDb 人物',`https://www.imdb.com/name/${encodeURIComponent(r.candidate_nconst)}/`);addLink('独立搜索对应作品',`https://www.imdb.com/find/?q=${encodeURIComponent(r.amazon_title)}&s=tt`);addLink('网页交叉核对',`https://www.google.com/search?q=${encodeURIComponent('"'+r.amazon_title+'" "'+r.candidate_name+'"')}`);$('rule').textContent='同名不等于同人：先由商品标题独立定位作品，再确认该 nconst 的演职员关系。查不到不是反证，应标 uncertain；不要借助系统选出的电影。'}
$('annotator').value=r.annotator||localStorage.getItem('annotation-annotator')||'';$('rationale').value=r.annotation_rationale||'';paintLabels();$('status').textContent=r.gold_label?'此条已标注，可修改后重新保存。':'';$('status').className='status';$('prev').disabled=index===0;$('next').disabled=index===payload.rows.length-1}
function choose(label){selected=label;dirty=true;paintLabels()}
function paintLabels(){document.querySelectorAll('.labelbtn').forEach(b=>b.classList.toggle('selected',b.dataset.label===selected))}
async function save(){const r=payload.rows[index],annotator=$('annotator').value.trim(),rationale=$('rationale').value.trim();try{const out=await api('/api/annotation',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({dataset:currentKey,index,evaluation_id:r.evaluation_id,gold_label:selected,annotator,annotation_rationale:rationale})});Object.assign(r,out);payload.completed=out.completed;localStorage.setItem('annotation-annotator',annotator);dirty=false;$('status').textContent='已安全保存到 CSV。';$('status').className='status';await refreshSummaries();setTimeout(nextPending,250)}catch(e){$('status').textContent=e.message;$('status').className='status error'}}
document.querySelectorAll('.labelbtn').forEach(b=>b.onclick=()=>choose(b.dataset.label));$('save').onclick=save;$('prev').onclick=()=>move(-1);$('next').onclick=()=>move(1);$('pendingOnly').onchange=()=>{const ids=visibleIndices();if(ids.length&&!ids.includes(index))show(ids[0])};$('annotator').oninput=$('rationale').oninput=()=>dirty=true;
document.addEventListener('keydown',e=>{if(e.ctrlKey&&e.key==='Enter'){e.preventDefault();save();return}if(['INPUT','TEXTAREA'].includes(document.activeElement.tagName))return;if(e.key==='1')choose('match');if(e.key==='2')choose('not_match');if(e.key==='3')choose('uncertain');if(e.key==='ArrowLeft')move(-1);if(e.key==='ArrowRight')move(1)});window.onbeforeunload=e=>{if(dirty){e.preventDefault();e.returnValue=''}};
(async()=>{try{await refreshSummaries();await loadDataset('calibration_movie')}catch(e){$('status').textContent=e.message;$('status').className='status error'}})();
</script></body></html>'''


def make_handler(store: AnnotationStore, token: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            print(f"[annotation-ui] {self.address_string()} - {fmt % args}")

        def _json(self, payload, status=HTTPStatus.OK):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            return secrets.compare_digest(self.headers.get("X-Annotation-Token", ""), token)

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/":
                body = HTML.replace("__TOKEN__", json.dumps(token)).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if not self._authorized():
                self._json({"error": "无效的本地会话"}, HTTPStatus.FORBIDDEN)
                return
            try:
                if parsed.path == "/api/datasets":
                    self._json(store.summaries())
                elif parsed.path == "/api/rows":
                    dataset = parse_qs(parsed.query).get("dataset", [""])[0]
                    self._json(store.public_payload(dataset))
                else:
                    self._json({"error": "页面不存在"}, HTTPStatus.NOT_FOUND)
            except AnnotationError as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        def do_POST(self):
            if not self._authorized():
                self._json({"error": "无效的本地会话"}, HTTPStatus.FORBIDDEN)
                return
            if urlparse(self.path).path != "/api/annotation":
                self._json({"error": "接口不存在"}, HTTPStatus.NOT_FOUND)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 32_768:
                    raise AnnotationError("请求内容大小无效")
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                result = store.update(
                    str(data.get("dataset", "")), int(data.get("index", -1)),
                    str(data.get("evaluation_id", "")), str(data.get("gold_label", "")),
                    str(data.get("annotator", "")), str(data.get("annotation_rationale", "")),
                )
                self._json(result)
            except (AnnotationError, ValueError, TypeError, json.JSONDecodeError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="启动本地实体匹配人工标注界面")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机")
    parser.add_argument("--port", type=int, default=8765, help="监听端口")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()
    store = AnnotationStore()
    token = secrets.token_urlsafe(24)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(store, token))
    url = f"http://{args.host}:{server.server_port}/"
    print(f"标注界面已启动：{url}")
    print("保持此窗口开启；完成后按 Ctrl+C 关闭。")
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n标注界面已关闭。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
