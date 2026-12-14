"""Autenticacao (JWT), autorizacao (papeis) e assinatura de servico (HMAC) do gateway."""
import datetime
import logging
import os
import secrets
import time
import uuid
from collections import defaultdict, deque

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from sqlalchemy import Column, Integer, String, Boolean, DateTime, func
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from database import Base, SessionLocal, ReplicaSessionLocal
import servicetoken

log = logging.getLogger("auth")
ROLES = ("traveler", "analyst", "admin")
_ROLE_LEVEL = {name: idx for idx, name in enumerate(ROLES, start=1)}
ALGO = "HS256"
JWT_ISSUER = os.getenv("JWT_ISSUER", "hospedasync-gateway")
JWT_AUDIENCE = os.getenv("JWT_AUDIENCE", "hospedasync-api")
JWT_TTL_MINUTES = int(os.getenv("JWT_TTL_MINUTES", "30"))
MIN_PASSWORD = 10
MIN_SECRET_LEN = 16
MAX_FAILS, WINDOW = 5, 60

JWT_SECRET = os.getenv("JWT_SECRET")
if not JWT_SECRET:
    JWT_SECRET = secrets.token_hex(32)
    log.warning("JWT_SECRET ausente: segredo aleatorio em memoria; tokens NAO sobrevivem a restart "
                "(e divergem entre replicas). Defina JWT_SECRET no ambiente.")

_ph = PasswordHasher()
_DUMMY_HASH = _ph.hash(secrets.token_hex(16))  # equaliza o tempo quando o usuario nao existe
_bearer = HTTPBearer(auto_error=False)
router = APIRouter()


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, unique=True, nullable=False, index=True)
    password_hash = Column(String, nullable=False)
    role = Column(String, nullable=False, default="analyst")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    disabled = Column(Boolean, nullable=False, default=False)


def get_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_table(db: Session):
    User.__table__.create(bind=db.get_bind(), checkfirst=True)


# ---------- senha / token ----------
def hash_password(p: str) -> str:
    return _ph.hash(p)


def verify_password(p: str, h: str) -> bool:
    try:
        return _ph.verify(h, p)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False


def validate_security_config() -> None:
    """Valida segredos obrigatorios em producao; falha fechada se ausentes ou curtos."""
    jwt_secret = os.getenv("JWT_SECRET", "")
    service_secret = os.getenv("SERVICE_SECRET", "")
    if len(jwt_secret) < MIN_SECRET_LEN:
        raise RuntimeError("JWT_SECRET ausente ou menor que 16 caracteres.")
    if len(service_secret) < MIN_SECRET_LEN:
        raise RuntimeError("SERVICE_SECRET ausente ou menor que 16 caracteres.")


def create_token(username: str, role: str):
    now = int(time.time())
    ttl = JWT_TTL_MINUTES * 60
    claims = {
        "sub": username,
        "role": role,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "iat": now,
        "exp": now + ttl,
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, JWT_SECRET, algorithm=ALGO), ttl


# ---------- limite de tentativas ----------
_FAILS = defaultdict(deque)


def _key(request: Request, username: str):
    ip = request.client.host if request.client else "?"
    return (ip, username.lower())


def _check_rate(key):
    q = _FAILS[key]
    now = time.monotonic()
    while q and now - q[0] > WINDOW:
        q.popleft()
    if len(q) >= MAX_FAILS:
        retry = max(1, int(WINDOW - (now - q[0])) + 1)
        raise HTTPException(429, "Muitas tentativas. Tente novamente em instantes.",
                            headers={"Retry-After": str(retry)})


def reset_rate_limit():
    _FAILS.clear()


# ---------- schemas ----------
class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    username: str
    password: str


class CreateUserRequest(BaseModel):
    username: str
    password: str
    role: str = "traveler"


# ---------- dependencias ----------
def _user_from_replica(username: str):
    """Leitura do usuario na replica quando o primario esta indisponivel; sem replica, 503 (nao 500)."""
    if ReplicaSessionLocal is None:
        raise HTTPException(503, "Banco indisponivel")
    rdb = ReplicaSessionLocal()
    try:
        return rdb.query(User).filter(User.username == username).first()
    except DBAPIError:
        raise HTTPException(503, "Banco indisponivel")
    finally:
        rdb.close()


def current_user(creds: HTTPAuthorizationCredentials = Depends(_bearer),
                 db: Session = Depends(get_session)) -> User:
    bad = HTTPException(401, "Nao autenticado", headers={"WWW-Authenticate": "Bearer"})
    if creds is None or creds.scheme.lower() != "bearer":
        raise bad
    try:
        claims = jwt.decode(
            creds.credentials,
            JWT_SECRET,
            algorithms=[ALGO],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
            options={"require": ["exp", "sub", "iat", "jti", "iss", "aud"]},
        )
    except jwt.PyJWTError:
        raise bad
    try:
        user = db.query(User).filter(User.username == claims["sub"]).first()
    except DBAPIError:
        user = _user_from_replica(claims["sub"])  # primario fora: autentica pela replica (somente leitura)
    if user is None or user.disabled:
        raise bad
    return user  # papel vem do banco, nao do token (revogacao de papel vale na hora)


def require_role(role: str):
    if role not in ROLES:
        raise ValueError(role)

    def dep(user: User = Depends(current_user)) -> User:
        if _ROLE_LEVEL.get(user.role, 0) >= _ROLE_LEVEL[role]:
            return user
        raise HTTPException(403, "Permissao insuficiente")
    return dep


def check_service_headers(request_headers, worker_id: str, endpoint: str) -> None:
    """Chamavel de dentro do handler; levanta 401 se a assinatura HMAC nao confere."""
    secret = os.getenv("SERVICE_SECRET", "")
    if not servicetoken.verify(secret, request_headers, worker_id, endpoint):
        raise HTTPException(401, "Assinatura de servico invalida")


async def verify_service_request(request: Request) -> None:
    """Dependencia: le o corpo JSON (worker_id, endpoint) e valida o HMAC."""
    try:
        body = await request.json()
        wid, ep = str(body["worker_id"]), str(body["endpoint"])
    except Exception:
        raise HTTPException(401, "Assinatura de servico invalida")
    check_service_headers(request.headers, wid, ep)


# ---------- seed ----------
def seed_admin(db: Session) -> bool:
    user, pwd = os.getenv("ADMIN_USER"), os.getenv("ADMIN_PASSWORD")
    if not user or not pwd:
        log.warning("ADMIN_USER/ADMIN_PASSWORD ausentes: nenhum admin criado.")
        return False
    ensure_table(db)
    if db.query(User).filter(User.username == user).first():
        return False
    if len(pwd) < MIN_PASSWORD:
        log.warning("ADMIN_PASSWORD menor que %d caracteres: admin nao criado.", MIN_PASSWORD)
        return False
    db.add(User(username=user, password_hash=hash_password(pwd), role="admin"))
    db.commit()
    return True


DEMO_USERS = {
    "demo_admin": "admin",
    "demo_analista": "analyst",
    "demo_cliente": "traveler",
}


def seed_demo_users(db: Session) -> int:
    """Idempotently provision the documented demo accounts with Argon2 hashes."""
    password = os.getenv("DEMO_USERS_PASSWORD", "hospeda12345")
    if len(password) < MIN_PASSWORD:
        raise RuntimeError(f"DEMO_USERS_PASSWORD deve ter ao menos {MIN_PASSWORD} caracteres")
    ensure_table(db)
    changed = 0
    for username, role in DEMO_USERS.items():
        matches = db.query(User).filter(func.lower(User.username) == username).all()
        if len(matches) > 1:
            raise RuntimeError(f"Mais de um usuario corresponde a {username}; seed interrompido")
        user = matches[0] if matches else None
        if user is None:
            db.add(User(username=username, password_hash=hash_password(password), role=role))
            changed += 1
            continue
        dirty = False
        if user.username != username:
            user.username = username
            dirty = True
        if not verify_password(password, user.password_hash):
            user.password_hash = hash_password(password)
            dirty = True
        if user.role != role:
            user.role = role
            dirty = True
        if user.disabled:
            user.disabled = False
            dirty = True
        changed += int(dirty)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise
    return changed


def _validate_credentials(username: str, password: str) -> str:
    clean = username.strip().lower()
    if len(clean) < 2 or len(clean) > 64:
        raise HTTPException(422, "username deve ter entre 2 e 64 caracteres")
    if len(password) < MIN_PASSWORD:
        raise HTTPException(422, f"Senha deve ter ao menos {MIN_PASSWORD} caracteres")
    return clean


def provision_user(db: Session, username: str, password: str, role: str, *, update: bool = False) -> tuple[User, bool]:
    """Cria (ou atualiza com update=True) usuario no PostgreSQL. Retorna (user, created)."""
    clean = username.strip().lower()
    if len(clean) < 2 or len(clean) > 64:
        raise ValueError("username deve ter entre 2 e 64 caracteres")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Senha deve ter ao menos {MIN_PASSWORD} caracteres")
    if role not in ROLES:
        raise ValueError(f"role deve ser um de {ROLES}")
    ensure_table(db)
    existing = db.query(User).filter(func.lower(User.username) == clean).first()
    if existing:
        if not update:
            raise FileExistsError(f"Usuario '{clean}' ja existe")
        existing.password_hash = hash_password(password)
        existing.role = role
        existing.disabled = False
        db.commit()
        return existing, False
    user = User(username=clean, password_hash=hash_password(password), role=role)
    db.add(user)
    db.commit()
    return user, True


# ---------- rotas ----------
@router.post("/auth/register", status_code=201)
def register(req: RegisterRequest, db: Session = Depends(get_session)):
    username = _validate_credentials(req.username, req.password)
    try:
        if db.query(User).filter(func.lower(User.username) == username).first():
            raise HTTPException(409, "Usuario ja existe")
        db.add(User(username=username, password_hash=hash_password(req.password), role="traveler"))
        db.commit()
    except HTTPException:
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Usuario ja existe")
    except DBAPIError:
        db.rollback()
        raise HTTPException(503, "Banco indisponivel")
    token, ttl = create_token(username, "traveler")
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": ttl,
        "role": "traveler",
        "username": username,
    }


@router.post("/auth/login")
def login(req: LoginRequest, request: Request, db: Session = Depends(get_session)):
    username = req.username.strip().lower()
    key = _key(request, username)
    _check_rate(key)
    try:
        user = db.query(User).filter(func.lower(User.username) == username).first()
    except DBAPIError:
        user = _user_from_replica(username)
    ok = verify_password(req.password, user.password_hash if user else _DUMMY_HASH)
    if not (user and ok) or user.disabled:
        _FAILS[key].append(time.monotonic())
        raise HTTPException(401, "Credenciais invalidas")
    _FAILS.pop(key, None)
    token, ttl = create_token(user.username, user.role)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": ttl,
        "role": user.role,
        "username": user.username,
    }


@router.get("/auth/me")
def me(user: User = Depends(current_user)):
    return {
        "username": user.username,
        "role": user.role,
        "user": {"username": user.username, "role": user.role},
    }


@router.post("/auth/users", status_code=201)
def create_user(req: CreateUserRequest, _: User = Depends(require_role("admin")),
                db: Session = Depends(get_session)):
    username = req.username.strip().lower()
    if req.role not in ROLES:
        raise HTTPException(422, f"role deve ser um de {ROLES}")
    if len(req.password) < MIN_PASSWORD:
        raise HTTPException(422, f"Senha deve ter ao menos {MIN_PASSWORD} caracteres")
    if not username:
        raise HTTPException(422, "username vazio")
    if db.query(User).filter(func.lower(User.username) == username).first():
        raise HTTPException(409, "Usuario ja existe")
    db.add(User(username=username, password_hash=hash_password(req.password), role=req.role))
    db.commit()
    return {"username": username, "role": req.role}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Provisiona usuario local no PostgreSQL.")
    parser.add_argument("--username", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--role", default="traveler", choices=ROLES)
    parser.add_argument("--update", action="store_true")
    args = parser.parse_args()
    session = SessionLocal()
    try:
        user, created = provision_user(session, args.username, args.password, args.role, update=args.update)
        action = "criado" if created else "atualizado"
        print(f"Usuario '{user.username}' ({user.role}) {action}.")
    finally:
        session.close()
