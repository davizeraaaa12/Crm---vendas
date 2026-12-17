from contextlib import asynccontextmanager, contextmanager
from datetime import date
from pathlib import Path
import sqlite3
from typing import Iterator, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

DB_PATH = Path(__file__).with_name("crm.db")
STAGES = {"new", "contacted", "proposal", "won", "lost"}
STAGE_TRANSITIONS = {
    "new": {"contacted", "lost"},
    "contacted": {"proposal", "lost"},
    "proposal": {"contacted", "won", "lost"},
    "won": set(),
    "lost": set(),
}


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize() -> None:
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY,
            company TEXT NOT NULL,
            contact TEXT NOT NULL,
            email TEXT,
            stage TEXT NOT NULL CHECK(stage IN ('new','contacted','proposal','won','lost')),
            value_cents INTEGER NOT NULL CHECK(value_cents >= 0),
            next_followup TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        if conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0:
            conn.executemany(
                "INSERT INTO leads(company,contact,email,stage,value_cents,next_followup) VALUES(?,?,?,?,?,?)",
                [
                    ("Clínica Horizonte", "Marina Lopes", "marina@example.test", "proposal", 240000, date.today().isoformat()),
                    ("Mercado Estrela", "Paulo Nunes", "paulo@example.test", "contacted", 89000, date.today().isoformat()),
                    ("Studio Forma", "Bianca Reis", "bianca@example.test", "new", 125000, None),
                ],
            )


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize()
    yield


app = FastAPI(title="CRM de Vendas", version="0.1.0", lifespan=lifespan)


class LeadInput(BaseModel):
    company: str = Field(min_length=2, max_length=120)
    contact: str = Field(min_length=2, max_length=100)
    email: str | None = Field(default=None, max_length=160)
    value_cents: int = Field(default=0, ge=0, le=5_000_000_000)
    next_followup: date | None = None


class StageInput(BaseModel):
    stage: Literal["new", "contacted", "proposal", "won", "lost"]


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home():
    return PAGE


@app.get("/api/leads")
def list_leads():
    with db() as conn:
        rows = conn.execute("SELECT * FROM leads ORDER BY COALESCE(next_followup,'9999-12-31'), id DESC").fetchall()
    return [dict(row) for row in rows]


@app.get("/api/summary")
def summary():
    with db() as conn:
        row = conn.execute("""
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN stage IN ('new','contacted','proposal') THEN value_cents ELSE 0 END),0) AS pipeline_cents,
                   SUM(CASE WHEN stage='won' THEN 1 ELSE 0 END) AS won
            FROM leads
        """).fetchone()
    return {key: row[key] or 0 for key in ("total", "pipeline_cents", "won")}


@app.post("/api/leads", status_code=201)
def create_lead(payload: LeadInput):
    with db() as conn:
        cursor = conn.execute(
            "INSERT INTO leads(company,contact,email,stage,value_cents,next_followup) VALUES(?,?,?,'new',?,?)",
            (payload.company.strip(), payload.contact.strip(), payload.email, payload.value_cents, payload.next_followup.isoformat() if payload.next_followup else None),
        )
        return dict(conn.execute("SELECT * FROM leads WHERE id=?", (cursor.lastrowid,)).fetchone())


@app.patch("/api/leads/{lead_id}/stage")
def update_stage(lead_id: int, payload: StageInput):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        lead = conn.execute("SELECT stage FROM leads WHERE id=?", (lead_id,)).fetchone()
        if lead is None:
            raise HTTPException(404, "Oportunidade não encontrada.")
        if payload.stage not in STAGE_TRANSITIONS[lead["stage"]]:
            raise HTTPException(409, "Essa mudança de etapa não é permitida.")
        conn.execute("UPDATE leads SET stage=? WHERE id=?", (payload.stage, lead_id))
        row = conn.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
    return dict(row)


PAGE = """<!doctype html><html lang='pt-BR'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>CRM de Vendas</title>
<style>body{font:15px system-ui;margin:0;background:#f3f6fa;color:#20314a}main{max-width:1050px;margin:40px auto;padding:0 18px}.muted{color:#718096}.cards{display:flex;gap:12px;margin:22px 0}.card,section{flex:1;background:white;border:1px solid #e2e8f0;border-radius:10px;padding:16px}.value{font-size:24px;font-weight:700}form{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0}input,button,select{padding:9px;border:1px solid #d9e0e9;border-radius:6px;background:white}button{cursor:pointer;background:#4569df;color:white}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:11px 8px;border-bottom:1px solid #edf0f4;font-size:13px}@media(max-width:700px){.cards{flex-direction:column}table{font-size:11px}}</style>
<main><h1>CRM de vendas</h1><p class='muted'>Acompanhe oportunidades e não deixe o próximo retorno passar.</p><div class='cards'><div class='card'>Contatos<div class='value' id='total'>—</div></div><div class='card'>Valor no funil<div class='value' id='pipeline'>—</div></div><div class='card'>Vendas ganhas<div class='value' id='won'>—</div></div></div><section><h2>Nova oportunidade</h2><form id='form'><input name='company' placeholder='Empresa' required><input name='contact' placeholder='Pessoa de contato' required><input name='email' type='email' placeholder='E-mail'><input name='value' type='number' min='0' step='0.01' placeholder='Valor estimado R$'><input name='next_followup' type='date'><button>Adicionar</button></form><table><thead><tr><th>Empresa / contato</th><th>Valor</th><th>Próximo retorno</th><th>Etapa</th><th>Atualizar</th></tr></thead><tbody id='rows'></tbody></table></section></main>
<script>const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));const stages={new:'Novo',contacted:'Contatado',proposal:'Proposta',won:'Ganho',lost:'Perdido'};const next={new:['contacted','lost'],contacted:['proposal','lost'],proposal:['contacted','won','lost'],won:[],lost:[]};const money=n=>new Intl.NumberFormat('pt-BR',{style:'currency',currency:'BRL'}).format(n/100);async function api(u,o){let r=await fetch(u,{...o,headers:{'Content-Type':'application/json',...(o?.headers||{})}}),d=await r.json();if(!r.ok)throw Error(d.detail||'Erro');return d}async function load(){let [a,s]=await Promise.all([api('/api/leads'),api('/api/summary')]);document.querySelector('#total').textContent=s.total;document.querySelector('#pipeline').textContent=money(s.pipeline_cents);document.querySelector('#won').textContent=s.won;document.querySelector('#rows').innerHTML=a.map(x=>`<tr><td><b>${esc(x.company)}</b><br>${esc(x.contact)}</td><td>${money(x.value_cents)}</td><td>${esc(x.next_followup||'—')}</td><td>${stages[x.stage]}</td><td><select onchange='stage(${x.id},this.value)'><option value='${x.stage}'>${stages[x.stage]}</option>${(next[x.stage]||[]).map(k=>`<option value='${k}'>${stages[k]}</option>`).join('')}</select></td></tr>`).join('')}async function stage(id,value){try{await api('/api/leads/'+id+'/stage',{method:'PATCH',body:JSON.stringify({stage:value})});load()}catch(e){alert(e.message)}}document.querySelector('#form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{await api('/api/leads',{method:'POST',body:JSON.stringify({company:f.get('company'),contact:f.get('contact'),email:f.get('email')||null,value_cents:Math.round(Number(f.get('value')||0)*100),next_followup:f.get('next_followup')||null})});e.target.reset();load()}catch(err){alert(err.message)}};load();</script></html>"""
