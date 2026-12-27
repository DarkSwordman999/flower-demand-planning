"""Small authenticated local research UI shared by independent ML branches."""
import hmac
import secrets
from fastapi import Header, HTTPException
from fastapi.responses import HTMLResponse

def access(key):
    if not key or len(key)<16:raise ValueError("ML_RESEARCH_KEY must be at least 16 characters")
    def check(x_ml_key: str=Header(default="")):
        if not hmac.compare_digest(x_ml_key.encode("utf-8"),key.encode("utf-8")):raise HTTPException(401,"Invalid research service key")
    return check

def ui(title,endpoint):
    # No external scripts, input and results remain in the local browser; textContent avoids HTML injection.
    nonce=secrets.token_urlsafe(24)
    html="""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>ML research</title>
<style>body{font:16px system-ui;max-width:900px;margin:40px auto;padding:18px;background:#f5f7fb;color:#14243b}textarea,pre{width:100%;box-sizing:border-box;padding:12px;border:1px solid #9faab8;background:#fff}button{padding:10px 20px;margin:12px 0;background:#24478f;color:white;border:0;border-radius:6px}pre{white-space:pre-wrap;overflow-wrap:anywhere}input{padding:8px}small{color:#555}</style>
<h1>""" + title + """</h1><p>Исследовательская модель. Не используется для решений по кредитам или закупкам. Основное приложение продолжает работать по штатным правилам.</p>
<label>Ключ исследовательского сервиса <input type="password" id="key" autocomplete="off"></label>
<p>JSON запроса (контракт <a href="openapi.json">OpenAPI</a>):</p><textarea id="payload" rows="12" spellcheck="false"></textarea><br>
<button id="go">Рассчитать</button><button id="model">Версия модели</button><pre id="result">Результат будет здесь</pre>
<script>
const out=document.getElementById('result');
async function request(path,method,payload){try{
let r=await fetch(path,{method,headers:{'Content-Type':'application/json','X-ML-Key':document.getElementById('key').value},...(payload?{body:JSON.stringify(payload)}:{})});
out.textContent=JSON.stringify(await r.json(),null,2);
}catch(e){out.textContent=String(e)}}
document.getElementById('go').onclick=()=>{try{request('""" +endpoint+ """','POST',JSON.parse(document.getElementById('payload').value))}catch(e){out.textContent=String(e)}};
document.getElementById('model').onclick=()=>request('v1/model','GET');
</script></html>"""
    html=html.replace("<style>",f' <style nonce="{nonce}">').replace("<script>",f'<script nonce="{nonce}">')
    csp=f"default-src 'self'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    return HTMLResponse(html,headers={"Content-Security-Policy":csp})

def mount_research(base,research,path="/ml"):
    """Mount before SPA catch-all; do not replace any authoritative API route."""
    if any(getattr(r,"path",None)==path for r in base.router.routes):
        raise ValueError("Research route already exists")
    base.mount(path,research,name="ml_research_"+path.replace("/","_"))
    mounted=base.router.routes.pop()
    base.router.routes.insert(0,mounted)
    return base
