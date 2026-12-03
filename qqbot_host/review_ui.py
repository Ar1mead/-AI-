"""Local operator review panel (standard library only).

A tiny HTTP server that serves a single-page UI for:
- viewing the review queue (failures highlighted red);
- resolving an item with one of the four operator choices;
- editing a few operator settings (retrieval limits, Ollama endpoints).

It is an operator adapter, NOT part of the cognitive core. It reads/writes the
ReviewQueue and a settings JSON only. No new dependency, no external network.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse, parse_qs

from .review_queue import (
    VALID_RESOLUTIONS,
    ReviewQueue,
    ReviewQueueError,
)


DEFAULT_SETTINGS: dict[str, Any] = {
    "max_items": 20,
    "total_chars": 16000,
    "ollama_base_url": "http://localhost:11434",
    "embedding_model": "nomic-embed-text",
    "generation_model": "my-gemma",
}


class SettingsStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict[str, Any]:
        result = dict(DEFAULT_SETTINGS)
        if not self.path.exists():
            return result
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return result
        if isinstance(data, Mapping):
            for key in result:
                if key in data:
                    result[key] = data[key]
        return result

    def save(self, data: Mapping[str, Any]) -> dict[str, Any]:
        current = self.load()
        for key in current:
            if key in data:
                current[key] = data[key]
        if not isinstance(current["max_items"], int) or not 1 <= current["max_items"] <= 32:
            raise ReviewQueueError("max_items must be 1..32")
        if not isinstance(current["total_chars"], int) or not 256 <= current["total_chars"] <= 32768:
            raise ReviewQueueError("total_chars must be 256..32768")
        for key in ("ollama_base_url", "embedding_model", "generation_model"):
            if not isinstance(current[key], str) or not current[key].strip():
                raise ReviewQueueError(f"{key} must be non-empty text")
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(self.path)
        return current


def _html() -> str:
    return """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>QQBOT 待处理面板</title>
<style>
:root{--bg:#f7f7f5;--card:#fff;--ink:#2c2c2a;--muted:#6b6b66;--line:#e3e3de;
--red:#c0392b;--redbg:#fdeceb;--amber:#9a6700;--green:#1d7a4f;}
*{box-sizing:border-box}
body{margin:0;font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
background:var(--bg);color:var(--ink)}
header{padding:18px 24px;background:var(--card);border-bottom:1px solid var(--line)}
h1{font-size:17px;margin:0;font-weight:600}
.sub{color:var(--muted);font-size:12px;margin-top:4px}
.wrap{max-width:1000px;margin:0 auto;padding:20px 24px 60px}
.stats{display:flex;gap:12px;margin-bottom:18px}
.stat{flex:1;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.stat b{font-size:24px;display:block;font-weight:600}
.stat span{font-size:12px;color:var(--muted)}
.stat.alert b{color:var(--red)}
.tabs{display:flex;gap:6px;margin-bottom:14px}
.tab{padding:7px 14px;border:1px solid var(--line);background:var(--card);border-radius:8px;
cursor:pointer;font-size:13px}
.tab.on{background:var(--ink);color:#fff;border-color:var(--ink)}
.item{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--amber);
border-radius:10px;padding:14px 16px;margin-bottom:10px}
.item.pending{border-left-color:var(--red);background:var(--redbg)}
.item.resolved{border-left-color:var(--green);opacity:.75}
.item-head{display:flex;justify-content:space-between;gap:10px;align-items:center}
.badge{font-size:11px;padding:2px 8px;border-radius:99px;background:#eee;color:var(--muted)}
.badge.pending{background:var(--red);color:#fff}
.badge.resolved{background:var(--green);color:#fff}
.item .content{margin-top:8px;white-space:pre-wrap;word-break:break-word}
.detail{color:var(--muted);font-size:12px;margin-top:6px}
.actions{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
button{padding:6px 12px;border:1px solid var(--line);background:#fff;border-radius:7px;
cursor:pointer;font-size:12px}
button:hover{border-color:var(--ink)}
button.primary{background:var(--ink);color:#fff}
.empty{color:var(--muted);text-align:center;padding:40px 0}
.settings{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px}
.row{display:flex;align-items:center;gap:12px;margin-bottom:12px}
.row label{width:180px;color:var(--muted)}
.row input{flex:1;padding:7px 10px;border:1px solid var(--line);border-radius:7px;font:inherit}
.msg{font-size:12px;margin-top:8px;color:var(--green)}
</style>
</head>
<body>
<header><h1>QQBOT 待处理面板</h1>
<div class="sub">失败事项标红 · 裁决后转绿 · 数据存本地 review_queue.json</div></header>
<div class="wrap">
<div class="stats">
<div class="stat"><b id="s-total">0</b><span>全部</span></div>
<div class="stat alert"><b id="s-pending">0</b><span>待处理（红）</span></div>
<div class="stat"><b id="s-resolved">0</b><span>已处理（绿）</span></div>
</div>
<div class="tabs">
<div class="tab on" data-tab="queue">待处理事项</div>
<div class="tab" data-tab="settings">设置</div>
</div>
<div id="queue-view">
<div class="row" style="max-width:420px">
<label>按类型筛选</label>
<select id="filter" style="flex:1;padding:7px;border:1px solid var(--line);border-radius:7px">
<option value="">全部</option>
<option value="model_format">模型输出不合格</option>
<option value="revision_target">修订指向出错</option>
<option value="quote_mismatch">引用与原文不符</option>
<option value="ollama_unavailable">Ollama 故障</option>
</select></div>
<div id="list"></div>
</div>
<div id="settings-view" style="display:none">
<div class="settings">
<div class="row"><label>检索条数上限</label><input id="set-max_items" type="number"></div>
<div class="row"><label>检索字符上限</label><input id="set-total_chars" type="number"></div>
<div class="row"><label>Ollama 地址</label><input id="set-ollama_base_url"></div>
<div class="row"><label>Embedding 模型</label><input id="set-embedding_model"></div>
<div class="row"><label>生成模型</label><input id="set-generation_model"></div>
<div class="row"><label></label><button class="primary" onclick="saveSettings()">保存设置</button></div>
<div class="msg" id="set-msg"></div>
</div></div>
</div>
<script>
let ITEMS=[];
async function load(){
  const r=await fetch('/api/items'); const d=await r.json(); ITEMS=d.items||[];
  document.getElementById('s-total').textContent=d.counts.total;
  document.getElementById('s-pending').textContent=d.counts.pending;
  document.getElementById('s-resolved').textContent=d.counts.resolved;
  render();
}
function esc(s){return (s||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
function render(){
  const f=document.getElementById('filter').value;
  const list=ITEMS.filter(i=>!f||i.failure_class===f);
  const el=document.getElementById('list');
  if(!list.length){el.innerHTML='<div class="empty">没有事项</div>';return;}
  el.innerHTML=list.map(i=>{
    const pend=i.status==='pending';
    const acts=pend?`<div class="actions">
      <button class="primary" onclick="resolve('${i.item_id}','discard')">废弃</button>
      <button onclick="resolve('${i.item_id}','merge')">融入历史记忆</button>
      <button onclick="resolve('${i.item_id}','new')">存为新记忆</button>
      <button onclick="manual('${i.item_id}')">手动改</button>
    </div>`:'';
    return `<div class="item ${i.status}">
      <div class="item-head"><div><b>${esc(i.item_id)}</b>
        <span class="badge ${i.status}">${pend?'待处理':'已处理'}</span></div>
        <span class="badge">${esc(i.failure_class)}</span></div>
      <div class="content">${esc(i.content)}</div>
      <div class="detail">根因: ${esc(i.root_cause)} · ${esc(i.detail)}</div>
      ${i.resolution?`<div class="detail">裁决: ${esc(i.resolution)} ${esc(i.operator_note||'')}</div>`:''}
      ${acts}</div>`;
  }).join('');
}
async function resolve(id,res){
  const note=prompt('处理备注（可留空）:','')||'';
  await fetch('/api/resolve',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({item_id:id,resolution:res,operator_note:note})});
  load();
}
async function manual(id){
  const note=prompt('手动处理结果说明:','')||'';
  if(!note)return;
  await fetch('/api/resolve',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({item_id:id,resolution:'manual',operator_note:note})});
  load();
}
async function loadSettings(){
  const d=await (await fetch('/api/settings')).json();
  Object.keys(d).forEach(k=>{const el=document.getElementById('set-'+k);if(el)el.value=d[k];});
}
async function saveSettings(){
  const keys=['max_items','total_chars','ollama_base_url','embedding_model','generation_model'];
  const data={};keys.forEach(k=>{const el=document.getElementById('set-'+k);data[k]=el?(k==='max_items'||k==='total_chars'?parseInt(el.value):el.value):undefined;});
  const r=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  document.getElementById('set-msg').textContent=r.ok?'已保存':'保存失败: '+await r.text();
}
document.getElementById('filter').addEventListener('change',render);
document.querySelectorAll('.tab').forEach(t=>t.onclick=()=>{
  document.querySelectorAll('.tab').forEach(x=>x.classList.remove('on'));t.classList.add('on');
  const s=t.dataset.tab==='settings';
  document.getElementById('queue-view').style.display=s?'none':'block';
  document.getElementById('settings-view').style.display=s?'block':'none';
  if(s)loadSettings();
});
load();
</script>
</body></html>"""


class ReviewHandler(BaseHTTPRequestHandler):
    queue: ReviewQueue
    settings: SettingsStore

    def log_message(self, fmt: str, *args: Any) -> None:
        pass  # keep the console clean

    def _send(self, code: int, body: str, content_type: str = "application/json; charset=utf-8") -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code: int, payload: Any) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False))

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in {"/", "/index.html"}:
            self._send(200, _html(), "text/html; charset=utf-8")
            return
        if path == "/api/items":
            items = self.queue.list_items()
            self._json(200, {
                "items": [i.to_dict() for i in items],
                "counts": self.queue.counts(),
            })
            return
        if path == "/api/settings":
            self._json(200, self.settings.load())
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        body = self._body()
        try:
            if path == "/api/resolve":
                item_id = str(body.get("item_id", ""))
                resolution = str(body.get("resolution", ""))
                if resolution not in VALID_RESOLUTIONS:
                    self._json(400, {"error": "invalid resolution"})
                    return
                item = self.queue.resolve(
                    item_id, resolution=resolution,
                    operator_note=str(body.get("operator_note", "")),
                    target_memory_id=body.get("target_memory_id"),
                    target_claim_id=body.get("target_claim_id"),
                )
                self._json(200, item.to_dict())
                return
            if path == "/api/settings":
                self._json(200, self.settings.save(body))
                return
        except ReviewQueueError as exc:
            self._json(400, {"error": str(exc)})
            return
        self._json(404, {"error": "not found"})


def serve(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    queue_path: Path | str = ".qqbot-data/review_queue.json",
    settings_path: Path | str = ".qqbot-data/review_settings.json",
) -> None:
    """Start the local panel. Binds loopback only; Ctrl+C to stop."""
    if host not in {"127.0.0.1", "localhost"}:
        raise ReviewQueueError("review UI must bind to loopback only")
    handler = type(
        "BoundReviewHandler",
        (ReviewHandler,),
        {
            "queue": ReviewQueue(queue_path),
            "settings": SettingsStore(settings_path),
        },
    )
    server = ThreadingHTTPServer((host, port), handler)
    print(f"QQBOT 待处理面板: http://{host}:{port}  (Ctrl+C 停止)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
