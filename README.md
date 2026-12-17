# CRM de vendas

Funil para registrar oportunidades, valores e próximos retornos.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app:app --reload
```

Aplicação: `http://127.0.0.1:8000`; documentação da API: `/docs`.
