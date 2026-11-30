from fastapi import FastAPI, HTTPException, Depends, Header
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
import httpx
import os
import uuid
import time
import random
import json
import hmac
import hashlib
import base64
from pathlib import Path
from typing import Optional

from database import init_db, SessionLocal, JobHistory
from distlock import acquire_lock, release_lock, is_locked, check_connection

app = FastAPI(title="HospedaSync API Gateway", version="1.0.0")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

ACTIVE_WORKERS = {}

# =========================================================
# AUTENTICAÇÃO JWT (HMAC-SHA256 NATIVO)
# =========================================================
JWT_SECRET = os.getenv("JWT_SECRET", "hospedasync_secret_key_2026")

def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()

# Usuários iniciais para demonstração
USERS_DB = {
    "admin": {
        "username": "admin",
        "password_hash": hash_password("admin123"),
        "role": "ADMIN"
    },
    "cliente": {
        "username": "cliente",
        "password_hash": hash_password("cliente123"),
        "role": "CLIENTE"
    }
}

def create_jwt_token(username: str, role: str) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    payload_data = {
        "sub": username,
        "role": role,
        "exp": int(time.time()) + 86400  # 24 horas
    }
    payload = base64.urlsafe_b64encode(json.dumps(payload_data).encode()).rstrip(b"=").decode()
    signing_input = f"{header}.{payload}".encode()
    signature = base64.urlsafe_b64encode(hmac.new(JWT_SECRET.encode(), signing_input, hashlib.sha256).digest()).rstrip(b"=").decode()
    return f"{header}.{payload}.{signature}"

def verify_jwt_token(token: str) -> dict:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("Token inválido")
        header, payload, signature = parts
        signing_input = f"{header}.{payload}".encode()
        expected_sig = base64.urlsafe_b64encode(hmac.new(JWT_SECRET.encode(), signing_input, hashlib.sha256).digest()).rstrip(b"=").decode()
        if not hmac.compare_digest(signature, expected_sig):
            raise ValueError("Assinatura inválida")
        padded_payload = payload + "=" * ((4 - len(payload) % 4) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded_payload).decode())
        if data.get("exp", 0) < time.time():
            raise ValueError("Token expirado")
        return data
    except Exception:
        raise HTTPException(status_code=401, detail="Sessão inválida ou expirada. Faça login novamente.")

class LoginRequest(BaseModel):
    username: str
    password: str

class RegisterUserRequest(BaseModel):
    username: str
    password: str
    role: str = "CLIENTE"

class RegisterWorkerRequest(BaseModel):
    worker_id: str
    endpoint: str

class TriggerJobRequest(BaseModel):
    hotel_name: str
    checkin_date: str
    checkout_date: str

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@app.on_event("startup")
def startup_event():
    try:
        init_db()
    except Exception as e:
        print(f"Aguardando conexão com o banco de dados... ({e})")

@app.get("/")
async def read_index():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": "HospedaSync API Gateway online."}

@app.get("/login")
async def read_login():
    login_file = STATIC_DIR / "login.html"
    if login_file.exists():
        return FileResponse(str(login_file))
    raise HTTPException(status_code=404, detail="Página de login não encontrada.")

@app.post("/auth/login")
def login(req: LoginRequest):
    user = USERS_DB.get(req.username.lower())
    if not user or user["password_hash"] != hash_password(req.password):
        raise HTTPException(status_code=401, detail="Usuário ou senha incorretos.")
    token = create_jwt_token(user["username"], user["role"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"username": user["username"], "role": user["role"]}
    }

@app.post("/auth/register")
def register_user(req: RegisterUserRequest):
    uname = req.username.lower().strip()
    if len(uname) < 3:
        raise HTTPException(status_code=400, detail="O usuário deve ter pelo menos 3 caracteres.")
    if uname in USERS_DB:
        raise HTTPException(status_code=409, detail="Este nome de usuário já está em uso.")
    role = req.role.upper() if req.role.upper() in ["ADMIN", "CLIENTE"] else "CLIENTE"
    USERS_DB[uname] = {
        "username": uname,
        "password_hash": hash_password(req.password),
        "role": role
    }
    token = create_jwt_token(uname, role)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"username": uname, "role": role}
    }

@app.get("/auth/me")
def get_current_user(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Token não fornecido.")
    token = authorization.split(" ")[1]
    data = verify_jwt_token(token)
    return {"username": data["sub"], "role": data["role"]}

@app.get("/health")
def health():
    redis_ok = check_connection()
    return {
        "status": "UP",
        "service": "api-gateway",
        "registered_workers": len(ACTIVE_WORKERS),
        "redis_lock_connection": "UP" if redis_ok else "DOWN"
    }

@app.get("/locks/{hotel_name}")
def get_lock_status(hotel_name: str):
    return {"hotel_name": hotel_name, "locked": is_locked(hotel_name)}

@app.post("/registry/register")
def register_worker(req: RegisterWorkerRequest):
    ACTIVE_WORKERS[req.worker_id] = {
        "endpoint": req.endpoint,
        "last_seen": time.time()
    }
    return {"status": "REGISTERED", "worker_id": req.worker_id}

@app.get("/registry/nodes")
def get_registered_nodes():
    now = time.time()
    valid_workers = {k: v for k, v in ACTIVE_WORKERS.items() if now - v["last_seen"] < 15}
    return {"active_nodes": valid_workers, "count": len(valid_workers)}

@app.get("/history")
def get_history(db: Session = Depends(get_db)):
    records = db.query(JobHistory).order_by(JobHistory.created_at.desc()).limit(50).all()
    return records

@app.post("/jobs/dispatch")
async def dispatch_job(req: TriggerJobRequest, db: Session = Depends(get_db)):
    now = time.time()
    valid_workers = {k: v for k, v in ACTIVE_WORKERS.items() if now - v["last_seen"] < 15}
    default_worker_url = os.getenv("WORKER_SERVICE_URL", "http://worker-node:8001")
    
    if valid_workers:
        selected_id, node_info = random.choice(list(valid_workers.items()))
        target_url = node_info["endpoint"]
    else:
        selected_id = "default-worker"
        target_url = default_worker_url

    job_id = f"job-{uuid.uuid4().hex[:8]}"
    payload = {
        "job_id": job_id,
        "hotel_name": req.hotel_name,
        "checkin_date": req.checkin_date,
        "checkout_date": req.checkout_date
    }

    if not acquire_lock(req.hotel_name, owner_id=job_id):
        raise HTTPException(
            status_code=409,
            detail=f"O hotel '{req.hotel_name}' ja esta sendo processado por outra requisicao. Tente novamente em instantes."
        )

    try:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(f"{target_url}/scrape", json=payload)
                if response.status_code != 200:
                    raise HTTPException(status_code=502, detail="Erro retornado pelo no worker.")
                worker_data = response.json()

        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Falha ao conectar ao Worker ({target_url}): {str(exc)}"
            )

        try:
            db_job = JobHistory(
                job_id=worker_data["job_id"],
                hotel_name=worker_data["hotel_name"],
                daily_rate=worker_data["daily_rate"],
                processed_by=worker_data["processed_by"],
                processing_time_ms=worker_data["processing_time_ms"],
                checkin_date=worker_data["checkin_date"],
                checkout_date=worker_data["checkout_date"]
            )
            db.add(db_job)
            db.commit()
        except Exception as e:
            db.rollback()
            print(f"Erro ao salvar no banco: {e}")

        return {
            "gateway_status": "SUCCESS",
            "dispatched_to": target_url,
            "selected_worker_id": selected_id,
            "result": worker_data
        }
    finally:
        release_lock(req.hotel_name, owner_id=job_id)